"""
Sector Rotation Intelligence — Phase 2 (entry bias + allocation + crowd control).

Measures relative sector strength from scanner OHLCV universe.
Does NOT modify exit logic.
"""

from __future__ import annotations

import json
import logging
import os
import statistics as st
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

import config

from core.sector_map import RANKING_SECTORS, SECTORS, resolve_sector

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_SNAPSHOT_PATH = os.path.join(_REPO, "data", "ops", "sector_rotation.json")
_STRENGTH_LOG = os.path.join(_REPO, "data", "ops", "sector_strength_snapshot.jsonl")

DEFAULT_SECTOR_STRENGTH = 0.5

_W_RET = (0.40, 0.30, 0.20, 0.10)  # 15m, 1h, 4h, 24h
_W_SCORE = (0.40, 0.25, 0.20, 0.15)  # return, breadth, volume, leaders


def sector_rotation_enabled() -> bool:
    return bool(getattr(config, "SECTOR_ROTATION_ENABLED", True))


def sector_rotation_enforcement_enabled() -> bool:
    return bool(getattr(config, "SECTOR_ROTATION_ENFORCEMENT", True))


def sector_rotation_shadow_enabled() -> bool:
    return bool(getattr(config, "SECTOR_ROTATION_SHADOW_ENABLED", True))


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _tf_minutes(tf: str) -> int:
    t = str(tf or "1h").strip().lower()
    table = {
        "1m": 1,
        "3m": 3,
        "5m": 5,
        "15m": 15,
        "30m": 30,
        "1h": 60,
        "2h": 120,
        "4h": 240,
        "6h": 360,
        "12h": 720,
        "1d": 1440,
        "d": 1440,
    }
    return table.get(t, 60)


def _closed_bar_return(df: Any, *, bars: int = 1) -> float:
    try:
        if df is None or getattr(df, "empty", True) or len(df) < bars + 2:
            return 0.0
        c0 = _f(df["close"].iloc[-2])
        c1 = _f(df["close"].iloc[-2 - bars])
        if c1 <= 0:
            return 0.0
        return (c0 / c1) - 1.0
    except Exception:
        return 0.0


def _intra_bar_15m_proxy(df: Any) -> float:
    """When primary TF >= 1h, use last closed candle open→close as short-term proxy."""
    try:
        if df is None or getattr(df, "empty", True) or len(df) < 2:
            return 0.0
        c = _f(df["close"].iloc[-2])
        o = _f(df["open"].iloc[-2])
        if o <= 0:
            return 0.0
        return (c / o) - 1.0
    except Exception:
        return 0.0


def _multi_horizon_returns(payload: dict[str, Any]) -> dict[str, float]:
    df_p = payload.get("df_primary")
    df_t = payload.get("df_trend")
    tf_p = str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h")
    tf_t = str(getattr(config, "TIMEFRAME_TREND", "4h") or "4h")
    pm = _tf_minutes(tf_p)
    tm = _tf_minutes(tf_t)
    bars_15 = max(1, round(15 / pm)) if pm <= 15 else 1
    bars_1h = max(1, round(60 / pm))
    bars_4h = max(1, round(240 / tm))
    bars_24h = max(1, round(1440 / tm))
    r15 = _closed_bar_return(df_p, bars=bars_15)
    if pm >= 60:
        r15 = _intra_bar_15m_proxy(df_p)
    return {
        "r15m": r15,
        "r1h": _closed_bar_return(df_p, bars=bars_1h),
        "r4h": _closed_bar_return(df_t, bars=bars_4h),
        "r24h": _closed_bar_return(df_t, bars=bars_24h),
    }


def _volume_expansion(df: Any) -> float:
    try:
        if df is None or getattr(df, "empty", True) or len(df) < 22:
            return 1.0
        vol = df["volume"].astype(float)
        cur = _f(vol.iloc[-2])
        avg = _f(vol.iloc[-22:-2].mean())
        if avg <= 0:
            return 1.0
        return cur / avg
    except Exception:
        return 1.0


