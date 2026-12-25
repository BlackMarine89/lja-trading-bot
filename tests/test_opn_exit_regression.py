"""
Regression: a position that peaked well in profit must not ride down to its stop loss.

No live exchange calls.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import config
from execution import (
    LiveExecutionEngine,
    PaperExecutionEngine,
    Position,
    _is_non_suppressible_exit,
    check_profit_lock_exit,
    compute_trailing_stop,
)


def _opn_position(**kw) -> Position:
    base = dict(
        id="contoh-1",
        pair="OPN/USDT",
        direction="long",
        entry_price=0.2507,
        qty=100.0,
        real_qty=99.9,
        stop_loss=0.2465,
        take_profit=0.2654,
        atr=0.0347,
        opened_at=time.time() - 4 * 3600,
        strategy_name="EARLY_MOMENTUM",
        regime="TRENDING_VOLATILE",
        position_type="live",
    )
    base.update(kw)
    return Position(**base)


def test_opn_peak_trail_locks_near_peak_not_breakeven_only() -> None:
    pos = _opn_position()
    peak_px = 0.2507 * 1.0818  # puncak +8.18%
    pos.peak_profit_pct = 0.0818
    compute_trailing_stop(pos, peak_px, 0.0347, "TRENDING_VOLATILE")
    assert pos.trailing_active
    assert pos.trailing_stop >= 0.2507 * 1.07


def test_opn_profit_lock_exits_before_stop_loss_on_giveback() -> None:
    eng = PaperExecutionEngine()
    pos = _opn_position(trailing_active=True, trailing_stop=0.270)
    pos.peak_profit_pct = 0.0818
    pos.trail_peak = pos.peak_profit_pct
    pos.tangga = 2                      # kedua penjualan bertahap sudah terjadi
    px = 0.2507 * 1.02                  # untung jauh berbalik dari puncak, masih di atas SL
    reason = eng._check_exit_core(pos, px, None)
    assert "PROFIT LOCK" in reason
    assert reason != "STOP LOSS"


def test_opn_stop_loss_only_when_below_sl_and_no_peak_lock() -> None:
    eng = PaperExecutionEngine()
    pos = _opn_position(trailing_active=False)
    pos.peak_profit_pct = 0.0818
    reason = eng._check_exit_core(pos, 0.2400, None)
    assert reason == "HARD STOP LOSS"


def test_zero_price_never_fires_exit() -> None:
    eng = PaperExecutionEngine()
    pos = _opn_position()
    pos.peak_profit_pct = 0.08
    assert eng._check_exit_core(pos, 0.0, None) == ""


def test_profit_lock_not_suppressed_for_recovered_position() -> None:
    eng = PaperExecutionEngine()
    pos = _opn_position(recovered=True, recovery_grace_until=time.time() + 600)
    pos.peak_profit_pct = 0.08
    pos.trail_peak = pos.peak_profit_pct
    pos.tangga = 2
    px = 0.2507 * 1.02
    reason = eng._check_exit(pos, px, None)
    assert "PROFIT LOCK" in reason


def test_resolve_monitor_price_orderbook_fallback() -> None:
    from execution import resolve_monitor_price

    with patch("bybit_executor.fetch_orderbook_bybit") as mock_ob:
        mock_ob.return_value = {"best_bid": 0.2265, "best_ask": 0.2270}
        with patch.object(config, "EXCHANGE", "bybit", create=True):
            px = resolve_monitor_price("OPN/USDT", {"last": 0, "bid": 0})
    assert abs(px - 0.2265) < 1e-9


def test_profit_lock_skips_when_current_loss() -> None:
    pos = _opn_position()
    pos.peak_profit_pct = 0.08
    assert check_profit_lock_exit(pos, 0.2400) == ""


def test_non_suppressible_includes_profit_lock() -> None:
    pos = _opn_position()
    assert _is_non_suppressible_exit("PROFIT LOCK (peak=8.18%)", pos)


def test_bybit_sell_retries_on_insufficient_balance() -> None:
    from execution import sell_with_reconciliation

    calls = {"n": 0}

    def _fake_sell(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"status": "error", "reason": "170131 Insufficient balance."}
        return {
            "status": "filled",
            "fill_price": 0.2265,
            "filled_qty": 99.7,
            "notional_usdt": 7.4,
            "order_id": "x1",
        }

    with patch.object(config, "EXCHANGE", "bybit", create=True):
        with patch("bybit_executor.bybit_limit_sell", side_effect=_fake_sell):
            with patch("execution.time.sleep"):
                res = sell_with_reconciliation(
                    None, "OPN/USDT", 100.0, max_retries=3, retry_delay=0
                )
    assert res["success"] is True
    assert calls["n"] == 2


def test_prepare_live_sell_qty_clamps_to_wallet() -> None:
    from core.execution.live_exchange_reconciliation import prepare_live_sell_qty

    pos = _opn_position()
    eng = MagicMock()
    eng.open_positions = [pos]
    mock_ex = MagicMock()
    mock_ex.fetch_balance.return_value = {"free": {"OPN": 99.9}}
    with patch("data.get_live_exchange_bybit", return_value=mock_ex):
        with patch(
            "core.persistence.live_positions_persistence.persist_open_positions_from_engine"
        ):
            qty = prepare_live_sell_qty(eng, pos, persist=False)
    assert qty <= 99.9 + 1e-9


def test_prepare_live_sell_qty_unlocks_on_aggressive_exit() -> None:
    from core.execution.live_exchange_reconciliation import prepare_live_sell_qty

    pos = _opn_position(real_qty=605.93, qty=605.93)
    eng = MagicMock()
    eng.open_positions = [pos]
    mock_ex = MagicMock()
    mock_ex.fetch_balance.return_value = {
        "free": {"OPN": 0.029},
        "used": {"OPN": 605.9},
        "total": {"OPN": 605.93},
    }
    unlock = {
        "unlocked": True,
        "free": 605.93,
        "used": 0.0,
        "total": 605.93,
    }
    with patch("data.get_live_exchange", return_value=mock_ex):
        with patch(
            "core.exchange.bybit_exchange_sltp.release_locked_balance_for_exit",
            return_value=unlock,
        ) as mock_unlock:
            with patch(
                "core.persistence.live_positions_persistence.persist_open_positions_from_engine"
            ):
                qty = prepare_live_sell_qty(eng, pos, persist=False, aggressive_exit=True)
    mock_unlock.assert_called_once()
    assert abs(qty - 605.93) < 1e-6


def test_live_engine_check_positions_persists_peak_updates() -> None:
    eng = LiveExecutionEngine.__new__(LiveExecutionEngine)
    eng.open_positions = [_opn_position()]
    eng._exchange_ready = True
    eng._exchange = MagicMock()
    eng.current_btc_bias = "neutral"
    eng._last_started_sell = {}
    eng._live_pnl = 0.0
    eng._trade_log = []

    pos = eng.open_positions[0]
    peak_px = 0.2507 * 1.05

    with patch.object(eng, "_ticker_snapshot", return_value={"last": peak_px, "bid": peak_px}):
        with patch(
            "core.persistence.live_positions_persistence.persist_open_positions_from_engine"
        ) as mock_persist:
            eng.check_positions()
    assert pos.peak_profit_pct > 0.04
    mock_persist.assert_called()
