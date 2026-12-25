"""Live entry score gate — live-only production filter."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.execution.live_score_gate import (
    apply_live_entry_score_gate,
    compute_live_entry_score,
    live_score_gate_enabled,
)


def _strong_trace() -> dict:
    return {
        "pair": "BTC/IDR",
        "regime": "TRENDING",
        "trade_grade": "STRONG",
        "final_edge_score": 0.72,
        "required_edge": 0.45,
        "predictive_confidence": 0.78,
        "calibrated_confidence": 0.75,
        "execution_confidence": 0.74,
        "execution_tier": "A",
        "execution_quality": 0.70,
        "trap_probability": 0.22,
        "structure_snapshot": {
            "mce": {
                "continuation_score": 0.68,
                "continuation_allow": True,
                "momentum_state": "HEALTHY_RUNNER",
            },
        },
    }


def _weak_trace() -> dict:
    return {
        "pair": "ETH/IDR",
        "regime": "CHOPPY",
        "trade_grade": "WEAK",
        "final_edge_score": 0.38,
        "required_edge": 0.50,
        "predictive_confidence": 0.42,
        "calibrated_confidence": 0.40,
        "execution_confidence": 0.38,
        "execution_tier": "D",
        "execution_quality": 0.35,
        "trap_probability": 0.62,
        "structure_snapshot": {"mce": {"continuation_score": 0.25}},
    }


def test_gate_enabled_by_default():
    assert live_score_gate_enabled() is True


def test_strong_setup_scores_above_threshold(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", False)
    result = compute_live_entry_score(
        _strong_trace(),
        post_pred={"allow_entry": True, "liquidity_score": 0.72},
        regime="TRENDING",
        btc_bias="bullish",
    )
    assert result["final_live_score"] > 4.00
    assert result["live_score_pass"] is True


def test_weak_setup_scores_below_threshold(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", False)
    result = compute_live_entry_score(
        _weak_trace(),
        post_pred={"allow_entry": False, "liquidity_score": 0.30},
        regime="CHOPPY",
        btc_bias="bearish",
    )
    assert result["final_live_score"] <= 4.00
    assert result["live_score_pass"] is False


def test_apply_blocks_live_below_threshold(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", False)
    engine = SimpleNamespace(mode="live")
    trace = {**_weak_trace(), "execution_allowed": True}
    out = apply_live_entry_score_gate(
        trace,
        engine=engine,
        post_pred={"allow_entry": False},
        regime="CHOPPY",
        btc_bias="bearish",
    )
    assert out["execution_allowed"] is False
    assert out["reject_reason"] == "LIVE_SCORE_BELOW_THRESHOLD"
    assert out["reject_layer"] == "live_score_gate"


def test_apply_allows_live_above_threshold(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", False)
    engine = SimpleNamespace(mode="live")
    trace = {**_strong_trace(), "execution_allowed": True}
    out = apply_live_entry_score_gate(
        trace,
        engine=engine,
        post_pred={"allow_entry": True, "liquidity_score": 0.72},
        regime="TRENDING",
        btc_bias="bullish",
    )
    assert out["execution_allowed"] is True
    assert out["final_live_score"] > 4.00


def test_paper_mode_skips_gate(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    engine = SimpleNamespace(mode="paper")
    trace = {**_weak_trace(), "execution_allowed": True}
    out = apply_live_entry_score_gate(trace, engine=engine)
    assert out["execution_allowed"] is True
    assert out["live_score_gate"].get("skipped") is True


def test_adaptive_trending_lowers_threshold(monkeypatch):
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", True)
    monkeypatch.setattr(config, "LIVE_SCORE_THRESHOLD_TRENDING", 3.80)
    result = compute_live_entry_score(_strong_trace(), regime="TRENDING", btc_bias="bullish")
    assert result["live_score_threshold"] == 3.80


def test_adaptive_chaotic_raises_threshold(monkeypatch):
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", True)
    monkeypatch.setattr(config, "LIVE_SCORE_THRESHOLD_CHAOTIC", 4.50)
    result = compute_live_entry_score(_weak_trace(), regime="CHAOTIC", btc_bias="neutral")
    assert result["live_score_threshold"] == 4.50


def test_breakdown_and_weights_present(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    result = compute_live_entry_score(_strong_trace(), regime="TRENDING", btc_bias="bullish")
    assert "mq_score" in result["live_score_breakdown"]
    assert result["live_score_weights"]["mq_score"] == 2.0
    assert result["live_score_components"]["continuation_score"] >= 0.0
