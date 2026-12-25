"""Risk circuit breakers added in post-audit patch."""

from __future__ import annotations

import config
from core.risk.risk import RiskManager


def _fresh_risk() -> RiskManager:
    rm = RiskManager()
    rm.initialize(10_000_000.0)
    return rm


def test_streak_hard_stop_blocks_entries(monkeypatch):
    monkeypatch.setattr(config, "LIVE_STREAK_HARD_STOP_ENABLED", True)
    monkeypatch.setattr(config, "LIVE_STREAK_HARD_STOP_AFTER", 6)
    monkeypatch.setattr(config, "MAX_CONSECUTIVE_LOSSES", 4)
    rm = _fresh_risk()
    rm.state.consecutive_losses = 6
    ok, reason = rm.can_trade("BTC/IDR")
    assert not ok
    assert "hard stop" in reason.lower()


def test_streak_hard_stop_auto_limit(monkeypatch):
    monkeypatch.setattr(config, "LIVE_STREAK_HARD_STOP_ENABLED", True)
    monkeypatch.setattr(config, "LIVE_STREAK_HARD_STOP_AFTER", 0)
    monkeypatch.setattr(config, "MAX_CONSECUTIVE_LOSSES", 4)
    rm = _fresh_risk()
    rm.state.consecutive_losses = 11
    ok, _ = rm.can_trade()
    assert ok
    rm.state.consecutive_losses = 12
    ok, reason = rm.can_trade()
    assert not ok
    assert "12" in reason


def test_floating_daily_drawdown_blocks(monkeypatch):
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0.05)
    rm = _fresh_risk()
    rm.state.daily_start_capital = 10_000_000.0
    rm.state.current_capital = 9_400_000.0
    ok, reason = rm.can_trade()
    assert not ok
    assert "floating" in reason.lower()


def test_peak_drawdown_disabled_by_default(monkeypatch):
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0)
    monkeypatch.setattr(config, "MAX_PEAK_DRAWDOWN_PCT", 0)
    rm = _fresh_risk()
    rm.state.live_peak_capital = 10_000_000.0
    rm.state.current_capital = 5_000_000.0
    ok, _ = rm.can_trade()
    assert ok


def test_peak_drawdown_blocks_when_enabled(monkeypatch):
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0)
    monkeypatch.setattr(config, "MAX_PEAK_DRAWDOWN_PCT", 0.10)
    rm = _fresh_risk()
    rm.state.live_peak_capital = 10_000_000.0
    rm.state.current_capital = 8_500_000.0
    ok, reason = rm.can_trade()
    assert not ok
    assert "peak" in reason.lower()


def test_rebase_capital_uses_equity_for_daily_start_not_invested(monkeypatch):
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0.10)
    rm = _fresh_risk()
    rm.update_equity(102.0, 90.0, 12.0)
    rm.rebase_capital(192.0, current_equity=102.0)
    assert rm.state.starting_capital == 192.0
    assert rm.state.daily_start_capital == 102.0
    assert rm.state.current_capital == 102.0
    ok, reason = rm.can_trade()
    assert ok, reason


def test_heal_stale_floating_drawdown_baseline(monkeypatch):
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0.10)
    rm = _fresh_risk()
    rm.state.daily_start_capital = 192.0
    rm.state.current_capital = 102.0
    rm.state.live_peak_capital = 102.0
    rm.update_equity(102.0, 90.0, 12.0)
    assert rm.state.daily_start_capital == 102.0
    ok, reason = rm.can_trade()
    assert ok, reason


def test_heal_catastrophic_stale_peak_and_daily(monkeypatch):
    """API failure equity (~10) vs peak (~102) must not leave 90% DD blocking."""
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0.10)
    rm = _fresh_risk()
    rm.state.daily_start_capital = 102.0
    rm.state.live_peak_capital = 102.0
    rm.state.current_capital = 102.0
    rm.update_equity(10.0, 0.0, 10.0)
    assert rm.state.current_capital == 102.0
    ok, reason = rm.can_trade()
    assert ok, reason


def test_heal_peak_when_equity_guard_rejects_then_accepts(monkeypatch):
    monkeypatch.setattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0.10)
    rm = _fresh_risk()
    rm.update_equity(102.0, 92.0, 10.0)
    rm.state.daily_start_capital = 102.0
    rm.state.live_peak_capital = 102.0
    rm.state.current_capital = 10.0
    rm._heal_live_peak_if_contaminated()
    rm._heal_stale_floating_drawdown_baseline()
    assert rm.state.live_peak_capital == 10.0
    assert rm.state.daily_start_capital == 10.0
