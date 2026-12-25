"""Exchange websocket facade routing tests."""

from __future__ import annotations

import config


def test_facade_routes_binance_public_ticker(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BINANCE_PUBLIC_WS_ENABLED", False)

    from core.exchange.exchange_ws_facade import fetch_ticker_from_public_ws

    assert fetch_ticker_from_public_ws("BTC/USDT") is None


def test_facade_ws_ensure_cycles_binance(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BINANCE_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", 12)

    from core.exchange.exchange_ws_facade import ws_ensure_every_n_cycles

    assert ws_ensure_every_n_cycles() == 12


def test_bybit_ws_dashboard_snapshot_merges_public_and_private(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "bybit")

    class _Pub:
        def dashboard_snapshot(self):
            return {"public_ws_connected": True, "public_ws_status": "connected"}

    class _Priv:
        def dashboard_snapshot(self):
            return {"ws_connected": True, "ws_reconnects": 2}

    monkeypatch.setattr(
        "core.exchange.bybit_public_ws_manager.get_public_manager",
        lambda: _Pub(),
    )
    monkeypatch.setattr(
        "core.exchange.bybit_ws_manager.get_manager",
        lambda: _Priv(),
    )

    from core.exchange.exchange_ws_facade import get_ws_dashboard_snapshot

    snap = get_ws_dashboard_snapshot()
    assert snap["exchange"] == "bybit"
    assert snap["public_ws_connected"] is True
    assert snap["private_ws_connected"] is True
    assert snap["ws_connected"] is True
    assert snap["ws_mode"] == "websocket"


def test_hybrid_public_ws_sync_runs_both(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    calls: list[tuple[str, dict]] = []

    def _bn(engine, *, watchlist=None, cycle=0):
        calls.append(("binance", {"engine": engine, "watchlist": watchlist, "cycle": cycle}))
        return {"pairs": 1}

    def _bb(*, engine=None, watchlist=None, cycle=0):
        calls.append(("bybit", {"engine": engine, "watchlist": watchlist, "cycle": cycle}))
        return {"pairs": 2}

    monkeypatch.setattr(
        "core.exchange.binance_public_ws_hybrid.sync_public_ws_subscriptions",
        _bn,
    )
    monkeypatch.setattr(
        "core.exchange.bybit_public_ws_hybrid.sync_public_ws_subscriptions",
        _bb,
    )

    from core.exchange.exchange_ws_facade import sync_public_ws_subscriptions

    eng = object()
    out = sync_public_ws_subscriptions(engine=eng, watchlist=["BTC/USDT"], cycle=1)
    assert out["hybrid"] is True
    assert ("binance", {"engine": eng, "watchlist": ["BTC/USDT"], "cycle": 1}) in calls
    assert ("bybit", {"engine": eng, "watchlist": ["BTC/USDT"], "cycle": 1}) in calls


def test_binance_public_ws_enabled_in_hybrid(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "BINANCE_PUBLIC_WS_ENABLED", True)

    from core.exchange.binance_public_ws_manager import _enabled

    assert _enabled() is True


def test_hybrid_ws_dashboard_snapshot_includes_both_exchanges(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")

    monkeypatch.setattr(
        "core.exchange.exchange_ws_facade._binance_ws_snapshot",
        lambda: {
            "exchange": "binance",
            "public_ws_connected": True,
            "private_ws_connected": False,
            "public_ws_active_topics": 12,
        },
    )
    monkeypatch.setattr(
        "core.exchange.exchange_ws_facade._bybit_ws_snapshot",
        lambda: {
            "exchange": "bybit",
            "public_ws_connected": True,
            "private_ws_connected": True,
            "ws_reconnects": 1,
            "public_ws_active_topics": 8,
        },
    )

    from core.exchange.exchange_ws_facade import get_ws_dashboard_snapshot

    snap = get_ws_dashboard_snapshot()
    assert snap["hybrid"] is True
    assert snap["binance"]["public_ws_connected"] is True
    assert snap["bybit"]["private_ws_connected"] is True
    assert snap["public_ws_active_topics"] == 8
