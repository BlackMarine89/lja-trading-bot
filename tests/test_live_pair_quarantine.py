"""Post-loss quarantine — blocks entry, recovery, and wallet adoption after HARD_STOP."""

from __future__ import annotations

import json
import time

import pytest

import config


class _Engine:
    pass


@pytest.fixture()
def gate_env(monkeypatch, tmp_path):
    import core.execution.live_min_notional_gate as gate
    import core.risk.hard_stop_pair_gate as hs

    monkeypatch.setattr(gate, "_COOLDOWN_STATE_PATH", tmp_path / "live_reentry_cooldown.json")
    monkeypatch.setattr(hs, "_STATE_PATH", tmp_path / "hard_stop_pair_gate.json")
    monkeypatch.setattr(hs.config, "HARD_STOP_PAIR_COOLDOWN_ENABLED", True)
    monkeypatch.setattr(hs.config, "HARD_STOP_PAIR_COOLDOWN_COUNT", 1)
    monkeypatch.setattr(
        "core.persistence.trade_history_json.load_trade_history_json",
        lambda *a, **k: [],
    )
    return gate


def test_quarantine_blocks_after_hard_stop_record(gate_env):
    gate = gate_env
    from core.risk.hard_stop_pair_gate import record_hard_stop_close

    eng = _Engine()
    record_hard_stop_close("W/USDT", "HARD STOP LOSS")
    blocked, reason = gate.live_pair_quarantined(eng, "W/USDT")
    assert blocked is True
    assert "hard_stop" in reason


def test_quarantine_persists_across_engine_restart(gate_env):
    gate = gate_env
    eng1 = _Engine()
    gate.record_live_reentry_cooldown(eng1, "W/USDT", reason="HARD_STOP_LOSS")
    eng2 = _Engine()
    gate.hydrate_live_reentry_cooldown(eng2)
    blocked, reason = gate.live_pair_quarantined(eng2, "W/USDT")
    assert blocked is True
    assert "reentry_cooldown" in reason


def test_wallet_adopt_rejects_quarantined_pair(gate_env, monkeypatch):
    gate = gate_env
    from core.recovery.position_recovery import wallet_adopt_allowed

    eng = _Engine()
    gate.record_live_reentry_cooldown(eng, "W/USDT", reason="STOP LOSS")
    monkeypatch.setattr(config, "WALLET_ADOPT_REQUIRE_PRIOR_TRACK", False)
    ok, reason = wallet_adopt_allowed(eng, "W/USDT", 1000.0, 0.012)
    assert ok is False
    assert "quarantine" in reason


def test_purge_quarantined_live_positions_file(gate_env, tmp_path, monkeypatch):
    gate = gate_env
    from core.persistence.live_positions_persistence import LIVE_POSITIONS_FILE

    lp = tmp_path / "live_positions.json"
    monkeypatch.setattr(
        "core.persistence.live_positions_persistence.LIVE_POSITIONS_FILE",
        str(lp),
    )
    eng = _Engine()
    gate.record_live_reentry_cooldown(eng, "W/USDT", reason="HARD STOP LOSS")
    lp.write_text(
        json.dumps(
            [
                {"pair": "W/USDT", "entry_price": 0.012, "qty": 100, "id": "x"},
                {"pair": "BTC/USDT", "entry_price": 60000, "qty": 0.01, "id": "y"},
            ]
        ),
        encoding="utf-8",
    )
    removed = gate.purge_quarantined_live_positions_file(eng)
    assert "W/USDT" in removed
    rows = json.loads(lp.read_text(encoding="utf-8"))
    assert len(rows) == 1
    assert rows[0]["pair"] == "BTC/USDT"
