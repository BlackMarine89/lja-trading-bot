"""Spike giveback ladder — warn 1.7%, take profit 1.5% after sharp spike."""

from __future__ import annotations

import time

import config
from core.execution.exit_layers import get_profit_floor
from execution import (
    Position,
    check_spike_giveback_exit,
    maybe_spike_giveback_warning,
)


def _pos(**kw) -> Position:
    base = dict(
        id="sg1",
        pair="NEAR/USDT",
        direction="long",
        entry_price=1.0,
        qty=10.0,
        real_qty=10.0,
        stop_loss=0.97,
        take_profit=1.05,
        atr=0.02,
        strategy_name="CONSENSUS_CONT",
        opened_at=time.time() - 600,
    )
    base.update(kw)
    return Position(**base)


def test_no_action_when_peak_below_ladder(monkeypatch):
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", True, raising=False)
    p = _pos(peak_profit_pct=0.008)
    assert check_spike_giveback_exit(p, 1.007) == ""


def test_warning_at_17pct_after_2pct_peak(monkeypatch):
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", True, raising=False)
    p = _pos(peak_profit_pct=0.02)
    assert check_spike_giveback_exit(p, 1.017) == ""
    maybe_spike_giveback_warning(p, 1.017)
    assert bool(getattr(p, "_spike_giveback_warned", False)) is True


def test_exit_at_15pct_after_spike(monkeypatch):
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", True, raising=False)
    p = _pos(peak_profit_pct=0.02)
    reason = check_spike_giveback_exit(p, 1.015)
    assert "SPIKE GIVEBACK TAKE PROFIT" in reason
    assert "peak=2.00%" in reason


def test_exit_when_falls_through_floor(monkeypatch):
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", True, raising=False)
    p = _pos(peak_profit_pct=0.025)
    reason = check_spike_giveback_exit(p, 1.012)
    assert "SPIKE GIVEBACK TAKE PROFIT" in reason


def test_sl_lock_on_warning(monkeypatch):
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_SL_LOCK_ON_WARN", True, raising=False)
    p = _pos(peak_profit_pct=0.02, stop_loss=0.97)
    maybe_spike_giveback_warning(p, 1.017)
    assert get_profit_floor(p) >= 1.0 * (1.0 + 0.015) - 1e-9
    assert p.stop_loss == 0.97            # stop asli tidak digeser


def test_disabled_skips_exit(monkeypatch):
    monkeypatch.setattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", False, raising=False)
    p = _pos(peak_profit_pct=0.02)
    assert check_spike_giveback_exit(p, 1.015) == ""
