"""Hybrid entry gate and intersection-only trading tests."""

from __future__ import annotations

from unittest.mock import patch

import config


def test_hybrid_entry_blocks_non_intersection(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "HYBRID_ENTRY_GATE_ENABLED", True)
    from core.exchange import hybrid_entry_gate as hg

    with patch("core.exchange.tradable_universe.pair_tradable_on_execution", return_value=False):
        ok, reason = hg.hybrid_entry_allowed("FOO/USDT", signal_price=1.0)
    assert ok is False
    assert reason == "hybrid_intersection_only"


def test_hybrid_entry_blocks_wide_spread(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "HYBRID_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "HYBRID_MAX_EXEC_SPREAD_PCT", 0.25)
    from core.exchange import hybrid_entry_gate as hg

    with patch("core.exchange.tradable_universe.pair_tradable_on_execution", return_value=True):
        with patch(
            "data.fetch_ticker",
            return_value={"last": 100.0, "bid": 99.0, "ask": 101.0},
        ):
            ok, reason = hg.hybrid_entry_allowed("BTC/USDT", signal_price=100.0)
    assert ok is False
    assert reason.startswith("hybrid_bybit_spread_")


def test_hybrid_entry_blocks_price_deviation(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "HYBRID_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "HYBRID_MAX_SIGNAL_VS_EXEC_PRICE_PCT", 0.40)
    monkeypatch.setattr(config, "HYBRID_MAX_EXEC_SPREAD_PCT", 1.0)
    from core.exchange import hybrid_entry_gate as hg

    with patch("core.exchange.tradable_universe.pair_tradable_on_execution", return_value=True):
        with patch(
            "data.fetch_ticker",
            return_value={"last": 102.0, "bid": 101.99, "ask": 102.01},
        ):
            ok, reason = hg.hybrid_entry_allowed("BTC/USDT", signal_price=100.0)
    assert ok is False
    assert reason.startswith("hybrid_price_dev_")


def test_hybrid_entry_passes_tight_market(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "HYBRID_ENTRY_GATE_ENABLED", True)
    from core.exchange import hybrid_entry_gate as hg

    with patch("core.exchange.tradable_universe.pair_tradable_on_execution", return_value=True):
        with patch(
            "data.fetch_ticker",
            return_value={"last": 100.05, "bid": 100.04, "ask": 100.06},
        ):
            ok, reason = hg.hybrid_entry_allowed("BTC/USDT", signal_price=100.0)
    assert ok is True
    assert reason == ""
