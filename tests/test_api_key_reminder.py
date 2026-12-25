"""Multi-exchange API key expiry reminder tests."""

from __future__ import annotations

from datetime import datetime, timezone

import config
from core.ops import api_key_reminder as rem


def test_ascendex_365_day_snapshot(monkeypatch):
    created = datetime(2026, 6, 21, 6, 27, 2, tzinfo=timezone.utc).timestamp()
    now = created + 86400.0
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_REMINDER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_CREATED_AT", "2026-06-21T06:27:02", raising=False)
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_EXPIRY_DAYS", 365, raising=False)
    snap = rem.snapshot_for(next(s for s in rem.SPECS if s.exchange_id == "ascendex"), now=now)
    assert snap["active"] is True
    assert snap["days_remaining"] == 364


def test_binance_estimated_flag(monkeypatch):
    monkeypatch.setattr(config, "BINANCE_API_KEY_REMINDER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BINANCE_API_KEY_CREATED_AT", "2026-06-18T00:00:00", raising=False)
    monkeypatch.setattr(config, "BINANCE_API_KEY_EXPIRY_DAYS", 90, raising=False)
    monkeypatch.setattr(config, "BINANCE_API_KEY_EXPIRY_ESTIMATED", True, raising=False)
    snap = rem.snapshot_for(next(s for s in rem.SPECS if s.exchange_id == "binance"), now=datetime(2026, 6, 20, tzinfo=timezone.utc).timestamp())
    assert snap["estimated_expiry"] is True
    assert snap["days_remaining"] <= 90


def test_all_snapshots_includes_three_exchanges(monkeypatch):
    monkeypatch.setattr(config, "BYBIT_API_KEY_CREATED_AT", "2026-06-18T20:28:04", raising=False)
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_CREATED_AT", "2026-06-21T06:27:02", raising=False)
    monkeypatch.setattr(config, "BINANCE_API_KEY_CREATED_AT", "2026-06-18T00:00:00", raising=False)
    all_s = rem.all_snapshots(now=datetime(2026, 6, 22, tzinfo=timezone.utc).timestamp())
    assert "bybit" in all_s["items"]
    assert "ascendex" in all_s["items"]
    assert "binance" in all_s["items"]
    assert all_s["worst"] is not None


def test_dashboard_alerts_mentions_exchange(monkeypatch):
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_REMINDER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_EXPIRES_AT", "2026-07-01 00:00:00", raising=False)
    alerts = rem.dashboard_alerts(now=datetime(2026, 6, 20, tzinfo=timezone.utc).timestamp())
    assert any("AscendEX" in a for a in alerts)
