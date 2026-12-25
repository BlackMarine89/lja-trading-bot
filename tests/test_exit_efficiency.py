"""Unit tests for exit efficiency analytics (no network)."""

from __future__ import annotations

from core.analytics.exit_efficiency import (
    _path_extremes,
    _post_exit_runner,
    analyze_trade,
    simulate_path_policy,
)


def test_path_extremes_long():
    candles = [
        [0, 100, 105, 99, 102, 1],
        [60000, 102, 110, 101, 108, 1],
    ]
    mfe, mae = _path_extremes(candles, 100.0, long=True)
    assert abs(mfe - 10.0) < 0.01
    assert abs(mae - (-1.0)) < 0.01


def test_post_exit_runner():
    candles = [[0, 102, 104, 101, 103, 1]]
    r = _post_exit_runner(candles, 100.0, long=True)
    assert r["runners"]["2"] is True
    assert r["runners"]["5"] is False


def test_analyze_trade():
    trade = {
        "trade_id": "t1",
        "pair": "BTC/USDT",
        "entry_price": 100.0,
        "exit_price": 102.0,
        "realized_pnl_pct": 2.0,
        "exit_reason_raw": "PROFIT WATCH (retrace peak=5%)",
        "duration_minutes": 10,
        "strategy_name": "CONSENSUS_CONT",
        "regime": "TRENDING",
    }
    path = {
        "in_trade": [[0, 100, 105, 98, 102, 1]],
        "post_exit": [[60000, 102, 106, 101, 105, 1]],
        "timeframe": "1m",
    }
    row = analyze_trade(trade, path)
    assert row is not None
    assert row["mfe_pct"] == 5.0
    assert row["capture_ratio"] == 0.4
    assert row["runner_2pct"] is True


def test_simulate_profit_watch_retrace():
    entry = 100.0
    candles = [
        [0, 100, 101.5, 99.5, 101.0, 1],
        [60000, 101, 101.2, 100.3, 100.4, 1],
    ]
    cfg = {"trigger": 0.010, "retrace": 0.006, "min_lock": 0.004}
    pnl, reason = simulate_path_policy(entry, 98.0, 110.0, candles, cfg)
    assert reason in ("PW_RETRACE", "WINDOW_END", "HARD_SL")
    assert isinstance(pnl, float)
