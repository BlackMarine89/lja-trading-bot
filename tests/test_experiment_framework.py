"""Tests for Jarvis Experiment Framework."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from core.experiments.experiment_metrics import bootstrap_pf, bucket_metrics, compute_experiment_metrics, profit_factor
from core.experiments.experiment_promotion import evaluate_promotion
from core.experiments.experiment_registry import Experiment, ExperimentRegistry, ExperimentStatus
from core.experiments.experiment_runner import (
    build_context,
    evaluate_exp001,
    evaluate_exp004,
    explain_difference,
    register_evaluator,
    run_experiment,
)


def _trace(proceed: bool = True, **extra) -> dict:
    base = {"proceed_to_signal": proceed, "final_edge_score": 0.75, "rr_planned": 1.6, "reject_reason": ""}
    base.update(extra)
    return base


def test_exp001_rejects_low_rr():
    ctx = build_context(
        pair="BTC/USDT",
        price=100.0,
        regime="TRENDING",
        btc_bias="neutral",
        decision_trace=_trace(rr_planned=1.2),
    )
    d = evaluate_exp001(ctx)
    assert d.action == "REJECT"
    assert "rr_gate" in d.gates_failed[0] or "rr_gate" in d.reason


def test_exp001_accepts_valid_rr():
    ctx = build_context(
        pair="BTC/USDT",
        price=100.0,
        regime="TRENDING",
        btc_bias="neutral",
        decision_trace=_trace(rr_planned=1.8),
    )
    d = evaluate_exp001(ctx)
    assert d.action == "BUY"


def test_exp004_blocks_consensus():
    ctx = build_context(
        pair="ETH/USDT",
        price=50.0,
        regime="TRENDING",
        btc_bias="bullish",
        decision_trace=_trace(strategy="CONSENSUS_CONT"),
    )
    d = evaluate_exp004(ctx)
    assert d.action == "REJECT"
    assert "consensus" in d.reason.lower()


def test_explain_difference_not_boolean():
    ctx = build_context(
        pair="SOL/USDT",
        price=10.0,
        regime="TRENDING",
        btc_bias="neutral",
        decision_trace=_trace(proceed=False, reject_reason="live_score_low"),
    )
    from core.experiments.experiment_runner import ExperimentDecision

    exp = ExperimentDecision(action="BUY", reason="breakout_pass", score=0.8, confidence=0.8)
    text = explain_difference("REJECT", exp, ctx)
    assert "Experiment BUY vs Current REJECT" in text
    assert "live_score_low" in text


def test_registry_enable_disable(tmp_path: Path):
    reg_path = tmp_path / "registry.json"
    reg = ExperimentRegistry(path=reg_path)
    assert len(reg.list_all()) >= 5
    reg.enable("EXP-001", False)
    assert reg.get("EXP-001").enabled is False
    reg.enable("EXP-001", True)


def test_profit_factor_and_bootstrap():
    trades = [
        {"pnl_pct": 1.0, "pnl_quote": 10},
        {"pnl_pct": -0.5, "pnl_quote": -5},
        {"pnl_pct": 0.8, "pnl_quote": 8},
    ] * 6
    assert profit_factor(trades) > 1.0
    boot = bootstrap_pf(trades)
    assert "p50" in boot


def test_promotion_not_eligible_without_trades():
    exp = Experiment(id="EXP-TEST", name="T", description="d")
    metrics = compute_experiment_metrics([])
    with mock.patch("core.experiments.experiment_promotion._cfg") as cfg:
        cfg.side_effect = lambda k, d: True if k == "ENABLE_PROMOTION" else d
        verdict = evaluate_promotion(exp, metrics)
    assert verdict["eligible"] is False


def test_register_custom_evaluator():
    def custom(ctx):
        from core.experiments.experiment_runner import ExperimentDecision

        return ExperimentDecision(action="REJECT", reason="custom_block")

    register_evaluator("EXP-CUSTOM", custom)
    ctx = build_context(
        pair="X/USDT",
        price=1.0,
        regime="TRENDING",
        btc_bias="neutral",
        decision_trace=_trace(),
    )
    d = run_experiment("EXP-CUSTOM", ctx)
    assert d.action == "REJECT"
    assert d.reason == "custom_block"
