"""
Sector Commander V1 — sector-first trade selection.

Sector First, Pair Second: health score, ranking, rotation, veto, allocation, forensics.
"""

from __future__ import annotations

import json
import logging
import os
import statistics as st
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import config

from core.intelligence.sector_commander_database import (
    COMMANDER_SECTORS,
    resolve_commander_sector,
    to_commander_sector,
)

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "sector_commander_state.json"
_FORENSICS_JSONL = _REPO / "data" / "analytics" / "sector_commander_forensics.jsonl"
_ROTATION_JSONL = _REPO / "data" / "analytics" / "sector_rotation_events.jsonl"

# Entry score deltas by health label
_SCORE_DELTA = {
    "ELITE": 20,
    "STRONG": 10,
    "NEUTRAL": 0,
    "WEAK": -15,
    "CRITICAL": -30,
}

_W_HEALTH = (0.25, 0.25, 0.20, 0.20, 0.10)  # RS, breadth, volume, momentum, leaders


def _enabled() -> bool:
    return bool(getattr(config, "SECTOR_COMMANDER_ENABLED", True))


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def health_label(score: float) -> str:
    s = _f(score)
    if s >= 81:
        return "ELITE"
    if s >= 61:
        return "STRONG"
    if s >= 41:
        return "NEUTRAL"
    if s >= 21:
        return "WEAK"
    return "CRITICAL"


def entry_score_delta(label: str) -> int:
    return int(_SCORE_DELTA.get(str(label or "NEUTRAL").upper(), 0) or _SCORE_DELTA.get(label, 0))


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0.0,
        "sectors": {},
        "rankings": {},
        "rotation_events": [],
        "forensics": {"7d": {}, "30d": {}, "90d": {}},
    }


def load_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return _default_state()
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base = _default_state()
            base.update(raw)
            return base
    except Exception:
        pass
    return _default_state()


def save_state(state: dict[str, Any]) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    tmp = _STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, _STATE_PATH)


def _gather_coin_rows(engine: Any | None) -> list[dict[str, Any]]:
    if engine is None:
        return []
    rows = getattr(engine, "_capital_flow_coin_rows", None)
    if isinstance(rows, list) and rows:
        return rows
    scan = getattr(engine, "_scanner_dashboard", {}) or {}
    rows = scan.get("capital_flow_coin_rows")
    if isinstance(rows, list) and rows:
        return rows
    return []


def _btc_return(coin_rows: list[dict[str, Any]]) -> float:
    for row in coin_rows:
        if str(row.get("pair") or "").upper().startswith("BTC/"):
            return _f(row.get("r1h"))
    return 0.0


def _market_median_return(coin_rows: list[dict[str, Any]]) -> float:
    vals = [_f(r.get("r1h")) for r in coin_rows if r.get("pair")]
    if not vals:
        return 0.0
    return st.median(vals)


