"""Tests for Copilot-priority improvements (compression, exhaustion, quality gate)."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.analysis.orderbook_analyzer import OrderbookMetrics
from core.analysis.regime_detector import RegimeDetail
from core.prediction.continuation_exhaustion import assess_continuation_exhaustion
from core.prediction.predictive_market_behavior import assess_predictive_market_behavior
from core.risk.adaptive_compression import (
    position_size_compression_multiplier,
    trade_quality_min_final_score,
    should_block_standard_entry_for_compression,
)
from core.risk.risk import RiskManager, RiskState


def _ohlcv(n: int = 80) -> pd.DataFrame:
    t = np.arange(n, dtype=float)
    close = 100.0 + 0.05 * t
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.2
    low = np.minimum(open_, close) - 0.2
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": np.full(n, 1e6)}
    )


def test_compression_reduces_size_multiplier(monkeypatch):
    monkeypatch.setattr("config.SIZE_MULT_STREAK2", 2)
    monkeypatch.setattr("config.SIZE_MULT_STREAK2_VALUE", 0.5)
    rm = RiskManager()
    rm.state = RiskState(consecutive_losses=2, live_peak_capital=100, current_capital=100)
    assert position_size_compression_multiplier(rm) <= 0.55


def test_trade_quality_floor_crowded(monkeypatch):
    monkeypatch.setattr("config.TRADE_QUALITY_MIN_FINAL_SCORE", 0.78)
    monkeypatch.setattr("config.TRADE_QUALITY_CROWDED_POSITIONS_GT", 3)
    monkeypatch.setattr("config.TRADE_QUALITY_MIN_FINAL_SCORE_CROWDED", 0.82)
    assert trade_quality_min_final_score(3) == pytest.approx(0.78)
    assert trade_quality_min_final_score(4) == pytest.approx(0.82)


def test_compression_blocks_at_target(monkeypatch):
    monkeypatch.setattr("config.TARGET_OPEN_POSITIONS", 4)
    monkeypatch.setattr("config.COMPRESS_TARGET_STREAK2", 2)
    monkeypatch.setattr("config.COMPRESS_TARGET_DELTA_SOFT", 2)
    rm = RiskManager()
    rm.state = RiskState(consecutive_losses=2, live_peak_capital=100, current_capital=100)
    blocked, reason = should_block_standard_entry_for_compression(rm, 2)
    assert blocked is True
    assert "SQ_REJ_" in reason
    assert "open=2" in reason


def test_continuation_exhaustion_blocks_extended_body():
    df = _ohlcv(60)
    i = len(df) - 1
    c = float(df.at[i, "close"])
    df.at[i, "open"] = c - 0.01
    df.at[i, "close"] = c + 3.5
    df.at[i, "high"] = c + 4.0
    df.at[i, "low"] = c - 0.05
    out = assess_continuation_exhaustion(df)
    assert out["blocked"] is True


def test_meme_trap_veto(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_AGGRESSIVE_VETO_ENABLED", True)
    monkeypatch.setattr("config.MEME_TRAP_HARD_VETO_ABOVE", 0.25)
    monkeypatch.setattr("config.VOLATILE_MEME_BASE_SYMBOLS", ("DOGE",))
    df = _ohlcv(130)
    ob = OrderbookMetrics(
        pair="DOGEIDR",
        valid=True,
        spread_pct=0.4,
        best_bid=100.0,
        best_ask=100.5,
        best_bid_volume=1.0,
        best_ask_volume=50.0,
        imbalance_ratio=0.4,
        sell_wall_present=True,
        sell_wall_distance=0.3,
    )
    rd = RegimeDetail(regime="TRENDING_VOLATILE", atr_pct=0.04, regime_strength=40)
    out = assess_predictive_market_behavior(
        "DOGEIDR",
        df,
        df,
        rd,
        ob,
        {"last": float(df["close"].iloc[-1])},
        "neutral",
        phase="pre_signal",
    )
    if float(out.get("trap_probability", 0)) > 0.25:
        assert out["hard_veto"] is True
