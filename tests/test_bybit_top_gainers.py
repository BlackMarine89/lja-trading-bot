"""Bybit top gainers board — 24h ticker ranking."""

from __future__ import annotations

import config
from core.intelligence import bybit_top_gainers as tg


def _candidates():
    return [
        ("BTC/USDT", {"pct_change": 1.2, "volume": 9e7, "spread": 0.001}),
        ("LOW/USDT", {"pct_change": 12.0, "volume": 1e5, "spread": 0.002}),
        ("HOT/USDT", {"pct_change": 8.5, "volume": 8e6, "spread": 0.001}),
        ("FLAT/USDT", {"pct_change": 0.2, "volume": 9e7, "spread": 0.001}),
    ]


def test_build_top_gainers_orders_by_pct(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_TOP_GAINERS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "SCANNER_TOP_GAINERS_MIN_PCT", 0.8)
    monkeypatch.setattr(config, "SCANNER_TOP_GAINERS_N", 5)
    monkeypatch.setattr(config, "SCANNER_TOP_GAINERS_MIN_VOLUME_FRAC", 0.0001)
    board = tg.build_top_gainers_board(_candidates())
    pairs = [r["pair"] for r in board]
    assert pairs[0] == "LOW/USDT"
    assert "FLAT/USDT" not in pairs
    assert board[0]["gainer_rank"] == 1


def test_prioritize_watchlist_puts_gainers_first(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_TOP_GAINERS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "SCANNER_TOP_GAINERS_WATCHLIST_RESERVE", 2)
    board = [
        {"pair": "HOT/USDT"},
        {"pair": "LOW/USDT"},
    ]
    ranked = [
        {"pair": "BTC/USDT", "market_score": 0.9},
        {"pair": "HOT/USDT", "market_score": 0.5},
        {"pair": "LOW/USDT", "market_score": 0.4},
    ]
    wl = tg.prioritize_watchlist(ranked, board, watch_n=4)
    assert wl[0] == "HOT/USDT"
    assert wl[1] == "LOW/USDT"


def test_live_score_boost_only_for_gainers(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_TOP_GAINERS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "TOP_GAINERS_LIVE_SCORE_BOOST", 1.20)
    keys = tg.gainer_pair_keys([{"pair": "HOT/USDT"}])
    mc = tg.apply_live_score_boost({"market_score": 0.5}, pair="HOT/USDT", gainer_keys=keys)
    assert mc["is_top_gainer"] is True
    assert mc["market_score"] == 0.6
    mc2 = tg.apply_live_score_boost({"market_score": 0.5}, pair="BTC/USDT", gainer_keys=keys)
    assert "is_top_gainer" not in mc2