def _normalize_unit(raw: dict[str, float]) -> dict[str, float]:
    if not raw:
        return {}
    vals = list(raw.values())
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-12:
        return {k: DEFAULT_SECTOR_STRENGTH for k in raw}
    return {k: round((v - lo) / (hi - lo), 4) for k, v in raw.items()}


def compute_sector_strength_rows(ohlcv_ready: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Phase 2 sector strength — return, breadth, volume expansion, leader count.
    strength_score is normalized 0.0–1.0 across sectors in this scan.
    """
    coin_rows: list[dict[str, Any]] = []
    for payload in ohlcv_ready or []:
        pair = str(payload.get("pair") or "")
        if not pair:
            continue
        rets = _multi_horizon_returns(payload)
        sector_return = (
            _W_RET[0] * rets["r15m"]
            + _W_RET[1] * rets["r1h"]
            + _W_RET[2] * rets["r4h"]
            + _W_RET[3] * rets["r24h"]
        )
        vol_exp = _volume_expansion(payload.get("df_primary"))
        vol_ratio = _f(payload.get("vol_ratio"), 1.0)
        is_leader = rets["r24h"] > 0.05 and max(vol_exp, vol_ratio) > 1.5
        coin_rows.append(
            {
                "pair": pair,
                "sector": resolve_sector(pair),
                "sector_return": sector_return,
                "r15m": rets["r15m"],
                "r1h": rets["r1h"],
                "r4h": rets["r4h"],
                "r24h": rets["r24h"],
                "volume_expansion": vol_exp,
                "is_leader": is_leader,
            }
        )

    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in coin_rows:
        buckets[c["sector"]].append(c)

    raw_return: dict[str, float] = {}
    raw_breadth: dict[str, float] = {}
    raw_volume: dict[str, float] = {}
    raw_leaders: dict[str, float] = {}
    rows: list[dict[str, Any]] = []
    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    other_coins = buckets.get("OTHER") or []

    for sec in RANKING_SECTORS:
        coins = buckets.get(sec) or []
        if not coins:
            continue
        avg_ret = st.mean(c["sector_return"] for c in coins)
        up = sum(1 for c in coins if c["sector_return"] > 0)
        breadth = up / max(len(coins), 1)
        avg_vol_exp = st.mean(c["volume_expansion"] for c in coins)
        leader_n = sum(1 for c in coins if c["is_leader"])
        leader_norm = min(1.0, leader_n / max(len(coins), 1))

        raw_return[sec] = avg_ret
        raw_breadth[sec] = breadth
        raw_volume[sec] = min(3.0, avg_vol_exp) / 3.0
        raw_leaders[sec] = leader_norm

        rows.append(
            {
                "timestamp": ts_str,
                "sector": sec,
                "avg_return_15m": round(st.mean(c["r15m"] for c in coins) * 100.0, 3),
                "avg_return_1h": round(st.mean(c["r1h"] for c in coins) * 100.0, 3),
                "avg_return_4h": round(st.mean(c["r4h"] for c in coins) * 100.0, 3),
                "avg_return_24h": round(st.mean(c["r24h"] for c in coins) * 100.0, 3),
                "breadth": round(breadth, 4),
                "volume_expansion": round(avg_vol_exp, 3),
                "leader_count": leader_n,
                "coin_count": len(coins),
                "_raw_return": avg_ret,
                "_raw_breadth": breadth,
                "_raw_volume": raw_volume[sec],
                "_raw_leaders": leader_norm,
            }
        )

    if not rows:
        return []

    norm_ret = _normalize_unit(raw_return)
    norm_breadth = _normalize_unit(raw_breadth)
    norm_vol = _normalize_unit(raw_volume)
    norm_leaders = _normalize_unit(raw_leaders)

    composite: dict[str, float] = {}
    for r in rows:
        sec = r["sector"]
        comp = (
            _W_SCORE[0] * norm_ret.get(sec, DEFAULT_SECTOR_STRENGTH)
            + _W_SCORE[1] * norm_breadth.get(sec, DEFAULT_SECTOR_STRENGTH)
            + _W_SCORE[2] * norm_vol.get(sec, DEFAULT_SECTOR_STRENGTH)
            + _W_SCORE[3] * norm_leaders.get(sec, DEFAULT_SECTOR_STRENGTH)
        )
        composite[sec] = comp
        r["strength_score"] = round(comp, 4)
        r["strength_score_pct"] = round(comp * 100.0, 1)
        r.pop("_raw_return", None)
        r.pop("_raw_breadth", None)
        r.pop("_raw_volume", None)
        r.pop("_raw_leaders", None)

    rows.sort(key=lambda x: x.get("strength_score", 0), reverse=True)
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    if other_coins:
        rows.append(
            {
                "timestamp": ts_str,
                "sector": "OTHER",
                "avg_return_15m": round(st.mean(c["r15m"] for c in other_coins) * 100.0, 3),
                "avg_return_1h": round(st.mean(c["r1h"] for c in other_coins) * 100.0, 3),
                "avg_return_4h": round(st.mean(c["r4h"] for c in other_coins) * 100.0, 3),
                "avg_return_24h": round(st.mean(c["r24h"] for c in other_coins) * 100.0, 3),
                "breadth": round(
                    sum(1 for c in other_coins if c["sector_return"] > 0) / max(len(other_coins), 1),
                    4,
                ),
                "volume_expansion": round(st.mean(c["volume_expansion"] for c in other_coins), 3),
                "leader_count": sum(1 for c in other_coins if c["is_leader"]),
                "coin_count": len(other_coins),
                "strength_score": DEFAULT_SECTOR_STRENGTH,
                "strength_score_pct": round(DEFAULT_SECTOR_STRENGTH * 100.0, 1),
                "rank": None,
                "monitoring_only": True,
            }
        )
    return rows


def append_strength_snapshots(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path = str(getattr(config, "SECTOR_STRENGTH_SNAPSHOT_PATH", _STRENGTH_LOG) or _STRENGTH_LOG)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, default=str) + "\n")
    except OSError:
        log.debug("[SECTOR_ROTATION] snapshot append failed", exc_info=True)


def compute_scan_cycle_strength(ohlcv_ready: list[dict[str, Any]]) -> dict[str, Any]:
    if not sector_rotation_enabled():
        return {"enabled": False, "mode": "disabled"}

    try:
        rows = compute_sector_strength_rows(ohlcv_ready)
    except Exception:
        log.warning("[SECTOR_ROTATION] strength compute failed — neutral fallback", exc_info=True)
        rows = []
    append_strength_snapshots(rows)
    ranking_rows = [r for r in rows if r.get("sector") != "OTHER" and not r.get("monitoring_only")]
    strength_by_sector = {r["sector"]: r["strength_score"] for r in ranking_rows}
    ranked_sectors = [r["sector"] for r in ranking_rows]
    other_monitor = next((r for r in rows if r.get("sector") == "OTHER"), None)
    top_n = int(getattr(config, "SECTOR_ROTATION_TOP_N", 3) or 3)
    mode = "phase2_enforcement" if sector_rotation_enforcement_enabled() else "observer"

    scan_pairs = [str(x.get("pair") or "") for x in ohlcv_ready if isinstance(x, dict)]
    sector_health: dict[str, Any] = {}
    try:
        from core.dynamic_sector_classifier import (
            build_sector_health_snapshot,
            generate_unclassified_discovery_report,
        )

        sector_health = build_sector_health_snapshot(scan_pairs)
        vol_by_base: dict[str, float] = {}
        for payload in ohlcv_ready or []:
            if not isinstance(payload, dict):
                continue
            from core.sector_map import base_symbol

            b = base_symbol(str(payload.get("pair") or ""))
            vol_by_base[b] = float(payload.get("quote_volume_24h") or payload.get("vol_ratio") or 0)
        generate_unclassified_discovery_report(scan_pairs, volume_by_base=vol_by_base)
    except Exception:
        log.debug("[SECTOR_ROTATION] health snapshot skipped", exc_info=True)

    return {
        "enabled": True,
        "mode": mode,
        "phase": 2.5,
        "enforcement": sector_rotation_enforcement_enabled(),
        "updated_at": time.time(),
        "updated_at_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ranking": ranking_rows,
        "strength_ranking": ranking_rows,
        "other_monitor": other_monitor,
        "ranked_sectors": ranked_sectors,
        "strength_by_sector": strength_by_sector,
        "top_sectors": ranked_sectors[:top_n],
        "weakest_sectors": ranked_sectors[-top_n:] if len(ranked_sectors) >= top_n else [],
        "universe_coins": sum(int(r.get("coin_count") or 0) for r in ranking_rows),
        "other_coin_count": int((other_monitor or {}).get("coin_count") or 0),
        "sector_health": sector_health,
        "fallback_strength": DEFAULT_SECTOR_STRENGTH,
    }


def _sector_trade_metrics(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from core.analytics.edge_longevity_monitor import trade_metrics

    by_sec: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades or []:
        pair = str(t.get("pair") or "")
        if not pair:
            continue
        by_sec[resolve_sector(pair)].append(t)

    rows: list[dict[str, Any]] = []
    for sec in SECTORS:
        batch = by_sec.get(sec) or []
        if not batch:
            continue
        m = trade_metrics(batch)
        rows.append(
            {
                "sector": sec,
                "n": int(m.get("n") or 0),
                "win_rate": round(_f(m.get("wr")), 1),
                "profit_factor": round(_f(m.get("pf")), 2) if m.get("pf") != float("inf") else 99.0,
                "net_pnl_quote": round(_f(m.get("pnl_quote")), 4),
                "expectancy_pct": round(_f(m.get("expectancy_pct")), 3),
            }
        )
    rows.sort(key=lambda x: _f(x.get("profit_factor")), reverse=True)
    return rows


def build_sector_pnl_ranking(trades: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if trades is None:
        try:
            from core.persistence.trade_history_json import load_trade_history_json

            trades = load_trade_history_json()
        except Exception:
            trades = []
    rows = _sector_trade_metrics(trades or [])
    return sorted(rows, key=lambda x: _f(x.get("net_pnl_quote")), reverse=True)


def build_sector_rotation_observer_snapshot(
    engine: Any,
    *,
    scanner_sector_block: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not sector_rotation_enabled():
        return {"enabled": False, "mode": "disabled"}

    scan = getattr(engine, "_scanner_dashboard", None) or {}
    sr = scanner_sector_block if isinstance(scanner_sector_block, dict) else scan.get("sector_rotation") or {}
    if not sr:
        sr = getattr(engine, "_sector_rotation_scan", {}) or {}

    try:
        from core.persistence.trade_history_json import load_trade_history_json
        from core.sector_rotation_proof import sector_proof_progress, slice_sector_proof_trades

        all_trades = load_trade_history_json()
        proof = sector_proof_progress(trades=all_trades)
        trades = slice_sector_proof_trades(all_trades)
    except Exception:
        trades = []
        proof = {"trade_count_epoch": 0, "min_trades_for_proof": 50, "proof_ready": False, "epoch": 1}

    perf = _sector_trade_metrics(trades)
    pnl_rank = sorted(perf, key=lambda x: _f(x.get("net_pnl_quote")), reverse=True)
    min_trades = int(proof.get("min_trades_for_proof") or getattr(config, "SECTOR_ROTATION_MIN_TRADES_FOR_PROOF", 50) or 50)

    try:
        from core.sector_rotation_entry import open_positions_by_sector

        open_by_sec = open_positions_by_sector(engine)
        total_notional = sum(_f(v.get("notional_quote")) for v in open_by_sec.values())
    except Exception:
        open_by_sec = {}
        total_notional = 0.0

    ranking_enriched: list[dict[str, Any]] = []
    perf_by_sec = {p.get("sector"): p for p in perf if isinstance(p, dict)}
    for r in sr.get("ranking") or []:
        if not isinstance(r, dict):
            continue
        sec = str(r.get("sector") or "")
        op = open_by_sec.get(sec) or {}
        op_n = int(op.get("count") or 0)
        op_not = _f(op.get("notional_quote"))
        cap_pct = round(100.0 * op_not / total_notional, 1) if total_notional > 0 else 0.0
        pf = perf_by_sec.get(sec) or {}
        ranking_enriched.append(
            {
                **r,
                "open_positions": op_n,
                "capital_pct": cap_pct,
                "win_rate": pf.get("win_rate"),
                "profit_factor": pf.get("profit_factor"),
            }
        )

    strongest = perf[0] if perf else None
    weakest = perf[-1] if perf else None

    sector_health = sr.get("sector_health") if isinstance(sr.get("sector_health"), dict) else {}
    if not sector_health.get("total_tradable_pairs"):
        try:
            from core.dynamic_sector_classifier import build_sector_health_snapshot

            scan_pairs = [
                str(row.get("pair") or "")
                for row in (scan.get("ranked_candidates") or scan.get("watchlist") or [])
                if isinstance(row, dict) and row.get("pair")
            ]
            sector_health = build_sector_health_snapshot(scan_pairs or None)
        except Exception:
            log.debug("[SECTOR_ROTATION] health snapshot fallback skipped", exc_info=True)

    out: dict[str, Any] = {
        "enabled": True,
        "mode": "phase2_enforcement" if sector_rotation_enforcement_enabled() else "observer",
        "phase": 2.5,
        "enforcement": sector_rotation_enforcement_enabled(),
        "updated_at": time.time(),
        "updated_at_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "strength_ranking": ranking_enriched or sr.get("strength_ranking") or sr.get("ranking") or [],
        "ranked_sectors": sr.get("ranked_sectors") or [],
        "strength_by_sector": sr.get("strength_by_sector") or {},
        "top_sectors": sr.get("top_sectors") or [],
        "weakest_sectors": sr.get("weakest_sectors") or [],
        "other_monitor": sr.get("other_monitor"),
        "sector_health": sector_health,
        "open_by_sector": open_by_sec,
        "sector_performance": perf,
        "sector_pnl_ranking": pnl_rank,
        "trade_count_epoch": int(proof.get("trade_count_epoch") or len(trades or [])),
        "proof_epoch": int(proof.get("epoch") or 1),
        "min_trades_for_proof": min_trades,
        "proof_ready": bool(proof.get("proof_ready") or len(trades or []) >= min_trades),
        "proof_started_at": proof.get("started_at"),
        "proof_reset_note": proof.get("reset_note") or "",
        "strongest_sector": strongest,
        "weakest_sector": weakest,
        "max_positions_per_sector": int(getattr(config, "MAX_POSITIONS_PER_SECTOR", 2) or 2),
    }
    return out


def persist_sector_rotation_snapshot(snapshot: dict[str, Any]) -> None:
    if not snapshot or not isinstance(snapshot, dict):
        return
    path = str(getattr(config, "SECTOR_ROTATION_SNAPSHOT_PATH", _SNAPSHOT_PATH) or _SNAPSHOT_PATH)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2, default=str)
        os.replace(tmp, path)
    except OSError:
        log.debug("[SECTOR_ROTATION] persist failed", exc_info=True)


def tick_sector_rotation_observer(engine: Any) -> dict[str, Any]:
    snap = build_sector_rotation_observer_snapshot(engine)
    if snap.get("enabled"):
        persist_sector_rotation_snapshot(snap)
        top = (snap.get("top_sectors") or [])[:3]
        log.info(
            "[SECTOR_ROTATION] phase2 top=%s epoch_trades=%s proof=%s/%s enforcement=%s",
            ",".join(top) if top else "—",
            snap.get("trade_count_epoch"),
            snap.get("trade_count_epoch"),
            snap.get("min_trades_for_proof"),
            snap.get("enforcement"),
        )
    setattr(engine, "_sector_rotation", snap)
    return snap


def strength_priority(strength: float, all_strengths: list[float]) -> str:
    """Shadow recommendation tier — log only."""
    if not all_strengths:
        return "NORMAL_PRIORITY"
    vals = sorted(all_strengths)
    n = len(vals)
    p25 = vals[max(0, int(n * 0.25) - 1)]
    p75 = vals[min(n - 1, int(n * 0.75))]
    if strength >= p75:
        return "HIGH_PRIORITY"
    if strength <= p25:
        return "LOW_PRIORITY"
    return "NORMAL_PRIORITY"
