"""Bybit cash/equity alignment with usdValue and totalEquity."""

from __future__ import annotations

import config
from bybit_executor import parse_bybit_account_wallet, resolve_bybit_usdt_cash
from core.exchange.bybit_ws_cache import BybitWsCache
import data as d


def test_resolve_usdt_cash_prefers_usd_value(monkeypatch):
    monkeypatch.setattr(config, "BYBIT_CASH_USE_USD_VALUE", True)
    cash = resolve_bybit_usdt_cash(wallet_balance=980.0, usd_value=978.5, available=978.0)
    assert cash == 978.5


def test_resolve_usdt_cash_legacy_wallet_balance(monkeypatch):
    monkeypatch.setattr(config, "BYBIT_CASH_USE_USD_VALUE", False)
    cash = resolve_bybit_usdt_cash(wallet_balance=980.0, usd_value=978.5, available=0.0)
    assert cash == 980.0


def test_parse_bybit_account_wallet():
    row = {
        "totalEquity": "1041.07",
        "totalAvailableBalance": "977.98",
        "coin": [
            {
                "coin": "USDT",
                "walletBalance": "979.17",
                "usdValue": "977.98",
            }
        ],
    }
    parsed = parse_bybit_account_wallet(row)
    assert parsed["USDT"] == 977.98
    assert parsed["equity"] == 1041.07
    assert parsed["usdt_wallet_balance"] == 979.17


def test_ws_cache_usdt_uses_usd_value(monkeypatch):
    monkeypatch.setattr(config, "BYBIT_CASH_USE_USD_VALUE", True)
    cache = BybitWsCache()
    cache.update_wallet(
        [
            {
                "totalEquity": "500",
                "totalAvailableBalance": "398.5",
                "totalWalletBalance": "400",
                "coin": [
                    {
                        "coin": "USDT",
                        "walletBalance": "400",
                        "usdValue": "398.5",
                        "availableToWithdraw": "400",
                    }
                ],
            }
        ]
    )
    w = cache.get_wallet()
    assert w is not None
    assert w.data["USDT"] == 398.5
    assert w.data["equity"] == 500.0


def test_total_equity_from_balances_uses_reported_total(monkeypatch):
    monkeypatch.setattr(config, "BYBIT_CASH_USE_USD_VALUE", True)
    monkeypatch.setattr(config, "BYBIT_EQUITY_USE_REPORTED_TOTAL", True)
    monkeypatch.setattr(config, "EXCHANGE", "bybit")

    free_balances = {"total": {"USDT": 400.0, "ETH": 0.01}}

    def _fake_fetch_balance():
        return {
            "USDT": 398.5,
            "equity": 500.0,
            "total": {"USDT": 400.0, "ETH": 0.01},
        }

    monkeypatch.setattr(
        "bybit_executor.fetch_bybit_balance",
        _fake_fetch_balance,
    )
    monkeypatch.setattr(
        "bybit_executor.fetch_bybit_reported_equity",
        lambda: 500.0,
    )
    monkeypatch.setattr(d, "mark_to_market_crypto_usdt", lambda _b: (101.5, {"ETH": 101.5}))

    cash, crypto, total = d.total_equity_from_balances(free_balances)
    assert cash == 398.5
    assert total == 500.0
    assert crypto == 101.5
