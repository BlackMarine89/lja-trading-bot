"""Phase 1 baseline validation — config gates and funnel accounting."""

from __future__ import annotations

import json
import os
import tempfile

import config
from core.ops import phase1_validation as p1


def test_phase1_active_by_default(monkeypatch):
    monkeypatch.setattr(config, "TRADING_VALIDATION_PHASE", "PHASE_1_BASELINE_VALIDATION")
    assert p1.is_phase1_active() is True


def test_shadow_influence_zero_in_phase1(monkeypatch):
    monkeypatch.setattr(config, "TRADING_VALIDATION_PHASE", "PHASE_1_BASELINE_VALIDATION")
    monkeypatch.delenv("SHADOW_LIVE_INFLUENCE_MULT", raising=False)
    monkeypatch.setattr(config, "SHADOW_LIVE_INFLUENCE_MULT", 0.0)
    assert p1.effective_shadow_live_influence_mult() == 0.0
    assert p1.shadow_influences_live() is False


def test_ml_advisory_blend_zero(monkeypatch):
    monkeypatch.setattr(config, "ML_MODE", "ADVISORY_ONLY")
    assert p1.ml_advisory_only() is True
    assert p1.effective_ml_blend_weight() == 0.0


def test_baseline_snapshot_written(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TRADING_VALIDATION_PHASE", "PHASE_1_BASELINE_VALIDATION")
    monkeypatch.setattr(p1, "_BASELINE_PATH", str(tmp_path / "entry_baseline_v1.json"))
    monkeypatch.setattr(p1, "_STATE_PATH", str(tmp_path / "phase1_validation_state.json"))
    snap = p1.ensure_entry_baseline_snapshot(force=True)
    assert snap["id"] == "ENTRY_BASELINE_V1"
    assert "config" in snap
    assert os.path.isfile(str(tmp_path / "entry_baseline_v1.json"))


def test_funnel_conversions():
    totals = {"qualified": 100, "top_n": 20, "blocked": 5, "committed": 40}
    outcomes = {"winning": 25, "losing": 10}
    conv = p1._funnel_conversions(totals, outcomes)
    assert conv["qualified_to_commit_pct"] == 40.0
    assert conv["commit_to_win_pct"] == 62.5
    assert conv["blocked_opportunity_rate_pct"] == 25.0


def test_parse_epoch_ts():
    ts = p1._parse_epoch_ts("2026-06-18 22:56:12")
    assert ts > 1_700_000_000
    assert p1._parse_epoch_ts(1781827757.8) == 1781827757.8
    assert p1._parse_epoch_ts("") == 0.0


def test_hybrid_forensics_log_and_parse(tmp_path, monkeypatch):
    from core.ops import hybrid_gate_forensics as hgf

    log_path = str(tmp_path / "blocks.jsonl")
    summary_path = str(tmp_path / "summary.json")
    monkeypatch.setattr(hgf, "_LOG_PATH", log_path)
    monkeypatch.setattr(hgf, "_SUMMARY_PATH", summary_path)

    hgf.log_hybrid_block(
        pair="CHZ/USDT",
        block_reason="hybrid_price_dev_0.55pct",
        consensus_score=62.5,
        signal_price=0.12,
    )
    rows = hgf._read_jsonl(log_path)
    assert len(rows) == 1
    assert rows[0]["pair"] == "CHZ/USDT"
    assert rows[0]["price_deviation"] == 0.55
    assert rows[0]["consensus_score"] == 62.5

    summary = hgf.load_forensics_summary()
    assert summary["blocked_count"] == 1
