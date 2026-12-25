"""Runtime realized stats — exclude legacy Indodax rows on Bybit live."""

from __future__ import annotations

import time
from time import strptime

import config
from core.persistence.trade_history_json import (
    compute_realized_stats,
    ensure_bybit_pnl_archive,
    filter_trades_for_runtime_stats,
    recompute_consecutive_losses,
    split_trades_by_pnl_scope,
    trade_counts_toward_live_realized_stats,
)


def test_bybit_excludes_idr_legacy(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    trades = [
        {"pair": "HBAR/IDR", "realized_pnl_quote": -2000.0, "live_or_shadow": "live"},
        {"pair": "LINK/USDT", "realized_pnl_quote": -0.05, "live_or_shadow": "live"},
        {"pair": "HOME/USDT", "realized_pnl_quote": 0.12, "source": "LIVE"},
    ]
    scoped, excl = filter_trades_for_runtime_stats(trades)
    assert excl == 1
    assert len(scoped) == 2
    assert not trade_counts_toward_live_realized_stats(trades[0])
    stats = compute_realized_stats(trades, net_invested_capital=100.0)
    assert stats["legacy_trades_excluded"] == 1
    assert stats["total_trades"] == 2
    assert abs(stats["total_realized_pnl_quote"] - 0.07) < 0.01


def test_bybit_excludes_pre_epoch_usdt(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    epoch = time.mktime(strptime("2026-06-02 05:10:52", "%Y-%m-%d %H:%M:%S"))
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", float(epoch))
    trades = [
        {
            "pair": "BNB/USDT",
            "realized_pnl_quote": -0.76,
            "closed_at": "2026-06-01 08:43:19",
            "live_or_shadow": "live",
        },
        {
            "pair": "VVV/USDT",
            "realized_pnl_quote": -0.22,
            "closed_at": "2026-06-04 08:40:25",
            "live_or_shadow": "live",
        },
    ]
    active, archived = split_trades_by_pnl_scope(trades)
    assert len(active) == 1
    assert len(archived) == 1
    assert active[0]["pair"] == "VVV/USDT"
    stats = compute_realized_stats(trades, net_invested_capital=100.0)
    assert stats["total_trades"] == 1
    assert stats["total_realized_pnl_quote"] == -0.22


def test_recompute_streak_from_scoped_trades(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    trades = [
        {"pair": "A/USDT", "realized_pnl_quote": 1.0, "closed_at": "2026-06-03 10:00:00", "live_or_shadow": "live"},
        {"pair": "B/USDT", "realized_pnl_quote": -0.5, "closed_at": "2026-06-03 11:00:00", "live_or_shadow": "live"},
        {"pair": "C/USDT", "realized_pnl_quote": -0.1, "closed_at": "2026-06-03 12:00:00", "live_or_shadow": "live"},
    ]
    assert recompute_consecutive_losses(trades) == 2.0


def test_shadow_rows_excluded(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    trades = [
        {"pair": "BTC/USDT", "realized_pnl_quote": 1.0, "source": "SHADOW"},
        {"pair": "BTC/USDT", "realized_pnl_quote": 0.5, "live_or_shadow": "live"},
    ]
    stats = compute_realized_stats(trades, net_invested_capital=100.0)
    assert stats["total_trades"] == 1
    assert stats["total_realized_pnl_quote"] == 0.5


def test_system_failure_excluded_from_trading_history(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    trades = [
        {
            "pair": "OPN/USDT",
            "realized_pnl_quote": -8.0,
            "exit_reason": "MANUAL_OVERRIDE",
            "live_or_shadow": "live",
            "trade_outcome_class": "system_failure",
            "counts_toward_strategy_learning": False,
        },
        {
            "pair": "VVV/USDT",
            "realized_pnl_quote": -0.22,
            "exit_reason": "STOP_LOSS",
            "live_or_shadow": "live",
            "trade_outcome_class": "clean",
        },
    ]
    from core.persistence.trade_history_json import (
        trade_counts_toward_trading_history,
    )

    assert not trade_counts_toward_trading_history(trades[0])
    assert trade_counts_toward_trading_history(trades[1])
    stats = compute_realized_stats(trades, net_invested_capital=100.0)
    assert stats["total_trades"] == 1
    assert stats["system_failure_excluded"] == 1
    assert stats["total_realized_pnl_quote"] == -0.22


def test_ensure_archive_splits_idr(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    import core.persistence.trade_history_json as thj

    active_path = tmp_path / "trade_history.json"
    archive_path = tmp_path / "archive.json"
    monkeypatch.setattr(thj, "TRADE_HISTORY_JSON_PATH", str(active_path))
    monkeypatch.setattr(config, "LIVE_PNL_ARCHIVE_PATH", str(archive_path))

    payload = {
        "trades": [
            {"pair": "X/IDR", "realized_pnl_quote": -100.0, "closed_at": "2026-05-22 19:32:31"},
            {"pair": "Y/USDT", "realized_pnl_quote": 0.5, "closed_at": "2026-06-04 08:40:25", "live_or_shadow": "live"},
        ]
    }
    active_path.parent.mkdir(parents=True, exist_ok=True)
    active_path.write_text(__import__("json").dumps(payload), encoding="utf-8")

    result = ensure_bybit_pnl_archive()
    assert result.get("ok") is True
    assert result["active_trades"] == 1
    assert result["archive_trades"] == 1
    active = thj.load_trade_history_json(str(active_path), raw=True)
    assert len(active) == 1
    assert active[0]["pair"] == "Y/USDT"
