"""Rate-limit-aware scanner and API budget tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

import config
from core.data import api_budget
from core.data.api_budget import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_MEDIUM
from core.data import market_cache


def test_budget_high_always_allowed():
    api_budget._REQUEST_TIMES.clear()
    for _ in range(200):
        assert api_budget.can_request(PRIORITY_HIGH) is True


def test_bybit_pause_thresholds_scale_with_limit(monkeypatch):
    api_budget._REQUEST_TIMES.clear()
    monkeypatch.setattr("config.API_BUDGET_PER_MINUTE", 3000)
    monkeypatch.setattr("config.API_BUDGET_LOW_PAUSE_REMAINING", 0)
    monkeypatch.setattr("config.API_BUDGET_MED_PAUSE_REMAINING", 0)
    monkeypatch.setattr("config.API_BUDGET_LOW_PAUSE_RATIO", 0.15)
    monkeypatch.setattr("config.API_BUDGET_MED_PAUSE_RATIO", 0.06)
    assert api_budget._low_pause_remaining() == 450
    assert api_budget._med_pause_remaining() == 180


def test_budget_blocks_low_when_exhausted(monkeypatch):
    api_budget._REQUEST_TIMES.clear()
    api_budget._EXEC_REQUEST_TIMES.clear()
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "bybit")
    monkeypatch.setattr(config, "HYBRID_SPLIT_API_BUDGET", False)
    monkeypatch.setattr(config, "API_BUDGET_PER_MINUTE", 5)
    for _ in range(5):
        api_budget.record_request("ticker", PRIORITY_LOW)
    assert api_budget.can_request(PRIORITY_LOW) is False
    assert api_budget.can_request(PRIORITY_HIGH) is True


def test_market_cache_ticker_ttl():
    market_cache.set_ticker("BTC/IDR", {"last": 1.0, "bid": 1.0, "ask": 1.0, "volume": 1e9})
    got = market_cache.get_ticker("BTC/IDR")
    assert got is not None
    assert got["last"] == 1.0


@patch("core.analysis.market_scanner.market_data.fetch_all_tickers_quote")
def test_scanner_stage1_bulk_only(mock_bulk, monkeypatch):
    from core.analysis import market_scanner as ms

    mock_bulk.return_value = {
        "BTC/IDR": {
            "last": 1e9,
            "bid": 0.99e9,
            "ask": 1.01e9,
            "volume": 5e12,
            "high": 1e9,
            "low": 1e9,
        },
        "ETH/IDR": {
            "last": 50e6,
            "bid": 49e6,
            "ask": 51e6,
            "volume": 2e12,
            "high": 50e6,
            "low": 50e6,
        },
    }
    monkeypatch.setattr("config.SCANNER_STAGE2_MAX_DEEP", 1)
    monkeypatch.setattr("config.FALLBACK_PAIRS", ["BTC/IDR"])

    with patch.object(ms, "fetch_ohlcv", return_value=pd.DataFrame()):
        out = ms.scan_market_for_watchlist(protected_pairs=["BTC/IDR"])
    assert out["watchlist"]
    assert mock_bulk.call_count == 1
    assert out["scan_meta"].get("engine") == "rate_aware_v1"
