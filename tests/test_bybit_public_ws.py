"""Bybit V5 public websocket infrastructure tests (no live network)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from core.exchange.bybit_public_ws_cache import (
    BybitPublicWsCache,
    ccxt_to_bybit_symbol,
    ticker_from_bybit_row,
)
from core.exchange.bybit_public_ws_hybrid import (
    build_subscription_topics,
    collect_kline_specs,
    collect_priority_pairs,
    fetch_ticker_from_public_ws,
)


def test_ccxt_to_bybit_symbol():
    assert ccxt_to_bybit_symbol("BTC/USDT") == "BTCUSDT"
    assert ccxt_to_bybit_symbol("ETHUSDT") == "ETHUSDT"


def test_ticker_from_bybit_row():
    row = {
        "symbol": "BTCUSDT",
        "lastPrice": "65000.5",
        "bid1Price": "64999",
        "ask1Price": "65001",
        "turnover24h": "1000000",
        "highPrice24h": "66000",
        "lowPrice24h": "64000",
        "price24hPcnt": "0.02",
    }
    t = ticker_from_bybit_row(row)
    assert t["last"] == 65000.5
    assert t["bid"] == 64999.0
    assert t["percentage"] == pytest.approx(2.0)


def test_public_cache_snapshot_and_delta():
    cache = BybitPublicWsCache()
    cache.update_ticker(
        {
            "symbol": "ETHUSDT",
            "lastPrice": "3000",
            "bid1Price": "2999",
            "ask1Price": "3001",
        }
    )
    snap = cache.get_ticker("ETH/USDT")
    assert snap is not None
    assert snap.data["last"] == 3000.0

    cache.update_ticker({"symbol": "ETHUSDT", "lastPrice": "3010"}, is_delta=True)
    snap2 = cache.get_ticker("ETH/USDT")
    assert snap2 is not None
    assert snap2.data["last"] == 3010.0
    assert snap2.data["bid"] == 2999.0


def test_fetch_ticker_from_public_ws_none_without_manager(monkeypatch):
    monkeypatch.setattr(
        "core.exchange.bybit_public_ws_hybrid.get_public_manager",
        lambda: None,
    )
    assert fetch_ticker_from_public_ws("BTC/USDT") is None


def test_fetch_ticker_from_public_ws_fresh(monkeypatch):
    cache = BybitPublicWsCache()
    cache.update_ticker(
        {
            "symbol": "BTCUSDT",
            "lastPrice": "100",
            "bid1Price": "99",
            "ask1Price": "101",
        }
    )
    mgr = MagicMock()
    mgr.is_connected.return_value = True
    mgr.cache = cache
    monkeypatch.setattr(
        "core.exchange.bybit_public_ws_hybrid.get_public_manager",
        lambda: mgr,
    )
    out = fetch_ticker_from_public_ws("BTC/USDT", realtime=True)
    assert out is not None
    assert out["last"] == 100.0
    assert out.get("source") == "public_websocket"


def test_collect_priority_pairs_engine():
    engine = MagicMock()
    pos = MagicMock()
    pos.pair = "INJ/USDT"
    pos.is_paper = False
    pos.position_type = "live"
    engine.open_positions = [pos]
    pairs = collect_priority_pairs(engine=engine, watchlist=["SOL/USDT", "DOGE/USDT"])
    assert "INJ/USDT" in pairs
    assert "BTC/USDT" in pairs
    assert pairs.index("INJ/USDT") < pairs.index("SOL/USDT")


def test_manager_set_desired_pairs():
    from core.exchange.bybit_public_ws_manager import BybitPublicWsManager

    mgr = BybitPublicWsManager()
    delta = mgr.set_desired_pairs(["BTC/USDT", "ETH/USDT", "SOL/USDT"])
    assert delta["desired"] == 3
    assert delta["added"] == 3


def test_apply_kline_row_to_df_updates_last_candle():
    import pandas as pd

    from core.exchange.bybit_public_ws_cache import apply_kline_row_to_df

    idx = pd.to_datetime([1_700_000_000_000], unit="ms")
    df = pd.DataFrame(
        [[100.0, 110.0, 90.0, 105.0, 10.0]],
        index=idx,
        columns=["open", "high", "low", "close", "volume"],
    )
    row = {
        "start": 1_700_000_000_000,
        "open": "100",
        "high": "115",
        "low": "88",
        "close": "112",
        "volume": "12",
        "confirm": False,
    }
    out = apply_kline_row_to_df(df, row)
    assert float(out.iloc[-1]["close"]) == 112.0
    assert float(out.iloc[-1]["high"]) == 115.0


def test_collect_kline_specs_includes_held_and_btc():
    engine = MagicMock()
    pos = MagicMock()
    pos.pair = "INJ/USDT"
    engine.open_positions = [pos]
    with patch(
        "core.ops.adaptive_cycle_focus.held_live_pairs",
        return_value=["INJ/USDT"],
    ):
        specs = collect_kline_specs(engine=engine, watchlist=["SOL/USDT"])
    pairs = {p for p, _ in specs}
    assert "INJ/USDT" in pairs
    assert "BTC/USDT" in pairs
    assert ("SOL/USDT", "1h") in specs


def test_build_subscription_topics_includes_kline():
    topics = build_subscription_topics(
        ticker_pairs=["BTC/USDT"],
        kline_specs=[("BTC/USDT", "1h"), ("ETH/USDT", "4h")],
    )
    assert "tickers.BTCUSDT" in topics
    assert "kline.60.BTCUSDT" in topics
    assert "kline.240.ETHUSDT" in topics
