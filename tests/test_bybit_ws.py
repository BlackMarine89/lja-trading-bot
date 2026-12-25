"""Bybit V5 private websocket infrastructure tests (no live network)."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from core.exchange.bybit_ws_cache import (
    BybitWsCache,
    ccxt_order_from_ws,
    symbol_to_ccxt,
)
from core.exchange.bybit_ws_hybrid import fetch_wallet_hybrid, poll_order_terminal_from_ws


def test_symbol_to_ccxt():
    assert symbol_to_ccxt("BTCUSDT") == "BTC/USDT"
    assert symbol_to_ccxt("BTC/USDT") == "BTC/USDT"


def test_ccxt_order_from_ws_filled():
    row = {
        "orderId": "abc123",
        "orderStatus": "Filled",
        "symbol": "BTCUSDT",
        "cumExecQty": "0.01",
        "avgPrice": "65000",
    }
    o = ccxt_order_from_ws(row)
    assert o["status"] == "closed"
    assert o["filled"] == 0.01
    assert o["symbol"] == "BTC/USDT"


def test_cache_order_and_wallet():
    cache = BybitWsCache()
    cache.update_orders(
        [{"orderId": "o1", "orderStatus": "New", "symbol": "ETHUSDT", "qty": "1"}]
    )
    snap = cache.get_order("o1")
    assert snap is not None
    assert snap.data["status"] == "open"

    cache.update_wallet(
        [
            {
                "totalEquity": "500",
                "totalAvailableBalance": "400",
                "totalWalletBalance": "450",
                "coin": [{"coin": "USDT", "walletBalance": "400", "availableToWithdraw": "400"}],
            }
        ]
    )
    w = cache.get_wallet()
    assert w is not None
    assert w.data["USDT"] == 400.0


def test_hybrid_wallet_none_without_manager():
    assert fetch_wallet_hybrid() is None


def test_poll_terminal_from_ws(monkeypatch):
    from core.exchange import bybit_ws_hybrid as hybrid_mod

    cache = BybitWsCache()
    cache.update_orders(
        [{"orderId": "x1", "orderStatus": "Filled", "symbol": "BTCUSDT", "cumExecQty": "0.1"}]
    )
    mgr = MagicMock()
    mgr.is_connected.return_value = True
    mgr.cache = cache
    monkeypatch.setattr(hybrid_mod, "get_manager", lambda: mgr)
    out = poll_order_terminal_from_ws("x1")
    assert out is not None
    assert out["status"] == "closed"


def test_manager_disabled_in_paper_mode(monkeypatch):
    import config
    from core.exchange.bybit_ws_bootstrap import should_start_bybit_ws

    monkeypatch.setattr(config, "BYBIT_WS_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_API_KEY", "k")
    monkeypatch.setattr(config, "BYBIT_SECRET_KEY", "s")
    assert should_start_bybit_ws(mode="paper") is False
