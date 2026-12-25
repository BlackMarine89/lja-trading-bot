"""Profit Watch — arm at 1.0%, protect against profit reversal into loss."""

from __future__ import annotations

from core.execution.exit_layers import get_profit_floor
from execution import (
    Position,
    _apply_breakeven_ratchet,
    _enforce_live_min_stop_width,
    _profit_watch_floor_pct,
    _update_unrealized_peak,
    check_profit_watch_exit,
    maybe_arm_profit_watch,
)


def _pos(**kw) -> Position:
    base = dict(
        id="pw1",
        pair="TEST/USDT",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=98.0,
        hard_stop_loss=98.0,
        take_profit=105.0,
        atr=1.0,
        strategy_name="CONSENSUS_CONT",
    )
    base.update(kw)
    return Position(**base)


def test_profit_watch_arms_at_one_percent(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_SL_LOCK_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.010)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ADAPTIVE_ENABLED", False)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_RETRACE_PCT", 0.006)
    pos = _pos(peak_profit_pct=0.0)
    _update_unrealized_peak(pos, 101.05)
    assert pos.profit_watch_active is True
    assert get_profit_floor(pos) >= 100.4
    assert pos.hard_stop_loss == 98.0


def test_profit_watch_floor_respects_min_atr_below_peak(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_MIN_SL_ATR_MULT", 1.0)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ADAPTIVE_ENABLED", False)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_RETRACE_PCT", 0.006)
    pos = _pos(atr=1.0, entry_price=100.0)
    floor = _profit_watch_floor_pct(pos, peak=0.012)
    assert floor >= 0.002


def test_enforce_min_width_skips_profit_stop_above_entry(monkeypatch):
    monkeypatch.setattr("execution.config.LIVE_MIN_STOP_LOSS_PCT", 0.02)
    pos = _pos(hard_stop_loss=98.0, profit_floor=100.35, stop_loss=98.0)
    _enforce_live_min_stop_width(pos)
    assert pos.hard_stop_loss == 98.0
    assert get_profit_floor(pos) == 100.35


def test_profit_watch_arms_at_half_percent(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_SL_LOCK_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.005)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ADAPTIVE_ENABLED", False)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_RETRACE_PCT", 0.0025)
    pos = _pos(peak_profit_pct=0.0)
    _update_unrealized_peak(pos, 100.52)
    assert pos.profit_watch_active is True
    assert get_profit_floor(pos) >= 100.1


def test_profit_watch_retrace_exit(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ADAPTIVE_ENABLED", False)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.005)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_RETRACE_PCT", 0.0025)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_MIN_LOCK_PCT", 0.001)
    monkeypatch.setattr("execution.config.FEE_ROUND_TRIP_TAKER", 0.0091)
    pos = _pos(peak_profit_pct=0.007, profit_watch_active=True)
    reason = check_profit_watch_exit(pos, 100.40)
    assert "PROFIT WATCH" in reason
    assert "retrace" in reason


def test_profit_watch_anti_loss_exit(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.005)
    pos = _pos(peak_profit_pct=0.006, profit_watch_active=True)
    reason = check_profit_watch_exit(pos, 99.95)
    assert reason == "PROFIT WATCH (anti-loss peak=0.60%)"


def test_profit_watch_sl_lock_ratchet(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ADAPTIVE_ENABLED", False)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.005)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_RETRACE_PCT", 0.0025)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_SL_LOCK_ENABLED", True)
    pos = _pos(peak_profit_pct=0.006, hard_stop_loss=98.0, stop_loss=98.0)
    maybe_arm_profit_watch(pos, 100.60)
    assert pos.profit_watch_active is True
    assert get_profit_floor(pos) >= 100.35


def test_profit_watch_inactive_below_trigger(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.005)
    pos = _pos(peak_profit_pct=0.003)
    maybe_arm_profit_watch(pos, 100.30)
    assert pos.profit_watch_active is False
    assert check_profit_watch_exit(pos, 100.30) == ""


def test_breakeven_ratchet_independent_of_profit_watch(monkeypatch):
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_ENABLED", True)
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_ARM_PCT", 0.003)
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_LOCK_PCT", 0.002)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_ENABLED", False)
    pos = _pos(hard_stop_loss=98.0, stop_loss=98.0, peak_profit_pct=0.0)
    _update_unrealized_peak(pos, 100.55)
    assert get_profit_floor(pos) >= 100.2
    assert pos.profit_watch_active is False


def test_breakeven_ratchet_does_not_arm_below_threshold(monkeypatch):
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_ENABLED", True)
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_ARM_PCT", 0.005)
    pos = _pos(hard_stop_loss=98.0, stop_loss=98.0, peak_profit_pct=0.0)
    _apply_breakeven_ratchet(pos)
    pos.peak_profit_pct = 0.003
    _apply_breakeven_ratchet(pos)
    assert pos.hard_stop_loss == 98.0
