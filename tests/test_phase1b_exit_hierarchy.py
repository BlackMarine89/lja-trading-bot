"""Phase 1B exit hierarchy gate — trailing/floor blocked until profit watch arms."""

from __future__ import annotations

import time

import config
from core.execution.exit_layers import (
    disable_trailing_stop,
    is_profit_watch_armed,
    set_profit_floor,
    trailing_stop_allowed,
)
from execution import PaperExecutionEngine, Position, compute_trailing_stop


def _pos(**kw) -> Position:
    base = dict(
        id="t1",
        pair="ETH/USDT",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=98.0,
        take_profit=104.0,
        atr=1.0,
        hard_stop_loss=98.0,
        peak_profit_pct=0.012,
    )
    base.update(kw)
    return Position(**base)


def test_trailing_blocked_until_watch_armed(monkeypatch):
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    p = _pos(profit_watch_active=False, peak_profit_pct=0.02)
    on, _ = compute_trailing_stop(p, 101.5, 1.0, "TRENDING")
    assert on is False
    assert p.trailing_active is False


def test_trailing_allowed_after_watch_armed(monkeypatch):
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    p = _pos(profit_watch_active=True, peak_profit_pct=0.02)
    px = 101.5
    on, _ = compute_trailing_stop(p, px, 1.0, "TRENDING")
    assert on is True
    assert p.trailing_active is True


def test_profit_floor_set_blocked_until_watch_armed(monkeypatch):
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    p = _pos(profit_watch_active=False)
    set_profit_floor(p, 100.5, source="peak_breakeven_ratchet")
    assert p.profit_floor == 0.0

    p2 = _pos(profit_watch_active=True)
    set_profit_floor(p2, 100.5, source="profit_watch_sl_lock")
    assert p2.profit_floor == 100.5


def test_profit_floor_exit_blocked_until_watch_armed(monkeypatch):
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    monkeypatch.setattr(config, "EXIT_LAYER_HIERARCHY_V2", False)
    monkeypatch.setattr(config, "PROFIT_WATCH_ENABLED", False)
    eng = PaperExecutionEngine()
    p = _pos(
        hard_stop_loss=98.0,
        profit_floor=101.0,
        stop_loss=98.0,
        profit_watch_active=False,
        peak_profit_pct=0.02,
        opened_at=time.time() - 86400,
    )
    assert eng._check_exit_core(p, 100.8, None) == ""

    p2 = _pos(
        hard_stop_loss=98.0,
        profit_floor=101.0,
        stop_loss=98.0,
        profit_watch_active=True,
        peak_profit_pct=0.02,
        opened_at=time.time() - 86400,
    )
    assert eng._check_exit_core(p2, 100.8, None) == "PROFIT FLOOR STOP"


def test_hard_stop_still_active_with_gate(monkeypatch):
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    monkeypatch.setattr(config, "PROFIT_WATCH_ENABLED", False)
    eng = PaperExecutionEngine()
    p = _pos(
        hard_stop_loss=98.0,
        profit_floor=0.0,
        profit_watch_active=False,
        peak_profit_pct=0.0,
    )
    assert eng._check_exit_core(p, 97.5, None) == "HARD STOP LOSS"


def test_disable_trailing_clears_state():
    p = _pos(trailing_active=True, trailing_stop=100.5)
    disable_trailing_stop(p)
    assert p.trailing_active is False
    assert p.trailing_stop == 0.0


def test_is_profit_watch_armed_alias():
    p = _pos(profit_watch_active=True)
    assert is_profit_watch_armed(p) is True
    assert trailing_stop_allowed(p) is True
