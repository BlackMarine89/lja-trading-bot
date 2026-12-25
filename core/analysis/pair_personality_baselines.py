"""
Static pair personality baselines — trap floors and spread strictness by symbol.

Complements EWMA profiles in pair_personality.py with hard minimums for known trap-prone assets.
"""

from __future__ import annotations

from typing import Any

import config

# minimum_trap_floor: composite trap_probability will not fall below this after baseline merge
_PERSONALITY: dict[str, dict[str, float]] = {
    "DOGE": {"minimum_trap_floor": 0.40, "spread_mult": 0.85, "continuation_mult": 0.88},
    "PEPE": {"minimum_trap_floor": 0.45, "spread_mult": 0.82, "continuation_mult": 0.85},
    "WIF": {"minimum_trap_floor": 0.48, "spread_mult": 0.80, "continuation_mult": 0.84},
    "SHIB": {"minimum_trap_floor": 0.42, "spread_mult": 0.85, "continuation_mult": 0.88},
    "PIPPIN": {"minimum_trap_floor": 0.55, "spread_mult": 0.72, "continuation_mult": 0.75},
    "FARTCOIN": {"minimum_trap_floor": 0.60, "spread_mult": 0.68, "continuation_mult": 0.72},
    "TROLLSOL": {"minimum_trap_floor": 0.65, "spread_mult": 0.65, "continuation_mult": 0.70},
    "TROLL": {"minimum_trap_floor": 0.58, "spread_mult": 0.70, "continuation_mult": 0.74},
    "ZEREBRO": {"minimum_trap_floor": 0.52, "spread_mult": 0.75, "continuation_mult": 0.78},
    "BONK": {"minimum_trap_floor": 0.44, "spread_mult": 0.83, "continuation_mult": 0.86},
    "MEME": {"minimum_trap_floor": 0.50, "spread_mult": 0.78, "continuation_mult": 0.80},
}


def _base_symbol(pair: str) -> str:
    p = str(pair or "").upper().replace("/", "")
    for suf in ("IDR", "USDT", "USDC"):
        if p.endswith(suf) and len(p) > len(suf):
            return p[: -len(suf)]
    return p


def get_personality_baseline(pair: str) -> dict[str, Any]:
    """Return personality dict for pair base symbol (empty if unknown)."""
    base = _base_symbol(pair)
    row = dict(_PERSONALITY.get(base, {}))
    meme_union = set(getattr(config, "MEME_COIN_BASES", ()) or ()) | set(
        getattr(config, "VOLATILE_MEME_BASE_SYMBOLS", ()) or ()
    )
    if base in meme_union and "minimum_trap_floor" not in row:
        row["minimum_trap_floor"] = float(
            getattr(config, "MEME_DEFAULT_TRAP_FLOOR", 0.38) or 0.38
        )
        row.setdefault("spread_mult", 0.88)
        row.setdefault("continuation_mult", 0.90)
    return row


def apply_trap_floor(pair: str, trap: float) -> float:
    """Raise trap estimate to personality minimum."""
    bl = get_personality_baseline(pair)
    floor = float(bl.get("minimum_trap_floor", 0) or 0)
    if floor <= 0:
        return max(0.0, min(1.0, trap))
    return max(trap, floor)


def personality_spread_multiplier(pair: str) -> float:
    bl = get_personality_baseline(pair)
    return float(bl.get("spread_mult", 1.0) or 1.0)


def personality_continuation_multiplier(pair: str) -> float:
    bl = get_personality_baseline(pair)
    return float(bl.get("continuation_mult", 1.0) or 1.0)
