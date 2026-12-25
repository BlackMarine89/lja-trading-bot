"""Balancing patch — soft penalties, confidence floor, conviction sizing."""

from core.intelligence.structure_penalty_engine import compute_structure_penalties
from core.ml.confidence_floor import apply_confidence_floor
from core.momentum.expansion_classifier import classify_expansion
from core.risk.conviction_sizing import grade_and_size


def test_confidence_floor_high_predictive():
    out, meta = apply_confidence_floor(0.77, 0.12, trap_probability=0.32, exec_q=0.88)
    assert out >= 0.35
    assert meta.get("floor_applied")


def test_conviction_speculative_sizing():
    s = grade_and_size(
        final_edge=0.52,
        trap_probability=0.38,
        predictive_confidence=0.77,
        calibrated_confidence=0.55,
        exec_q=0.88,
    )
    assert s["trade_grade"] == "SPECULATIVE"
    assert s["proceed"] is True
    assert 0.2 <= s["size_mult"] <= 0.55


def test_structure_penalty_not_zero_on_overextended():
    mce = {
        "momentum_state": "OVEREXTENDED",
        "continuation_score": 0.58,
        "expansion_quality": 0.55,
        "pullback_quality": 0.5,
        "liquidity_acceleration": 0.6,
        "trend_alignment": 0.62,
        "euphoria_risk": 0.35,
        "rv_score": 0.9,
    }
    cex = {"blocked": False, "penalty": 0.05}
    pre = {"predictive_confidence": 0.77, "trap_probability": 0.32, "execution_quality_prediction": 0.88}
    exp = {"expansion_state": "HEALTHY_EXPANSION", "structure_penalty_frac": 0.04}
    sp = compute_structure_penalties(
        pair="BTC/IDR", mce=mce, cex=cex, predictive_pre=pre, expansion=exp, regime="TRENDING"
    )
    assert sp["structure_score"] > 0.35
    assert not sp["catastrophic_structure"]
    assert sp["structure_penalty_total"] > 0


def test_expansion_classifier_healthy():
    out = classify_expansion(
        None,
        mce={"euphoria_risk": 0.2, "expansion_quality": 0.7, "momentum_state": "HEALTHY_RUNNER"},
        cex={"expansion_ratio": 1.4, "vertical_candle": False},
        predictive_pre={"trap_probability": 0.35, "execution_quality_prediction": 0.75},
    )
    assert out["expansion_state"] in ("HEALTHY_EXPANSION", "NEUTRAL", "OVEREXTENDED")
