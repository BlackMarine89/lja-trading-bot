"""Telegram entry size must reflect actual fill, not post-open sizing recompute."""

from __future__ import annotations

from types import SimpleNamespace

from core.execution.live_commit import _entry_notional_usdt


def test_entry_notional_from_position_fill():
    pos = SimpleNamespace(entry_price=6.021, qty=7.838, real_qty=7.838)
    assert abs(_entry_notional_usdt(pos) - 47.192598) < 0.01


def test_entry_notional_zero_when_no_fill():
    pos = SimpleNamespace(entry_price=0.0, qty=0.0)
    assert _entry_notional_usdt(pos) == 0.0
