"""
Cross-Sectional Alpha Engine — RS rotation + sector breadth + leader-follower overlay.

Does not generate entries. Ranks and adjusts live candidates before commit.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "cross_sectional_alpha_state.json"

_RS_W = (0.35, 0.25, 0.15, 0.15, 0.10)  # r24h, r4h, r1h, vol_expansion, rel_vol

_SECTOR_STATE_SCORE = {
    "STRONG": 90.0,
    "HEALTHY": 70.0,
    "NEUTRAL": 50.0,
    "WEAK": 20.0,
}

_SECTOR_STATE_ADJ = {
    "STRONG": 10,
    "HEALTHY": 5,
    "NEUTRAL": 0,
    "WEAK": -10,
}

_ALPHA_CLASS_ADJ = {
    "ALPHA_ELITE": 15,
    "ALPHA_STRONG": 8,
    "ALPHA_NEUTRAL": 0,
    "ALPHA_WEAK": -10,
}


def _enabled() -> bool:
    return bool(getattr(config, "CROSS_SECTIONAL_ALPHA_ENABLED", True))


def _tick_interval_s() -> float:
    return float(getattr(config, "CROSS_SECTIONAL_ALPHA_TICK_INTERVAL_S", 120) or 120)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _gather_coin_rows(engine: Any | None) -> list[dict[str, Any]]:
    try:
        from core.intelligence.sector_commander import _gather_coin_rows as _g

        return _g(engine)
    except Exception:
        rows = getattr(engine, "_capital_flow_coin_rows", None) if engine else None
        return list(rows or [])


def _normalize_series(values: list[float]) -> list[float]:
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi - lo < 1e-12:
        return [50.0 for _ in values]
    return [max(0.0, min(100.0, (v - lo) / (hi - lo) * 100.0)) for v in values]


def _percentile_rank(sorted_vals: list[float], value: float) -> float:
    if not sorted_vals:
        return 50.0
    below = sum(1 for v in sorted_vals if v < value)
    return round(100.0 * below / max(len(sorted_vals), 1), 1)


def compute_rs_raw_components(row: dict[str, Any]) -> dict[str, float]:
    r24 = _f(row.get("r24h")) * 100.0
    r4 = _f(row.get("r4h")) * 100.0
    r1 = _f(row.get("r1h")) * 100.0
    vol_exp = min(_f(row.get("volume_expansion"), 1.0), 3.0)
    rel_vol = min(_f(row.get("vol_ratio"), 1.0), 3.0)
    vol_norm = max(0.0, min(100.0, (vol_exp - 0.5) / 2.5 * 100.0))
    rv_norm = max(0.0, min(100.0, (rel_vol - 0.5) / 2.5 * 100.0))
    return {
        "r24h": r24,
        "r4h": r4,
        "r1h": r1,
        "volume_expansion": vol_norm,
        "relative_volume": rv_norm,
    }


def compute_relative_strength_universe(
    coin_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Module 1 — per-pair RS score 0-100 + percentile + rank."""
    usable = [r for r in coin_rows if r.get("pair")]
    if not usable:
        return {}

    comp_keys = ("r24h", "r4h", "r1h", "volume_expansion", "relative_volume")
    comp_series: dict[str, list[float]] = {k: [] for k in comp_keys}
    per_pair_comp: dict[str, dict[str, float]] = {}

    for row in usable:
        pair = str(row["pair"])
        comp = compute_rs_raw_components(row)
        per_pair_comp[pair] = comp
        for k in comp_keys:
            comp_series[k].append(comp[k])

    norm_by_key = {k: _normalize_series(comp_series[k]) for k in comp_keys}

    raw_scores: list[tuple[str, float]] = []
    for i, row in enumerate(usable):
        pair = str(row["pair"])
        weighted = 0.0
        for j, k in enumerate(comp_keys):
            weighted += _RS_W[j] * norm_by_key[k][i]
        raw_scores.append((pair, weighted))

    raw_scores.sort(key=lambda x: x[1], reverse=True)
    score_vals = [s for _, s in raw_scores]
    out: dict[str, dict[str, Any]] = {}
    for rank, (pair, rs_score) in enumerate(raw_scores, start=1):
        pct = _percentile_rank(score_vals, rs_score)
        out[pair] = {
            "relative_strength_score": round(rs_score, 2),
            "relative_strength_percentile": pct,
            "relative_strength_rank": rank,
            "rs_components": per_pair_comp.get(pair, {}),
            "rs_percentile_adjustment": rs_percentile_adjustment(pct),
        }
    return out


