"""Tests for consensus fallback signal and ATR vol penalty."""

import pytest

from core.intelligence.consensus_engine import compute_atr_consensus_penalty, compute_consensus_score
from core.intelligence.consensus_rejection_forensic import build_forensic_row, classify_reject_reason
from core.intelligence.consensus_signal_fallback import (
    _build_consensus_fallback_sltp,
    fallback_eligible,
)


def test_atr_penalty_curve():
    assert compute_atr_consensus_penalty(0.03) == 0.0
    assert compute_atr_consensus_penalty(0.05) == -3.0
    assert compute_atr_consensus_penalty(0.07) == pytest.approx(-7.0)
    assert compute_atr_consensus_penalty(0.09) == -12.0
    assert compute_atr_consensus_penalty(0.115) < -12.0


def test_atr_penalty_reduces_consensus_score():
    specs = {
        "regime": {"score": 0.9},
        "mce": {"score": 0.75},
        "predictive": {"score": 0.7, "risk_penalty": -0.05},
        "memory": {"historical_edge": 0.6},
        "liquidity": {"execution_quality": 0.8},
        "btc": {"score": 0.85},
    }
    trace_low = {
        "structure_penalty": 0.05,
        "veto": {"adaptive_penalty": 0.02},
        "_rd_detail": type("R", (), {"atr_pct": 0.03})(),
    }
    trace_high = {
        "structure_penalty": 0.05,
        "veto": {"adaptive_penalty": 0.02},
        "_rd_detail": type("R", (), {"atr_pct": 0.07})(),
    }
    low, _ = compute_consensus_score(specs, trace=trace_low)
    high, bd = compute_consensus_score(specs, trace=trace_high)
    assert high < low
    assert bd["specialists"].get("atr_vol_penalty") == pytest.approx(-7.0)


def test_fallback_eligible_when_consensus_high():
    ctx = {
        "proceed_to_signal": True,
        "consensus_score": 56.7,
        "consensus_pass": True,
        "final_edge_score": 0.62,
        "required_edge": 0.45,
        "_predictive_pre": {"execution_quality_prediction": 0.55},
    }
    ok, reason = fallback_eligible(ctx)
    assert ok is True
    assert reason == ""


def test_fallback_eligible_at_consensus_min():
    ctx = {
        "proceed_to_signal": True,
        "consensus_score": 55.0,
        "consensus_pass": True,
        "final_edge_score": 0.55,
        "required_edge": 0.45,
        "_predictive_pre": {"execution_quality_prediction": 0.55},
    }
    ok, reason = fallback_eligible(ctx)
    assert ok is True


def test_fallback_rejected_low_consensus():
    ctx = {
        "proceed_to_signal": True,
        "consensus_score": 54.0,
        "final_edge_score": 0.62,
        "required_edge": 0.45,
        "_predictive_pre": {"execution_quality_prediction": 0.55},
    }
    ok, reason = fallback_eligible(ctx)
    assert ok is False
    assert "consensus_below" in reason


def test_consensus_fallback_sltp_relaxed_rr():
    import pandas as pd

    entry = 1000.0
    atr_val = 25.0  # 2.5%
    df = pd.DataFrame(
        {
            "close": [1000.0] * 30,
            "high": [1010.0] * 30,
            "low": [980.0] * 30,
        }
    )
    sl, tp, stage = _build_consensus_fallback_sltp(entry=entry, atr_val=atr_val, df=df, regime="TRENDING")
    assert stage == ""
    assert sl < entry < tp
    rr = (tp - entry) / (entry - sl)
    assert rr >= 1.35 - 0.01


def test_forensic_row_sltp_failed_classification():
    trace = {
        "proceed_to_signal": True,
        "consensus_score": 60.0,
        "consensus_pass": True,
        "final_edge_score": 0.62,
        "consensus_breakdown": {"specialists": {"btc": {"score": 0.4, "weight": 0.1, "weighted": 0.04}}},
        "specialists": {
            "mce": {"score": 0.7},
            "memory": {"historical_edge": 0.55},
            "liquidity": {"execution_quality": 0.6},
        },
    }
    row = build_forensic_row(
        pair="HBAR",
        trace=trace,
        btc_bias="bearish",
        fallback_diag={"reject": "sltp_failed"},
    )
    assert row["reject_reason"] == "SLTP_FAILED"
    assert row["consensus"] == 60.0
    assert row["btc_penalty"] < 0
