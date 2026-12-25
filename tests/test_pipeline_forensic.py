"""Pipeline forensic counters — telemetry only."""

from __future__ import annotations

import logging

from core.ml import pipeline_forensic as pf


def test_reset_and_record_cycle():
    pf.reset_cycle()
    pf.record_scanner_candidate(3)
    pf.record_enqueue_success()
    pf.record_dequeue_processed()
    pf.record_would_enter()
    pf.record_commit_attempt()
    pf.record_commit_success()
    snap = pf.get_snapshot()
    assert snap["scanner_candidates"] == 3
    assert snap["enqueue_success"] == 1
    assert snap["commit_success"] == 1


def test_classify_commit_reject():
    pf.reset_cycle()
    pf.record_commit_fail("governance:policy_position_cap")
    pf.classify_commit_reject("governance:policy_position_cap")
    snap = pf.get_snapshot()
    assert snap["governance_veto"] == 1
    assert snap["policy_full_skip"] == 1

    pf.reset_cycle()
    pf.record_commit_fail("governance:shadow_total_cap")
    pf.classify_commit_reject("governance:shadow_total_cap")
    snap2 = pf.get_snapshot()
    assert snap2["governance_veto"] == 1
    assert snap2["policy_full_skip"] == 0

    pf.reset_cycle()
    pf.record_commit_fail("shadow_total_cap")
    pf.classify_commit_reject("shadow_total_cap")
    assert pf.get_snapshot()["capacity_block"] == 1


def test_commit_attempt_saved_and_policy_cap_forensic(caplog):
    pf.reset_cycle()
    pf.record_policy_full_skip()
    pf.record_commit_attempt_saved()
    pf.record_commit_attempt()
    with caplog.at_level(logging.INFO):
        pf.emit_policy_cap_forensic(200)
    line = next(r.message for r in caplog.records if "[POLICY_CAP_FORENSIC]" in r.message)
    assert "cycle=200" in line
    assert "policy_full_skips=1" in line
    assert "commit_attempt_saved=1" in line
    assert "commit_attempt_actual=1" in line


def test_emit_pipeline_forensic_format(caplog):
    pf.reset_cycle()
    pf.record_scanner_candidate(2)
    pf.record_enqueue_success()
    with caplog.at_level(logging.INFO):
        pf.emit_pipeline_forensic(100, force=True)
    line = next(r.message for r in caplog.records if "[PIPELINE_FORENSIC]" in r.message)
    assert "cycle=100" in line
    assert "scanner=2" in line
    assert "enqueue=1" in line