def rs_percentile_adjustment(percentile: float) -> int:
    p = _f(percentile)
    if p >= 90:
        return 15
    if p >= 80:
        return 10
    if p >= 70:
        return 5
    if p <= 10:
        return -20
    if p <= 20:
        return -15
    if p <= 30:
        return -10
    return 0


def sector_state_from_breadth(breadth_pct: float) -> str:
    b = _f(breadth_pct)
    if b > 80:
        return "STRONG"
    if b >= 60:
        return "HEALTHY"
    if b >= 40:
        return "NEUTRAL"
    return "WEAK"


def compute_sector_breadth_alpha(
    coin_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Module 2 — sector breadth % advancing (24h) + state + score adjustment."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in coin_rows:
        sec = str(row.get("sector") or "OTHER")
        buckets.setdefault(sec, []).append(row)

    out: dict[str, dict[str, Any]] = {}
    for sec, coins in buckets.items():
        if not coins:
            continue
        total = len(coins)
        up = sum(1 for c in coins if _f(c.get("r24h")) > 0)
        breadth_pct = round(100.0 * up / max(total, 1), 1)
        state = sector_state_from_breadth(breadth_pct)
        out[sec] = {
            "sector_breadth": round(up / max(total, 1), 4),
            "sector_breadth_pct": breadth_pct,
            "sector_state": state,
            "sector_breadth_adjustment": _SECTOR_STATE_ADJ.get(state, 0),
            "sector_breadth_score": _SECTOR_STATE_SCORE.get(state, 50.0),
            "advancing": up,
            "total": total,
        }
    return out


def _leader_score(row: dict[str, Any]) -> float:
    r24 = _f(row.get("r24h")) * 100.0
    vol = min(_f(row.get("volume_expansion"), 1.0), 3.0)
    r1 = _f(row.get("r1h")) * 100.0
    persistence = 1.0 if r24 > 0 and r1 > 0 else 0.5 if r24 > 0 else 0.0
    return r24 * 0.50 + vol * 8.0 + persistence * 12.0


def compute_leader_follower_alpha(
    coin_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Module 3 — leader/follower bonus per pair within sector."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in coin_rows:
        sec = str(row.get("sector") or "OTHER")
        buckets.setdefault(sec, []).append(row)

    out: dict[str, dict[str, Any]] = {}
    for sec, coins in buckets.items():
        if len(coins) < 2:
            continue
        ranked = sorted(coins, key=_leader_score, reverse=True)
        leader = ranked[0]
        leader_pair = str(leader.get("pair") or "")
        leader_r24 = _f(leader.get("r24h"))
        leader_r1 = _f(leader.get("r1h"))
        leader_base = str(leader_pair).split("/")[0].upper()

        for row in ranked:
            pair = str(row.get("pair") or "")
            if not pair:
                continue
            base = pair.split("/")[0].upper()
            is_leader = base == leader_base
            follower_r24 = _f(row.get("r24h"))
            follower_r1 = _f(row.get("r1h"))
            distance = leader_r24 - follower_r24
            bonus = 0
            lf_state = "neutral"

            if is_leader:
                lf_state = "leader"
            elif leader_r24 < -0.02 or leader_r1 < -0.03:
                bonus = -10
                lf_state = "leader_breakdown"
            elif leader_r1 < -0.01:
                bonus = 0
                lf_state = "leader_weakening"
            elif leader_r24 > 0.05 and distance > 0.03:
                vol_exp = _f(row.get("volume_expansion"), 1.0)
                if follower_r1 > 0.01 and vol_exp >= 1.15:
                    bonus = 10
                    lf_state = "follower_breakout"
                elif distance > 0.03:
                    bonus = 5
                    lf_state = "follower_lagging"

            lf_score = max(0.0, min(100.0, (bonus + 10) / 20.0 * 100.0))
            out[pair] = {
                "sector_leader": leader_pair,
                "is_sector_leader": is_leader,
                "leader_distance": round(distance * 100.0, 2),
                "leader_follower_bonus": bonus,
                "leader_follower_state": lf_state,
                "leader_follower_score": round(lf_score, 1),
            }
    return out


def alpha_class_from_score(score: float) -> str:
    s = _f(score)
    if s >= 80:
        return "ALPHA_ELITE"
    if s >= 65:
        return "ALPHA_STRONG"
    if s >= 50:
        return "ALPHA_NEUTRAL"
    return "ALPHA_WEAK"


def compute_alpha_composite(
    rs_score: float,
    sector_breadth_score: float,
    leader_follower_score: float,
) -> float:
    """Module 4 — composite 0-100."""
    return round(
        0.50 * _f(rs_score)
        + 0.30 * _f(sector_breadth_score)
        + 0.20 * _f(leader_follower_score),
        2,
    )


def build_cross_sectional_snapshot(engine: Any | None) -> dict[str, Any]:
    coin_rows = _gather_coin_rows(engine)
    rs_map = compute_relative_strength_universe(coin_rows)
    breadth_map = compute_sector_breadth_alpha(coin_rows)
    lf_map = compute_leader_follower_alpha(coin_rows)

    pairs_ctx: dict[str, dict[str, Any]] = {}
    for row in coin_rows:
        pair = str(row.get("pair") or "")
        if not pair:
            continue
        sec = str(row.get("sector") or "OTHER")
        rs = rs_map.get(pair, {})
        br = breadth_map.get(sec, {})
        lf = lf_map.get(pair, {})
        alpha_score = compute_alpha_composite(
            _f(rs.get("relative_strength_score"), 50.0),
            _f(br.get("sector_breadth_score"), 50.0),
            _f(lf.get("leader_follower_score"), 50.0),
        )
        alpha_class = alpha_class_from_score(alpha_score)
        rs_adj = int(rs.get("rs_percentile_adjustment") or 0)
        br_adj = int(br.get("sector_breadth_adjustment") or 0)
        lf_adj = int(lf.get("leader_follower_bonus") or 0)
        class_adj = int(_ALPHA_CLASS_ADJ.get(alpha_class, 0))
        total_adj = rs_adj + br_adj + lf_adj + class_adj

        pairs_ctx[pair] = {
            "sector": sec,
            "relative_strength_score": rs.get("relative_strength_score"),
            "relative_strength_percentile": rs.get("relative_strength_percentile"),
            "relative_strength_rank": rs.get("relative_strength_rank"),
            "sector_breadth": br.get("sector_breadth"),
            "sector_breadth_pct": br.get("sector_breadth_pct"),
            "sector_state": br.get("sector_state"),
            "sector_leader": lf.get("sector_leader"),
            "leader_distance": lf.get("leader_distance"),
            "leader_follower_bonus": lf.get("leader_follower_bonus"),
            "leader_follower_state": lf.get("leader_follower_state"),
            "alpha_score": alpha_score,
            "alpha_class": alpha_class,
            "alpha_adjustment": total_adj,
            "alpha_rs_adjustment": rs_adj,
            "alpha_sector_adjustment": br_adj,
            "alpha_leader_adjustment": lf_adj,
            "alpha_class_adjustment": class_adj,
        }

    top_rs = sorted(
        pairs_ctx.items(),
        key=lambda kv: _f((kv[1] or {}).get("relative_strength_score")),
        reverse=True,
    )[:15]

    return {
        "version": 1,
        "updated_at": time.time(),
        "universe_size": len(coin_rows),
        "pairs": pairs_ctx,
        "top_relative_strength": [
            {"pair": p, **ctx} for p, ctx in top_rs
        ],
        "sector_breadth": breadth_map,
        "relative_strength": rs_map,
        "leader_follower": lf_map,
    }


def tick_cross_sectional_alpha(engine: Any, *, force: bool = False) -> dict[str, Any]:
    if not _enabled():
        return {}
    now = time.time()
    last = float(getattr(engine, "_cross_sectional_alpha_tick_at", 0) or 0)
    if not force and now - last < _tick_interval_s():
        cached = getattr(engine, "_cross_sectional_alpha", None)
        return dict(cached) if isinstance(cached, dict) else {}

    snap = build_cross_sectional_snapshot(engine)
    setattr(engine, "_cross_sectional_alpha", snap)
    setattr(engine, "_cross_sectional_alpha_tick_at", now)
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _STATE_PATH.write_text(json.dumps(snap, indent=2, default=str), encoding="utf-8")
    except Exception:
        log.debug("[CROSS_SECTIONAL_ALPHA] state persist skipped", exc_info=True)
    return snap


def alpha_context_for_pair(pair: str, engine: Any | None) -> dict[str, Any]:
    if not _enabled() or not engine:
        return {}
    snap = getattr(engine, "_cross_sectional_alpha", None)
    if not isinstance(snap, dict) or not snap.get("pairs"):
        snap = tick_cross_sectional_alpha(engine, force=False)
    pairs = (snap or {}).get("pairs") or {}
    ctx = pairs.get(str(pair or ""))
    return dict(ctx) if isinstance(ctx, dict) else {}


def cross_sectional_entry_veto(
    pair: str,
    engine: Any | None,
    *,
    entry_quality: float = 0.0,
    conviction_score: float = 0.0,
) -> tuple[bool, str, dict[str, Any]]:
    """
  Module 5 — block weak-sector longs or ALPHA_WEAK + low conviction.
  Returns (veto, reason, ctx).
    """
    ctx = alpha_context_for_pair(pair, engine)
    if not ctx:
        return False, "", {}

    exceptional = float(
        getattr(config, "CROSS_SECTIONAL_EXCEPTIONAL_QUALITY", 88.0) or 88.0
    )
    weak_conv_min = float(
        getattr(config, "CROSS_SECTIONAL_ALPHA_WEAK_CONVICTION_MIN", 55.0) or 55.0
    )
    block_breadth = float(
        getattr(config, "CROSS_SECTIONAL_SECTOR_BLOCK_BREADTH_PCT", 25.0) or 25.0
    )

    eq = max(_f(entry_quality), _f(conviction_score))
    breadth_pct = _f(ctx.get("sector_breadth_pct"), 50.0)
    alpha_class = str(ctx.get("alpha_class") or "ALPHA_NEUTRAL")
    rs_pct = _f(ctx.get("relative_strength_percentile"), 50.0)

    if breadth_pct < block_breadth and eq < exceptional:
        return (
            True,
            f"cross_sectional_sector_weak:{ctx.get('sector')}:{breadth_pct:.0f}%<{block_breadth:.0f}%",
            ctx,
        )

    if rs_pct <= 10 and eq < exceptional:
        return (
            True,
            f"cross_sectional_rs_bottom_decile:{rs_pct:.0f}",
            ctx,
        )

    if alpha_class == "ALPHA_WEAK" and eq < weak_conv_min:
        return (
            True,
            f"cross_sectional_alpha_weak:score={_f(ctx.get('alpha_score')):.0f} conviction={eq:.0f}",
            ctx,
        )

    return False, "", ctx


def apply_cross_sectional_ranking_boost(
    candidate: dict[str, Any],
    engine: Any | None,
) -> dict[str, Any]:
    """Attach alpha fields and boost adaptive_rank_score / final_live_score."""
    if not _enabled():
        return candidate
    row = dict(candidate)
    pair = str(row.get("pair") or "")
    ctx = alpha_context_for_pair(pair, engine)
    if not ctx:
        return row

    adj = int(ctx.get("alpha_adjustment") or 0)
    row["cross_sectional_alpha"] = ctx
    row["alpha_score"] = ctx.get("alpha_score")
    row["alpha_class"] = ctx.get("alpha_class")
    row["alpha_adjustment"] = adj
    row["relative_strength_rank"] = ctx.get("relative_strength_rank")
    row["relative_strength_percentile"] = ctx.get("relative_strength_percentile")
    row["sector_breadth"] = ctx.get("sector_breadth")
    row["sector_state"] = ctx.get("sector_state")
    row["sector_leader"] = ctx.get("sector_leader")
    row["leader_distance"] = ctx.get("leader_distance")
    row["leader_follower_bonus"] = ctx.get("leader_follower_bonus")

    base_rank = _f(row.get("adaptive_rank_score", row.get("consensus_score")))
    row["adaptive_rank_score"] = round(base_rank + adj, 3)
    if row.get("final_live_score") is not None:
        row["final_live_score"] = round(_f(row.get("final_live_score")) + adj * 0.1, 3)
    return row


def attach_alpha_to_decision_trace(
    decision_trace: dict[str, Any],
    pair: str,
    engine: Any | None,
) -> dict[str, Any]:
    ctx = alpha_context_for_pair(pair, engine)
    if ctx:
        decision_trace = dict(decision_trace)
        decision_trace["cross_sectional_alpha"] = ctx
    return decision_trace


def attach_alpha_to_position(pos: Any, ctx: dict[str, Any]) -> None:
    if not ctx or pos is None:
        return
    fields = (
        "sector",
        "relative_strength_rank",
        "relative_strength_percentile",
        "sector_breadth",
        "sector_state",
        "sector_leader",
        "leader_distance",
        "leader_follower_bonus",
        "alpha_score",
        "alpha_class",
    )
    for key in fields:
        val = ctx.get(key)
        if val is not None:
            setattr(pos, key, val)
    setattr(pos, "alpha_context", dict(ctx))


def build_dashboard_payload() -> dict[str, Any]:
    try:
        if _STATE_PATH.is_file():
            raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {"enabled": _enabled(), **raw}
    except Exception:
        pass
    return {"enabled": _enabled(), "pairs": {}, "top_relative_strength": []}
