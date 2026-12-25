"""Tests for daily macro trend filter."""

from __future__ import annotations

import pandas as pd

import config
from core.analysis.daily_trend import daily_macro_allows_entry, evaluate_daily_macro


def _make_daily(n: int = 220, *, bullish: bool = True) -> pd.DataFrame:
    if bullish:
        closes = [100.0 + i * 0.5 for i in range(n)]
    else:
        closes = [200.0 - i * 0.5 for i in range(n)]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 1 for c in closes],
            "low": [c - 1 for c in closes],
            "close": closes,
            "volume": [1000.0] * n,
        }
    )


def test_evaluate_daily_macro_bullish():
    df = _make_daily(bullish=True)
    macro = evaluate_daily_macro(df)
    assert macro["ok"] is True
    assert macro["bullish"] is True
    assert macro["score_adj"] > 0


def test_evaluate_daily_macro_bearish():
    df = _make_daily(bullish=False)
    macro = evaluate_daily_macro(df)
    assert macro["ok"] is True
    assert macro["bullish"] is False
    assert macro["score_adj"] < 0


def test_daily_hard_block_only_deep_bearish():
    orig_hard = config.DAILY_MACRO_HARD_BLOCK
    orig_gap = config.DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT
    config.DAILY_MACRO_HARD_BLOCK = True
    config.DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT = -2.0
    config.DAILY_TREND_FILTER_ENABLED = True
    try:
        # Slightly below EMA but within -2% band → still allowed
        n = 220
        closes = [100.0] * (n - 1) + [98.5]  # ~-1.5% vs flat ema ~100
        df = pd.DataFrame(
            {
                "open": closes,
                "high": [c + 1 for c in closes],
                "low": [c - 1 for c in closes],
                "close": closes,
                "volume": [1000.0] * n,
            }
        )
        allow, _ = daily_macro_allows_entry(df)
        assert allow is True

        allow2, _ = daily_macro_allows_entry(_make_daily(bullish=False))
        assert allow2 is False
        allow3, _ = daily_macro_allows_entry(_make_daily(bullish=True))
        assert allow3 is True
    finally:
        config.DAILY_MACRO_HARD_BLOCK = orig_hard
        config.DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT = orig_gap


def test_adaptive_ema_period_with_120_bars():
    df = _make_daily(n=120, bullish=True)
    macro = evaluate_daily_macro(df)
    assert macro["ok"] is True
    assert int(macro.get("ema_period_used") or 0) <= 115


def test_insufficient_bars_passes_through():
    df = _make_daily(n=50)
    macro = evaluate_daily_macro(df)
    assert macro["ok"] is False
    allow, _ = daily_macro_allows_entry(df)
    assert allow is True
