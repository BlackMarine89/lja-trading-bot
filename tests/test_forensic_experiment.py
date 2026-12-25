"""Forensic experiment gates — entry block + A/B arms."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.ops import forensic_experiment as fe


@pytest.fixture()
def exp_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "forensic_experiment.json"
    monkeypatch.setattr(fe, "_STATE_PATH", path)
    monkeypatch.setattr(fe, "_LOG_PATH", tmp_path / "forensic_experiment.jsonl")
    monkeypatch.setattr(fe, "_trade_target", lambda: 50)
    monkeypatch.setattr(fe, "_arm_split", lambda: 25)
    st = fe.start_experiment(note="test")
    return st, path


def test_block_consensus_volatile(exp_state):
    st, _ = exp_state
    assert st["active"] is True
    ok, reason, arm = fe.check_live_entry_allowed("CONSENSUS_CONT", "TRENDING_VOLATILE")
    assert ok is False
    assert "consensus_volatile" in reason
    assert arm == "trend_only"


def test_trend_only_arm_blocks_consensus(exp_state):
    fe.check_live_entry_allowed("CONSENSUS_CONT", "TRENDING")
    ok, reason, arm = fe.check_live_entry_allowed("CONSENSUS_CONT", "TRENDING")
    assert ok is False
    assert "trend_only" in reason


def test_trend_strategy_allowed(exp_state):
    ok, reason, arm = fe.check_live_entry_allowed("TREND", "TRENDING_VOLATILE")
    assert ok is True
    assert reason == ""
    assert arm == "trend_only"


def test_second_arm_allows_consensus_non_volatile(exp_state):
    st, _ = exp_state
    st["total_closes"] = 25
    fe.save_state(st)
    ok, reason, arm = fe.check_live_entry_allowed("CONSENSUS_CONT", "TRENDING")
    assert ok is True
    assert arm == "trend_plus_consensus"


def test_record_close_completes_at_target(exp_state):
    st, _ = exp_state
    for i in range(50):
        st = fe.record_experiment_close(
            {
                "result": "win" if i % 2 == 0 else "loss",
                "pnl_quote": 0.1 if i % 2 == 0 else -0.1,
                "strategy": "TREND" if i < 25 else "CONSENSUS_CONT",
                "experiment_arm": "trend_only" if i < 25 else "trend_plus_consensus",
                "counts_toward_strategy_learning": True,
            }
        )
    assert st["completed"] is True
    assert st["active"] is False
    s = fe.summary(st)
    assert s["trend_only"]["n"] == 25
    assert s["trend_plus_consensus"]["n"] == 25


def test_stop_experiment_restores_consensus(exp_state):
    st, _ = exp_state
    fe.stop_experiment(note="test stop")
    assert fe.experiment_running() is False
    ok, reason, arm = fe.check_live_entry_allowed("CONSENSUS_CONT", "TRENDING")
    assert ok is True
    assert reason == ""
    assert arm == ""
