"""Operational maturity: fast reconcile, manual override, exit-intel slippage, trail lock."""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from core.persistence.exit_dashboard_intel import lifecycle_advanced
from execution import Position, compute_trailing_stop


def test_lifecycle_exit_blocked_times_out_after_max_minutes() -> None:
    class P:
        safe_mode = False
        pending = False
        partial_tp_done = False
        metadata_reconstructed = False
        recovery_confidence = 1.0
        regime = ""

    p = P()
    tick = {
        "bid": 100.0,
        "ask": 100.7,
        "last": 100.35,
        "high": 101.0,
        "low": 99.0,
    }
    tp = 100.5
    cur = 100.15
    early = lifecycle_advanced(
        p,
        direction="long",
        cur=cur,
        entry=99.0,
        tp=tp,
        sl=0.0,
        dur_min=3.0,
        trail_ph="OFF",
        tick=tick,
    )
    late = lifecycle_advanced(
        p,
        direction="long",
        cur=cur,
        entry=99.0,
        tp=tp,
        sl=0.0,
        dur_min=60.0,
        trail_ph="OFF",
        tick=tick,
    )
    assert early == "EXIT_BLOCKED"
    assert late == "HOLDING"


def test_detect_manual_wallet_mismatch_zero_exchange(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.recovery import position_recovery as pr

    monkeypatch.setattr(pr, "remove_position_on_close", lambda **k: None)
    monkeypatch.setattr(
        "core.recovery.trade_memory.record_trade",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "core.ml.learning_store.append_shadow_event",
        lambda *a, **k: None,
    )

    pos = Position(
        id="x1",
        pair="BTC/IDR",
        direction="long",
        entry_price=100_000_000.0,
        qty=0.01,
        real_qty=0.01,
        stop_loss=90_000_000.0,
        take_profit=120_000_000.0,
        atr=500_000.0,
        opened_at=time.time() - 3600,
        position_type="live",
    )
    risk = MagicMock()

    class Eng:
        def __init__(self) -> None:
            self.open_positions = [pos]
            self._ops_alerts: list[str] = []
            self._last_started_sell: dict[str, float] = {}
            self._boot_ts = time.time() - 400.0

        def get_balance(self) -> float:
            return 15_000_000.0

    engine = Eng()
    exb = {"BTC": {"total": 0.0, "free": 0.0}}
    prices = {"BTC/IDR": 101_000_000.0}
    pr.detect_manual_wallet_mismatch(engine, risk, exb, prices, quote_cash_before=14_000_000.0)

    assert engine.open_positions == []
    risk.on_position_close.assert_called_once()
    assert any("MANUAL_EXIT_DETECTED" in a for a in engine._ops_alerts)


def test_run_light_live_reconciliation_emits_note(monkeypatch: pytest.MonkeyPatch) -> None:
    import config

    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "LIGHT_RECONCILE_EVERY_N_CYCLES", 1, raising=False)

    from core.recovery import position_recovery as pr

    monkeypatch.setattr(pr, "remove_position_on_close", lambda **k: None)
    monkeypatch.setattr(
        "core.recovery.trade_memory.record_trade",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine",
        lambda *a, **k: None,
    )

    pos = Position(
        id="x2",
        pair="ETH/IDR",
        direction="long",
        entry_price=50_000_000.0,
        qty=0.2,
        real_qty=0.2,
        stop_loss=40_000_000.0,
        take_profit=60_000_000.0,
        atr=400_000.0,
        opened_at=time.time() - 3600,
        position_type="live",
    )
    risk = MagicMock()

    class Eng:
        _exchange_ready = True

        def __init__(self) -> None:
            self.open_positions = [pos]
            self._ops_alerts: list[str] = []

        def fetch_all_balances(self):
            return {"ETH": {"total": 0.0, "free": 0.0}}

        def get_balance(self) -> float:
            return 10_000_000.0

    engine = Eng()

    def _detect_real(e, r, ex, prc, quote_cash_before=None):
        e.open_positions = []

    monkeypatch.setattr(pr, "detect_manual_wallet_mismatch", _detect_real)

    notes = pr.run_light_live_reconciliation(engine, risk, cycle=4)
    assert notes and "FAST_RECONCILE" in notes[0]
    assert engine._ops_alerts


def test_trailing_lock_floor_above_break_even() -> None:
    import config

    p = Position(
        id="t3",
        pair="BNB/IDR",
        direction="long",
        entry_price=1_000_000.0,
        qty=2.0,
        real_qty=2.0,
        stop_loss=800_000.0,
        take_profit=1_200_000.0,
        atr=25_000.0,
        opened_at=time.time() - 7200,
        regime="SIDEWAYS",
        peak_profit_pct=0.0,
    )
    cur = 1_020_000.0
    on, ts = compute_trailing_stop(p, cur, float(p.atr), "SIDEWAYS")
    assert on is True
    be = 1_000_000.0 * (1.0 + float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0091)))
    assert ts >= be * 0.999
