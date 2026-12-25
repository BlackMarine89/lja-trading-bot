"""Bybit spot cost from execution history."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import config
from core.exchange.bybit_spot_cost import compute_average_cost_from_executions
from core.recovery.position_recovery import (
    _resolve_orphan_entry,
    sync_exchange_entry_prices_for_tracked_positions,
)


def test_compute_average_cost_buy_only():
    legs = [
        {"side": "Buy", "execQty": "100", "execPrice": "0.0721", "execTime": "1"},
        {"side": "Buy", "execQty": "200", "execPrice": "0.0721", "execTime": "2"},
    ]
    qty, avg = compute_average_cost_from_executions(legs)
    assert qty == 300.0
    assert abs(avg - 0.0721) < 1e-9


def test_compute_average_cost_with_partial_sell():
    legs = [
        {"side": "Buy", "execQty": "100", "execPrice": "0.10", "execTime": "1"},
        {"side": "Sell", "execQty": "40", "execPrice": "0.11", "execTime": "2"},
    ]
    qty, avg = compute_average_cost_from_executions(legs)
    assert qty == 60.0
    assert abs(avg - 0.10) < 1e-9


def test_resolve_orphan_entry_prefers_bybit_spot_cost(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "BYBIT_ENTRY_AS_SOURCE_OF_TRUTH", True, raising=False)
    monkeypatch.setattr(
        "core.exchange.bybit_spot_cost.resolve_bybit_spot_entry",
        lambda pair, qty, **_: (0.0721, 0.95, "bybit_spot_cost"),
    )
    ep, conf, tag = _resolve_orphan_entry("LA/USDT", 600.0, 0.07, [])
    assert ep == 0.0721
    assert tag == "bybit_spot_cost"
    assert conf == 0.95


def test_sync_exchange_entry_updates_position(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "BYBIT_ENTRY_AS_SOURCE_OF_TRUTH", True, raising=False)

    pos = SimpleNamespace(
        pair="LA/USDT",
        qty=600.0,
        real_qty=600.0,
        entry_price=0.0692,
        avg_entry=0.0692,
        original_entry=0.0692,
        position_type="live",
        entry_inference="mark_fallback",
        recovery_confidence=0.55,
    )
    eng = MagicMock()
    eng.open_positions = [pos]
    eng._exchange_ready = True

    monkeypatch.setattr(
        "core.exchange.bybit_spot_cost.resolve_bybit_spot_entry",
        lambda pair, qty, **_: (0.0721, 0.95, "bybit_spot_cost"),
    )
    monkeypatch.setattr(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine",
        MagicMock(),
    )

    n = sync_exchange_entry_prices_for_tracked_positions(
        eng, {"LA": 600.0}, persist=True
    )
    assert n == 1
    assert pos.entry_price == 0.0721
    assert pos.entry_inference == "bybit_spot_cost"