def compute_sector_metrics(coin_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-commander-sector metrics from scanner coin rows."""
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in coin_rows:
        pair = str(row.get("pair") or "")
        if not pair:
            continue
        sec = resolve_commander_sector(pair, fallback_sector=str(row.get("sector") or ""))
        buckets[sec].append(row)

    btc_r1h = _btc_return(coin_rows)
    market_med = _market_median_return(coin_rows)
    total3_vals = [
        _f(r.get("r1h"))
        for r in coin_rows
        if not str(r.get("pair") or "").upper().startswith("BTC/")
    ]
    total3_med = st.median(total3_vals) if total3_vals else market_med

    sectors: dict[str, Any] = {}
    for sec in COMMANDER_SECTORS:
        coins = buckets.get(sec) or []
        if not coins:
            continue
        r15 = [(_f(c.get("r15m")) * 100) for c in coins]
        r1h = [(_f(c.get("r1h")) * 100) for c in coins]
        r4h = [(_f(c.get("r4h")) * 100) for c in coins]
        r24 = [(_f(c.get("r24h")) * 100) for c in coins]
        avg_r1h = st.mean(r1h) if r1h else 0.0
        med_r1h = st.median(r1h) if r1h else 0.0
        advancing = sum(1 for c in coins if _f(c.get("r1h")) > 0)
        declining = len(coins) - advancing
        breadth_pct = advancing / max(len(coins), 1) * 100.0
        vol_growth = st.mean([_f(c.get("volume_expansion"), 1.0) for c in coins])
        leaders = [
            c
            for c in coins
            if _f(c.get("r24h")) > 0.03 and max(_f(c.get("volume_expansion"), 1), _f(c.get("vol_ratio"), 1)) > 1.3
        ]
        leader_pairs = [str(c.get("pair")) for c in sorted(leaders, key=lambda x: -_f(x.get("r24h")))[:3]]
        rs_btc = avg_r1h / 100.0 - btc_r1h
        rs_total3 = avg_r1h / 100.0 - total3_med
        participation = min(1.0, len(coins) / 8.0)
        single_asset_penalty = 1.0 if len(coins) >= 3 else 0.55
        leader_concentration = (
            max(_f(c.get("r24h")) for c in coins) / max(sum(_f(c.get("r24h")) for c in coins if _f(c.get("r24h")) > 0), 1e-9)
            if coins
            else 0.0
        )
        volume_bonus = 1.0 if len(coins) >= 4 and vol_growth > 1.1 else (0.7 if vol_growth < 0.9 else 1.0)

        sectors[sec] = {
            "sector": sec,
            "asset_count": len(coins),
            "performance": {
                "r15m_pct": round(st.mean(r15), 3) if r15 else 0.0,
                "r1h_pct": round(avg_r1h, 3),
                "r4h_pct": round(st.mean(r4h), 3) if r4h else 0.0,
                "r24h_pct": round(st.mean(r24), 3) if r24 else 0.0,
                "avg_return_pct": round(avg_r1h, 3),
                "median_return_pct": round(med_r1h, 3),
            },
            "breadth": {
                "advancing": advancing,
                "declining": declining,
                "breadth_pct": round(breadth_pct, 1),
                "participation": round(participation, 3),
            },
            "volume": {
                "expansion": round(vol_growth, 3),
                "participation": round(min(1.0, vol_growth / 2.0), 3),
                "single_asset_penalty": single_asset_penalty,
                "volume_bonus": volume_bonus,
            },
            "momentum": _momentum_state(coins),
            "leaders": leader_pairs,
            "leader_count": len(leaders),
            "relative_strength": {
                "vs_btc": round(rs_btc * 100, 3),
                "vs_total3": round(rs_total3 * 100, 3),
            },
            "leader_concentration": round(leader_concentration, 3),
        }
    return {"sectors": sectors, "market": {"btc_r1h_pct": round(btc_r1h * 100, 3), "median_r1h_pct": round(market_med * 100, 3)}}


def _momentum_state(coins: list[dict[str, Any]]) -> dict[str, Any]:
    if not coins:
        return {"short": 0, "medium": 0, "long": 0, "state": "STABLE", "persistence": 0.5}
    short = st.mean([_f(c.get("r15m")) for c in coins])
    medium = st.mean([_f(c.get("r1h")) for c in coins])
    long = st.mean([_f(c.get("r4h")) for c in coins])
    accel = short - medium
    state = "STABLE"
    if short > 0 and medium > 0 and accel > 0.002:
        state = "ACCELERATING"
    elif short < 0 and medium < 0 and accel < -0.002:
        state = "DECELERATING"
    persistence = 0.5 + (0.25 if state == "ACCELERATING" else (-0.2 if state == "DECELERATING" else 0))
    return {
        "short": round(short * 100, 3),
        "medium": round(medium * 100, 3),
        "long": round(long * 100, 3),
        "acceleration": round(accel * 100, 3),
        "state": state,
        "persistence": round(max(0.0, min(1.0, persistence)), 3),
    }


def compute_sector_health_score(metrics: dict[str, Any]) -> dict[str, Any]:
    """SECTOR_HEALTH_SCORE 0-100 with component breakdown."""
    perf = metrics.get("performance") or {}
    breadth = metrics.get("breadth") or {}
    volume = metrics.get("volume") or {}
    momentum = metrics.get("momentum") or {}
    rs = metrics.get("relative_strength") or {}

    rs_score = max(0.0, min(1.0, (_f(rs.get("vs_btc")) + 2.0) / 4.0))
    rs_score = 0.5 * rs_score + 0.5 * max(0.0, min(1.0, (_f(rs.get("vs_total3")) + 2.0) / 4.0))
    breadth_score = max(0.0, min(1.0, _f(breadth.get("breadth_pct")) / 100.0))
    vol_raw = _f(volume.get("expansion"), 1.0)
    vol_score = max(0.0, min(1.0, vol_raw / 2.0)) * _f(volume.get("volume_bonus"), 1.0) * _f(
        volume.get("single_asset_penalty"), 1.0
    )
    mom_score = _f(momentum.get("persistence"), 0.5)
    if str(momentum.get("state")) == "ACCELERATING":
        mom_score = min(1.0, mom_score + 0.1)
    leader_n = int(metrics.get("leader_count") or 0)
    assets = max(1, int(metrics.get("asset_count") or 1))
    leader_score = min(1.0, leader_n / max(3, assets * 0.4))
    if _f(metrics.get("leader_concentration")) > 0.75 and assets < 4:
        leader_score *= 0.6

    components = {
        "relative_strength": round(rs_score * 100, 1),
        "breadth": round(breadth_score * 100, 1),
        "volume_expansion": round(vol_score * 100, 1),
        "momentum": round(mom_score * 100, 1),
        "leader_participation": round(leader_score * 100, 1),
    }
    raw = sum(components[k] * w for k, w in zip(components.keys(), _W_HEALTH))
    health = round(max(0.0, min(100.0, raw)), 1)
    label = health_label(health)
    return {
        "sector_health_score": health,
        "health_label": label,
        "entry_score_delta": entry_score_delta(label),
        "components": components,
    }


def _build_rankings(sector_health: dict[str, Any]) -> dict[str, Any]:
    ranked = sorted(
        sector_health.items(),
        key=lambda x: _f((x[1] or {}).get("sector_health_score")),
        reverse=True,
    )
    top5 = [{"sector": s, **(d or {})} for s, d in ranked[:5]]
    bottom5 = [{"sector": s, **(d or {})} for s, d in ranked[-5:][::-1]]
    improving = [x for x in top5 if str((x.get("momentum") or {}).get("state")) == "ACCELERATING"]
    deteriorating = [
        x for x in bottom5 if str((x.get("momentum") or {}).get("state")) == "DECELERATING"
    ]
    by_volume = sorted(
        ranked,
        key=lambda x: _f(((x[1] or {}).get("volume") or {}).get("expansion")),
        reverse=True,
    )[:5]
    return {
        "top_5": top5,
        "bottom_5": bottom5,
        "improving": improving[:5],
        "deteriorating": deteriorating[:5],
        "most_active": [{"sector": s, **d} for s, d in ranked if _f(d.get("asset_count")) >= 4][:5],
        "highest_volume": [{"sector": s, **(d or {})} for s, d in by_volume],
        "ordered": [s for s, _ in ranked],
    }


def _detect_rotation_events(
    prior: dict[str, Any],
    current: dict[str, Any],
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if not prior:
        return events
    ranked_prior = sorted(prior.items(), key=lambda x: -_f(x[1].get("sector_health_score")))
    ranked_cur = sorted(current.items(), key=lambda x: -_f(x[1].get("sector_health_score")))
    if not ranked_prior or not ranked_cur:
        return events
    src = ranked_prior[0][0]
    dst = ranked_cur[0][0]
    if src != dst:
        delta = _f(ranked_cur[0][1].get("sector_health_score")) - _f(ranked_prior[0][1].get("sector_health_score"))
        strength = abs(delta)
        conf = "HIGH" if strength >= 15 else ("MEDIUM" if strength >= 8 else "LOW")
        events.append(
            {
                "event": "SECTOR_ROTATION_EVENT",
                "source_sector": src,
                "destination_sector": dst,
                "strength": round(strength, 1),
                "confidence": conf,
                "ts": time.time(),
            }
        )
    for sec, cur in current.items():
        prev = prior.get(sec) or {}
        drop = _f(prev.get("sector_health_score")) - _f(cur.get("sector_health_score"))
        if drop >= 12:
            events.append(
                {
                    "event": "SECTOR_ROTATION_EVENT",
                    "source_sector": sec,
                    "destination_sector": ranked_cur[0][0] if ranked_cur else "",
                    "strength": round(drop, 1),
                    "confidence": "MEDIUM",
                    "direction": "OUTFLOW",
                    "ts": time.time(),
                }
            )
    return events


def build_sector_commander_snapshot(engine: Any | None) -> dict[str, Any]:
    coin_rows = _gather_coin_rows(engine)
    if not coin_rows:
        cached = getattr(engine, "_sector_commander", None) if engine else None
        if isinstance(cached, dict) and cached.get("sectors"):
            return cached
        return {"enabled": _enabled(), "warming": True, "message": "awaiting scan data"}

    metrics = compute_sector_metrics(coin_rows)
    sector_health: dict[str, Any] = {}
    for sec, m in (metrics.get("sectors") or {}).items():
        health = compute_sector_health_score(m)
        sector_health[sec] = {**m, **health}

    rankings = _build_rankings(sector_health)
    prior_state = load_state()
    prior_health = prior_state.get("sectors") or {}
    rotation_events = _detect_rotation_events(prior_health, sector_health)

    cf = getattr(engine, "_capital_flow", None) or {} if engine else {}
    snapshot = {
        "enabled": _enabled(),
        "updated_at": time.time(),
        "sectors": sector_health,
        "rankings": rankings,
        "rotation_events": rotation_events[-10:],
        "market": metrics.get("market") or {},
        "capital_flow_overlay": {
            "flow_bias": cf.get("flow_bias"),
            "strongest": (cf.get("ranking") or {}).get("strongest_sector"),
            "weakest": (cf.get("ranking") or {}).get("weakest_sector"),
        },
        "forensics": prior_state.get("forensics") or {},
    }
    return snapshot


def tick_sector_commander(engine: Any, *, force: bool = False) -> dict[str, Any]:
    if not _enabled():
        return {"enabled": False}
    interval = float(getattr(config, "SECTOR_COMMANDER_TICK_INTERVAL_S", 120) or 120)
    last = float(getattr(engine, "_sector_commander_tick_at", 0) or 0)
    now = time.time()
    if not force and now - last < interval:
        cached = getattr(engine, "_sector_commander", None)
        if isinstance(cached, dict) and cached.get("sectors"):
            return cached

    snap = build_sector_commander_snapshot(engine)
    setattr(engine, "_sector_commander", snap)
    setattr(engine, "_sector_commander_tick_at", now)

    if snap.get("sectors"):
        state = load_state()
        state["sectors"] = snap["sectors"]
        state["rankings"] = snap.get("rankings") or {}
        state["rotation_events"] = (state.get("rotation_events") or [])[-50:] + snap.get(
            "rotation_events"
        ) or []
        save_state(state)
        for ev in snap.get("rotation_events") or []:
            _append_jsonl(_ROTATION_JSONL, ev)

    return snap


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def sector_context_for_pair(pair: str, engine: Any | None) -> dict[str, Any]:
    sec = resolve_commander_sector(pair)
    snap = getattr(engine, "_sector_commander", None) if engine else None
    if not isinstance(snap, dict):
        snap = load_state()
    data = (snap.get("sectors") or {}).get(sec) or {}
    if not data:
        return {
            "sector": sec,
            "sector_health_score": 50.0,
            "health_label": "NEUTRAL",
            "entry_score_delta": 0,
            "sector_rank": 99,
        }
    rank = 99
    ordered = (snap.get("rankings") or {}).get("ordered") or []
    if sec in ordered:
        rank = ordered.index(sec) + 1
    return {
        "sector": sec,
        "sector_health_score": _f(data.get("sector_health_score"), 50),
        "health_label": str(data.get("health_label") or health_label(_f(data.get("sector_health_score"), 50))),
        "entry_score_delta": int(data.get("entry_score_delta") or 0),
        "sector_rank": rank,
        "components": data.get("components") or {},
        "leaders": data.get("leaders") or [],
        "momentum_state": (data.get("momentum") or {}).get("state"),
    }


def sector_commander_veto(
    pair: str,
    engine: Any | None,
    *,
    entry_quality: float = 0.0,
    profile: dict[str, Any] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """
    Block entries in CRITICAL sectors unless exceptional quality.
    Returns (blocked, reason, context).
    """
    if not _enabled():
        return False, "", {}
    ctx = sector_context_for_pair(pair, engine)
    score = _f(ctx.get("sector_health_score"))
    quality = _f(entry_quality)

    thresholds = {
        "veto_score": float(getattr(config, "SECTOR_COMMANDER_VETO_SCORE", 30) or 30),
        "weak_score": float(getattr(config, "SECTOR_COMMANDER_WEAK_SCORE", 40) or 40),
        "exceptional_quality": float(
            getattr(config, "SECTOR_COMMANDER_EXCEPTIONAL_QUALITY", 90) or 90
        ),
    }
    if profile is None:
        try:
            from core.intelligence.adaptive_pair_entry_profile import sector_thresholds_for_pair

            thresholds = sector_thresholds_for_pair(pair)
        except Exception:
            pass
    else:
        thresholds = {
            "veto_score": _f(profile.get("veto_score"), thresholds["veto_score"]),
            "weak_score": _f(profile.get("weak_score"), thresholds["weak_score"]),
            "exceptional_quality": _f(profile.get("exceptional_quality"), thresholds["exceptional_quality"]),
        }

    veto_floor = _f(thresholds.get("veto_score"))
    weak_floor = _f(thresholds.get("weak_score"))
    exceptional = _f(thresholds.get("exceptional_quality"))
    ctx["adaptive_thresholds"] = thresholds

    if score < veto_floor and quality < exceptional:
        return True, f"sector_commander_veto:{ctx.get('sector')}:{score:.0f}<{veto_floor:.0f}", ctx
    if score < weak_floor and quality < exceptional:
        return (
            True,
            f"sector_commander_weak:{ctx.get('sector')}:{score:.0f} need_quality>={exceptional:.0f}",
            ctx,
        )
    return False, "", ctx


def apply_sector_commander_ranking_boost(
    candidate: dict[str, Any],
    engine: Any | None,
) -> dict[str, Any]:
    if not _enabled() or engine is None:
        return candidate
    pair = str(candidate.get("pair") or "")
    if not pair:
        return candidate
    ctx = sector_context_for_pair(pair, engine)
    delta = int(ctx.get("entry_score_delta") or 0)
    base = _f(candidate.get("adaptive_rank_score") or candidate.get("consensus_score"))
    if base <= 0:
        return candidate
    row = dict(candidate)
    row["sector_commander"] = ctx
    row["sector_health_score"] = ctx.get("sector_health_score")
    row["sector_health_label"] = ctx.get("health_label")
    row["adaptive_rank_score"] = round(base + delta, 3)
    row["sector_commander_delta"] = delta
    return row


def prioritize_candidates_by_sector(
    candidates: list[dict[str, Any]],
    engine: Any | None,
) -> list[dict[str, Any]]:
    """Sector-first sort unless Entry Quality Commander owns ranking."""
    if not candidates:
        return candidates
    try:
        from core.intelligence.entry_quality_commander import entry_quality_ranking_active

        if entry_quality_ranking_active():
            return list(candidates)
    except Exception:
        pass
    if not _enabled():
        return candidates

    def _health(c: dict[str, Any]) -> float:
        if c.get("sector_health_score") is not None:
            return _f(c.get("sector_health_score"))
        ctx = c.get("sector_commander")
        if isinstance(ctx, dict) and ctx.get("sector_health_score") is not None:
            return _f(ctx.get("sector_health_score"))
        return _f(sector_context_for_pair(str(c.get("pair") or ""), engine).get("sector_health_score"), 50)

    def _key(c: dict[str, Any]) -> tuple:
        return (
            _health(c),
            _f(c.get("adaptive_rank_score", c.get("consensus_score"))),
            _f(c.get("final_edge_score")),
        )

    return sorted(candidates, key=_key, reverse=True)


def allocation_priority_multiplier(ctx: dict[str, Any]) -> float:
    label = str(ctx.get("health_label") or "NEUTRAL")
    rank = int(ctx.get("sector_rank") or 99)
    mult = 1.0
    if label == "ELITE":
        mult = float(getattr(config, "SECTOR_COMMANDER_ALLOC_ELITE", 1.35) or 1.35)
    elif label == "STRONG":
        mult = float(getattr(config, "SECTOR_COMMANDER_ALLOC_STRONG", 1.15) or 1.15)
    elif label == "WEAK":
        mult = float(getattr(config, "SECTOR_COMMANDER_ALLOC_WEAK", 0.75) or 0.75)
    elif label == "CRITICAL":
        mult = float(getattr(config, "SECTOR_COMMANDER_ALLOC_CRITICAL", 0.5) or 0.5)
    if rank <= 3:
        mult *= 1.05
    elif rank > 10:
        mult *= 0.9
    return round(mult, 3)


def record_sector_close_forensics(rec: dict[str, Any]) -> None:
    """Track sector performance on each closed trade."""
    if not _enabled():
        return
    pair = str(rec.get("pair") or "")
    if not pair:
        return
    sec = resolve_commander_sector(pair)
    pnl = _f(rec.get("pnl_quote") or rec.get("realized_pnl_quote"))
    won = pnl > 0
    reason = str(rec.get("exit_reason") or "")
    is_hs = "HARD" in reason.upper() and "STOP" in reason.upper()

    row = {
        "ts": time.time(),
        "pair": pair,
        "sector": sec,
        "strategy": str(rec.get("strategy") or rec.get("strategy_name") or ""),
        "regime": str(rec.get("regime") or ""),
        "pnl": round(pnl, 4),
        "won": won,
        "hard_stop": is_hs,
    }
    _append_jsonl(_FORENSICS_JSONL, row)
    _refresh_forensics_rolling()


def _refresh_forensics_rolling() -> None:
    if not _FORENSICS_JSONL.is_file():
        return
    now = time.time()
    rows: list[dict[str, Any]] = []
    try:
        for line in _FORENSICS_JSONL.read_text(encoding="utf-8").splitlines()[-2000:]:
            if line.strip():
                rows.append(json.loads(line))
    except Exception:
        return

    def _window(days: float) -> dict[str, Any]:
        cutoff = now - days * 86400
        recent = [r for r in rows if _f(r.get("ts")) >= cutoff]
        by_sec: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"n": 0, "wins": 0, "pnl": 0.0, "hard_stops": 0}
        )
        for r in recent:
            s = str(r.get("sector") or "Unknown")
            by_sec[s]["n"] += 1
            if r.get("won"):
                by_sec[s]["wins"] += 1
            by_sec[s]["pnl"] = round(by_sec[s]["pnl"] + _f(r.get("pnl")), 4)
            if r.get("hard_stop"):
                by_sec[s]["hard_stops"] += 1
        summary = {}
        for s, d in by_sec.items():
            n = int(d["n"])
            wins = int(d["wins"])
            losses = n - wins
            gross_win = sum(_f(r.get("pnl")) for r in recent if str(r.get("sector")) == s and _f(r.get("pnl")) > 0)
            gross_loss = abs(sum(_f(r.get("pnl")) for r in recent if str(r.get("sector")) == s and _f(r.get("pnl")) < 0))
            pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else None
            summary[s] = {
                "count": n,
                "win_rate": round(wins / n, 3) if n else 0,
                "profit_factor": pf,
                "expectancy": round(d["pnl"] / n, 4) if n else 0,
                "total_pnl": d["pnl"],
                "hard_stop_rate": round(d["hard_stops"] / n, 3) if n else 0,
            }
        best = sorted(summary.items(), key=lambda x: -x[1].get("expectancy", 0))[:5]
        worst = sorted(summary.items(), key=lambda x: x[1].get("expectancy", 0))[:5]
        dangerous = sorted(summary.items(), key=lambda x: -x[1].get("hard_stop_rate", 0))[:5]
        return {
            "by_sector": summary,
            "best_sectors": [{"sector": s, **d} for s, d in best],
            "worst_sectors": [{"sector": s, **d} for s, d in worst],
            "dangerous_sectors": [{"sector": s, **d} for s, d in dangerous],
        }

    state = load_state()
    state["forensics"] = {"7d": _window(7), "30d": _window(30), "90d": _window(90)}
    save_state(state)


def build_dashboard_payload() -> dict[str, Any]:
    state = load_state()
    snap = state.get("sectors") or {}
    return {
        "enabled": _enabled(),
        "ts": time.time(),
        "sectors": snap,
        "rankings": state.get("rankings") or {},
        "rotation_events": (state.get("rotation_events") or [])[-15:],
        "forensics": state.get("forensics") or {},
        "score_deltas": _SCORE_DELTA,
    }
