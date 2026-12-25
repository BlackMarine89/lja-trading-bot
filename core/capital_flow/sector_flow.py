"""
Volume expansion + capital flow score + orchestrator tick.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import config

from core.capital_flow.sector_breadth import breadth_label, compute_sector_breadth
from core.capital_flow.sector_classifier import classify_asset, classify_pairs
from core.capital_flow.sector_leaders import compute_sector_leaders
from core.capital_flow.sector_momentum import compute_sector_momentum
from core.capital_flow.sector_registry import canonicalize_sector
from core.ops.safe_persistence import atomic_write_json_safe, load_json_safe

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "capital_flow_state.json"
_HISTORY_PATH = _REPO / "data" / "ops" / "capital_flow_history.jsonl"

_VOLUME_LABELS = ("CONTRACTING", "NORMAL", "EXPANDING", "SURGING")
_FLOW_LABELS = ("COLD", "WEAK", "NEUTRAL", "STRONG", "HOT")


def _enabled() -> bool:
    return bool(getattr(config, "CAPITAL_FLOW_ENABLED", True))


def _interval_s() -> float:
    return float(getattr(config, "CAPITAL_FLOW_COLLECT_INTERVAL_S", 300) or 300)


def _f(v: Any, d: float = 0.0) -> float:
    try:
        return float(v) if v is not None else d
    except (TypeError, ValueError):
        return d


def volume_expansion_label(ratio: float) -> str:
    if ratio < 0.85:
        return "CONTRACTING"
    if ratio < 1.15:
        return "NORMAL"
    if ratio < 1.6:
        return "EXPANDING"
    return "SURGING"


def flow_score_label(score: float) -> str:
    if score >= 80:
        return "HOT"
    if score >= 60:
        return "STRONG"
    if score >= 40:
        return "NEUTRAL"
    if score >= 20:
        return "WEAK"
    return "COLD"


def build_coin_rows_from_ohlcv(ohlcv_ready: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lightweight coin rows from scanner OHLCV payloads."""
    try:
        from core.sector_rotation import _multi_horizon_returns, _volume_expansion
    except ImportError:
        return []

    rows: list[dict[str, Any]] = []
    for payload in ohlcv_ready or []:
        if not isinstance(payload, dict):
            continue
        pair = str(payload.get("pair") or "")
        if not pair:
            continue
        cls = classify_asset(pair)
        rets = _multi_horizon_returns(payload)
        vol_exp = _volume_expansion(payload.get("df_primary"))
        rows.append(
            {
                "pair": pair,
                "sector": cls["sector"],
                "sector_confidence": cls["confidence"],
                "r15m": rets["r15m"],
                "r1h": rets["r1h"],
                "r4h": rets["r4h"],
                "r24h": rets["r24h"],
                "volume_expansion": vol_exp,
                "vol_ratio": _f(payload.get("vol_ratio"), 1.0),
            }
        )
    return rows


def _compute_volume_expansion(coin_rows: list[dict[str, Any]]) -> dict[str, Any]:
    buckets: dict[str, list[float]] = {}
    for row in coin_rows:
        sec = str(row.get("sector") or "OTHER")
        buckets.setdefault(sec, []).append(_f(row.get("volume_expansion"), 1.0))
    sectors: dict[str, Any] = {}
    for sec, vals in buckets.items():
        if sec == "OTHER" or not vals:
            continue
        avg = sum(vals) / len(vals)
        sectors[sec] = {
            "sector_volume_ratio": round(avg, 3),
            "label": volume_expansion_label(avg),
            "1h_proxy": round(avg, 3),
            "4h_proxy": round(avg, 3),
            "24h_proxy": round(avg, 3),
        }
    return {"sectors": sectors}


def compute_capital_flow_scores(
    breadth: dict[str, Any],
    volume: dict[str, Any],
    leaders: dict[str, Any],
    momentum: dict[str, Any],
) -> dict[str, Any]:
    """capital_flow_score = 40% breadth + 30% vol + 20% leaders + 10% momentum persistence."""
    scores: dict[str, Any] = {}
    b_secs = breadth.get("sectors") or {}
    v_secs = volume.get("sectors") or {}
    l_secs = leaders.get("leaders") or {}
    m_secs = momentum.get("sectors") or {}

    all_sectors = set(b_secs) | set(v_secs) | set(l_secs) | set(m_secs)
    for sec in all_sectors:
        if sec == "OTHER":
            continue
        b = _f((b_secs.get(sec) or {}).get("breadth"), 0.5)
        vol = min(1.0, _f((v_secs.get(sec) or {}).get("sector_volume_ratio"), 1.0) / 2.0)
        leader_rows = l_secs.get(sec) or []
        leader_strength = min(1.0, len(leader_rows) / 3.0) * (
            sum(_f(r.get("r24h_pct")) for r in leader_rows) / max(len(leader_rows), 1) / 10.0 + 0.5
        )
        leader_strength = max(0.0, min(1.0, leader_strength))
        mom = m_secs.get(sec) or {}
        mom_persist = _f(mom.get("persistence"), 0.5)
        if str(mom.get("state")) == "ACCELERATING":
            mom_persist = min(1.0, mom_persist + 0.15)
        elif str(mom.get("state")) == "DECELERATING":
            mom_persist = max(0.0, mom_persist - 0.15)

        raw = 0.40 * b + 0.30 * vol + 0.20 * leader_strength + 0.10 * mom_persist
        score = round(max(0.0, min(100.0, raw * 100.0)), 1)
        scores[sec] = {
            "capital_flow_score": score,
            "label": flow_score_label(score),
            "components": {
                "breadth": round(b * 100, 1),
                "volume": round(vol * 100, 1),
                "leaders": round(leader_strength * 100, 1),
                "momentum": round(mom_persist * 100, 1),
            },
        }
    return {"scores": scores}


