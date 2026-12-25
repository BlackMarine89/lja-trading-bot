"""Tests for hard-stop repeat offender pair gate."""

from __future__ import annotations

import json
import time

import pytest

from core.risk import hard_stop_pair_gate as gate


@pytest.fixture()
def gate_on(monkeypatch: pytest.MonkeyPatch, tmp_path):
    state_path = tmp_path / "hard_stop_pair_gate.json"
    hist_path = tmp_path / "trade_history.json"
    monkeypatch.setattr(gate, "_STATE_PATH", state_path)
    monkeypatch.setattr(gate.config, "HARD_STOP_PAIR_COOLDOWN_ENABLED", True)
    monkeypatch.setattr(gate.config, "HARD_STOP_PAIR_COOLDOWN_COUNT", 1)
    monkeypatch.setattr(gate.config, "HARD_STOP_PAIR_COOLDOWN_HOURS", 24)
    return {"state_path": state_path, "hist_path": hist_path}


@pytest.fixture()
def gate_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "HARD_STOP_PAIR_COOLDOWN_ENABLED", False)


def test_is_hard_stop_reason_matches_variants():
    assert gate.is_hard_stop_reason("HARD_STOP") is True
    assert gate.is_hard_stop_reason("hard_stop_loss") is True
    assert gate.is_hard_stop_reason("HARD STOP LOSS") is True
    assert gate.is_hard_stop_reason("TAKE_PROFIT") is False


def test_single_hard_stop_blocks_entry(gate_on):
    gate.record_hard_stop_close("ORDI/USDT", "HARD_STOP_LOSS")
    blocked, reason = gate.hard_stop_pair_blocks_entry("ORDI/USDT")
    assert blocked is True
    assert "hard_stop_pair_cooldown:1>=1_in_24h" in reason


def test_two_hard_stops_block_entry(gate_on, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "HARD_STOP_PAIR_COOLDOWN_COUNT", 2)
    t0 = time.time()
    monkeypatch.setattr(gate.time, "time", lambda: t0)
    gate.record_hard_stop_close("IO/USDT", "HARD_STOP")
    monkeypatch.setattr(gate.time, "time", lambda: t0 + 300)
    gate.record_hard_stop_close("IO/USDT", "HARD_STOP_LOSS")
    blocked, reason = gate.hard_stop_pair_blocks_entry("IO/USDT")
    assert blocked is True
    assert "hard_stop_pair_cooldown:2>=2_in_24h" in reason


def test_non_hard_stop_close_not_recorded(gate_on):
    gate.record_hard_stop_close("XLM/USDT", "TAKE_PROFIT")
    gate.record_hard_stop_close("XLM/USDT", "TRAILING_STOP")
    blocked, _ = gate.hard_stop_pair_blocks_entry("XLM/USDT")
    assert blocked is False


def test_gate_disabled_allows_entry(gate_off):
    gate.record_hard_stop_close("OP/USDT", "HARD_STOP")
    gate.record_hard_stop_close("OP/USDT", "HARD_STOP")
    blocked, reason = gate.hard_stop_pair_blocks_entry("OP/USDT")
    assert blocked is False
    assert reason == ""


def test_trade_history_counts_hard_stops(gate_on, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate.config, "HARD_STOP_PAIR_COOLDOWN_COUNT", 2)
    now = time.time()
    rows = [
        {
            "pair": "ENSO/USDT",
            "exit_reason": "HARD_STOP_LOSS",
            "closed_at": now - 3600,
        },
        {
            "pair": "ENSO/USDT",
            "exit_reason": "HARD_STOP",
            "closed_at": now - 7200,
        },
    ]
    monkeypatch.setattr(
        "core.persistence.trade_history_json.load_trade_history_json",
        lambda *a, **k: rows,
    )
    blocked, reason = gate.hard_stop_pair_blocks_entry("ENSO/USDT")
    assert blocked is True
    assert "ENSO" not in reason
    assert "2>=2" in reason


def test_old_hard_stops_outside_window_ignored(gate_on):
    st = gate.load_state()
    old_ts = time.time() - (25 * 3600)
    st["stops"] = {
        "ORDI/USDT": [
            {"ts": old_ts, "reason": "HARD_STOP"},
            {"ts": old_ts + 60, "reason": "HARD_STOP"},
        ]
    }
    gate.save_state(st)
    blocked, _ = gate.hard_stop_pair_blocks_entry("ORDI/USDT")
    assert blocked is False


def test_state_persisted_on_record(gate_on):
    gate.record_hard_stop_close("NEAR/USDT", "HARD_STOP_LOSS")
    raw = json.loads(gate_on["state_path"].read_text(encoding="utf-8"))
    assert "NEAR/USDT" in raw["stops"]
    assert len(raw["stops"]["NEAR/USDT"]) == 1
