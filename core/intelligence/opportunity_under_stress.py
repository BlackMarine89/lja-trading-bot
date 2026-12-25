"""
Opportunity Under Stress — hunt decoupled alpha when macro is under pressure.

Not a fear kill-switch: boosts/selects pairs that outperform BTC with independent volume.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)

_CELAH_CACHE: dict[str, dict[str, Any]] = {}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _pair_key(pair: str) -> str:
    try:
        return config.normalize_pair(str(pair or ""))
    except Exception:
        return str(pair or "").strip().upper()


def _bar_return(df: pd.DataFrame | None, bars: int) -> float:
    if df is None or df.empty or len(df) < bars + 2:
        return 0.0
    close = df["close"].astype(float)
    a = _f(close.iloc[-2])
    b = _f(close.iloc[-2 - bars])
    if b <= 0:
        return 0.0
    return (a / b) - 1.0


def _volume_spike_ratio(df: pd.DataFrame | None, *, min_bars: int = 12) -> float:
    if df is None or df.empty or "volume" not in df.columns or len(df) < min_bars + 2:
        return 1.0
    tail = df["volume"].astype(float)
    last = _f(tail.iloc[-2])
    avg = _f(tail.iloc[-(min_bars + 1) : -2].mean())
    if avg <= 0:
        return 1.0
    return max(0.0, last / avg)


def compute_rs_vs_btc(
    df_coin: pd.DataFrame | None,
    df_btc: pd.DataFrame | None,
    *,
    lookback: int | None = None,
) -> dict[str, Any]:
    """Relative strength: coin return minus BTC return (positive = decoupled strength)."""
    lb = int(lookback or getattr(config, "STRESS_RS_LOOKBACK_BARS", 6) or 6)
    rc = _bar_return(df_coin, lb)
    rb = _bar_return(df_btc, lb)
    spread = rc - rb
    # +2% RS spread → ~0.74; flat → 0.5; -2% → ~0.26
    rs_score = _clamp(0.5 + spread * 12.0)
    return {
        "coin_ret": round(rc, 5),
        "btc_ret": round(rb, 5),
        "rs_spread": round(spread, 5),
        "rs_score": round(rs_score, 4),
    }


def compute_volume_decouple(
    df_coin: pd.DataFrame | None,
    df_btc: pd.DataFrame | None,
    *,
    coin_vol_ratio: float = 0.0,
) -> dict[str, Any]:
    """Volume decoupling: coin volume spike independent of BTC volume."""
    coin_vr = _f(coin_vol_ratio) if coin_vol_ratio > 0 else _volume_spike_ratio(df_coin)
    btc_vr = _volume_spike_ratio(df_btc)
    ratio = coin_vr / max(btc_vr, 0.55)
    excess = max(0.0, ratio - 1.0)
    min_excess = float(getattr(config, "STRESS_VOLUME_DECOUPLE_MIN", 0.25) or 0.25)
    decouple_score = _clamp((excess - min_excess * 0.5) / 1.2) if excess >= min_excess * 0.35 else 0.0
    return {
        "coin_vol_ratio": round(coin_vr, 4),
        "btc_vol_ratio": round(btc_vr, 4),
        "vol_decouple_ratio": round(ratio, 4),
        "vol_decouple_score": round(decouple_score, 4),
    }


def score_celah_opportunity(
    pair: str,
    df_coin: pd.DataFrame | None,
    df_btc: pd.DataFrame | None = None,
    *,
    coin_vol_ratio: float = 0.0,
) -> dict[str, Any]:
    """Composite celah score 0..1 + tier STRONG | MODERATE | NONE."""
    if not bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
        return {
            "pair": _pair_key(pair),
            "celah_score": 0.0,
            "celah_tier": "NONE",
            "is_celah": False,
            "enabled": False,
        }

    rs = compute_rs_vs_btc(df_coin, df_btc)
    vd = compute_volume_decouple(df_coin, df_btc, coin_vol_ratio=coin_vol_ratio)
    vol_bonus = _clamp(min(1.0, _f(coin_vol_ratio if coin_vol_ratio > 0 else vd.get("coin_vol_ratio")) / 2.0))

    celah_score = _clamp(
        0.42 * _f(rs.get("rs_score"))
        + 0.33 * _f(vd.get("vol_decouple_score"))
        + 0.25 * vol_bonus
    )

    strong_min = float(getattr(config, "STRESS_CELAH_STRONG_MIN", 0.62) or 0.62)
    moderate_min = float(getattr(config, "STRESS_CELAH_MODERATE_MIN", 0.48) or 0.48)
    rs_min = float(getattr(config, "STRESS_RS_SPREAD_MIN", 0.004) or 0.004)

    rs_spread = _f(rs.get("rs_spread"))
    vol_ok = _f(vd.get("vol_decouple_score")) >= 0.35 or _f(vd.get("coin_vol_ratio")) >= 1.35
    is_celah = rs_spread >= rs_min and (vol_ok or rs_spread >= rs_min * 3.0)

    if celah_score >= strong_min and is_celah:
        tier = "STRONG"
    elif celah_score >= moderate_min and is_celah:
        tier = "MODERATE"
    else:
        tier = "NONE"

    out = {
        "pair": _pair_key(pair),
        "enabled": True,
        "celah_score": round(celah_score, 4),
        "celah_tier": tier,
        "is_celah": bool(is_celah and tier != "NONE"),
        "rs_vs_btc": rs,
        "volume_decouple": vd,
        "updated_at": time.time(),
    }
    _CELAH_CACHE[_pair_key(pair)] = out
    return out


def lookup_celah_from_scanner(engine: Any, pair: str) -> dict[str, Any]:
    """Read celah fields from last scanner row or in-memory cache."""
    pk = _pair_key(pair)
    dash = getattr(engine, "_scanner_dashboard", None) or {}
    for bucket in ("ranked_candidates", "deep_candidates", "display_candidates"):
        for row in dash.get(bucket) or []:
            if not isinstance(row, dict):
                continue
            if _pair_key(row.get("pair") or "") == pk:
                if row.get("celah_score") is not None:
                    return {
                        "pair": pk,
                        "celah_score": _f(row.get("celah_score")),
                        "celah_tier": str(row.get("celah_tier") or "NONE"),
                        "is_celah": bool(row.get("is_celah")),
                        "rs_spread": _f((row.get("rs_vs_btc") or {}).get("rs_spread")
                            if isinstance(row.get("rs_vs_btc"), dict)
                            else row.get("rs_spread")),
                    }
    return dict(_CELAH_CACHE.get(pk) or {"pair": pk, "celah_score": 0.0, "celah_tier": "NONE"})


def get_market_stress_context(engine: Any | None = None) -> dict[str, Any]:
    sent: dict[str, Any] = {}
    if engine is not None:
        raw = getattr(engine, "_market_sentiment", None)
        if isinstance(raw, dict):
            sent = raw
    score = _f(sent.get("score"), 50.0)
    classification = str(sent.get("classification") or "")
    fear_labels = frozenset({"Extreme Fear", "Fear"})
    extreme = classification in fear_labels and score <= float(
        getattr(config, "STRESS_EXTREME_FEAR_SCORE_MAX", 35.0) or 35.0
    )
    pressured = extreme or (
        classification in fear_labels
        and score <= float(getattr(config, "STRESS_FEAR_SCORE_MAX", 45.0) or 45.0)
    )
    return {
        "classification": classification,
        "sentiment_score": round(score, 1),
        "extreme_fear": extreme,
        "market_pressured": pressured,
    }


def apply_celah_market_boost(market_components: dict[str, Any], celah: dict[str, Any]) -> dict[str, Any]:
    """Small market_score boost for ranked watchlist priority (not auto-entry)."""
    if not bool(celah.get("is_celah")):
        return market_components
    tier = str(celah.get("celah_tier") or "")
    mult = 1.0
    if tier == "STRONG":
        mult = float(getattr(config, "STRESS_CELAH_MARKET_BOOST_STRONG", 1.10) or 1.10)
    elif tier == "MODERATE":
        mult = float(getattr(config, "STRESS_CELAH_MARKET_BOOST_MODERATE", 1.04) or 1.04)
    raw = _f(market_components.get("market_score"))
    market_components = dict(market_components)
    market_components["market_score_raw"] = market_components.get("market_score_raw", raw)
    market_components["market_score"] = round(raw * mult, 5)
    market_components["celah_boost_mult"] = mult
    return market_components


def apply_stress_decision_adjustments(
    trace: dict[str, Any],
    *,
    engine: Any | None = None,
    celah: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Tiered entry under pressure — celah kuat = micro entry + edge relief;
    no celah in extreme fear = tighter required edge (not global block).
    """
    if not bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
        return trace

    pair = str(trace.get("pair") or "")
    if celah is None and engine is not None:
        celah = lookup_celah_from_scanner(engine, pair)
    celah = celah or {}
    stress = get_market_stress_context(engine)

    trace["celah"] = {
        "score": _f(celah.get("celah_score")),
        "tier": str(celah.get("celah_tier") or "NONE"),
        "is_celah": bool(celah.get("is_celah")),
        "rs_spread": _f(celah.get("rs_spread") or (celah.get("rs_vs_btc") or {}).get("rs_spread")),
    }
    trace["market_stress"] = stress

    tier = str(celah.get("celah_tier") or "NONE")
    edge_boost = 0.0
    req_edge_delta = 0.0
    size_mult = 1.0

    if tier == "STRONG":
        edge_boost = float(getattr(config, "STRESS_CELAH_EDGE_BOOST_STRONG", 0.035) or 0.035)
        size_mult = float(getattr(config, "STRESS_CELAH_SIZE_MULT_STRONG", 0.45) or 0.45)
    elif tier == "MODERATE":
        edge_boost = float(getattr(config, "STRESS_CELAH_EDGE_BOOST_MODERATE", 0.018) or 0.018)
        size_mult = float(getattr(config, "STRESS_CELAH_SIZE_MULT_MODERATE", 0.32) or 0.32)

    if stress.get("extreme_fear"):
        if tier == "NONE":
            req_edge_delta = float(getattr(config, "STRESS_NO_CELAH_EDGE_PENALTY", 0.04) or 0.04)
        elif tier == "MODERATE":
            req_edge_delta = float(getattr(config, "STRESS_MODERATE_CELAH_EDGE_DELTA", -0.01) or -0.01)
        elif tier == "STRONG":
            req_edge_delta = float(getattr(config, "STRESS_STRONG_CELAH_EDGE_DELTA", -0.025) or -0.025)
    elif stress.get("market_pressured") and tier == "STRONG":
        edge_boost += 0.01

    if edge_boost:
        cur = _f(trace.get("final_edge_score"))
        trace["final_edge_score"] = round(_clamp(cur + edge_boost), 4)
        trace["celah_edge_boost"] = round(edge_boost, 4)

    if req_edge_delta:
        cur_req = _f(trace.get("required_edge"))
        trace["required_edge"] = round(
            max(
                float(getattr(config, "EDGE_REQUIRED_MIN", 0.42) or 0.42),
                cur_req + req_edge_delta,
            ),
            4,
        )
        trace["celah_required_edge_delta"] = round(req_edge_delta, 4)

    if tier in ("STRONG", "MODERATE") and bool(celah.get("is_celah")):
        trace["stress_gap_size_mult"] = round(size_mult, 4)
        trace["celah_micro_entry"] = True

    if tier == "STRONG" and stress.get("market_pressured"):
        log.info(
            "[CELAH_ENTRY] pair=%s tier=STRONG celah=%.3f rs=%+.3f%% fear=%s size_mult=%.2f",
            pair[:20],
            _f(celah.get("celah_score")),
            _f(trace["celah"].get("rs_spread")) * 100.0,
            stress.get("classification"),
            _f(trace.get("stress_gap_size_mult"), 1.0),
        )

    return trace


