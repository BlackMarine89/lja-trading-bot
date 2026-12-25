"""Tests for predictive single-pass evaluation."""

from __future__ import annotations

import pandas as pd

import config
from core.analysis.orderbook_analyzer import OrderbookMetrics
from core.prediction.predictive_market_behavior import (
    assess_predictive_market_behavior,
    compute_predictive_core,
    predictive_evaluate,
    predictive_finalize_full,
)


def _sample_df(n: int = 60) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=n, freq="h")
    return pd.DataFrame(
        {
            "open": [100 + i * 0.1 for i in range(n)],
            "high": [101 + i * 0.1 for i in range(n)],
            "low": [99 + i * 0.1 for i in range(n)],
            "close": [100.5 + i * 0.1 for i in range(n)],
            "volume": [1000 + i for i in range(n)],
        },
        index=idx,
    )


def test_predictive_single_pass_matches_separate_calls(monkeypatch):
    monkeypatch.setattr(config, "PREDICTIVE_LAYER_ENABLED", True)
    df = _sample_df()
    ob = OrderbookMetrics(pair="BTC/USDT", valid=True, spread_pct=0.08)
    ticker = {"last": float(df.iloc[-1]["close"])}

    bundle = predictive_evaluate("BTC/USDT", df, df, None, ob, ticker, "neutral")
    pre_single = bundle["pre"]
    core = bundle["core"]

    pre_sep = assess_predictive_market_behavior(
        "BTC/USDT", df, df, None, ob, ticker, "neutral", phase="pre_signal",
    )
    assert pre_single.get("allow_entry") == pre_sep.get("allow_entry")
    assert abs(float(pre_single.get("predictive_confidence", 0)) - float(pre_sep.get("predictive_confidence", 0))) < 0.01

    full_sep = assess_predictive_market_behavior(
        "BTC/USDT", df, df, None, ob, ticker, "neutral", phase="full",
    )
    full_single = predictive_finalize_full(
        core, pair="BTC/USDT", df_primary=df, rd=None, ob=ob, signal=None,
    )
    assert full_single.get("phase") == "full"
    assert abs(float(full_single.get("predictive_confidence", 0)) - float(full_sep.get("predictive_confidence", 0))) < 0.01


def test_compute_predictive_core_has_trap():
    df = _sample_df()
    ob = OrderbookMetrics(pair="BTC/USDT", valid=True, spread_pct=0.08)
    core = compute_predictive_core("ETH/USDT", df, df, None, ob, {"last": 100}, "neutral")
    assert "trap" in core
    assert "predictive_confidence" in core
