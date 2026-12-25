"""
Trap-pair watchlist — pairs with high WR but poor payoff (e.g. ADA, MOVR).

Not a blacklist: live entries remain allowed with reduced size, stricter
wallet-adopt caps, and elevated confidence requirements.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def trap_pair_bases() -> frozenset[str]:
    raw = str(getattr(config, "TRAP_PAIR_WATCH_BASES", "ADA,MOVR") or "ADA,MOVR")
    return frozenset(x.strip().upper() for x in raw.split(",") if x.strip())


def is_trap_pair(pair: str) -> bool:
    base = str(pair or "").split("/")[0].strip().upper()
    return bool(base) and base in trap_pair_bases()


def trap_pair_size_mult(pair: str) -> float:
    if not is_trap_pair(pair):
        return 1.0
    return float(getattr(config, "TRAP_PAIR_SIZE_MULT", 0.5) or 0.5)


def trap_pair_wallet_adopt_max_pct(pair: str) -> float:
    """Max notional vs equity when wallet recon adopts this asset."""
    default = float(getattr(config, "WALLET_ADOPT_MAX_NOTIONAL_PCT", 0.15) or 0.15)
    if not is_trap_pair(pair):
        return default
    return float(getattr(config, "TRAP_PAIR_WALLET_ADOPT_MAX_PCT", 0.08) or 0.08)


def trap_pair_min_confidence_boost(pair: str) -> float:
    if not is_trap_pair(pair):
        return 0.0
    return float(getattr(config, "TRAP_PAIR_MIN_CONF_BOOST", 0.05) or 0.05)


def trap_pair_execution_adjustments(pair: str) -> dict[str, Any]:
    if not is_trap_pair(pair):
        return {"size_mult": 1.0, "min_conf_boost": 0.0, "log_note": ""}
    mult = trap_pair_size_mult(pair)
    boost = trap_pair_min_confidence_boost(pair)
    note = f"trap_pair_watch base={pair.split('/')[0].upper()} size_mult={mult:.2f}"
    return {"size_mult": mult, "min_conf_boost": boost, "log_note": note}


def log_trap_pair_live_entry(pair: str, *, size_mult: float, confidence: float) -> None:
    if not is_trap_pair(pair):
        return
    log.info(
        "[TRAP_PAIR_WATCH] pair=%s size_mult=%.2f conf=%.3f — reduced allocation, not blacklisted",
        pair,
        size_mult,
        confidence,
    )
