"""Bybit API key expiry reminder tests."""

from __future__ import annotations

from datetime import datetime, timezone

import config
from core.ops import api_key_reminder as akr
from core.ops import bybit_api_key_reminder as rem


def test_snapshot_days_remaining(monkeypatch):
    created = datetime(2026, 6, 18, 20, 28, 4, tzinfo=timezone.utc).timestamp()
    now = created + 86400.0  # 1 day later
    monkeypatch.setattr(config, "BYBIT_API_KEY_REMINDER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY_CREATED_AT", "2026-06-18 20:28:04", raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY_EXPIRY_DAYS", 90, raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY_LABEL", "JarvisTradingbybit", raising=False)
    snap = rem.snapshot(now=now)
    assert snap["active"] is True
    assert snap["days_remaining"] == 89


def test_dashboard_alert_within_30_days(monkeypatch):
    monkeypatch.setattr(config, "BYBIT_API_KEY_REMINDER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY_EXPIRES_AT", "2026-07-01 00:00:00", raising=False)
    alerts = rem.dashboard_alerts(now=datetime(2026, 6, 20, tzinfo=timezone.utc).timestamp())
    assert alerts
    assert "expires in" in alerts[0].lower()


def test_telegram_threshold_once(monkeypatch, tmp_path):
    monkeypatch.setattr(akr, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(config, "BYBIT_API_KEY_REMINDER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "ASCENDEX_API_KEY_REMINDER_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "BINANCE_API_KEY_REMINDER_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY_EXPIRES_AT", "2026-06-30 00:00:00", raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY_REMINDER_DAYS", "14,7,3,1", raising=False)
    sent: list[str] = []

    def _fake_send(text: str, **kw):
        sent.append(text)
        return True

    monkeypatch.setattr("core.ops.telegram_notifier.send_telegram_message", _fake_send)
    now = datetime(2026, 6, 20, tzinfo=timezone.utc).timestamp()
    akr.maybe_notify_telegram(cycle=1, now=now)
    assert len(sent) == 1
    assert "10 day" in sent[0]
    akr.maybe_notify_telegram(cycle=2, now=now)
    assert len(sent) == 1
