"""Unified decision pipeline tests."""

import pandas as pd

from core.intelligence.decision_trace import grade_from_edge
from core.ml.confidence_calibrator import calibrate_confidence


def _df(n: int = 80) -> pd.DataFrame:
    import numpy as np

    c = 1000.0 * (1 + np.arange(n) * 0.002)
    return pd.DataFrame(
        {
            "open": c * 0.999,
            "high": c * 1.002,
            "low": c * 0.998,
            "close": c,
            "volume": np.full(n, 1200.0),
        }
    )


def test_grade_zones():
    assert grade_from_edge(0.85) == "ELITE"
    assert grade_from_edge(0.74) == "STRONG"
    assert grade_from_edge(0.62) == "MODERATE"
    assert grade_from_edge(0.50) == "SPECULATIVE"
    assert grade_from_edge(0.40) == "WEAK"


def test_calibration_cold_start_floor():
    out = calibrate_confidence(0.69, pair="NEW/IDR", regime="TRENDING", market_uncertainty=0.2)
    assert float(out["calibrated_confidence"]) >= 0.69 * 0.60
    assert float(out["calibrated_confidence"]) <= 0.85


def test_fusion_rejects_low_edge():
    from core.intelligence.decision_pipeline import _layer5_fusion, new_trace

    trace = new_trace("TEST/IDR")
    trace["structure_score"] = 0.35
    trace["_predictive_pre"] = {"predictive_confidence": 0.4, "trap_probability": 0.5}
    trace["predictive_confidence"] = 0.4
    trace["trap_probability"] = 0.5
    trace["memory_adjustment"] = 0.0
    trace["historical_confidence"] = 0.5
    trace["market_risk_multiplier"] = 1.0
    trace["structure_snapshot"] = {"cex": {}, "mce": {}}
    trace["portfolio_risk"] = {}
    trace["_btc_bias"] = "neutral"
    out = _layer5_fusion(trace, pair="TEST/IDR", regime="TRENDING", risk=None, engine=None, effective_open=0)
    assert out.get("reject_reason") or out.get("final_edge_score", 0) < 0.58