def _default_state() -> dict[str, Any]:
    return {"version": 1, "enabled": True, "updated_at": 0.0, "scores": {}}


def load_state() -> dict[str, Any]:
    return load_json_safe(_STATE_PATH, default=_default_state())


def save_state(state: dict[str, Any]) -> bool:
    return atomic_write_json_safe(_STATE_PATH, state, with_checksum=True, backup=True)


def _append_history(row: dict[str, Any]) -> None:
    _HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _HISTORY_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({**row, "ts": time.time()}, default=str) + "\n")


def _gather_coin_rows(engine: Any) -> list[dict[str, Any]]:
    rows = getattr(engine, "_capital_flow_coin_rows", None)
    if isinstance(rows, list) and rows:
        return rows
    scan = getattr(engine, "_scanner_dashboard", {}) or {}
    rows = scan.get("capital_flow_coin_rows")
    if isinstance(rows, list) and rows:
        return rows
    return []


def tick_capital_flow_intelligence(engine: Any, *, force: bool = False) -> dict[str, Any]:
    """Full capital flow cycle — market data first, news context only if available."""
    if not _enabled():
        return {"enabled": False}

    from core.capital_flow.capital_flow_dashboard import build_flow_report
    from core.capital_flow.sector_audit import run_other_audit
    from core.capital_flow.sector_ranking import build_sector_ranking
    from core.capital_flow.sector_rotation import detect_rotation, detect_sector_collapse

    state = load_state()
    now = time.time()
    if not force and now - float(state.get("last_collect_at") or 0) < _interval_s():
        cached = getattr(engine, "_capital_flow", None)
        if isinstance(cached, dict) and cached:
            return cached

    coin_rows = _gather_coin_rows(engine)
    if not coin_rows:
        return state if state.get("scores") else {"enabled": True, "warming": True, "message": "awaiting scan"}

    pairs = [str(r.get("pair") or "") for r in coin_rows if r.get("pair")]
    breadth = compute_sector_breadth(coin_rows)
    volume = _compute_volume_expansion(coin_rows)
    leaders = compute_sector_leaders(coin_rows)
    momentum = compute_sector_momentum(coin_rows)
    scores = compute_capital_flow_scores(breadth, volume, leaders, momentum)

    prior_scores = state.get("scores") or {}
    rotation = detect_rotation(prior_scores, scores.get("scores") or {})
    collapse = detect_sector_collapse(breadth, volume, leaders)
    ranking = build_sector_ranking(scores.get("scores") or {}, breadth, volume, momentum)
    audit = run_other_audit(pairs, coin_rows)

    brief_interval = float(getattr(config, "CAPITAL_FLOW_BRIEF_INTERVAL_S", 1800) or 1800)
    brief = state.get("brief") if isinstance(state.get("brief"), dict) else {}
    if now - float(state.get("last_brief_at") or 0) >= brief_interval or force:
        brief = build_flow_report(
            ranking=ranking,
            rotation=rotation,
            audit=audit,
            scores=scores,
            collapse=collapse,
        )
        state["last_brief_at"] = now

    from core.capital_flow.capital_flow_dashboard import build_ticker_items

    ticker = build_ticker_items(ranking, rotation, collapse, audit, leaders)

    # Market flow bias from top sectors
    ranked = ranking.get("ranking") or []
    top_scores = [float(r.get("score") or 0) for r in ranked[:3]]
    flow_conf = round(sum(top_scores) / max(len(top_scores), 1), 0) if top_scores else 50.0
    if flow_conf >= 65:
        flow_bias = "BULLISH"
    elif flow_conf <= 35:
        flow_bias = "BEARISH"
    else:
        flow_bias = "NEUTRAL"

    out = {
        "enabled": True,
        "updated_at": now,
        "last_collect_at": now,
        "coin_count": len(coin_rows),
        "breadth": breadth,
        "volume": volume,
        "leaders": leaders,
        "momentum": momentum,
        "scores": scores.get("scores") or {},
        "ranking": ranking,
        "rotation": rotation,
        "collapse_warnings": collapse,
        "audit": audit,
        "brief": brief,
        "ticker": ticker,
        "flow_bias": flow_bias,
        "flow_confidence": flow_conf,
        "principle": "Price is truth. Volume is evidence. Capital flow is intent.",
    }
    save_state(out)
    _append_history(
        {
            "type": "snapshot",
            "ranking": [r.get("sector") for r in ranked[:6]],
            "flow_bias": flow_bias,
            "other_ratio": audit.get("other_ratio"),
        }
    )
    setattr(engine, "_capital_flow", out)
    # Enrich sector rotation observer with capital flow overlay
    try:
        sr = dict(getattr(engine, "_sector_rotation", {}) or {})
        sr["capital_flow"] = {
            "ranking": ranked[:10],
            "flow_bias": flow_bias,
            "scores": scores.get("scores") or {},
        }
        setattr(engine, "_sector_rotation", sr)
    except Exception:
        pass
    log.info(
        "[CAPITAL_FLOW] sectors=%d top=%s bias=%s other=%.1f%%",
        len(ranked),
        ranked[0].get("sector") if ranked else "—",
        flow_bias,
        _f(audit.get("other_ratio")) * 100,
    )
    return out
