"""Tests for win lesson engine — attribution, persistence, cross-pair match."""

from __future__ import annotations

import json
import os
import tempfile

import pytest

import config
from core.ml import win_lesson_engine as wle


@pytest.fixture
def lesson_paths(tmp_path, monkeypatch):
    ml = tmp_path / "ml"
    ml.mkdir()
    lessons = ml / "win_lessons.jsonl"
    playbook = ml / "win_playbook.json"
    monkeypatch.setattr(wle, "_ML_DIR", str(ml))
    monkeypatch.setattr(wle, "_LESSONS_PATH", str(lessons))
    monkeypatch.setattr(wle, "_PLAYBOOK_PATH", str(playbook))
    wle._PLAYBOOK_CACHE = None
    wle._PLAYBOOK_MTIME = 0.0
    monkeypatch.setattr(config, "WIN_LESSON_ENABLED", True)
    monkeypatch.setattr(config, "WIN_LESSON_MIN_PATTERN_SAMPLES", 2)
    return lessons, playbook


def test_attribute_win_drivers_low_trap_continuation():
    ctx = {
        "pair": "SOL/USDT",
        "regime": "TRENDING_VOLATILE",
        "btc_bias": "bullish",
        "exit_reason": "take_profit",
        "return_pct": 0.032,
        "hold_s": 1800,
        "mfe_pct": 0.04,
        "mae_pct": 0.008,
    }
    entry = {
        "continuation_score": 0.62,
        "predictive_confidence": 0.68,
        "trap_probability": 0.28,
        "execution_quality": 0.6,
        "greenlight_pass": True,
    }
    drivers, tags, summary = wle.attribute_win_drivers(ctx, entry=entry)
    assert "low_trap_risk" in drivers or "acceptable_trap_level" in drivers
    assert "strong_continuation" in drivers
    assert any(t.startswith("regime:") for t in tags)
    assert "SOL" in summary


def test_ingest_win_lesson_persists(lesson_paths):
    lessons_path, playbook_path = lesson_paths
    lesson = wle.ingest_win_lesson(
        {
            "pair": "BTC/USDT",
            "regime": "TRENDING",
            "pnl_quote": 50000,
            "return_pct": 0.025,
            "exit_reason": "tp",
            "continuation_quality": 0.6,
            "predictive_score": 0.65,
            "trap_probability": 0.3,
        },
        source="shadow",
    )
    assert lesson is not None
    assert os.path.isfile(lessons_path)
    with open(lessons_path, encoding="utf-8") as f:
        row = json.loads(f.readline())
    assert row["pair"] == "BTC/USDT"
    assert row["source"] == "shadow"
    assert row.get("win_drivers")

    wle.ingest_win_lesson(
        {
            "pair": "ETH/USDT",
            "regime": "TRENDING",
            "pnl_quote": 30000,
            "return_pct": 0.02,
            "exit_reason": "tp",
            "continuation_quality": 0.6,
            "predictive_score": 0.65,
            "trap_probability": 0.3,
        },
        source="shadow",
    )
    pb = wle.load_playbook(max_age_s=0)
    assert int(pb.get("lesson_count") or 0) >= 2
    assert os.path.isfile(playbook_path)


def test_ingest_skips_loss(lesson_paths):
    out = wle.ingest_win_lesson(
        {"pair": "X/USDT", "pnl_quote": -100, "return_pct": -0.01},
        source="live",
    )
    assert out is None
    lessons_path, _ = lesson_paths
    assert not os.path.isfile(lessons_path) or os.path.getsize(lessons_path) == 0


def test_playbook_match_after_samples(lesson_paths):
    base = {
        "regime": "TRENDING_VOLATILE",
        "pnl_quote": 10000,
        "return_pct": 0.03,
        "exit_reason": "take_profit",
        "continuation_quality": 0.62,
        "predictive_score": 0.7,
        "trap_probability": 0.25,
        "btc_bias": "neutral",
        "greenlight_pass": True,
        "mfe_pct": 0.035,
        "mae_pct": 0.01,
    }
    wle.ingest_win_lesson({**base, "pair": "A/USDT"}, source="shadow")
    wle.ingest_win_lesson({**base, "pair": "B/USDT"}, source="shadow")

    match = wle.evaluate_win_playbook_match(
        pair="C/USDT",
        regime="TRENDING_VOLATILE",
        setup_type="continuation",
        btc_bias="neutral",
        entry_context={
            "continuation_score": 0.62,
            "predictive_confidence": 0.7,
            "trap_probability": 0.25,
            "greenlight_pass": True,
        },
    )
    assert match["pattern_hits"] >= 2
    assert match["adjustment"] > 0


def test_backfill_dedup_and_rebuild(lesson_paths, monkeypatch):
    import json as _json

    lessons_path, playbook_path = lesson_paths
    data_dir = lessons_path.parent.parent
    trades = data_dir / "trades.jsonl"
    trades.write_text(
        _json.dumps(
            {
                "trade_id": "live-1",
                "pair": "BTC/USDT",
                "pnl_quote": 1000,
                "pnl_pct": 2.5,
                "regime": "TRENDING",
                "result": "win",
                "exit_reason": "tp",
                "continuation_quality": 0.6,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(wle, "_TRADES_JSONL", str(trades))
    monkeypatch.setattr(wle, "_SHADOW_LEDGER", str(data_dir / "ml" / "none.jsonl"))

    stats = wle.backfill_win_lessons(
        include_shadow_store=False,
        include_shadow_ledger=False,
        rebuild_playbook=True,
    )
    assert stats["ingested"] == 1
    stats2 = wle.backfill_win_lessons(
        include_shadow_store=False,
        include_shadow_ledger=False,
    )
    assert stats2["skipped_duplicate"] >= 1
    assert stats2["ingested"] == 0
    pb = wle.load_playbook(max_age_s=0)
    assert int(pb.get("lesson_count") or 0) >= 1
