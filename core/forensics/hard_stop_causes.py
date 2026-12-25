"""
Hard-stop forensic cause taxonomy and scoring weights.
"""

from __future__ import annotations

from typing import Any

# Category codes (Part 2)
BTC_WEAKNESS = "BTC_WEAKNESS"
SECTOR_WEAKNESS = "SECTOR_WEAKNESS"
BREADTH_FAILURE = "BREADTH_FAILURE"
CHASED_MOVE = "CHASED_MOVE"
VOLUME_TRAP = "VOLUME_TRAP"
REENTRY_AFTER_LOSS = "REENTRY_AFTER_LOSS"
LOW_CONSENSUS_ENTRY = "LOW_CONSENSUS_ENTRY"
VOLATILITY_EXPANSION = "VOLATILITY_EXPANSION"

ALL_CAUSES: tuple[str, ...] = (
    BTC_WEAKNESS,
    SECTOR_WEAKNESS,
    BREADTH_FAILURE,
    CHASED_MOVE,
    VOLUME_TRAP,
    REENTRY_AFTER_LOSS,
    LOW_CONSENSUS_ENTRY,
    VOLATILITY_EXPANSION,
)

# Part 3 — weighted scores (higher = more likely primary cause)
CAUSE_WEIGHTS: dict[str, int] = {
    BTC_WEAKNESS: 30,
    SECTOR_WEAKNESS: 20,
    BREADTH_FAILURE: 25,
    CHASED_MOVE: 35,
    VOLUME_TRAP: 30,
    REENTRY_AFTER_LOSS: 50,
    LOW_CONSENSUS_ENTRY: 40,
    VOLATILITY_EXPANSION: 25,
}


def empty_cause_scores() -> dict[str, float]:
    return {c: 0.0 for c in ALL_CAUSES}


def pick_primary_cause(scores: dict[str, float]) -> tuple[str, float]:
    """Return (primary_cause, confidence 0..1)."""
    active = {k: v for k, v in scores.items() if v > 0}
    if not active:
        return "UNKNOWN", 0.0
    primary = max(active, key=active.get)
    total = sum(active.values())
    confidence = round(active[primary] / total, 3) if total > 0 else 0.0
    return primary, confidence


def forensic_causes_list(scores: dict[str, float]) -> list[str]:
    return [c for c in ALL_CAUSES if scores.get(c, 0) > 0]
