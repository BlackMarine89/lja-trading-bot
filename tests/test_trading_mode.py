"""Tests for paper-as-live trading mode helpers."""

from __future__ import annotations

import types

import config
from core.ops import trading_mode as tm
from core.risk.risk import RiskManager


def test_paper_simulate_enables_strategy_gates(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", True)
    engine = types.SimpleNamespace(mode="paper")
    assert tm.strategy_gates_active(engine) is True
    assert tm.wallet_gates_active() is False
    assert tm.executes_on_exchange(engine) is False


def test_live_mode_all_gates(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "live")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", False)
    engine = types.SimpleNamespace(mode="live")
    assert tm.strategy_gates_active(engine) is True
    assert tm.wallet_gates_active() is True
    assert tm.executes_on_exchange(engine) is True


def test_plain_paper_isolated(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", False)
    engine = types.SimpleNamespace(mode="paper")
    assert tm.strategy_gates_active(engine) is False
    assert tm.risk_counts_position_type("paper") is False


def test_risk_counts_paper_when_simulating(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", True)
    risk = RiskManager()
    assert risk.state.open_positions == 0
    risk.on_position_open(position_type="paper")
    assert risk.state.open_positions == 1
    risk.on_position_close(1.0, pair="BTC/USDT", position_type="paper")
    assert risk.state.open_positions == 0


def test_paper_trade_history_labels_when_simulating(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", True)
    assert tm.paper_trade_history_labels() == ("live", "LIVE")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", False)
    assert tm.paper_trade_history_labels() == ("paper", "PAPER")
