"""Bullish choppy regime guard — live score threshold escalation."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.execution.live_score_gate import (
    _bullish_choppy_threshold_delta,
    apply_live_entry_score_gate,
)


def test_bullish_sideways_raises_threshold(monkeypatch):
    monkeypatch.setattr(config, "BULLISH_CHOPPY_REGIME_GUARD_ENABLED", True)
    monkeypatch.setattr(config, "BULLISH_CHOPPY_SCORE_PENALTY", 1.5)
    delta, tag = _bullish_choppy_threshold_delta("bullish", "SIDEWAYS")
    assert delta == 1.5
    assert tag == "sideways"


def test_bullish_trending_volatile_raises_threshold(monkeypatch):
    monkeypatch.setattr(config, "BULLISH_CHOPPY_REGIME_GUARD_ENABLED", True)
    monkeypatch.setattr(config, "BULLISH_CHOPPY_SCORE_PENALTY", 2.0)
    delta, _ = _bullish_choppy_threshold_delta("bullish", "TRENDING_VOLATILE")
    assert delta == 2.0


def test_bearish_unchanged(monkeypatch):
    monkeypatch.setattr(config, "BULLISH_CHOPPY_REGIME_GUARD_ENABLED", True)
    delta, tag = _bullish_choppy_threshold_delta("bearish", "SIDEWAYS")
    assert delta == 0.0
    assert tag == ""


def test_apply_escalates_threshold_for_bullish_choppy(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00)
    monkeypatch.setattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", True)
    monkeypatch.setattr(config, "LIVE_SCORE_THRESHOLD_TRENDING_VOLATILE", 4.20)
    monkeypatch.setattr(config, "BULLISH_CHOPPY_REGIME_GUARD_ENABLED", True)
    monkeypatch.setattr(config, "BULLISH_CHOPPY_SCORE_PENALTY", 1.5)
    monkeypatch.setattr(config, "LIVE_SCORE_STREAK_GATE_ENABLED", False)
    trace = {
        "pair": "ETH/USDT",
        "regime": "TRENDING_VOLATILE",
        "trade_grade": "MODERATE",
        "final_edge_score": 0.62,
        "required_edge": 0.45,
        "predictive_confidence": 0.62,
        "calibrated_confidence": 0.60,
        "execution_confidence": 0.58,
        "execution_tier": "B",
        "execution_quality": 0.55,
        "trap_probability": 0.35,
        "structure_snapshot": {"mce": {"continuation_score": 0.55}},
        "execution_allowed": True,
    }
    engine = SimpleNamespace(mode="live")
    out = apply_live_entry_score_gate(
        trace,
        engine=engine,
        post_pred={"allow_entry": True, "liquidity_score": 0.6},
        regime="TRENDING_VOLATILE",
        btc_bias="bullish",
        consecutive_losses=0,
    )
    assert out["live_score_threshold"] == 5.50  # capped at LIVE_SCORE_STREAK_THRESHOLD_MAX
    gate = out.get("live_score_gate") or {}
    assert gate.get("live_score_bullish_choppy_delta") == 1.5
