"""Trend conviction — probabilistic modifiers, not hard vetoes."""

from __future__ import annotations

import config
from core.ml.trend_conviction_filter import (
    active_shadow_policies,
    compute_trend_conviction_score,
    policy_is_active,
    trend_follower_mode_enabled,
)


def test_trend_mode_active_policies(monkeypatch):
    monkeypatch.setattr(config, "STRATEGY_TREND_FOLLOWER_MODE", True)
    monkeypatch.setattr(config, "STRATEGY_STAGED_MULTI_POLICY", False)
    pids = active_shadow_policies()
    assert "MOMENTUM_HUNTER" in pids
    assert "BREAKOUT_HUNTER" in pids
    assert not policy_is_active("MEAN_REVERSION")


def test_staged_multi_policy_enables_more(monkeypatch):
    monkeypatch.setattr(config, "STRATEGY_TREND_FOLLOWER_MODE", True)
    monkeypatch.setattr(config, "STRATEGY_STAGED_MULTI_POLICY", True)
    monkeypatch.setattr(
        config,
        "STRATEGY_STAGED_SHADOW_POLICIES",
        ("MOMENTUM_HUNTER", "BREAKOUT_HUNTER", "MEAN_REVERSION", "CONSERVATIVE"),
    )
    pids = active_shadow_policies()
    assert "MOMENTUM_HUNTER" in pids
    assert "MEAN_REVERSION" in pids
    assert "CONSERVATIVE" in pids
    assert policy_is_active("MEAN_REVERSION")
    assert not policy_is_active("ADAPTIVE_ML")


def test_btc_neutral_does_not_hard_block(monkeypatch):
    monkeypatch.setattr(config, "STRATEGY_TREND_FOLLOWER_MODE", True)
    conv = compute_trend_conviction_score(
        policy_id="MOMENTUM_HUNTER",
        regime="TRENDING",
        btc_bias="neutral",
        confidence=0.86,
        confidence_tier="A",
        mq_score=0.72,
        continuation_score=0.75,
        liquidity_score=0.70,
        spread_pct=0.4,
        trap=0.30,
    )
    assert conv["hard_block"] is False
    assert conv["pass"] is True
    assert conv["conviction_score"] >= 4.0


def test_bearish_reduces_size_not_hard_block(monkeypatch):
    monkeypatch.setattr(config, "STRATEGY_TREND_FOLLOWER_MODE", True)
    conv = compute_trend_conviction_score(
        policy_id="MOMENTUM_HUNTER",
        regime="TRENDING",
        btc_bias="bearish",
        confidence=0.86,
        mq_score=0.72,
        continuation_score=0.75,
    )
    assert conv["hard_block"] is False
    assert conv["size_mult_modifier"] <= 0.55


def test_catastrophic_trap_hard_blocks(monkeypatch):
    conv = compute_trend_conviction_score(trap=0.90, mq_score=0.5)
    assert conv["hard_block"] is True
    assert conv["pass"] is False