def apply_stress_execution_gate(
    *,
    confidence: float,
    tier: Any,
    trace: dict[str, Any],
    engine: Any | None = None,
) -> tuple[bool, float, str]:
    """
    Extreme fear: only tighten tier C/D — never block strong celah tier A/B.
    Returns (allow_adjusted, min_conf_effective, note).
    """
    stress = get_market_stress_context(engine)
    celah_tier = str((trace.get("celah") or {}).get("tier") or trace.get("celah_tier") or "NONE")
    min_conf = float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48)

    if not stress.get("extreme_fear"):
        return True, min_conf, ""

    tier_name = str(getattr(tier, "value", tier) or tier).upper()
    if celah_tier in ("STRONG", "MODERATE") and tier_name in ("A", "B"):
        return True, min_conf, "celah_tier_ab_ok"

    if tier_name == "C" and celah_tier == "NONE":
        min_conf += float(getattr(config, "STRESS_EXTREME_FEAR_TIER_C_DELTA", 0.07) or 0.07)
        if confidence < min_conf:
            return False, min_conf, "extreme_fear_tier_c_no_celah"

    return True, min_conf, ""


def rank_celah_candidates(
    candidates: list[dict[str, Any]],
    *,
    min_score: float | None = None,
    max_n: int | None = None,
) -> list[dict[str, Any]]:
    min_score = float(min_score or getattr(config, "STRESS_CELAH_MODERATE_MIN", 0.48) or 0.48)
    max_n = int(max_n or getattr(config, "STRESS_CELAH_DASHBOARD_N", 12) or 12)
    rows: list[dict[str, Any]] = []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        score = _f(row.get("celah_score"))
        if score < min_score * 0.85:
            continue
        rs = row.get("rs_vs_btc") if isinstance(row.get("rs_vs_btc"), dict) else {}
        vd = row.get("volume_decouple") if isinstance(row.get("volume_decouple"), dict) else {}
        rows.append(
            {
                "pair": row.get("pair"),
                "celah_score": score,
                "celah_tier": row.get("celah_tier"),
                "is_celah": row.get("is_celah"),
                "market_score": row.get("market_score"),
                "rs_spread_pct": round(_f(rs.get("rs_spread")) * 100.0, 3),
                "coin_ret_pct": round(_f(rs.get("coin_ret")) * 100.0, 3),
                "btc_ret_pct": round(_f(rs.get("btc_ret")) * 100.0, 3),
                "coin_vol_ratio": _f(vd.get("coin_vol_ratio")),
                "vol_decouple_ratio": _f(vd.get("vol_decouple_ratio")),
                "predictive_confidence": row.get("predictive_confidence"),
                "trap_risk": row.get("trap_risk"),
            }
        )
    rows.sort(key=lambda r: (_f(r.get("celah_score")), _f(r.get("market_score"))), reverse=True)
    return rows[:max_n]


