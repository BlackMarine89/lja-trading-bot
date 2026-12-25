"""
Capital flow entry integration — max ±15% influence on confidence/ranking.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _enabled() -> bool:
    return bool(getattr(config, "CAPITAL_FLOW_ENABLED", True))


def _max_influence() -> float:
    return float(getattr(config, "CAPITAL_FLOW_MAX_ENTRY_INFLUENCE", 0.15) or 0.15)


def capital_flow_confidence_adjustment(
    base: float,
    *,
    pair: str,
    engine: Any = None,
) -> tuple[float, dict[str, Any]]:
    if not _enabled() or base <= 0:
        return base, {"enabled": False}

    from core.capital_flow.sector_leaders import is_sector_leader
    from core.capital_flow.sector_ranking import sector_rank_for_pair

    cf = getattr(engine, "_capital_flow", None) or {}
    if not cf.get("enabled"):
        return base, {"enabled": True, "skipped": "no_snapshot"}

    sec, rank, score, label = sector_rank_for_pair(pair, engine)
    max_pct = _max_influence()
    adj = 0.0
    detail: dict[str, Any] = {"sector": sec, "rank": rank, "score": score, "label": label}

    if rank <= 3:
        top_boost = float(getattr(config, "CAPITAL_FLOW_TOP3_BOOST", 0.10) or 0.10)
        adj += min(max_pct, top_boost)
        detail["top3_boost"] = top_boost
    if label == "HOT":
        hot_boost = float(getattr(config, "CAPITAL_FLOW_HOT_BOOST", 0.15) or 0.15)
        adj += min(max_pct, hot_boost)
        detail["hot_boost"] = hot_boost
    elif label == "COLD":
        cold_pen = float(getattr(config, "CAPITAL_FLOW_COLD_PENALTY", -0.15) or -0.15)
        adj += max(-max_pct, cold_pen)
        detail["cold_penalty"] = cold_pen

    leaders = cf.get("leaders") or {}
    is_ldr, lrank = is_sector_leader(pair, leaders)
    if is_ldr and rank <= 3:
        lbonus = float(getattr(config, "CAPITAL_FLOW_LEADER_BONUS_MAX", 0.05) or 0.05)
        adj += min(lbonus, max_pct * 0.33)
        detail["leader_bonus"] = lbonus
        detail["leader_rank"] = lrank

    collapse = cf.get("collapse_warnings") or []
    for w in collapse:
        if str(w.get("sector")) == sec:
            pen = float(getattr(config, "CAPITAL_FLOW_COLLAPSE_PENALTY", -0.08) or -0.08)
            adj += max(-max_pct, pen)
            detail["collapse_penalty"] = pen
            break

    if score < 20:
        adj += max(-max_pct, -0.06)
        detail["cold_score_block"] = True

    if rank > 10:
        adj += max(-max_pct, -0.04)
        detail["low_priority_sector"] = True

    adj = max(-max_pct, min(max_pct, adj))
    adjusted = base * (1.0 + adj)
    detail["adjustment_pct"] = round(adj, 4)
    detail["advisory_only"] = True
    return adjusted, detail


def apply_capital_flow_ranking_boost(candidate: dict[str, Any], engine: Any | None) -> dict[str, Any]:
    if not _enabled() or engine is None:
        return candidate
    try:
        pair = str(candidate.get("pair") or "")
        base = float(candidate.get("adaptive_rank_score") or candidate.get("consensus_score") or 0)
        if base <= 0:
            return candidate
        adjusted, detail = capital_flow_confidence_adjustment(base, pair=pair, engine=engine)
        delta = adjusted - base
        if abs(delta) < 1e-6:
            return candidate
        row = dict(candidate)
        row["capital_flow_boost"] = round(delta, 3)
        row["capital_flow_detail"] = detail
        row["adaptive_rank_score"] = round(adjusted, 3)
        return row
    except Exception:
        log.debug("[CAPITAL_FLOW] ranking boost skipped", exc_info=True)
        return candidate
