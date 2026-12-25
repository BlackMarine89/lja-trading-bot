"""
Sector Rotation Phase 2 — entry bias, allocation weight, crowd control.

Does NOT modify exit logic (hard stop, profit watch, trailing, TP).
On failure falls back to neutral (strength 0.5, weight 1.0, no block).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict
from typing import Any

import config

from core.sector_map import resolve_sector
from core.sector_rotation import (
    DEFAULT_SECTOR_STRENGTH,
    sector_rotation_enabled,
    sector_rotation_enforcement_enabled,
)

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_ENTRY_LOG = os.path.join(_REPO, "data", "ops", "sector_rotation_entry.jsonl")


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _append_jsonl(row: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_ENTRY_LOG), exist_ok=True)
        with open(_ENTRY_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except OSError:
        log.debug("[SECTOR_ENTRY] jsonl append failed", exc_info=True)


def _sector_snapshot(engine: Any | None) -> dict[str, Any]:
    if engine is None:
        return {}
    snap = getattr(engine, "_sector_rotation", None) or {}
    if snap.get("strength_by_sector"):
        return snap
    scan = getattr(engine, "_scanner_dashboard", None) or {}
    sr = scan.get("sector_rotation") or {}
    return sr if isinstance(sr, dict) else {}


def strength_for_pair(pair: str, engine: Any | None) -> float:
    if not sector_rotation_enabled():
        return DEFAULT_SECTOR_STRENGTH
    try:
        sec = resolve_sector(pair)
        snap = _sector_snapshot(engine)
        raw = (snap.get("strength_by_sector") or {}).get(sec)
        if raw is None:
            return DEFAULT_SECTOR_STRENGTH
        v = _f(raw)
        # Accept legacy 0-100 scores
        if v > 1.0:
            v = v / 100.0
        return max(0.0, min(1.0, v))
    except Exception:
        return DEFAULT_SECTOR_STRENGTH


def sector_rank_for_pair(pair: str, engine: Any | None) -> tuple[str, int, float]:
    """Return (sector, rank 1-based, strength 0-1). Unknown rank = 99."""
    sec = resolve_sector(pair)
    strength = strength_for_pair(pair, engine)
    if engine is None:
        return sec, 99, strength
    snap = _sector_snapshot(engine)
    ranked = snap.get("ranked_sectors") or []
    if not ranked:
        ranking = snap.get("strength_ranking") or []
        ranked = [r.get("sector") for r in ranking if isinstance(r, dict) and r.get("sector")]
    try:
        idx = ranked.index(sec)
        return sec, idx + 1, strength
    except ValueError:
        return sec, 99, strength


def confidence_bias_for_rank(rank: int) -> float:
    bonus = float(getattr(config, "SECTOR_ENTRY_CONFIDENCE_BONUS", 0.10) or 0.10)
    penalty = float(getattr(config, "SECTOR_ENTRY_CONFIDENCE_PENALTY", 0.10) or 0.10)
    if rank <= 3:
        return bonus
    if rank <= 6:
        return 0.0
    return -penalty


def allocation_weight_for_rank(rank: int) -> float:
    """Soft capital rotation multiplier — rank 4-6 ≈ 1.0."""
    if rank == 1:
        return float(getattr(config, "SECTOR_ALLOC_WEIGHT_RANK1", 1.40) or 1.40)
    if rank == 2:
        return float(getattr(config, "SECTOR_ALLOC_WEIGHT_RANK2", 1.15) or 1.15)
    if rank == 3:
        return float(getattr(config, "SECTOR_ALLOC_WEIGHT_RANK3", 1.00) or 1.00)
    if rank <= 6:
        return float(getattr(config, "SECTOR_ALLOC_WEIGHT_MID", 0.95) or 0.95)
    return float(getattr(config, "SECTOR_ALLOC_WEIGHT_TAIL", 0.70) or 0.70)


def open_positions_by_sector(engine: Any | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "notional_quote": 0.0, "pairs": []})
    if engine is None:
        return {}
    try:
        from execution import _unwrap_position

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            if pos is None:
                continue
            pair = str(getattr(pos, "pair", "") or "")
            if not pair:
                continue
            sec = resolve_sector(pair)
            qty = abs(_f(getattr(pos, "qty", 0)))
            px = _f(getattr(pos, "current_price", 0) or getattr(pos, "entry_price", 0))
            notional = qty * px if qty > 0 and px > 0 else 0.0
            out[sec]["count"] += 1
            out[sec]["notional_quote"] += notional
            out[sec]["pairs"].append(pair)
    except Exception:
        log.debug("[SECTOR_ENTRY] open position scan failed", exc_info=True)
    return dict(out)


def sector_crowd_blocks_entry(engine: Any | None, pair: str) -> tuple[bool, str]:
    """Hard cap per sector — MAX_POSITIONS_PER_SECTOR."""
    if not sector_rotation_enforcement_enabled():
        return False, ""
    try:
        cap = int(getattr(config, "MAX_POSITIONS_PER_SECTOR", 2) or 2)
        if cap <= 0:
            return False, ""
        sec = resolve_sector(pair)
        by_sec = open_positions_by_sector(engine)
        n = int((by_sec.get(sec) or {}).get("count") or 0)
        if n >= cap:
            return True, f"SECTOR_CROWD_{sec}_{n}/{cap}"
    except Exception:
        return False, ""
    return False, ""


def apply_sector_entry_context(
    *,
    pair: str,
    engine: Any | None,
    decision_trace: dict[str, Any] | None = None,
    signal: Any | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    """
    Attach sector rank/strength, confidence bias, allocation weight.
    Never raises — returns context dict for logging and ranking.
    """
    ctx: dict[str, Any] = {
        "enabled": sector_rotation_enabled(),
        "enforcement": sector_rotation_enforcement_enabled(),
        "sector": resolve_sector(pair),
        "sector_rank": 99,
        "sector_strength": DEFAULT_SECTOR_STRENGTH,
        "confidence_before": 0.0,
        "confidence_after": 0.0,
        "confidence_bias": 0.0,
        "allocation_weight": 1.0,
        "ranking_only": not sector_rotation_enforcement_enabled(),
    }
    if not sector_rotation_enabled():
        return ctx

    try:
        sec, rank, strength = sector_rank_for_pair(pair, engine)
        detail = {}
        try:
            from core.sector_map import classify_sector_detail

            detail = classify_sector_detail(pair)
        except Exception:
            detail = {}
        conf = float(detail.get("sector_confidence") or 0.0)
        bias = confidence_bias_for_rank(rank) if sector_rotation_enforcement_enabled() else 0.0
        weight = allocation_weight_for_rank(rank) if sector_rotation_enforcement_enabled() else 1.0

        conf_before = 0.0
        if isinstance(decision_trace, dict):
            conf_before = _f(
                decision_trace.get("execution_confidence")
                or decision_trace.get("calibrated_confidence")
                or decision_trace.get("final_edge_score")
            )
        conf_after = max(0.0, min(1.0, conf_before + bias))

        ctx.update(
            {
                "sector": sec,
                "sector_rank": rank,
                "sector_strength": round(strength, 4),
                "sector_confidence": round(conf, 4),
                "sector_source": detail.get("source"),
                "confidence_before": round(conf_before, 4),
                "confidence_after": round(conf_after, 4),
                "confidence_bias": round(bias, 4),
                "allocation_weight": round(weight, 4),
            }
        )

        if isinstance(decision_trace, dict) and sector_rotation_enforcement_enabled():
            if conf_before > 0:
                decision_trace["execution_confidence"] = conf_after
            decision_trace["sector_rank"] = rank
            decision_trace["sector_strength"] = round(strength, 4)
            decision_trace["sector_confidence"] = round(conf, 4)
            decision_trace["sector_confidence_bias"] = round(bias, 4)
            decision_trace["sector_allocation_weight"] = round(weight, 4)
            # Ranking boost for consensus selector (±10 points scale)
            decision_trace["sector_rank_boost"] = round(bias * 100.0, 2)
            try:
                from core.capital_flow.entry_integration import capital_flow_confidence_adjustment

                cf_base = _f(decision_trace.get("execution_confidence") or conf_after)
                cf_adj, cf_det = capital_flow_confidence_adjustment(cf_base, pair=pair, engine=engine)
                if abs(cf_adj - cf_base) > 1e-9:
                    decision_trace["execution_confidence"] = max(0.0, min(1.0, cf_adj))
                    decision_trace["capital_flow"] = cf_det
            except Exception:
                log.debug("[CAPITAL_FLOW] entry context skipped pair=%s", pair, exc_info=True)

        if signal is not None and sector_rotation_enforcement_enabled():
            setattr(signal, "sector_allocation_weight", weight)
            setattr(signal, "_sector_rank", rank)
            setattr(signal, "_sector_strength", strength)

        if sector_rotation_enforcement_enabled():
            row = {
                "ts": time.time(),
                "cycle": int(cycle),
                "pair": pair,
                "sector": sec,
                "sector_rank": rank,
                "sector_strength": round(strength, 4),
                "sector_confidence": round(conf, 4),
                "confidence_before": round(conf_before, 4),
                "confidence_after": round(conf_after, 4),
                "confidence_bias": round(bias, 4),
                "allocation_weight": round(weight, 4),
                "action": "ENTRY_CONTEXT",
            }
            _append_jsonl(row)
            log.info(
                "[SECTOR_ENTRY] pair=%s sector=%s rank=%s strength=%.2f conf %.3f→%.3f alloc_w=%.2f",
                pair.replace("/USDT", ""),
                sec,
                rank,
                strength,
                conf_before,
                conf_after,
                weight,
            )
            if isinstance(decision_trace, dict):
                decision_trace["sector_entry"] = row
    except Exception:
        log.warning("[SECTOR_ENTRY] context failed pair=%s — neutral fallback", pair, exc_info=True)

    return ctx


def apply_sector_ranking_boost(candidate: dict[str, Any], engine: Any | None) -> dict[str, Any]:
    """Boost adaptive/consensus rank from sector — ranking only, no reject."""
    if not sector_rotation_enabled() or not sector_rotation_enforcement_enabled():
        return candidate
    try:
        pair = str(candidate.get("pair") or "")
        _, rank, _ = sector_rank_for_pair(pair, engine)
        bias_pts = confidence_bias_for_rank(rank) * 100.0
        if bias_pts == 0:
            return candidate
        row = dict(candidate)
        base = _f(row.get("adaptive_rank_score") or row.get("consensus_score"))
        row["sector_rank"] = rank
        row["sector_rank_boost"] = round(bias_pts, 2)
        row["adaptive_rank_score"] = round(base + bias_pts, 3)
        return row
    except Exception:
        return candidate
