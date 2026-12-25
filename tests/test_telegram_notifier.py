"""Tests for Telegram notifier (no network)."""

from __future__ import annotations

import urllib.request

import config
from core.ops import telegram_notifier as tg


def test_disabled_without_token(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "123")
    assert tg.telegram_enabled() is False
    assert tg.send_telegram_message("hi") is False


def test_enabled_with_credentials(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "99")
    assert tg.telegram_enabled() is True


def test_format_daily_report():
    text = tg.format_daily_report(
        {
            "date": "2026-06-19",
            "total_trades": 3,
            "wins": 2,
            "win_rate": 66.7,
            "total_pnl_quote": 1.25,
            "total_pnl_pct": 0.12,
            "strategies": {
                "CONSENSUS": {"trades": 2, "win_rate": 50.0, "pnl_quote": 0.5},
            },
        }
    )
    assert "Daily Report" in text
    assert "1.25" in text


def test_notify_entry_respects_flag(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "99")
    monkeypatch.setattr(config, "TELEGRAM_NOTIFY_TRADE_ENTRY", False)
    called = []

    def _fake_send(text: str, **kwargs):
        called.append(text)
        return True

    monkeypatch.setattr(tg, "send_telegram_message", _fake_send)
    tg.notify_trade_entry(pair="BTC/USDT", alloc_usdt=50)
    assert called == []


def test_critical_dedup(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_ENABLED", True)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "99")
    tg._recent_hashes.clear()
    calls: list[str] = []

    class _Resp:
        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=10):
        calls.append(req.full_url)
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    tg.send_telegram_message("same alert", dedup=True)
    tg.send_telegram_message("same alert", dedup=True)
    assert len(calls) == 1
