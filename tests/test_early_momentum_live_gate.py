"""Tests for EARLY_MOMENTUM live entry gate (shadow-only default)."""

from __future__ import annotations

import pytest

from core.risk import early_momentum_live_gate as gate


@pytest.fixture()
def live_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_ENABLED", False)
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "TRENDING")


@pytest.fixture()
def live_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_ENABLED", True)
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "TRENDING")


def test_live_disabled_blocks_early_momentum(live_disabled):
    blocked, reason = gate.is_early_momentum_live_blocked("EARLY_MOMENTUM", "SIDEWAYS")
    assert blocked is True
    assert reason == "early_momentum_live_disabled"


def test_live_disabled_default_config(live_disabled):
    assert gate.early_momentum_live_enabled() is False


def test_other_strategy_not_blocked(live_disabled):
    blocked, reason = gate.is_early_momentum_live_blocked("TREND", "TRENDING")
    assert blocked is False
    assert reason == ""


def test_live_enabled_blocked_in_trending(live_enabled):
    blocked, reason = gate.is_early_momentum_live_blocked("EARLY_MOMENTUM", "TRENDING")
    assert blocked is True
    assert reason == "early_momentum_blocked_regime:TRENDING"


def test_live_enabled_allowed_in_sideways(live_enabled):
    blocked, reason = gate.is_early_momentum_live_blocked("EARLY_MOMENTUM", "SIDEWAYS")
    assert blocked is False
    assert reason == ""


def test_live_enabled_none_unblocks_trending(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_ENABLED", True)
    monkeypatch.setattr(gate.config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "NONE")
    blocked, reason = gate.is_early_momentum_live_blocked("EARLY_MOMENTUM", "TRENDING")
    assert blocked is False
    assert reason == ""
