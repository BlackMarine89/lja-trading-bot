"""Tests for Binance kline WS cache and smart orderbook TTL."""

from __future__ import annotations

import pandas as pd

from core.exchange.binance_kline_ws_cache import (
    apply_kline_row_to_df,
    BinanceKlineWsCache,
    kline_row_from_binance_event,
    normalize_kline_tf,
)
from core.data.smart_orderbook_cache import orderbook_ttl_for_symbol


def test_normalize_kline_tf():
    assert normalize_kline_tf("1H") == "1h"
    assert normalize_kline_tf("2h") == "1h"


def test_apply_kline_row_appends_new_candle():
    idx = pd.date_range("2024-01-01", periods=3, freq="h")
    df = pd.DataFrame(
        {"open": [1, 2, 3], "high": [2, 3, 4], "low": [0.5, 1.5, 2.5], "close": [1.5, 2.5, 3.5], "volume": [10, 20, 30]},
        index=idx,
    )
    row = {
        "timestamp_ms": int(idx[-1].value // 1_000_000) + 3_600_000,
        "open": 4.0,
        "high": 5.0,
        "low": 3.5,
        "close": 4.5,
        "volume": 40.0,
    }
    out = apply_kline_row_to_df(df, row)
    assert len(out) == 4
    assert float(out.iloc[-1]["close"]) == 4.5


def test_kline_row_from_binance_event():
    data = {
        "k": {
            "t": 1700000000000,
            "o": "1.0",
            "h": "2.0",
            "l": "0.5",
            "c": "1.5",
            "v": "100",
            "x": False,
            "i": "1h",
        }
    }
    row = kline_row_from_binance_event(data)
    assert row["timestamp_ms"] == 1700000000000
    assert row["close"] == 1.5


def test_kline_cache_update_and_get():
    cache = BinanceKlineWsCache()
    cache.update_kline("BTC/USDT", "1h", {"timestamp_ms": 1, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 1})
    snap = cache.get_kline("BTC/USDT", "1h")
    assert snap is not None
    assert snap.data["close"] == 1.5


def test_smart_orderbook_default_ttl(monkeypatch):
    import config

    monkeypatch.setattr(config, "SMART_ORDERBOOK_CACHE_ENABLED", False)
    monkeypatch.setattr(config, "CACHE_TTL_ORDERBOOK_SEC", 30)
    assert orderbook_ttl_for_symbol("BTC/USDT") == 30.0


def test_kline_freshness_matches_bybit_target(monkeypatch):
    """Hybrid tuning: BINANCE_KLINE_WS_MAX_AGE_S should track Bybit kline WS window."""
    import time

    import config
    from core.exchange import binance_kline_ws_hybrid as mod

    monkeypatch.setattr(config, "BINANCE_KLINE_WS_MAX_AGE_S", 8)
    now = time.time()
    assert mod._kline_fresh(now - 5) is True
    assert mod._kline_fresh(now - 9) is False
    assert mod._max_kline_age_s() == 8.0
