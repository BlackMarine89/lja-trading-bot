"""Daily live entry caps disabled by default (experiment + LIVE_MAX_ENTRIES_PER_DAY)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import config
from core.execution.live_min_notional_gate import live_daily_entry_cap_blocked, record_live_entry_opened
from pair_affinity_engine import PairAffinityEngine


def test_live_max_entries_per_day_default_unlimited(monkeypatch):
    monkeypatch.delenv("LIVE_MAX_ENTRIES_PER_DAY", raising=False)
    monkeypatch.setattr(config, "LIVE_MAX_ENTRIES_PER_DAY", 0)
    assert int(config.LIVE_MAX_ENTRIES_PER_DAY) == 0


def test_daily_entry_cap_never_blocks_when_cap_zero(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MAX_ENTRIES_PER_DAY", 0)
    eng = SimpleNamespace()
    record_live_entry_opened(eng)
    record_live_entry_opened(eng)
    blocked, reason = live_daily_entry_cap_blocked(eng)
    assert blocked is False
    assert reason == ""


def test_experiment_max_trades_per_day_skipped_on_binance():
    engine = PairAffinityEngine.__new__(PairAffinityEngine)
    engine._phase_state = {
        "trades_today_date": "2099-01-01",
        "trades_today": 999,
    }
    with patch("config.EXCHANGE", "binance"):
        assert engine.max_trades_per_day_reached() is False


def test_experiment_max_trades_per_day_never_blocks_on_bybit():
    engine = PairAffinityEngine.__new__(PairAffinityEngine)
    engine._phase_state = {
        "trades_today_date": __import__("datetime").date.today().isoformat(),
        "trades_today": 999,
    }
    with patch("config.EXCHANGE", "bybit"):
        assert engine.max_trades_per_day_reached() is False
