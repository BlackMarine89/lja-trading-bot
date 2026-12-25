"""Tests for UPS power guard (pmset parsing + transitions)."""

from __future__ import annotations

import json
import os
import tempfile

import config
from core.ops import ups_power_guard as guard


def test_parse_ac():
    src, raw = guard.parse_pmset_line("Now drawing from 'AC Power'")
    assert src == "ac"
    assert "AC" in raw


def test_parse_battery():
    src, _ = guard.parse_pmset_line("Now drawing from 'Battery Power'")
    assert src == "battery"


def test_parse_ups_name():
    src, _ = guard.parse_pmset_line("Now drawing from 'UPS Battery'")
    assert src == "battery"


def test_transition_ac_to_battery_arms(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        state_path = os.path.join(tmp, "ups.json")
        monkeypatch.setattr(config, "UPS_POWER_GUARD_ENABLED", True)
        monkeypatch.setattr(config, "UPS_POWER_ARM_EXCHANGE_SLTP", True)
        monkeypatch.setattr(config, "UPS_POWER_STATE_PATH", state_path)
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump({"source": "ac", "raw": "AC"}, fh)

        calls: list[str] = []

        def fake_read():
            return "battery", "Battery Power"

        def fake_arm(**_kw):
            calls.append("arm")
            return {"ok": True, "armed": 2, "failed": 0, "skipped": 0}

        monkeypatch.setattr(guard, "read_power_source", fake_read)
        monkeypatch.setattr(guard, "_notify", lambda _m: None)

        import core.exchange.bybit_exchange_sltp as sltp

        monkeypatch.setattr(sltp, "exchange_sltp_status", lambda: {"armed": False})
        monkeypatch.setattr(sltp, "arm_exchange_sltp", fake_arm)
        monkeypatch.setattr(sltp, "format_arm_result_message", lambda r: str(r))

        out = guard.tick_ups_power_guard()
        assert out.get("transition") == "ac->battery"
        assert calls == ["arm"]


def test_transition_battery_to_ac_notifies(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        state_path = os.path.join(tmp, "ups.json")
        monkeypatch.setattr(config, "UPS_POWER_GUARD_ENABLED", True)
        monkeypatch.setattr(config, "UPS_POWER_STATE_PATH", state_path)
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump({"source": "battery"}, fh)

        msgs: list[str] = []
        monkeypatch.setattr(guard, "read_power_source", lambda: ("ac", "AC Power"))
        monkeypatch.setattr(guard, "_notify", lambda m: msgs.append(m))

        out = guard.tick_ups_power_guard()
        assert out.get("transition") == "battery->ac"
        assert msgs and "disarm" in msgs[0].lower()
