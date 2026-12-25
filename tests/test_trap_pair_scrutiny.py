"""Trap-pair watchlist — scrutiny without blacklist."""

from __future__ import annotations

import config
from core.risk.trap_pair_scrutiny import (
    is_trap_pair,
    trap_pair_execution_adjustments,
    trap_pair_wallet_adopt_max_pct,
)


def test_ada_and_movr_are_trap_pairs() -> None:
    assert is_trap_pair("ADA/USDT") is True
    assert is_trap_pair("MOVR/USDT") is True
    assert is_trap_pair("NEAR/USDT") is False


def test_trap_pair_reduces_size_mult() -> None:
    adj = trap_pair_execution_adjustments("ADA/USDT")
    assert adj["size_mult"] == float(config.TRAP_PAIR_SIZE_MULT)
    assert adj["min_conf_boost"] > 0


def test_trap_pair_tighter_wallet_adopt_cap() -> None:
    ada_cap = trap_pair_wallet_adopt_max_pct("ADA/USDT")
    near_cap = trap_pair_wallet_adopt_max_pct("NEAR/USDT")
    assert ada_cap < near_cap
