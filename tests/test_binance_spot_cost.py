"""Tests for Binance spot cost and symbol helpers."""

from __future__ import annotations

import config
from core.exchange.binance_symbols import binance_symbol_to_pair, pair_to_binance_symbol
from core.exchange.spot_cost_common import compute_average_cost_from_executions


def test_pair_to_binance_symbol():
    assert pair_to_binance_symbol("DOT/USDT") == "DOTUSDT"
    assert binance_symbol_to_pair("DOTUSDT") == "DOT/USDT"


def test_compute_average_cost_buy_only():
    legs = [
        {"side": "buy", "execQty": "10", "execPrice": "1.0", "execTime": "100"},
        {"side": "buy", "execQty": "10", "execPrice": "2.0", "execTime": "200"},
    ]
    qty, avg = compute_average_cost_from_executions(legs)
    assert qty == 20
    assert avg == 1.5


def test_resolve_binance_spot_entry_cached(monkeypatch):
    import core.exchange.binance_spot_cost as bsc

    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "TRADING_MODE", "live")
    monkeypatch.setattr(config, "BINANCE_ENTRY_AS_SOURCE_OF_TRUTH", True)
    bsc._CACHE.clear()
    bsc._cache_put("DOTUSDT", remaining_qty=12.87, avg_cost=1.004, legs_n=2)

    ep, conf, tag = bsc.resolve_binance_spot_entry("DOT/USDT", 12.87)
    assert ep == 1.004
    assert conf == 0.95
    assert tag == "binance_spot_cost"