def build_celah_pasar_snapshot(engine: Any | None = None) -> dict[str, Any]:
    """Dashboard payload — celah pairs under current market stress."""
    dash = getattr(engine, "_scanner_dashboard", None) if engine is not None else None
    dash = dash if isinstance(dash, dict) else {}
    candidates = list(dash.get("ranked_candidates") or []) + list(dash.get("deep_candidates") or [])
    stress = get_market_stress_context(engine)
    gaps = rank_celah_candidates(candidates)
    live_open: list[str] = []
    if engine is not None:
        for pos in getattr(engine, "open_positions", []) or []:
            pk = _pair_key(getattr(pos, "pair", "") or "")
            if pk:
                live_open.append(pk)

    return {
        "enabled": bool(getattr(config, "STRESS_CELAH_ENABLED", True)),
        "updated_at": time.time(),
        "market_stress": stress,
        "gaps": gaps,
        "gap_count": len(gaps),
        "strong_count": sum(1 for g in gaps if str(g.get("celah_tier")) == "STRONG"),
        "live_open_pairs": live_open,
        "philosophy": "selective_aggressive_not_fearful",
    }


def inject_celah_into_watchlist(
    watchlist: list[str],
    *,
    engine: Any | None = None,
    max_inject: int | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Prepend STRONG celah pairs from last scanner (selective, not fear block)."""
    meta: dict[str, Any] = {"injected": [], "skipped": "disabled"}
    if not bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
        return watchlist, meta

    max_inject = int(max_inject or getattr(config, "STRESS_CELAH_WATCHLIST_INJECT", 4) or 4)
    dash = getattr(engine, "_scanner_dashboard", None) if engine is not None else None
    dash = dash if isinstance(dash, dict) else {}
    gaps = (dash.get("celah_pasar") or {}).get("gaps") or []
    if not gaps:
        gaps = rank_celah_candidates(
            list(dash.get("ranked_candidates") or []) + list(dash.get("deep_candidates") or [])
        )

    existing = {_pair_key(p) for p in watchlist}
    injected: list[str] = []
    for row in gaps:
        if str(row.get("celah_tier") or "") != "STRONG":
            continue
        pair = _pair_key(row.get("pair") or "")
        if not pair or pair in existing:
            continue
        injected.append(pair)
        existing.add(pair)
        if len(injected) >= max_inject:
            break

    if not injected:
        return watchlist, {**meta, "skipped": "no_strong_celah"}

    boosted = injected + [_pair_key(p) for p in watchlist if _pair_key(p) not in set(injected)]
    return boosted, {"injected": injected, "n_after": len(boosted)}


def refresh_celah_cache_from_scanner(scan: dict[str, Any]) -> None:
    for bucket in ("ranked_candidates", "deep_candidates", "display_candidates"):
        for row in scan.get(bucket) or []:
            if isinstance(row, dict) and row.get("pair"):
                pk = _pair_key(row["pair"])
                if row.get("celah_score") is not None:
                    _CELAH_CACHE[pk] = {
                        "pair": pk,
                        "celah_score": row.get("celah_score"),
                        "celah_tier": row.get("celah_tier"),
                        "is_celah": row.get("is_celah"),
                        "rs_spread": _f((row.get("rs_vs_btc") or {}).get("rs_spread")),
                    }
