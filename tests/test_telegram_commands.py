"""Tests for Telegram command parsing."""

from __future__ import annotations

import config
from core.ops import telegram_commands as tc


def test_command_text():
    assert tc._command_text({"text": "/report"}) == "/report"
    assert tc._command_text({"text": "/status@JarvisTradingBybit_bot"}) == "/status"
    assert tc._command_text({"text": "hello"}) == ""


def test_allowed_chat(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "123456789")
    assert tc._allowed_chat(123456789) is True
    assert tc._allowed_chat("123456789") is True
    assert tc._allowed_chat(999) is False


def test_format_positions_empty():
    assert "Tidak ada" in tc.format_positions_report([])
