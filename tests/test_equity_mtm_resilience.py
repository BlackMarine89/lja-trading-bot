"""Equity MTM resilience — no cash-only equity when crypto holdings exist."""

from __future__ import annotations

from types import SimpleNamespace

import config
import data as d
from core.data import api_budget
from core.risk.equity_snapshot import assess_equity_snapshot


def test_balance_has_material_crypto_detects_holdings():
    bal = {"USDT": 747.0, "total": {"USDT": 747.0, "ADA": 546.5, "BTC": 0.001}}
    assert d._balance_has_material_crypto(bal) is True
    assert d._balance_has_material_crypto({"USDT": 747.0}) is False


def test_total_equity_uses_cached_crypto_mtm_when_prices_fail(monkeypatch):
    bal = {"USDT": 746.7, "total": {"USDT": 746.7, "ADA": 546.5}}
    monkeypatch.setattr(d, "mark_to_market_crypto_usdt", lambda _b: (0.0, {}))
    monkeypatch.setattr(
        "binance_executor.peek_binance_balance_cache",
        lambda **_: {"USDT": 746.7, "crypto_mtm": 256.4, "equity": 1003.1},
    )
    monkeypatch.setattr(d, "_active_exchange", lambda: "binance")

    cash, crypto, total = d.total_equity_from_balances(bal)
    assert crypto == 256.4
    assert total == 1003.1


def test_fetch_balance_uses_full_snapshot_on_ip_ban(monkeypatch):
    snap = {"USDT": 746.7, "total": {"USDT": 746.7, "ADA": 546.5}}
    monkeypatch.setattr(d, "_last_balance_snapshot", dict(snap))
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(api_budget, "is_ip_banned", lambda: True)

    out = d.fetch_balance()
    assert out.get("total", {}).get("ADA") == 546.5


def test_record_ip_ban_blocks_rest_window():
    api_budget.record_ip_ban(30.0)
    assert api_budget.is_ip_banned() is True
    stats = api_budget.get_budget_stats()
    assert stats.get("ip_banned") is True


def test_assess_equity_uses_binance_cache_when_raw_mtm_zero(monkeypatch):
    engine = SimpleNamespace(open_positions=[SimpleNamespace(pair="ADA/USDT")])
    monkeypatch.setattr(
        "core.recovery.position_recovery.count_live_open_positions",
        lambda _e: 1,
    )
    monkeypatch.setattr(
        "core.persistence.open_positions_mtm.compute_unrealized_open_positions",
        lambda _e: (0.0, 0.0),
    )
    monkeypatch.setattr(
        "binance_executor.peek_binance_balance_cache",
        lambda **_: {"USDT": 746.7, "crypto_mtm": 256.0, "equity": 1002.7},
    )
    monkeypatch.setattr("core.risk.equity_snapshot._api_degraded", lambda: True)

    ctx = assess_equity_snapshot(
        engine,
        quote_cash=746.7,
        crypto_mtm=0.0,
        total_equity=746.7,
    )
    assert ctx["trusted"] is True
    assert ctx["crypto_mtm"] == 256.0
    assert ctx["total_equity"] == 1002.7
