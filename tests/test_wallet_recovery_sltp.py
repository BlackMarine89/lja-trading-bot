"""Wallet recovery SL/TP planning."""

from __future__ import annotations

from core.recovery.wallet_recovery_sltp import (
    compute_wallet_recovery_sltp,
    is_wallet_recovered_position,
    refresh_wallet_recovered_sltp,
)
from core.execution.exit_layers import get_profit_floor
from execution import Position, _apply_breakeven_ratchet


def test_compute_sltp_near_entry():
    sl, tp, atr, plan = compute_wallet_recovery_sltp("TEST/USDT", 1.0, 1.0)
    assert sl < 1.0 < tp
    assert plan == "entry_atr_rr"
    assert atr > 0


def test_compute_sltp_underwater_uses_mark_anchor():
    sl, tp, _atr, plan = compute_wallet_recovery_sltp("TEST/USDT", 1.0, 0.90)
    assert plan == "underwater_market_anchor"
    assert sl < 0.90
    assert tp >= 0.90


def test_compute_sltp_profit_protect():
    sl, tp, _atr, plan = compute_wallet_recovery_sltp("TEST/USDT", 1.0, 1.10)
    assert plan == "profit_protect_mark"
    assert sl >= 1.0
    assert tp > 1.10


class _Pos:
    recovered = True
    strategy_name = "EXCHANGE_RECOVERY"
    metadata_reconstructed = True
    recovery_source = "wallet_inventory_audit"
    position_source = ""


def test_is_wallet_recovered_position():
    assert is_wallet_recovered_position(_Pos()) is True


def test_compute_sltp_small_green_floors_at_breakeven(monkeypatch):
    monkeypatch.setattr("core.recovery.wallet_recovery_sltp.config.BREAKEVEN_RATCHET_LOCK_PCT", 0.002)
    sl, tp, _atr, plan = compute_wallet_recovery_sltp("XRP/USDT", 1.2223, 1.2274)
    assert sl > 1.2223
    assert plan == "entry_atr_rr_be_floor"
    assert tp > 1.2274


def test_breakeven_ratchet_arms_from_highest_price_seen(monkeypatch):
    """XRP-like: peak_profit_pct 0.417% with highest_price_seen should arm at 0.3%."""
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_ENABLED", True)
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_ARM_PCT", 0.003)
    monkeypatch.setattr("execution.config.BREAKEVEN_RATCHET_LOCK_PCT", 0.002)
    pos = Position(
        id="xrp1",
        pair="XRP/USDT",
        direction="long",
        entry_price=1.2223,
        qty=13.0,
        real_qty=13.0,
        hard_stop_loss=1.204,
        stop_loss=1.204,
        take_profit=1.259,
        atr=0.012,
        strategy_name="EXCHANGE_RECOVERY",
        recovered=True,
        metadata_reconstructed=True,
    )
    pos.peak_profit_pct = 0.004172
    pos.highest_price_seen = 1.2274
    _apply_breakeven_ratchet(pos)
    assert get_profit_floor(pos) >= 1.2223 * 1.002 - 1e-9


def test_wallet_refresh_does_not_downgrade_raised_stop(monkeypatch):
    monkeypatch.setattr("core.recovery.wallet_recovery_sltp.config.BREAKEVEN_RATCHET_ENABLED", True)
    monkeypatch.setattr("core.recovery.wallet_recovery_sltp.config.BREAKEVEN_RATCHET_ARM_PCT", 0.003)
    monkeypatch.setattr("core.recovery.wallet_recovery_sltp.config.BREAKEVEN_RATCHET_LOCK_PCT", 0.002)
    pos = Position(
        id="xrp2",
        pair="XRP/USDT",
        direction="long",
        entry_price=1.2223,
        qty=13.0,
        real_qty=13.0,
        hard_stop_loss=1.2247,
        stop_loss=1.2247,
        profit_floor=1.2247,
        take_profit=1.259,
        atr=0.012,
        strategy_name="EXCHANGE_RECOVERY",
        recovered=True,
        metadata_reconstructed=True,
    )
    pos.peak_profit_pct = 0.004172
    pos.highest_price_seen = 1.2274
    engine = type("E", (), {"open_positions": [pos]})()
    refresh_wallet_recovered_sltp(engine, {"XRP/USDT": 1.2172}, persist=False)
    assert get_profit_floor(pos) >= 1.2247 - 1e-9


def test_wallet_recovery_skips_be_floor_during_grace(monkeypatch) -> None:
    import time

    from core.recovery.wallet_recovery_sltp import refresh_wallet_recovered_sltp
    from execution import Position

    monkeypatch.setattr("core.recovery.wallet_recovery_sltp.config.BREAKEVEN_RATCHET_LOCK_PCT", 0.002)
    pos = Position(
        id="sign1",
        pair="SIGN/USDT",
        direction="long",
        entry_price=0.009437,
        qty=1000.0,
        real_qty=1000.0,
        stop_loss=0.009107,  # wide -3.5% stop
        take_profit=0.009672,
        atr=0.0003,
        strategy_name="EXCHANGE_RECOVERY",
        recovered=True,
        metadata_reconstructed=True,
    )
    pos.recovery_grace_until = time.time() + 120
    pos.peak_profit_pct = 0.0064
    engine = type("E", (), {"open_positions": [pos]})()
    refresh_wallet_recovered_sltp(engine, {"SIGN/USDT": 0.009497}, persist=False)
    assert pos.stop_loss <= 0.009437 + 1e-9  # must not tighten above entry during grace
