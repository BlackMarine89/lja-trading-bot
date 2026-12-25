"""Entry veto tracker — unit tests for centralized observability."""

from __future__ import annotations

import pytest

from core.ops.entry_veto_tracker import (
    _classify_veto,
    begin_cycle,
    compute_adaptive_threshold,
    emit_cycle_summary,
    get_veto_stats,
    record_candidate,
    record_entry,
    record_pipeline_trace,
    record_veto,
    reset_frequency_window,
)


def test_classify_veto_categories():
    assert _classify_veto("weak_expectancy_score") == "weak_expectancy"
    assert _classify_veto("continuation_below_floor") == "trend_decay"
    assert _classify_veto("edge_below_required") == "weak_expectancy"
    assert _classify_veto("confidence_too_low") == "confidence_low"
    assert _classify_veto("adaptive_reject") == "confidence_low"
    assert _classify_veto("deploy_liquidity_fail") == "liq_fail"
    assert _classify_veto("portfolio_heat_high") == "portfolio_heat"
    assert _classify_veto("regime_block_low_participation") == "regime_block"
    assert _classify_veto("cooldown_active") == "cooldown"
    assert _classify_veto("throttle_hard_block") == "throttle_hard"
    assert _classify_veto("governance_slot_full") == "governance_slot"
    assert _classify_veto("rotation_failed") == "governance_rotation"
    assert _classify_veto("notional_below_min") == "notional_below_min"
    assert _classify_veto("pair_already_open") == "pair_already_open"
    assert _classify_veto("price_sanity_reject") == "price_sanity"
    assert _classify_veto("catastrophic_drawdown") == "catastrophic_veto"
    assert _classify_veto("policy_disabled_trend_mode") == "policy_disabled"
    assert _classify_veto("random_unknown_thing") == "other"


def test_record_and_stats():
    reset_frequency_window()
    begin_cycle(1)
    record_candidate("BTC/IDR")
    record_veto(pair="BTC/IDR", policy_id="CONSERVATIVE", reason="edge_below_required", stage="policy")
    record_veto(pair="ETH/IDR", policy_id="BALANCED", reason="cooldown_active", stage="throttle")
    record_entry("SOL/IDR", "MOMENTUM_HUNTER")
    stats = get_veto_stats()
    assert stats.get("weak_expectancy", 0) >= 1
    assert stats.get("cooldown", 0) >= 1


def test_pipeline_trace():
    record_pipeline_trace(
        pair="ADA/IDR",
        policy_id="BREAKOUT_HUNTER",
        scanner=True,
        enqueue=True,
        dequeue=True,
        validation=True,
        policy_pass=False,
        approved=False,
        veto="exploration_breakout_reject",
    )


def test_pipeline_trace_commit_pass_split(caplog, monkeypatch):
    import logging

    import config

    monkeypatch.setattr(config, "SHADOW_VERBOSE_TRACE", True, raising=False)
    with caplog.at_level(logging.INFO):
        record_pipeline_trace(
            pair="SOL/USDT",
            policy_id="MOMENTUM_HUNTER",
            policy_pass=True,
            throttle_pass=True,
            governance_pass=True,
            capital_pass=True,
            commit_pass=False,
            final_commit=False,
            commit_reason="cooldown_after_loss_pair_strategy",
            reject_reason="cooldown_after_loss_pair_strategy",
            approved=False,
        )
    line = next(r.message for r in caplog.records if "[ENTRY_PIPELINE]" in r.message)
    assert "governance_pass=True" in line
    assert "commit_pass=False" in line
    assert "commit_reason=cooldown_after_loss_pair_strategy" in line


def test_cycle_summary():
    begin_cycle(99)
    record_candidate("XRP/IDR")
    record_veto(pair="XRP/IDR", policy_id="ADAPTIVE_ML", reason="soft_size_below_floor", stage="trace")
    summary = emit_cycle_summary(99)
    assert "veto_distribution" in summary
    assert "frequency" in summary
    assert summary["frequency"]["candidates_this_cycle"] >= 1


def test_adaptive_threshold_disabled_by_default():
    adjusted, was_adjusted, reason = compute_adaptive_threshold(3.8, queue_healthy=True, entries_last_n_cycles=0)
    assert not was_adjusted
    assert adjusted == 3.8
    assert reason == "disabled"


def test_adaptive_threshold_with_env(monkeypatch):
    import config

    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_THRESHOLD", True)
    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_THRESHOLD_MAX_REDUCTION", 0.4)
    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_THRESHOLD_FLOOR", 3.0)
    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_LOW_ENTRY_CYCLES", 5)

    adjusted, was_adjusted, reason = compute_adaptive_threshold(
        3.8, queue_healthy=True, entries_last_n_cycles=1, cycle=10
    )
    assert was_adjusted
    assert adjusted == pytest.approx(3.4)
    assert reason == "low_entry_frequency"


def test_adaptive_threshold_respects_floor(monkeypatch):
    import config

    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_THRESHOLD", True)
    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_THRESHOLD_MAX_REDUCTION", 2.0)
    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_THRESHOLD_FLOOR", 3.0)
    monkeypatch.setattr(config, "SHADOW_ADAPTIVE_LOW_ENTRY_CYCLES", 5)

    adjusted, _, _ = compute_adaptive_threshold(
        3.2, queue_healthy=True, entries_last_n_cycles=0
    )
    assert adjusted >= 3.0
