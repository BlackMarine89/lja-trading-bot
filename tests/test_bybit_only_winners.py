"""Tests for curated Bybit-only winner screening track."""

from __future__ import annotations

from unittest.mock import patch

import config
from core.intelligence import bybit_only_winners as winners


def test_default_winners_include_hype(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "")
    pairs = winners.list_bybit_only_winner_pairs()
    assert "HYPE/USDT" in pairs
    assert "VVV/USDT" in pairs
    assert "MNT/USDT" in pairs
    assert pairs[:3] == ["HYPE/USDT", "VVV/USDT", "MNT/USDT"]
    assert "PEPE/USDT" not in pairs


def test_env_override_still_pins_core_winners(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT,FOO/USDT")
    pairs = winners.list_bybit_only_winner_pairs()
    assert pairs[:3] == ["HYPE/USDT", "VVV/USDT", "MNT/USDT"]
    assert "FOO/USDT" in pairs


def test_winner_screen_disabled_off_bybit(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    assert winners.list_bybit_only_winner_pairs() == []


def test_pair_uses_bybit_market_data_hybrid(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT")
    assert winners.pair_uses_bybit_market_data("HYPE/USDT") is True
    assert winners.pair_uses_bybit_market_data("BTC/USDT") is False


def test_tradable_bypass_intersection_for_winner(monkeypatch):
    from core.exchange.tradable_universe import pair_tradable_on_execution

    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "TRADABLE_UNIVERSE_INTERSECTION", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT")

    with patch(
        "core.exchange.tradable_universe.refresh_universe_cache",
        return_value={"execution": 1, "intersection": 1, "cached": 0},
    ):
        with patch("core.exchange.tradable_universe._CACHE", {
            "ts": 9999999999.0,
            "bases": set(),
            "by_execution": {"HYPE"},
        }):
            assert pair_tradable_on_execution("HYPE/USDT") is True
            assert pair_tradable_on_execution("RANDOM/USDT") is False


def test_validate_pair_accepts_winner(monkeypatch):
    from core.analysis.pair_validation import validate_pair_for_trading

    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT")

    with patch(
        "core.exchange.tradable_universe.refresh_universe_cache",
        return_value={"execution": 1, "intersection": 1, "cached": 0},
    ):
        with patch("core.exchange.tradable_universe._CACHE", {
            "ts": 9999999999.0,
            "bases": set(),
            "by_execution": {"HYPE"},
        }):
            ok, reason = validate_pair_for_trading("HYPE/USDT")
            assert ok is True
            assert reason == "ok"


def test_ohlcv_routes_winner_to_bybit(monkeypatch):
    import pandas as pd

    import data as data_mod

    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "OHLCV_SOURCE", "binance")
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT")

    sample = pd.DataFrame(
        {"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]},
        index=pd.to_datetime(["2026-01-01"]),
    )
    sample.index.name = "timestamp"

    with patch.object(data_mod, "_fetch_ohlcv_bybit", return_value=sample) as bybit_fetch:
        with patch.object(data_mod, "_fetch_ohlcv_binance", return_value=pd.DataFrame()) as bin_fetch:
            with patch.object(data_mod.api_budget, "can_request", return_value=True):
                with patch.object(data_mod.market_cache, "get_ohlcv", return_value=None):
                    with patch.object(data_mod.market_cache, "set_ohlcv"):
                        out = data_mod.fetch_ohlcv("HYPE/USDT", limit=50)
    assert not out.empty
    bybit_fetch.assert_called_once()
    bin_fetch.assert_not_called()
