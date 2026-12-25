"""Execution unblock — speculative gate, trend score, memory refinement."""

from core.behavior.memory_bias_refinement import evaluate_refined_memory
from core.execution.speculative_execution_gate import evaluate_speculative_execution
from core.momentum.trend_score_recalibration import recalibrate_trend_score


def test_speculative_allowed():
    trace = {
        "pair": "ETH/IDR",
        "trade_grade": "SPECULATIVE",
        "final_edge_score": 0.41,
        "required_edge": 0.47,
        "speculative_threshold": 0.39,
        "veto_severity": "low",
        "execution_quality": 0.82,
        "trap_probability": 0.35,
        "portfolio_risk": {},
        "size_mult": 0.35,
    }
    spec = evaluate_speculative_execution(trace, post_pred={"allow_entry": True}, risk=None)
    assert spec["speculative_allowed"] is True
    assert spec["decision"] == "EXECUTE_SPECULATIVE"


def test_trend_recalibration_strong_adx():
    cal, meta = recalibrate_trend_score(0.25, adx=48.0)
    assert cal >= 0.50
    assert meta["adx_1h"] == 48.0


def test_memory_refinement_caps_negative():
    mem = evaluate_refined_memory("BTC/IDR", regime="TRENDING", setup_type="continuation")
    assert mem["final_memory_adjustment"] >= -0.07
