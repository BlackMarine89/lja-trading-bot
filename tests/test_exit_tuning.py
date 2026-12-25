"""Tests for exit tuning experiment and exit layer gates."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.execution.exit_layers import (
    profit_floor_update_allowed,
    trailing_stop_allowed,
)
from core.ops import exit_tuning_experiment as ete


def _pos(**kw):
    defaults = {
        "pair": "DOGE/USDT",
        "entry_price": 100.0,
        "peak_profit_pct": 0.0,
        "profit_watch_active": False,
        "highest_price_seen": 0.0,
    }
    defaults.update(kw)
    return SimpleNamespace(**defaults)


def test_trailing_disabled_when_experiment_active(monkeypatch, tmp_path):
    path = tmp_path / "exit_tuning.json"
    monkeypatch.setattr(ete, "_STATE_PATH", path)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_TRAILING_DISABLED", True)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_EXPERIMENT_TARGET", 50)
    ete.ensure_started()
    assert ete.trailing_disabled_experiment() is True
    assert trailing_stop_allowed(_pos()) is False


def test_trailing_reenables_after_experiment_complete(monkeypatch, tmp_path):
    path = tmp_path / "exit_tuning.json"
    monkeypatch.setattr(ete, "_STATE_PATH", path)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_TRAILING_DISABLED", True)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_EXPERIMENT_TARGET", 2)
    ete.ensure_started()
    ete.record_experiment_close(pair="A", pnl_quote=-1, won=False, exit_reason="HARD_STOP")
    ete.record_experiment_close(pair="B", pnl_quote=1, won=True, exit_reason="PROFIT_WATCH")
    assert ete.trailing_disabled_experiment() is False
    monkeypatch.setattr(
        "core.execution.exit_layers.config.TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM",
        False,
    )
    assert trailing_stop_allowed(_pos()) is True


def test_profit_floor_blocked_below_1pct_peak(monkeypatch):
    monkeypatch.setattr(
        "core.execution.exit_layers.config.PROFIT_FLOOR_MIN_PEAK_PCT",
        0.01,
    )
    monkeypatch.setattr(
        "core.execution.exit_layers.config.TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM",
        False,
    )
    pos = _pos(peak_profit_pct=0.004, highest_price_seen=100.4)
    assert profit_floor_update_allowed(pos, source="test") is False


def test_profit_floor_allowed_after_1pct_peak(monkeypatch):
    monkeypatch.setattr(
        "core.execution.exit_layers.config.PROFIT_FLOOR_MIN_PEAK_PCT",
        0.01,
    )
    monkeypatch.setattr(
        "core.execution.exit_layers.config.TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM",
        False,
    )
    pos = _pos(peak_profit_pct=0.012, highest_price_seen=101.2)
    assert profit_floor_update_allowed(pos, source="test") is True


def test_profit_floor_requires_profit_watch_when_phase1b(monkeypatch):
    monkeypatch.setattr(
        "core.execution.exit_layers.config.PROFIT_FLOOR_MIN_PEAK_PCT",
        0.01,
    )
    monkeypatch.setattr(
        "core.execution.exit_layers.config.TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM",
        True,
    )
    pos = _pos(peak_profit_pct=0.02, profit_watch_active=False)
    assert profit_floor_update_allowed(pos) is False
    pos.profit_watch_active = True
    assert profit_floor_update_allowed(pos) is True
