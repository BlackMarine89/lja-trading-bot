"""Tests for EXECUTION_GATE_FORENSIC_V1."""

from core.intelligence.execution_gate_forensic import (
    diagnose_execution_gate_blocks,
    format_execution_gate_forensic,
)


def test_live_score_block_tags():
    trace = {
        "pair": "ONDO/USDT",
        "consensus_score": 48.2,
        "final_edge_score": 0.58,
        "final_live_score": 3.42,
        "live_score_threshold": 4.0,
        "execution_allowed": False,
        "reject_reason": "LIVE_SCORE_BELOW_THRESHOLD",
        "dominant_reject": "live_score_gate",
        "live_score_gate": {
            "live_score_pass": False,
            "live_score_fail_reasons": ["mq_soft", "conf_soft"],
        },
    }
    blocks = diagnose_execution_gate_blocks(trace)
    assert "live_score" in blocks
    assert "mq_soft" in blocks
    assert "conf_soft" in blocks


def test_adaptive_exec_confidence_block():
    trace = {
        "execution_allowed": False,
        "reject_reason": "EXEC_CONF_BELOW_MIN",
        "adaptive_execution": {
            "allow": False,
            "hard_reject": True,
            "block_reason": "EXEC_CONF_BELOW_MIN",
            "execution_tier": "D",
        },
    }
    blocks = diagnose_execution_gate_blocks(trace)
    assert "exec_confidence" in blocks


def test_format_execution_gate_row():
    row = format_execution_gate_forensic(
        "WLD/USDT",
        {
            "consensus_score": 44.1,
            "final_live_score": 3.1,
            "live_score_threshold": 4.0,
            "reject_reason": "LIVE_SCORE_BELOW_THRESHOLD",
            "live_score_gate": {"live_score_pass": False, "live_score_fail_reasons": ["cont_soft"]},
        },
    )
    assert row["pair"] == "WLD/USDT"
    assert "live_score" in row["blocked_by"]
