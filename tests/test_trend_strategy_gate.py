"""Tests for TREND strategy regime gate (regime attribution audit policy)."""

from __future__ import annotations

import pytest

from core.risk import trend_strategy_gate as gate
from pair_affinity_engine import get_regime_candidate_strategies


@pytest.fixture()
def gate_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "SKIP_TREND_STRATEGY_ENABLED", True)
    monkeypatch.setattr(
        gate.config,
        "SKIP_TREND_STRATEGY_REGIMES",
        "TRENDING,TRENDING_VOLATILE",
    )


@pytest.fixture()
def gate_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "SKIP_TREND_STRATEGY_ENABLED", False)


def test_blocked_in_trending_regimes(gate_on):
    assert gate.is_trend_strategy_blocked("TRENDING") is True
    assert gate.is_trend_strategy_blocked("TRENDING_VOLATILE") is True


def test_not_blocked_in_sideways(gate_on):
    assert gate.is_trend_strategy_blocked("SIDEWAYS") is False
    assert gate.is_trend_strategy_blocked("HIGH_VOLATILITY") is False


def test_gate_disabled_allows_trend(gate_off):
    assert gate.is_trend_strategy_blocked("TRENDING") is False


def test_filter_removes_trend_from_candidates(gate_on):
    out = gate.filter_trend_strategy_candidates(
        ["TREND", "EARLY_MOMENTUM", "CONSENSUS_CONT"],
        "TRENDING",
    )
    assert out == ["EARLY_MOMENTUM", "CONSENSUS_CONT"]


def test_get_regime_candidates_respects_gate(gate_on, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "pair_affinity_engine.filter_trend_strategy_candidates",
        gate.filter_trend_strategy_candidates,
    )
    trending = get_regime_candidate_strategies("TRENDING")
    assert "TREND" not in trending
    assert "CONSENSUS_CONT" in trending
    assert "EARLY_MOMENTUM" in trending


def test_high_volatility_still_has_trend_when_gate_on(gate_on, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "pair_affinity_engine.filter_trend_strategy_candidates",
        gate.filter_trend_strategy_candidates,
    )
    hv = get_regime_candidate_strategies("HIGH_VOLATILITY")
    assert "TREND" in hv
