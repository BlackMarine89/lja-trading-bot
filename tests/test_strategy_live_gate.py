"""Tests for unified per-strategy live gates."""

from __future__ import annotations

import pytest

from core.risk import early_momentum_live_gate as em_gate
from core.risk import strategy_live_gate as gate


@pytest.fixture()
def all_live_unlocked(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(em_gate.config, "EARLY_MOMENTUM_LIVE_ENABLED", True)
    monkeypatch.setattr(em_gate.config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "NONE")
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_ENABLED", True)
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "NONE")
    monkeypatch.setattr(gate.config, "MEAN_REV_LIVE_ENABLED", True)
    monkeypatch.setattr(gate.config, "BREAKOUT_LIVE_ENABLED", True)


def test_early_momentum_none_unblocks_all_regimes(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(em_gate.config, "EARLY_MOMENTUM_LIVE_ENABLED", True)
    monkeypatch.setattr(em_gate.config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "NONE")
    blocked, reason = em_gate.is_early_momentum_live_blocked("EARLY_MOMENTUM", "TRENDING")
    assert blocked is False
    assert reason == ""


def test_strategy_live_all_unlocked(all_live_unlocked):
    for strat, reg in (
        ("EARLY_MOMENTUM", "TRENDING"),
        ("MEAN_REV", "SIDEWAYS"),
        ("BREAKOUT", "HIGH_VOLATILITY"),
        ("CONSENSUS_CONT", "TRENDING_VOLATILE"),
    ):
        ok, reason = gate.is_strategy_live_committable(strat, reg)
        assert ok is True, f"{strat}/{reg} blocked: {reason}"


def test_mean_rev_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "MEAN_REV_LIVE_ENABLED", False)
    monkeypatch.setattr(gate.config, "BREAKOUT_LIVE_ENABLED", True)
    ok, reason = gate.is_strategy_live_committable("MEAN_REV", "SIDEWAYS")
    assert ok is False
    assert reason == "mean_rev_live_disabled"
