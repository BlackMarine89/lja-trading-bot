"""Tests for Hard Stop Forensic Engine."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

import config
from core.forensics.hard_stop_causes import CAUSE_WEIGHTS, pick_primary_cause
from core.forensics.hard_stop_classifier import classify_hard_stop, is_hard_stop_forensic_reason
from core.forensics import hard_stop_forensic_engine as engine


def test_is_hard_stop_forensic_reason_variants():
    assert is_hard_stop_forensic_reason("HARD STOP LOSS")
    assert is_hard_stop_forensic_reason("HARD_STOP_LOSS")
    assert is_hard_stop_forensic_reason("STOP_LOSS")
    assert is_hard_stop_forensic_reason("EMERGENCY_STOP")
    assert not is_hard_stop_forensic_reason("TRAILING_STOP")
    assert not is_hard_stop_forensic_reason("TAKE_PROFIT")


def test_pick_primary_cause():
    scores = {"REENTRY_AFTER_LOSS": 50.0, "BTC_WEAKNESS": 30.0}
    primary, conf = pick_primary_cause(scores)
    assert primary == "REENTRY_AFTER_LOSS"
    assert conf == pytest.approx(50 / 80, rel=1e-3)


def test_classify_reentry_after_loss(monkeypatch: pytest.MonkeyPatch, tmp_path):
    import core.risk.hard_stop_pair_gate as hs

    monkeypatch.setattr(hs, "_STATE_PATH", tmp_path / "gate.json")
    hs.record_hard_stop_close("W/USDT", "HARD STOP LOSS")

    pos = SimpleNamespace(
        pair="W/USDT",
        entry_price=1.0,
        exit_price=0.95,
        opened_at=time.time() - 120,
        closed_at=time.time(),
        exit_reason="HARD STOP LOSS",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING_VOLATILE",
        signal_score=58,
        final_score=0.55,
        continuation_quality=0.4,
        vol_ratio=2.1,
        peak_profit_pct=0.001,
        btc_bias="bearish",
        atr=0.03,
        continuation_exhausted=True,
        feature_payload={"consensus_score": 52},
    )
    rec = {
        "pair": "W/USDT",
        "exit_reason": "HARD STOP LOSS",
        "pnl_quote": -2.5,
        "hold_minutes": 45,
        "opened_at": pos.opened_at,
        "max_profit_pct": 0.1,
    }
    out = classify_hard_stop(pos, rec)
    assert out["primary_cause"] in CAUSE_WEIGHTS or out["primary_cause"] == "UNKNOWN"
    assert out["confidence"] >= 0
    assert isinstance(out["forensic_causes"], list)


def test_record_and_defense(monkeypatch: pytest.MonkeyPatch, tmp_path):
    jsonl = tmp_path / "forensics.jsonl"
    state = tmp_path / "state.json"
    daily = tmp_path / "daily.json"
    monkeypatch.setattr(engine, "_FORENSIC_JSONL", jsonl)
    monkeypatch.setattr(engine, "_STATE_PATH", state)
    monkeypatch.setattr(engine, "_DAILY_REPORT_PATH", daily)
    monkeypatch.setattr(config, "HARD_STOP_FORENSIC_ENABLED", True)
    monkeypatch.setattr(config, "HARD_STOP_FORENSIC_DOMINANCE_PCT", 25.0)

    pos = SimpleNamespace(
        pair="SUI/USDT",
        entry_price=2.0,
        exit_price=1.9,
        opened_at=time.time() - 60,
        closed_at=time.time(),
        exit_reason="HARD STOP LOSS",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING_VOLATILE",
        signal_score=50,
        final_score=0.5,
        continuation_quality=0.3,
        vol_ratio=1.0,
        peak_profit_pct=0.0,
        btc_bias="neutral",
        atr=0.04,
        continuation_exhausted=False,
        feature_payload={},
    )
    rec = {
        "pair": "SUI/USDT",
        "strategy": "CONSENSUS_CONT",
        "regime": "TRENDING_VOLATILE",
        "exit_reason": "HARD STOP LOSS",
        "pnl_quote": -3.0,
        "hold_minutes": 20,
        "opened_at": pos.opened_at,
    }

    for _ in range(4):
        engine.record_hard_stop_forensic(pos, rec)

    assert jsonl.is_file()
    lines = jsonl.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 4
    row = json.loads(lines[-1])
    assert row["pair"] == "SUI/USDT"
    assert "primary_cause" in row
    assert state.is_file()
    payload = engine.build_dashboard_payload()
    assert payload["enabled"] is True
    assert payload["records_total"] == 4
