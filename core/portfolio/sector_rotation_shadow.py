"""Sector Rotation Phase 2 — shadow recommendations (log only, never blocks)."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

from core.sector_map import resolve_sector
from core.sector_rotation import (
    sector_rotation_shadow_enabled,
    strength_priority,
)

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DECISION_LOG = os.path.join(_REPO, "data", "ops", "sector_rotation_decision.jsonl")

PRIORITIES = ("HIGH_PRIORITY", "NORMAL_PRIORITY", "LOW_PRIORITY")


def _append_jsonl(path: str, row: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except OSError:
        log.debug("[SECTOR_ENGINE] jsonl append failed", exc_info=True)


def evaluate_sector_shadow(
    pair: str,
    engine: Any,
    *,
    decision_trace: dict[str, Any] | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    """
    Log sector strength recommendation for a candidate entry.
    Does NOT block or modify scores.
    """
    if not sector_rotation_shadow_enabled():
        return {"skipped": True, "recommendation": "NORMAL_PRIORITY", "sector_strength": 0.0}

    sec = resolve_sector(pair)
    snap = getattr(engine, "_sector_rotation", None) or {}
    strength_map = snap.get("strength_by_sector") or {}
    if not strength_map:
        scan = getattr(engine, "_scanner_dashboard", None) or {}
        sr = scan.get("sector_rotation") or {}
        strength_map = sr.get("strength_by_sector") or {}

    strength = float(strength_map.get(sec) or 0.0)
    all_strengths = [float(v) for v in strength_map.values() if v is not None]
    rec = strength_priority(strength, all_strengths)

    row = {
        "ts": time.time(),
        "cycle": int(cycle),
        "pair": pair,
        "sector": sec,
        "sector_strength": round(strength, 1),
        "recommendation": rec,
        "enforcement": False,
        "action": "SHADOW_ONLY",
    }
    path = str(
        getattr(config, "SECTOR_ROTATION_DECISION_LOG_PATH", _DECISION_LOG) or _DECISION_LOG
    )
    _append_jsonl(path, row)
    log.info(
        "[SECTOR_ENGINE] Pair: %s Sector: %s Strength: %s Recommendation: %s",
        pair.replace("/USDT", ""),
        sec,
        int(strength),
        rec,
    )
    if isinstance(decision_trace, dict):
        decision_trace["sector_shadow"] = row
    return row
