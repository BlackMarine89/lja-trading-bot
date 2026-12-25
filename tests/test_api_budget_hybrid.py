"""Hybrid split API budget tests — Binance weight vs Bybit execution count."""

from __future__ import annotations

from unittest.mock import patch

import config
from core.data import api_budget
from core.data.api_budget import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_MEDIUM


def _reset_budget() -> None:
    api_budget._REQUEST_TIMES.clear()
    api_budget._EXEC_REQUEST_TIMES.clear()
    api_budget._REQUEST_WEIGHTS.clear()


def test_hybrid_screening_uses_weight_not_exec_count(monkeypatch):
    _reset_budget()
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "HYBRID_SPLIT_API_BUDGET", True)
    monkeypatch.setattr(config, "API_BUDGET_WEIGHT_PER_MINUTE", 100)
    monkeypatch.setattr(config, "API_BUDGET_EXECUTION_PER_MINUTE", 5)

    with patch("core.exchange.tradable_universe.hybrid_market_data_enabled", return_value=True):
        for _ in range(50):
            api_budget.record_request("ohlcv", PRIORITY_LOW)
        assert api_budget.execution_used_last_minute() == 0
        assert api_budget.weight_used_last_minute() == 100
        assert api_budget.can_request(PRIORITY_LOW, "ohlcv") is False
        assert api_budget.can_request(PRIORITY_HIGH, "ticker") is True


def test_hybrid_execution_uses_exec_counter(monkeypatch):
    _reset_budget()
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "HYBRID_SPLIT_API_BUDGET", True)
    monkeypatch.setattr(config, "API_BUDGET_PER_MINUTE", 800)
    monkeypatch.setattr(config, "API_BUDGET_EXECUTION_PER_MINUTE", 3)
    monkeypatch.setattr(config, "API_BUDGET_WEIGHT_PER_MINUTE", 0)

    with patch("core.exchange.tradable_universe.hybrid_market_data_enabled", return_value=True):
        for _ in range(3):
            api_budget.record_request("ticker", PRIORITY_HIGH)
        assert api_budget.execution_used_last_minute() == 3
        assert api_budget.execution_remaining() == 0
        # MEDIUM is screening-only (weight); with weight limit 0 it falls through to exec budget
        assert api_budget.can_request(PRIORITY_MEDIUM, "ticker") is False
        assert api_budget.can_request(PRIORITY_HIGH, "ticker") is True
