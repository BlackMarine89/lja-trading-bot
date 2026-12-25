"""Dynamic ATR swing bounds and live position sizing."""

from __future__ import annotations

import pandas as pd
import pytest

from core.ml.swing_atr_bounds import (
    calculate_ml_swing_bounds,
    compute_true_atr,
    infer_asset_tier_from_pair,
    minimum_invalidation_distance,
)
from core.risk.swing_position_sizing import calculate_live_position_size


def _ohlcv(closes: list[float]) -> pd.DataFrame:
    rows = []
    for i, c in enumerate(closes):
        rows.append(
            {
                "open": c * 0.99,
                "high": c * 1.02,
                "low": c * 0.98,
                "close": c,
                "volume": 1000.0 + i,
            }
        )
    return pd.DataFrame(rows)


def test_infer_asset_tier():
    assert infer_asset_tier_from_pair("BTC/IDR") == "tier1"
    assert infer_asset_tier_from_pair("ETH/IDR") == "tier1"
    assert infer_asset_tier_from_pair("SOL/IDR") == "tier2"


def test_tier1_pct_floor_when_atr_tiny():
    entry = 1_000_000.0
    dist, mult, pct = minimum_invalidation_distance(entry, atr_value=1.0, asset_tier="tier1")
    assert mult == 1.5
    assert pct == pytest.approx(0.05)
    assert dist == pytest.approx(entry * 0.05)


def test_calculate_ml_swing_bounds_long():
    df = _ohlcv([100.0] * 30)
    out = calculate_ml_swing_bounds(df, "tier2", "long")
    assert out["ok"] is True
    assert out["predicted_direction"] == "long"
    assert out["entry_price_target"] == pytest.approx(100.0)
    assert out["suggested_stop_loss"] < out["entry_price_target"]


def test_live_position_size_applies_floor_and_sizes():
    # 2% stop on tier1 should widen to 5% floor
    entry = 1_000_000.0
    tight_sl = entry * 0.98
    out = calculate_live_position_size(
        10_000_000.0,
        0.01,
        entry,
        tight_sl,
        pair="BTC/IDR",
    )
    assert out["ok"] is True
    assert out["floor_triggered"] is True
    assert out["final_stop_loss_price"] == pytest.approx(entry * 0.95)
    assert out["risk_amount_usdt"] == pytest.approx(100_000.0)
    stop_dist = entry - out["final_stop_loss_price"]
    assert out["position_size_crypto"] == pytest.approx(100_000.0 / stop_dist)


def test_compute_true_atr_positive():
    df = _ohlcv([100 + i * 0.5 for i in range(40)])
    atr = compute_true_atr(df, period=14)
    assert atr > 0
