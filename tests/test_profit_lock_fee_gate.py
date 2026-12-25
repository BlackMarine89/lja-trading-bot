"""Profit lock must not fire below round-trip fee breakeven."""

from __future__ import annotations

from execution import Position, check_consensus_early_lock_exit, check_consensus_micro_lock_exit


def test_micro_lock_skips_below_fee_breakeven(monkeypatch):
    monkeypatch.setattr("execution.config.FEE_ROUND_TRIP_TAKER", 0.0091)
    pos = Position(
        id="t1",
        pair="ID/USDT",
        direction="long",
        entry_price=1.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=0.98,
        take_profit=1.05,
        atr=0.01,
        strategy_name="CONSENSUS_CONT",
        peak_profit_pct=0.0073,
    )
    assert check_consensus_micro_lock_exit(pos, 1.006) == ""


def test_early_lock_fires_above_fee_breakeven(monkeypatch):
    monkeypatch.setattr("execution.config.FEE_ROUND_TRIP_TAKER", 0.0091)
    monkeypatch.setattr("execution.config.CONSENSUS_EARLY_LOCK_TRIGGER", 0.008)
    monkeypatch.setattr("execution.config.CONSENSUS_EARLY_LOCK_RETRACE", 0.0035)
    monkeypatch.setattr("execution.config.CONSENSUS_PROFIT_LOCK_TRIGGER", 0.012)
    pos = Position(
        id="t2",
        pair="SOL/USDT",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=98.0,
        take_profit=105.0,
        atr=1.0,
        strategy_name="CONSENSUS_CONT",
        peak_profit_pct=0.0095,
    )
    # peak 0.95%, floor 0.60% after retrace — price at +0.60%
    assert "PROFIT LOCK" in check_consensus_early_lock_exit(pos, 100.60)
