"""Tests for CONSENSUS regime gate (win profile: TRENDING_VOLATILE)."""

from __future__ import annotations

import config
from core.intelligence import consensus_regime_gate as gate
from core.intelligence.consensus_signal_fallback import fallback_eligible


def test_preferred_regime_lower_floor(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_REGIME_GATE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_PREFERRED_MIN_SCORE", 55.0)
    monkeypatch.setattr(config, "CONSENSUS_RESTRICTED_MIN_SCORE_BOOST", 8.0)
    monkeypatch.setattr(config, "CONSENSUS_MIN_SCORE", 55.0)
    assert gate.effective_consensus_min_score_for_regime("TRENDING_VOLATILE") == 55.0
    assert gate.effective_consensus_min_score_for_regime("TRENDING") == 63.0


def test_fallback_blocked_in_trending(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_REGIME_GATE_ENABLED", True)
    assert gate.is_consensus_fallback_blocked("TRENDING") is True
    assert gate.is_consensus_fallback_blocked("TRENDING_VOLATILE") is False


def test_fallback_eligible_blocks_trending(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_MODE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_FALLBACK_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_REGIME_GATE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", False)
    ok, reason = fallback_eligible(
        {
            "proceed_to_signal": True,
            "consensus_pass": True,
            "consensus_score": 60.0,
            "regime": "TRENDING",
            "pair": "BTC/USDT",
        }
    )
    assert ok is False
    assert "consensus_regime_blocked" in reason


def test_fallback_eligible_allows_volatile(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_MODE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_FALLBACK_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_REGIME_GATE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", False)
    monkeypatch.setattr(config, "FORENSIC_EXPERIMENT_ENABLED", False)
    ok, reason = fallback_eligible(
        {
            "proceed_to_signal": True,
            "consensus_pass": True,
            "consensus_score": 60.0,
            "final_edge_score": 0.5,
            "required_edge": 0.45,
            "regime": "TRENDING_VOLATILE",
            "pair": "BTC/USDT",
            "_predictive_pre": {},
        }
    )
    assert ok is True
    assert reason == ""
