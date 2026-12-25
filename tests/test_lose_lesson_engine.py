"""Tests for lose lesson engine."""

from __future__ import annotations

import json

import pytest

import config
from core.ml import lose_lesson_engine as lle
from core.ml import trade_lesson_shared as tls


@pytest.fixture
def lesson_paths(tmp_path, monkeypatch):
    ml = tmp_path / "ml"
    ml.mkdir()
    lessons = ml / "lose_lessons.jsonl"
    playbook = ml / "lose_playbook.json"
    monkeypatch.setattr(lle, "_ML_DIR", str(ml))
    monkeypatch.setattr(lle, "_LESSONS_PATH", str(lessons))
    monkeypatch.setattr(lle, "_PLAYBOOK_PATH", str(playbook))
    lle._PLAYBOOK_CACHE = None
    lle._PLAYBOOK_MTIME = 0.0
    lle.reset_dedup_cache()
    monkeypatch.setattr(config, "LOSE_LESSON_ENABLED", True)
    monkeypatch.setattr(config, "LOSE_LESSON_MIN_PATTERN_SAMPLES", 2)
    return lessons, playbook


def test_attribute_loss_trap():
    ctx = {
        "pair": "DOGE/USDT",
        "regime": "CHOPPY",
        "exit_reason": "stop_loss",
        "return_pct": -0.02,
        "hold_s": 600,
        "mfe_pct": 0.005,
        "mae_pct": 0.03,
    }
    entry = {
        "continuation_score": 0.35,
        "predictive_confidence": 0.55,
        "trap_probability": 0.62,
        "execution_quality": 0.4,
    }
    drivers, tags, summary = lle.attribute_loss_drivers(ctx, entry=entry)
    assert "high_trap_entry" in drivers or "elevated_trap_entry" in drivers
    assert "stopped_out" in drivers
    assert "DOGE" in summary


def test_ingest_lose_persists(lesson_paths):
    lessons_path, _ = lesson_paths
    lesson = lle.ingest_lose_lesson(
        {
            "pair": "ETH/USDT",
            "regime": "CHOP",
            "pnl_quote": -5000,
            "return_pct": -0.018,
            "exit_reason": "sl",
            "trap_probability": 0.5,
            "continuation_quality": 0.4,
        },
        source="shadow",
    )
    assert lesson is not None
    with open(lessons_path, encoding="utf-8") as f:
        row = json.loads(f.readline())
    assert row.get("loss_drivers")


def test_backfill_lose_dedup(lesson_paths, monkeypatch):
    data_dir = lesson_paths[0].parent.parent
    trades = data_dir / "trades.jsonl"
    trades.write_text(
        json.dumps(
            {
                "trade_id": "live-loss-1",
                "pair": "X/USDT",
                "pnl_quote": -100,
                "pnl_pct": -1.2,
                "regime": "CHOP",
                "result": "loss",
                "exit_reason": "stop_loss",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tls, "_TRADES_JSONL", str(trades))

    stats = lle.backfill_lose_lessons(
        include_shadow_store=False,
        include_shadow_ledger=False,
        rebuild_playbook=True,
    )
    assert stats["ingested"] == 1
    stats2 = lle.backfill_lose_lessons(
        include_shadow_store=False,
        include_shadow_ledger=False,
    )
    assert stats2["skipped_duplicate"] >= 1


def test_lose_playbook_penalty(lesson_paths):
    base = {
        "regime": "CHOPPY",
        "pnl_quote": -8000,
        "return_pct": -0.025,
        "exit_reason": "stop_loss",
        "continuation_quality": 0.32,
        "predictive_score": 0.5,
        "trap_probability": 0.58,
        "btc_bias": "neutral",
    }
    lle.ingest_lose_lesson({**base, "pair": "A/USDT"}, source="shadow")
    lle.ingest_lose_lesson({**base, "pair": "B/USDT"}, source="shadow")
    match = lle.evaluate_lose_playbook_match(
        pair="C/USDT",
        regime="CHOPPY",
        setup_type="continuation",
        entry_context={
            "continuation_score": 0.32,
            "predictive_confidence": 0.5,
            "trap_probability": 0.58,
        },
    )
    assert match["penalty"] > 0
    assert match["adjustment"] < 0
