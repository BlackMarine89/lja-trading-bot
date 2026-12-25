"""Tests for WIB session clock."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from core.ops import wib_trading_session as wib


@pytest.fixture(autouse=True)
def _enable_session(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(wib.config, "WIB_SESSION_CLOCK_ENABLED", True)
    monkeypatch.setattr(wib.config, "WIB_SESSION_AGGRESSIVE_SCORE_DELTA", -0.20)
    monkeypatch.setattr(wib.config, "WIB_SESSION_CONSERVATIVE_SCORE_DELTA", 0.30)
    monkeypatch.setattr(wib.config, "WIB_SESSION_DANGEROUS_SCORE_DELTA", 0.25)
    monkeypatch.setattr(wib.config, "WIB_SESSION_WEEKEND_SCORE_DELTA", 0.15)
    monkeypatch.setattr(wib.config, "WIB_SESSION_WEEKEND_TIGHTEN", True)


def test_aggressive_prime_time():
    tz = ZoneInfo("Asia/Jakarta")
    # 23:00 — aggressive, outside US-open dangerous window
    ts = datetime(2026, 6, 16, 23, 0, tzinfo=tz).timestamp()
    snap = wib.session_snapshot(now=ts)
    assert snap["mode"] == "aggressive"
    assert snap["dangerous_window"] is False
    delta, _ = wib.entry_score_threshold_delta(now=ts)
    assert delta < 0


def test_conservative_dead_zone():
    tz = ZoneInfo("Asia/Jakarta")
    ts = datetime(2026, 6, 17, 4, 30, tzinfo=tz).timestamp()
    snap = wib.session_snapshot(now=ts)
    assert snap["mode"] == "conservative"
    delta, _ = wib.entry_score_threshold_delta(now=ts)
    assert delta > 0.2


def test_dangerous_window_overridden_during_aggressive(monkeypatch: pytest.MonkeyPatch):
    tz = ZoneInfo("Asia/Jakarta")
    ts = datetime(2026, 6, 17, 20, 15, tzinfo=tz).timestamp()
    monkeypatch.setattr(wib.config, "WIB_SESSION_DANGEROUS_OVERRIDE_IN_AGGRESSIVE", True)
    snap = wib.session_snapshot(now=ts)
    assert snap["mode"] == "aggressive"
    assert snap["dangerous_window"] is True
    delta, detail = wib.entry_score_threshold_delta(now=ts)
    assert detail.get("dangerous_overridden") is True
    assert detail.get("dangerous_delta") == 0.0
    assert delta < -0.15


def test_session_execution_readiness_aggressive(monkeypatch: pytest.MonkeyPatch):
    tz = ZoneInfo("Asia/Jakarta")
    ts = datetime(2026, 6, 17, 21, 0, tzinfo=tz).timestamp()
    ready = wib.session_execution_readiness(now=ts)
    assert ready["enabled"] is True
    assert ready["mode"] == "aggressive"
    assert ready["min_exec_conf_delta"] < 0
    assert ready["top_n_boost"] >= 1


def test_discovery_mult_only_aggressive(monkeypatch: pytest.MonkeyPatch):
    tz = ZoneInfo("Asia/Jakarta")
    agg_ts = datetime(2026, 6, 17, 21, 0, tzinfo=tz).timestamp()
    con_ts = datetime(2026, 6, 17, 4, 0, tzinfo=tz).timestamp()
    monkeypatch.setattr(wib.config, "WIB_SESSION_AGGRESSIVE_DISCOVERY_MULT", 1.2)
    assert wib.discovery_size_mult(now=agg_ts) == 1.2
    assert wib.discovery_size_mult(now=con_ts) == 1.0
