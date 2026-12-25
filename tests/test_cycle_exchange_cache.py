"""Cycle-scoped exchange snapshot cache for live reconcile."""

from __future__ import annotations

from unittest.mock import MagicMock

import config
from core.execution import live_exchange_reconciliation as ler


def _patch_reconcile_deps(monkeypatch):
    monkeypatch.setattr(
        "core.recovery.position_recovery.build_wallet_price_map",
        lambda exb, engine=None: {"DOGE/USDT": 1.0, "ADA/USDT": 2.0},
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery._log_wallet_balance_rows",
        lambda *a, **k: (2, 0, 0),
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery._flatten_exchange_balances",
        lambda raw: dict(raw or {}),
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery._pair_for_asset",
        lambda a, t: f"{a}/USDT",
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery._tradeable_pair_set",
        lambda: set(),
    )


def _engine():
    eng = MagicMock()
    eng._exchange_ready = True
    eng.open_positions = []
    eng.fetch_all_balances.return_value = {"DOGE": 10.0, "ADA": 5.0}
    return eng


def test_fetch_exchange_cache_hit_same_cycle(monkeypatch):
    monkeypatch.setattr(config, "LIVE_CYCLE_EXCHANGE_CACHE_ENABLED", True)
    _patch_reconcile_deps(monkeypatch)
    ler.reset_cycle_exchange_cache(7)
    eng = _engine()

    first = ler.fetch_exchange_live_assets(eng)
    second = ler.fetch_exchange_live_assets(eng)

    assert first is second
    assert eng.fetch_all_balances.call_count == 1


def test_fetch_exchange_cache_miss_after_reset(monkeypatch):
    monkeypatch.setattr(config, "LIVE_CYCLE_EXCHANGE_CACHE_ENABLED", True)
    _patch_reconcile_deps(monkeypatch)
    eng = _engine()

    ler.reset_cycle_exchange_cache(1)
    ler.fetch_exchange_live_assets(eng)
    ler.reset_cycle_exchange_cache(2)
    ler.fetch_exchange_live_assets(eng)

    assert eng.fetch_all_balances.call_count == 2


def test_get_cycle_balances_warms_cache(monkeypatch):
    monkeypatch.setattr(config, "LIVE_CYCLE_EXCHANGE_CACHE_ENABLED", True)
    _patch_reconcile_deps(monkeypatch)
    ler.reset_cycle_exchange_cache(3)
    eng = _engine()

    bal = ler.get_cycle_exchange_balances(eng, flat=False)
    prices = ler.get_cycle_wallet_prices(eng, extra_pairs=["DOGE/USDT"])

    assert bal.get("DOGE") == 10.0
    assert prices.get("DOGE/USDT") == 1.0
    assert eng.fetch_all_balances.call_count == 1
