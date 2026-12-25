"""Yahoo Finance market overview tests."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from dashboard.yahoo_market_overview import (
    build_yahoo_market_overview_payload,
    fetch_yahoo_crypto_movers,
    yahoo_symbol_to_spot,
)


def test_yahoo_symbol_to_spot():
    assert yahoo_symbol_to_spot("BTC-USD") == "BTCUSDT"
    assert yahoo_symbol_to_spot("eth-usd") == "ETHUSDT"


def test_fetch_yahoo_crypto_movers_mock(monkeypatch: pytest.MonkeyPatch):
    class _InfoTicker:
        def __init__(self, info: dict):
            self.info = info

    class _Tickers:
        tickers = {
            "BTC-USD": _InfoTicker(
                {
                    "regularMarketPrice": 65000.0,
                    "regularMarketChangePercent": 2.5,
                    "regularMarketVolume": 1e10,
                }
            ),
            "ETH-USD": _InfoTicker(
                {
                    "regularMarketPrice": 3500.0,
                    "regularMarketChangePercent": 5.0,
                    "regularMarketVolume": 5e9,
                }
            ),
            "SOL-USD": _InfoTicker(
                {
                    "regularMarketPrice": 150.0,
                    "regularMarketChangePercent": -1.0,
                    "regularMarketVolume": 1e9,
                }
            ),
        }

    fake_yf = MagicMock()
    fake_yf.Tickers.return_value = _Tickers()
    monkeypatch.setitem(__import__("sys").modules, "yfinance", fake_yf)

    items, err = fetch_yahoo_crypto_movers(limit=2)
    assert err == ""
    assert len(items) == 2
    assert items[0]["symbol"] == "ETHUSDT"
    assert items[0]["day_change_pct"] == pytest.approx(5.0)
    assert items[0]["rank"] == 1


def test_build_payload_caches(monkeypatch: pytest.MonkeyPatch):
    import dashboard.yahoo_market_overview as ymo

    ymo._CACHE.clear()
    monkeypatch.setattr(
        ymo,
        "fetch_yahoo_crypto_movers",
        lambda limit=10: ([{"symbol": "BTCUSDT", "day_change_pct": 1.0, "rank": 1}], ""),
    )
    a = build_yahoo_market_overview_payload()
    b = build_yahoo_market_overview_payload()
    assert a["source"] == "yfinance"
    assert a["items"][0]["symbol"] == "BTCUSDT"
    assert b is a or b["items"] == a["items"]
