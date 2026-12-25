"""Bybit market metadata helpers — precision and min-notional."""

from __future__ import annotations

from unittest.mock import MagicMock

from core.exchange.bybit_market_meta import (
    apply_order_precision,
    exchange_min_notional,
    precision_fields,
    resolve_effective_min_notional,
    resolve_sell_qty_from_wallet,
)


def test_precision_fields_from_market():
    market = {
        "precision": {"amount": 0.0001, "price": 0.01},
        "limits": {
            "amount": {"min": 0.001},
            "cost": {"min": 5.0},
            "price": {"min": 0.01},
        },
    }
    f = precision_fields(market)
    assert f["min_cost"] == 5.0
    assert exchange_min_notional(market) == 5.0


def test_apply_order_precision_emits(monkeypatch, caplog):
    import logging

    ex = MagicMock()
    ex.markets = {"BTC/USDT": {}}
    ex.amount_to_precision = lambda _p, q: f"{q:.4f}"
    ex.price_to_precision = lambda _p, p: f"{p:.2f}"
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.market_for_pair",
        lambda _ex, _pair: {
            "precision": {"amount": 0.0001, "price": 0.01},
            "limits": {"cost": {"min": 5.0}},
        },
    )
    with caplog.at_level(logging.INFO):
        qty, price, meta = apply_order_precision(ex, "BTC/USDT", qty=0.12345678, price=50000.123)
    assert qty == 0.1235
    assert price == 50000.12
    assert meta["cost"] == qty * price
    assert any("[BYBIT_PRECISION]" in r.message for r in caplog.records)


def test_resolve_sell_qty_clamps_to_free_wallet(monkeypatch, caplog):
    import logging

    ex = MagicMock()
    ex.fetch_balance.return_value = {"free": {"OPN": 32.7672}}
    ex.amount_to_precision = lambda _p, q: f"{float(q):.1f}"
    ex.price_to_precision = lambda _p, p: f"{float(p):.4f}"
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.market_for_pair",
        lambda _ex, _pair: {
            "precision": {"amount": 0.1, "price": 0.0001},
            "limits": {"cost": {"min": 5.0}},
        },
    )
    with caplog.at_level(logging.WARNING):
        qty, price, meta = resolve_sell_qty_from_wallet(
            ex, "OPN/USDT", qty=32.8, price=0.2296
        )
    assert qty == 32.7
    assert meta["free_balance"] == 32.7672
    assert meta["requested_qty"] == 32.8
    assert any("[BYBIT_SELL_CLAMP]" in r.message for r in caplog.records)


def test_resolve_effective_min_notional_fallback(monkeypatch, caplog):
    import logging

    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.market_for_pair",
        MagicMock(side_effect=RuntimeError("no network")),
    )
    import config

    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10.0, raising=False)
    with caplog.at_level(logging.INFO):
        ex_min, cfg_min, eff = resolve_effective_min_notional("BTC/USDT", price=50000.0)
    assert ex_min == 0.0
    assert cfg_min == 10.0
    assert eff == 10.0
    assert any("[BYBIT_MIN_NOTIONAL]" in r.message for r in caplog.records)
