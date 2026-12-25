"""Technical filters — MACD, Fib, EMA hierarchy, composite."""

from __future__ import annotations

import numpy as np
import pandas as pd

import config
from core.analysis.technical_filters import (
    compute_macd,
    ema_trend_hierarchy,
    evaluate_technical_filters,
    fibonacci_dynamic_tp,
    macd_momentum_confirm,
    refine_take_profit_with_fib,
    volume_expansion_detect,
)


def _trending_df(n: int = 120) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    close = 100 + np.cumsum(rng.normal(0.15, 0.4, n))
    high = close + rng.uniform(0.1, 0.8, n)
    low = close - rng.uniform(0.1, 0.8, n)
    open_ = close + rng.normal(0, 0.2, n)
    vol = rng.uniform(800, 1200, n)
    vol[-1] = vol[-2] * 2.8
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol}
    )


def test_macd_computes_and_confirms_uptrend():
    df = _trending_df()
    macd_l, sig_l, hist = compute_macd(df["close"])
    assert len(macd_l) == len(df)
    out = macd_momentum_confirm(df)
    assert "score" in out
    assert out["macd"] != 0.0 or out["signal"] != 0.0


def test_ema_hierarchy_bullish_stack():
    df = _trending_df(220)
    out = ema_trend_hierarchy(df, df)
    assert out["price_above_ema20"] is True
    assert out["score"] > 0.4


def test_volume_expansion_detects_spike():
    df = _trending_df()
    out = volume_expansion_detect(df)
    assert out["vol_ratio"] >= 1.5
    assert out["expanding"] is True


def test_fibonacci_dynamic_tp_above_entry():
    df = _trending_df()
    entry = float(df["close"].iloc[-1])
    fib = fibonacci_dynamic_tp(entry=entry, df=df, direction="long")
    assert fib["ok"] is True
    assert fib["tp_price"] > entry


def test_refine_take_profit_with_fib():
    fib = {"tp_price": 110.0, "ok": True}
    tp = refine_take_profit_with_fib(
        entry=100.0,
        stop_loss=97.0,
        take_profit=105.0,
        fib=fib,
    )
    assert tp >= 105.0


def test_evaluate_technical_filters_composite(monkeypatch):
    monkeypatch.setattr(config, "TECHNICAL_FILTERS_ENABLED", True)
    monkeypatch.setattr(config, "TECH_FILTER_HARD_GATE", False)
    df = _trending_df(220)
    out = evaluate_technical_filters(
        pair="TEST/USDT",
        df_primary=df,
        df_trend=df,
        atr_pct=0.012,
        regime="TRENDING",
        vol_ratio=2.5,
    )
    assert "composite_score" in out
    assert out["composite_score"] > 0.35
    assert "components" in out
    assert "macd" in out["components"]
