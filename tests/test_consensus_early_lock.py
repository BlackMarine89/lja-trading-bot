"""CONSENSUS_CONT profit-lock — P0: wider retrace, SL raise replaces breakeven panic exit."""

from __future__ import annotations

import time

import config
from core.execution.exit_layers import get_profit_floor
from execution import (
    Position,
    _maybe_raise_stop_loss_after_peak,
    check_consensus_early_lock_exit,
    check_consensus_micro_lock_exit,
    check_profit_lock_exit,
    compute_trailing_stop,
)


def _consensus_pos(**kw) -> Position:
    base = dict(
        id="c1",
        pair="LIT/USDT",
        direction="long",
        entry_price=1.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=0.97,
        hard_stop_loss=0.97,
        take_profit=1.05,
        atr=0.02,
        strategy_name="CONSENSUS_CONT",
        opened_at=time.time() - 600,
    )
    base.update(kw)
    return Position(**base)


def test_lit_peak_exits_on_giveback_at_consensus_trigger(monkeypatch):
    """Peak 1.3% at 1.2% trigger; retrace 0.6% → exit below floor (net-of-fee OK)."""
    monkeypatch.setattr(config, "MIN_NET_WIN_QUOTE", 0.01, raising=False)
    p = _consensus_pos(qty=50.0, real_qty=50.0)
    p.peak_profit_pct = 0.013
    px = 1.0065  # +0.65% after peak 1.3% (floor ~0.7%)
    reason = check_profit_lock_exit(p, px)
    assert "PROFIT LOCK" in reason
    assert check_consensus_early_lock_exit(p, px) == ""


def test_small_peak_does_not_force_breakeven_exit(monkeypatch):
    """Peak 0.85% — no panic breakeven exit; SL raise handles profit→SL guard."""
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.008)
    monkeypatch.setattr("execution.config.LIVE_EARLY_SL_RATCHET_ENABLED", True)
    p = _consensus_pos()
    p.peak_profit_pct = 0.0085
    px = 1.0050
    assert check_consensus_early_lock_exit(p, px) == ""
    _maybe_raise_stop_loss_after_peak(p)
    fee = float(config.FEE_ROUND_TRIP_TAKER)
    assert get_profit_floor(p) >= 1.0 * (1.0 + fee) - 1e-9


def test_no_breakeven_panic_exit_when_price_turns_negative(monkeypatch):
    """After peak, negative price does not force PROFIT LOCK breakeven — SL ratchet instead."""
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.008)
    monkeypatch.setattr("execution.config.LIVE_EARLY_SL_RATCHET_ENABLED", True)
    p = _consensus_pos()
    p.peak_profit_pct = 0.0108
    px = 0.998
    assert check_profit_lock_exit(p, px) == ""
    _maybe_raise_stop_loss_after_peak(p)
    assert get_profit_floor(p) >= 1.0 * (1.0 + float(config.FEE_ROUND_TRIP_TAKER)) - 1e-9


def test_non_consensus_uses_global_profit_lock_trigger():
    p = _consensus_pos(strategy_name="TREND")
    p.peak_profit_pct = 0.0108
    px = 1.0068
    assert check_profit_lock_exit(p, px) == ""
    assert check_consensus_early_lock_exit(p, px) == ""


def test_micro_lock_covers_sub_early_peak_band(monkeypatch):
    """Peak 0.65% — micro lock exits on retrace when explicitly enabled."""
    monkeypatch.setattr(config, "CONSENSUS_MICRO_LOCK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_MICRO_LOCK_TRIGGER", 0.006, raising=False)
    monkeypatch.setattr(config, "MIN_NET_WIN_QUOTE", 0.01, raising=False)
    p = _consensus_pos(qty=50.0, real_qty=50.0)
    p.peak_profit_pct = 0.0065
    px = 1.0034  # just below micro floor after 0.65% peak
    reason = check_consensus_micro_lock_exit(p, px)
    assert "PROFIT LOCK" in reason
    assert "micro" in reason


def test_early_lock_band_between_micro_and_full_trigger(monkeypatch):
    monkeypatch.setattr(config, "MIN_NET_WIN_QUOTE", 0.01, raising=False)
    p = _consensus_pos(qty=50.0, real_qty=50.0)
    p.peak_profit_pct = 0.010
    px = 1.0045  # +0.45% after 1.0% peak (floor ~0.65% with 0.35% retrace)
    reason = check_consensus_early_lock_exit(p, px)
    assert "PROFIT LOCK" in reason
    assert "early" in reason


def test_stale_peak_reset_preserves_meaningful_peak():
    p = _consensus_pos(entry_price=0.2507, stop_loss=0.24, take_profit=0.27, atr=0.01)
    fee_be = float(config.FEE_BREAKEVEN_TAKER)
    buf = float(config.CONSENSUS_TRAIL_ACTIVATION_BUFFER)
    activation = fee_be + buf
    min_prot = float(getattr(config, "PEAK_SL_RAISE_MIN_PCT", 0.003) or 0.003)
    p.peak_profit_pct = max(min_prot + 0.001, activation + 0.001)
    px = 0.2507 * (1.0 + activation * 0.2)
    compute_trailing_stop(p, px, 0.01, "TRENDING_VOLATILE")
    assert p.peak_profit_pct >= min_prot - 1e-9


def test_sl_raise_fires_at_0_3pct_peak(monkeypatch):
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.003)
    monkeypatch.setattr("execution.config.LIVE_EARLY_SL_RATCHET_ENABLED", True)
    p = _consensus_pos()
    p.hard_stop_loss = 0.97
    p.stop_loss = 0.97
    p.peak_profit_pct = 0.0035
    _maybe_raise_stop_loss_after_peak(p)
    fee = float(config.FEE_ROUND_TRIP_TAKER)
    assert get_profit_floor(p) >= 1.0 * (1.0 + fee) - 1e-9


def test_consensus_trailing_activates_earlier_than_trending_volatile():
    p = _consensus_pos(entry_price=0.2507, stop_loss=0.24, take_profit=0.27, atr=0.01)
    fee_be = float(config.FEE_BREAKEVEN_TAKER)
    buf = float(config.CONSENSUS_TRAIL_ACTIVATION_BUFFER)
    px = 0.2507 * (1.0 + fee_be + buf + 0.002)
    p.peak_profit_pct = fee_be + buf + 0.002
    on, _ = compute_trailing_stop(p, px, 0.01, "TRENDING_VOLATILE")
    assert on is True
