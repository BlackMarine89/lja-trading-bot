"""Hybrid market-data source routing tests."""

from __future__ import annotations

from unittest.mock import patch

import config


def test_market_data_exchange_uses_ohlcv_source(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    import data

    assert data._market_data_exchange() == "binance"
    assert data._active_exchange() == "bybit"


def test_tradable_universe_hybrid_flag(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    from core.exchange.tradable_universe import hybrid_market_data_enabled

    assert hybrid_market_data_enabled() is True


def test_rest_exchange_routes_execution_to_bybit(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    import data
    from core.data.api_budget import PRIORITY_HIGH, PRIORITY_LOW

    binance_ex = object()
    bybit_ex = object()
    with patch.object(data, "get_public_exchange_binance", return_value=binance_ex):
        with patch.object(data, "get_public_exchange_bybit", return_value=bybit_ex):
            assert data._get_public_exchange() is binance_ex
            assert data._rest_exchange_for_priority(PRIORITY_LOW) is binance_ex
            assert data._rest_exchange_for_priority(PRIORITY_HIGH) is bybit_ex


def test_market_data_cache_patch_uses_ohlcv_source_in_hybrid(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    from core.data.market_data_cache import MarketDataCache

    with patch(
        "core.exchange.binance_kline_ws_hybrid.patch_ohlcv_from_kline_ws",
        return_value=None,
    ) as mock_binance:
        with patch(
            "core.exchange.bybit_public_ws_hybrid.patch_ohlcv_from_public_ws",
            return_value=None,
        ) as mock_bybit:
            MarketDataCache.patch_from_ws("BTC/USDT", "5m")
            mock_binance.assert_called_once_with("BTC/USDT", "5m")
            mock_bybit.assert_not_called()


def test_market_data_cache_patch_uses_bybit_when_ohlcv_source_bybit(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "bybit")
    from core.data.market_data_cache import MarketDataCache

    with patch(
        "core.exchange.binance_kline_ws_hybrid.patch_ohlcv_from_kline_ws",
        return_value=None,
    ) as mock_binance:
        with patch(
            "core.exchange.bybit_public_ws_hybrid.patch_ohlcv_from_public_ws",
            return_value=None,
        ) as mock_bybit:
            MarketDataCache.patch_from_ws("BTC/USDT", "5m")
            mock_bybit.assert_called_once_with("BTC/USDT", "5m")
            mock_binance.assert_not_called()


def test_kline_ws_enabled_when_hybrid_screening_binance(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "BINANCE_KLINE_WS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BINANCE_PUBLIC_WS_ENABLED", True, raising=False)
    from core.exchange import binance_kline_ws_hybrid as bk

    with patch(
        "core.exchange.binance_public_ws_bootstrap.should_start_binance_public_ws",
        side_effect=RuntimeError("force fallback"),
    ):
        assert bk.kline_ws_enabled() is True
