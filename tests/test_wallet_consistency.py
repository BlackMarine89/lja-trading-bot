"""Wallet consistency monitoring layer."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.ops.wallet_consistency import (
    _max_spread_fraction,
    compute_bot_equity,
    compute_dashboard_equity,
    compute_risk_equity,
    emit_wallet_reconcile,
)
from core.risk.risk import RiskState


def test_max_spread_fraction():
    assert _max_spread_fraction([300.0, 299.78, 299.9, 300.0]) < 0.01
    assert _max_spread_fraction([300.0, 150.0]) == 0.5


def test_emit_wallet_reconcile_in_sync(monkeypatch):
    monkeypatch.setattr(config, "WALLET_CONSISTENCY_ENABLED", True)
    monkeypatch.setattr(config, "WALLET_DESYNC_ALERT_PCT", 0.01)
    engine = SimpleNamespace(
        mode="paper",
        _dashboard_equity=299.78,
        get_balance=lambda: 299.0,
        paper_total_equity=lambda: 299.78,
    )
    risk = SimpleNamespace(
        state=RiskState(current_capital=299.78, live_peak_capital=300.0)
    )
    snap = emit_wallet_reconcile(
        engine, risk, cycle=1, cycle_total_equity=299.78
    )
    assert snap["delta"] < 0.01
    assert snap["bot_equity"] == 299.78
    assert snap["risk_equity"] == 299.78
    assert snap["dashboard_equity"] == 299.78


def test_emit_wallet_reconcile_desync_alert(monkeypatch, caplog):
    import logging

    monkeypatch.setattr(config, "WALLET_CONSISTENCY_ENABLED", True)
    monkeypatch.setattr(config, "WALLET_DESYNC_ALERT_PCT", 0.01)
    engine = SimpleNamespace(
        mode="paper",
        _dashboard_equity=300.0,
        get_balance=lambda: 300.0,
        paper_total_equity=lambda: 300.0,
    )
    risk = SimpleNamespace(state=RiskState(current_capital=200.0))
    with caplog.at_level(logging.WARNING):
        snap = emit_wallet_reconcile(
            engine, risk, cycle=2, cycle_total_equity=300.0
        )
    assert snap["delta"] > 0.01
    assert any("[WALLET_DESYNC_ALERT]" in r.message for r in caplog.records)


def test_compute_helpers():
    engine = SimpleNamespace(_dashboard_equity=100.0)
    assert compute_dashboard_equity(engine, cycle_total_equity=99.0) == 100.0
    assert compute_bot_equity(engine, cycle_total_equity=50.0) == 50.0
    risk = SimpleNamespace(state=RiskState(current_capital=42.0))
    assert compute_risk_equity(risk) == 42.0
