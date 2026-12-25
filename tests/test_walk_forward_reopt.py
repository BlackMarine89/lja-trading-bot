"""Tests for walk-forward re-optimization scoring."""

from __future__ import annotations

import pandas as pd

from core.ops.strategy_auto_tuner import (
    TuneTrial,
    _combine_walk_forward_score,
    _split_train_test,
    evaluate_params_walk_forward,
)


def _ohlcv(n: int, drift: float = 0.001) -> pd.DataFrame:
    closes = [100.0 * (1 + drift) ** i for i in range(n)]
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c * 1.002 for c in closes],
            "low": [c * 0.998 for c in closes],
            "close": closes,
            "volume": [5000.0 + i * 10 for i in range(n)],
        }
    )


def test_split_train_test():
    df = _ohlcv(200)
    train, test = _split_train_test(df, train_pct=0.70)
    assert len(train) == 140
    assert len(test) == 60


def test_combine_walk_forward_score_penalizes_overfit():
    is_m = {"score": 0.80, "trade_count": 20}
    oos_m = {"score": 0.40, "trade_count": 10}
    wf = _combine_walk_forward_score(is_m, oos_m, min_oos_trades=5)
    assert wf["overfit_gap"] > 0
    assert wf["score"] < is_m["score"]


def test_combine_walk_forward_low_oos_trades():
    is_m = {"score": 0.70, "trade_count": 15}
    oos_m = {"score": 0.60, "trade_count": 2}
    wf = _combine_walk_forward_score(is_m, oos_m, min_oos_trades=5)
    assert wf["score"] < oos_m["score"]


def test_evaluate_params_walk_forward_runs():
    pair_data = {
        "BTC/USDT": (_ohlcv(180, drift=0.002), _ohlcv(60, drift=0.002), None),
    }
    params = {
        "TECH_FILTER_MIN_COMPOSITE": 0.42,
        "TECH_FILTER_SCORE_MULT": 0.14,
        "TECH_EMA_MIN_SCORE": 0.45,
        "VOLUME_EXPANSION_MULT": 1.5,
        "FIB_TP_DEFAULT": 0.618,
        "FIB_TP_MAX_EXTENSION_MULT": 1.35,
        "SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE": 1.05,
        "SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE_FULL": 0.95,
        "MIN_RISK_REWARD": 2.0,
        "ABSOLUTE_MIN_SIGNAL_SCORE_FLOOR": 0.468,
        "EARLY_MOMENTUM_MIN_STRENGTH": 0.55,
        "MACD_FAST": 12,
        "MACD_SLOW": 26,
    }
    trial = evaluate_params_walk_forward(params, pair_data, trial_id=1, train_pct=0.70)
    assert isinstance(trial, TuneTrial)
    assert trial.trial_id == 1
    assert trial.oos_trade_count >= 0
