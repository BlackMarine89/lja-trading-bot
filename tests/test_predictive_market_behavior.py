"""Tests for predictive market-behavior layer, ordering, and observability stores."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.analysis.orderbook_analyzer import OrderbookMetrics, check_entry_conditions
from core.analysis.regime_detector import RegimeDetail
from core.prediction import pair_personality as pp
from core.prediction import prediction_accuracy_store as pas
from core.prediction.predictive_market_behavior import assess_predictive_market_behavior


def _ohlcv(n: int = 130, *, last_trap: bool = False) -> pd.DataFrame:
    t = np.arange(n, dtype=float)
    close = 100.0 + 0.08 * t + 0.15 * np.sin(t / 7.0)
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.35
    low = np.minimum(open_, close) - 0.35
    vol = np.full(n, 5e5)
    vol[-1] = 1e3  # thin last bar → breakout-failure component
    df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol})
    if last_trap:
        i = n - 1
        o = float(df.at[i, "close"])
        df.at[i, "open"] = o
        df.at[i, "high"] = o + 2.5
        df.at[i, "low"] = o - 0.05
        df.at[i, "close"] = o + 0.02
    return df


def _good_ob(pair: str = "TESTIDR") -> OrderbookMetrics:
    return OrderbookMetrics(
        pair=pair,
        valid=True,
        spread_pct=0.08,
        best_bid=1_000_000.0,
        best_ask=1_000_800.0,
        best_bid_volume=2.0,
        best_ask_volume=2.0,
        total_bid_volume=10.0,
        total_ask_volume=10.0,
        imbalance_ratio=1.05,
        sell_wall_present=False,
    )


def test_evaluate_pair_ordering_orderbook_before_signal():
    """Regression: infrastructure + predictive pre-gate must precede generate_signal.

    The safety invariant is that BOTH the orderbook infrastructure check and the
    predictive pre-gate complete before live ``generate_signal`` runs. The early
    pre-signal predictive call (used to seed shadow learning) may occur upstream
    of the OB check — that is allowed; it only constrains the live signal path.
    """
    import inspect

    import main as main_mod

    src = inspect.getsource(main_mod._evaluate_pair)
    i_ob = src.find("ob_ok_infra, ob_reason_infra = check_entry_conditions")
    i_pre_first = src.find("pre_pred = assess_predictive_market_behavior")
    i_pre_last = src.rfind("pre_pred = assess_predictive_market_behavior")
    i_sig = src.rfind("signal = generate_signal(")
    assert i_ob != -1 and i_sig != -1 and i_pre_first != -1
    assert i_ob < i_sig, "OB infra check must precede live signal generation"
    assert i_pre_last < i_sig, "predictive pre-gate must precede live signal generation"
    assert i_pre_first < i_sig, "shadow-feed predictive must also precede live signal"


def test_check_entry_conditions_reuses_valid_metrics(monkeypatch):
    from core.analysis import orderbook_analyzer as oba

    calls: list[str] = []

    def spy_get(pair: str, depth: int = 10):
        calls.append(pair)
        return OrderbookMetrics(pair=pair, valid=False)

    monkeypatch.setattr(oba, "get_orderbook_metrics", spy_get)
    m = _good_ob("BTCIDR")
    ok, _reason = check_entry_conditions("BTCIDR", metrics=m)
    assert ok is True
    assert calls == []


def test_spread_microstructure_raises_expansion_risk(monkeypatch):
    monkeypatch.setattr(
        "config.MAX_SPREAD_PCT",
        0.005,
        raising=False,
    )
    ob = OrderbookMetrics(
        pair="DOGEIDR",
        valid=True,
        spread_pct=0.55,
        best_bid=100.0,
        best_ask=100.55,
        best_bid_volume=1e6,
        best_ask_volume=1e6,
        total_bid_volume=5e6,
        total_ask_volume=5e6,
        imbalance_ratio=0.95,
        sell_wall_present=True,
    )
    df = _ohlcv()
    rd = RegimeDetail(
        regime="TRENDING",
        regime_strength=55,
        trend_persistence=True,
        continuation_quality=0.55,
        adx=28.0,
        atr_pct=0.02,
        confidence=0.62,
    )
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
    assert out["spread_expansion_risk"] >= 0.35
    assert out["execution_quality_prediction"] < 0.85


def test_fake_breakout_trap_elevates_trap_probability(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", True, raising=False)
    df_trap = _ohlcv(last_trap=True)
    df_norm = _ohlcv(last_trap=False)
    ob = _good_ob()
    rd = RegimeDetail(
        regime="TRENDING",
        regime_strength=50,
        trend_persistence=True,
        continuation_quality=0.5,
        adx=22.0,
        atr_pct=0.018,
        confidence=0.55,
    )
    t = {"last": float(df_trap["close"].iloc[-1])}
    trap = assess_predictive_market_behavior(
        "SUIIDR", df_trap, df_trap, rd, ob, t, "neutral", phase="pre_signal"
    )["trap_probability"]
    base = assess_predictive_market_behavior(
        "SUIIDR", df_norm, df_norm, rd, ob, t, "neutral", phase="pre_signal"
    )["trap_probability"]
    assert trap > base


def test_pair_personality_multipliers(monkeypatch, tmp_path):
    path = tmp_path / "pair_prediction_profile.json"
    monkeypatch.setattr(pp, "_PATH", str(path))
    path.write_text(
        json.dumps(
            {
                "DOGEIDR": {
                    "ewma_spread_pct": 0.9,
                    "ewma_trap_score": 0.85,
                    "ewma_atr_pct": 0.03,
                    "n_updates": 10,
                }
            }
        ),
        encoding="utf-8",
    )
    m = pp.personality_multipliers("DOGEIDR")
    assert m["trap_bias"] > 1.0
    assert m["continuation_bias"] < 1.0


def test_momentum_persistence_uptrend(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", True, raising=False)
    df = _ohlcv()
    ob = _good_ob()
    rd = RegimeDetail(regime="TRENDING", regime_strength=60, trend_persistence=True)
    out = assess_predictive_market_behavior(
        "XRPIDR",
        df,
        df,
        rd,
        ob,
        {"last": float(df["close"].iloc[-1])},
        "neutral",
        phase="pre_signal",
    )
    assert out["momentum_persistence"] >= 0.45


def test_capital_efficiency_and_exit_keys_in_full_phase(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", True, raising=False)
    df = _ohlcv()
    ob = _good_ob()
    rd = RegimeDetail(regime="TRENDING", regime_strength=58, trend_persistence=True)
    sig = SimpleNamespace(
        entry=100.0,
        take_profit=112.0,
        stop_loss=96.0,
        final_score=0.72,
        strategy_name="TrendFollowing",
    )
    out = assess_predictive_market_behavior(
        "BTCIDR",
        df,
        df,
        rd,
        ob,
        {"last": 100.0},
        "neutral",
        signal=sig,
        phase="full",
    )
    assert "exit_capital_efficiency_score" in out
    assert "exit_tp_reach_probability" in out
    assert 0.0 <= float(out["exit_capital_efficiency_score"]) <= 1.0


def test_predictive_hard_veto_exec_quality(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", True, raising=False)
    monkeypatch.setattr(
        "config.PREDICTIVE_HARD_VETO_EXEC_QUALITY", 0.95, raising=False
    )  # loose floor → veto when exec_q very bad
    df = _ohlcv()
    ob = OrderbookMetrics(
        pair="LOWIDR",
        valid=True,
        spread_pct=2.8,
        best_bid=10.0,
        best_ask=10.35,
        best_bid_volume=1.0,
        best_ask_volume=50.0,
        imbalance_ratio=0.35,
        sell_wall_present=True,
    )
    rd = RegimeDetail(regime="TRENDING_VOLATILE", regime_strength=20)
    out = assess_predictive_market_behavior(
        "LOWIDR",
        df,
        df,
        rd,
        ob,
        {"last": float(df["close"].iloc[-1])},
        "bearish",
        phase="pre_signal",
    )
    assert out["hard_veto"] is True
    assert out["allow_entry"] is False


def test_prediction_accuracy_rollup_by_strategy(monkeypatch, tmp_path):
    logf = tmp_path / "pred.jsonl"
    monkeypatch.setattr(pas, "_PATH", str(logf))
    pas.append_prediction_event(
        {
            "pair": "A",
            "regime": "TRENDING",
            "strategy": "S1",
            "combined_confidence": 0.4,
        }
    )
    pas.append_prediction_event(
        {
            "pair": "B",
            "regime": "SIDEWAYS",
            "strategy": "S2",
            "combined_confidence": 0.8,
        }
    )
    r = pas.rollup_last_n(50)
    assert r["n"] == 2
    assert "S1" in r["by_strategy"] and "S2" in r["by_strategy"]


def test_regime_persistence_weak_trend(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", True, raising=False)
    df = _ohlcv()
    ob = _good_ob()
    rd_weak = RegimeDetail(
        regime="TRENDING",
        regime_strength=12,
        trend_persistence=False,
        continuation_quality=0.25,
        adx=14.0,
        atr_pct=0.03,
        confidence=0.35,
    )
    rd_strong = RegimeDetail(
        regime="TRENDING",
        regime_strength=78,
        trend_persistence=True,
        continuation_quality=0.72,
        adx=32.0,
        atr_pct=0.015,
        confidence=0.75,
    )
    weak = assess_predictive_market_behavior(
        "ETHIDR", df, df, rd_weak, ob, {"last": 100.0}, "neutral", phase="pre_signal"
    )
    strong = assess_predictive_market_behavior(
        "ETHIDR", df, df, rd_strong, ob, {"last": 100.0}, "neutral", phase="pre_signal"
    )
    assert weak["regime_continuation_probability"] < strong["regime_continuation_probability"]
    assert weak["trend_exhaustion_risk"] >= strong["trend_exhaustion_risk"] - 1e-6


def test_tp_stagnation_soft_reject(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", True, raising=False)
    monkeypatch.setattr("config.PREDICTIVE_MIN_TP_REACH", 0.99, raising=False)
    monkeypatch.setattr("config.PREDICTIVE_MAX_STAGNATION", 0.01, raising=False)
    df = _ohlcv()
    ob = _good_ob()
    rd = RegimeDetail(regime="TRENDING", regime_strength=50, trend_persistence=True)
    sig = SimpleNamespace(
        entry=100.0,
        take_profit=100.8,
        stop_loss=99.0,
        final_score=0.95,
        strategy_name="Scalp",
    )
    out = assess_predictive_market_behavior(
        "BTCIDR",
        df,
        df,
        rd,
        ob,
        {"last": 100.0},
        "neutral",
        signal=sig,
        phase="full",
    )
    assert out["allow_entry"] is False
    assert "tp_unlikely" in str(out.get("hard_veto_reason", "")) or out.get(
        "hard_veto_reason"
    ) == "tp_unlikely_stagnant"


def test_predictive_layer_disabled_is_permissive(monkeypatch):
    monkeypatch.setattr("config.PREDICTIVE_LAYER_ENABLED", False, raising=False)
    df = _ohlcv()
    ob = OrderbookMetrics(pair="X", valid=False)
    out = assess_predictive_market_behavior(
        "X", df, df, None, ob, {}, "neutral", phase="pre_signal"
    )
    assert out["allow_entry"] is True and out["hard_veto"] is False
