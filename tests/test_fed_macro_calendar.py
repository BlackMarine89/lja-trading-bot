"""Tests for Fed / FOMC macro event calendar."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.ops import fed_macro_calendar as fed


@pytest.fixture(autouse=True)
def _enable_fed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    sched = {
        "events": [
            {
                "id": "fomc-test",
                "label": "Test FOMC",
                "at_et": "2026-06-17T14:00:00",
                "pre_min": 45,
                "post_min": 90,
            }
        ]
    }
    p = tmp_path / "fed.json"
    p.write_text(json.dumps(sched), encoding="utf-8")
    monkeypatch.setattr(fed.config, "FED_MACRO_CALENDAR_ENABLED", True)
    monkeypatch.setattr(fed.config, "FED_MACRO_SCHEDULE_PATH", str(p))
    monkeypatch.setattr(fed.config, "FED_MACRO_SCORE_DELTA", 0.35)
    monkeypatch.setattr(fed.config, "FED_MACRO_BLOCK_NEW_ENTRIES", False)
    monkeypatch.setattr(fed.config, "FED_MACRO_WARN_BEFORE_MIN", 180)


def _announce_ts() -> float:
    dt = datetime(2026, 6, 17, 14, 0, tzinfo=ZoneInfo("America/New_York"))
    return dt.astimezone(ZoneInfo("Asia/Jakarta")).timestamp()


def test_announce_converts_to_wib_same_day_early_morning():
    # 14:00 ET Jun 17 (EDT) → 01:00 WIB Jun 18
    ts = _announce_ts()
    wib = datetime.fromtimestamp(ts, tz=ZoneInfo("Asia/Jakarta"))
    assert wib.day == 18
    assert wib.hour == 1


def test_pre_window_active():
    announce = _announce_ts()
    pre_ts = announce - 30 * 60  # 30 min before
    win = fed.active_macro_window(now=pre_ts)
    assert win["active"] is True
    assert win["phase"] == "pre"
    delta, _ = fed.entry_score_threshold_delta(now=pre_ts)
    assert delta == pytest.approx(0.35)


def test_outside_window_idle():
    announce = _announce_ts()
    idle_ts = announce - 4 * 3600
    win = fed.active_macro_window(now=idle_ts)
    assert win["active"] is False
    assert win["phase"] == "idle"


def test_upcoming_warning_within_three_hours():
    announce = _announce_ts()
    ts = announce - 2 * 3600
    win = fed.active_macro_window(now=ts)
    assert win["upcoming"] is True
    assert win["phase"] == "upcoming"


def test_block_entries_when_configured(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fed.config, "FED_MACRO_BLOCK_NEW_ENTRIES", True)
    announce = _announce_ts()
    blocked, reason = fed.entries_blocked(now=announce - 600)
    assert blocked is True
    assert "fed_macro" in reason


def test_outcome_bearish_after_hold_hawkish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(fed.config, "FED_MACRO_AUTO_FETCH_ENABLED", False)
    outcomes = {
        "outcomes": {
            "fomc-test": {
                "announce_et": "2026-06-17T14:00:00",
                "action": "hold",
                "guidance": "hawkish",
                "crypto_bias": "bearish",
                "reaction_hours": 48,
            }
        }
    }
    op = tmp_path / "outcomes.json"
    op.write_text(json.dumps(outcomes), encoding="utf-8")
    monkeypatch.setattr(fed.config, "FED_MACRO_OUTCOME_BIAS_ENABLED", True)
    monkeypatch.setattr(fed.config, "FED_MACRO_OUTCOMES_PATH", str(op))
    monkeypatch.setattr(fed.config, "FED_MACRO_BEARISH_SCORE_DELTA", 0.25)
    announce = _announce_ts()
    post_ts = announce + 3600
    bias = fed.active_outcome_bias(now=post_ts)
    assert bias["active"] is True
    assert bias["crypto_bias"] == "bearish"
    delta, detail = fed.entry_score_threshold_delta(now=post_ts)
    assert delta >= 0.25


def test_outcome_cut_bullish_easier_entries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(fed.config, "FED_MACRO_AUTO_FETCH_ENABLED", False)
    outcomes = {
        "outcomes": {
            "fomc-cut": {
                "announce_et": "2026-06-17T14:00:00",
                "action": "cut",
                "bps_change": -25,
                "crypto_bias": "bullish",
                "reaction_hours": 48,
            }
        }
    }
    op = tmp_path / "outcomes.json"
    op.write_text(json.dumps(outcomes), encoding="utf-8")
    monkeypatch.setattr(fed.config, "FED_MACRO_OUTCOME_BIAS_ENABLED", True)
    monkeypatch.setattr(fed.config, "FED_MACRO_OUTCOMES_PATH", str(op))
    announce = _announce_ts()
    bias = fed.active_outcome_bias(now=announce + 7200)
    assert bias["crypto_bias"] == "bullish"
    delta, _ = fed.entry_score_threshold_delta(now=announce + 7200)
    assert delta < 0
