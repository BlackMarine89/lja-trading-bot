"""Adaptive probabilistic live execution engine."""

from __future__ import annotations

import config
from core.execution.adaptive_execution_engine import (
    ExecutionTier,
    btc_size_multiplier,
    compute_execution_confidence,
    evaluate_adaptive_live_execution,
    evaluate_hard_safety,
    size_mult_from_confidence,
    tier_from_confidence,
)


def _trace(**kwargs):
    base = {
        "pair": "BTC/IDR",
        "_btc_bias": "neutral",
        "final_edge_score": 0.52,
        "predictive_confidence": 0.62,
        "calibrated_confidence": 0.58,
        "execution_quality": 0.71,
        "trap_probability": 0.35,
        "market_risk_multiplier": 1.0,
        "edge_size_multiplier": 0.7,
        "structure_snapshot": {
            "mce": {
                "continuation_score": 0.59,
                "continuation_allow": False,
                "expansion_quality": 0.55,
                "pullback_quality": 0.5,
                "trend_alignment": 0.6,
                "euphoria_risk": 0.2,
                "momentum_state": "HEALTHY_RUNNER",
            },
            "cex": {"blocked": False, "penalty": 0.0},
        },
    }
    base.update(kwargs)
    return base


def test_continuation_soft_factor_allows_borderline():
    conf = compute_execution_confidence(trace=_trace())
    assert conf["continuation_score"] == 0.59
    assert conf["continuation_factor"] > 0.4
    assert conf["execution_confidence"] >= 0.48


def test_btc_bearish_suppresses_not_blocks(monkeypatch):
    monkeypatch.setattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)
    mult, hard = btc_size_multiplier("bearish")
    assert mult < 1.0
    assert hard is False


def test_tier_and_sizing_curve():
    assert tier_from_confidence(0.80) == ExecutionTier.A
    assert tier_from_confidence(0.68) == ExecutionTier.B
    assert tier_from_confidence(0.58) == ExecutionTier.C
    assert tier_from_confidence(0.50) == ExecutionTier.C
    assert tier_from_confidence(0.40) == ExecutionTier.D
    assert size_mult_from_confidence(0.76, ExecutionTier.A) == 1.0
    assert size_mult_from_confidence(0.50, ExecutionTier.C) > 0


def test_adaptive_allows_strong_near_threshold():
    out = evaluate_adaptive_live_execution(
        trace=_trace(),
        post_pred={"allow_entry": True, "liquidity_score": 0.65},
    )
    assert out["allow"] is True
    assert out["execution_tier"] in ("A", "B", "C")
    assert out["size_mult"] > 0.12


def test_hard_reject_catastrophic_trap():
    trace = _trace(trap_probability=0.88)
    hard, reason = evaluate_hard_safety(trace=trace, post_pred={"trap_probability": 0.88})
    assert hard is True
    assert reason == "TRAP_CATASTROPHIC"


def test_hard_reject_low_liquidity():
    out = evaluate_adaptive_live_execution(
        trace=_trace(),
        post_pred={"liquidity_score": 0.10, "trap_probability": 0.2},
    )
    assert out["allow"] is False
    assert out["hard_reject"] is True
