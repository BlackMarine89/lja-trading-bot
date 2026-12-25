"""Low-liquidity WIB session entry gate."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import config
from core.risk import low_liq_session_gate as gate


def test_blocks_during_03_wib(monkeypatch):
    monkeypatch.setattr(config, "LOW_LIQ_SESSION_GATE_ENABLED", True)
    monkeypatch.setattr(config, "LOW_LIQ_SESSION_START_WIB", 2)
    monkeypatch.setattr(config, "LOW_LIQ_SESSION_END_WIB", 5)
    monkeypatch.setattr(config, "LOW_LIQ_SESSION_END_MINUTE_WIB", 30)
    tz = ZoneInfo("Asia/Jakarta")
    ts = datetime(2026, 7, 2, 3, 15, tzinfo=tz).timestamp()
    blocked, reason = gate.low_liq_session_blocks_entry(now=ts)
    assert blocked is True
    assert "LOW_LIQUIDITY_SESSION_BLOCK" in reason


def test_allows_outside_window(monkeypatch):
    monkeypatch.setattr(config, "LOW_LIQ_SESSION_GATE_ENABLED", True)
    tz = ZoneInfo("Asia/Jakarta")
    ts = datetime(2026, 7, 2, 6, 0, tzinfo=tz).timestamp()
    blocked, reason = gate.low_liq_session_blocks_entry(now=ts)
    assert blocked is False
    assert reason == ""


def test_includes_end_boundary_0530(monkeypatch):
    monkeypatch.setattr(config, "LOW_LIQ_SESSION_GATE_ENABLED", True)
    tz = ZoneInfo("Asia/Jakarta")
    ts = datetime(2026, 7, 2, 5, 30, tzinfo=tz).timestamp()
    assert gate.low_liq_session_active(now=ts) is True
    ts_after = datetime(2026, 7, 2, 5, 31, tzinfo=tz).timestamp()
    assert gate.low_liq_session_active(now=ts_after) is False
