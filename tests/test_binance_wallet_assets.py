"""Binance wallet asset classification — earn vs spot (LDO false-positive guard)."""

from __future__ import annotations

import config
from core.exchange.binance_wallet import is_binance_simple_earn_asset, is_ignored_wallet_asset


def test_ldo_is_not_ignored_spot_asset(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BINANCE_IGNORE_WALLET_ASSETS", "LDUSDT")
    monkeypatch.setattr(config, "BINANCE_EARN_TOKEN_PREFIX", "LD")
    assert is_ignored_wallet_asset("LDO") is False
    assert is_binance_simple_earn_asset("LDO") is False


def test_ldusdt_is_ignored_earn_asset(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BINANCE_IGNORE_WALLET_ASSETS", "LDUSDT")
    monkeypatch.setattr(config, "BINANCE_EARN_TOKEN_PREFIX", "LD")
    assert is_ignored_wallet_asset("LDUSDT") is True
    assert is_binance_simple_earn_asset("LDUSDT") is True


def test_ldbnb_is_ignored_earn_asset(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BINANCE_EARN_TOKEN_PREFIX", "LD")
    assert is_ignored_wallet_asset("LDBNB") is True


def test_bybit_never_ignores_ldo(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    assert is_ignored_wallet_asset("LDO") is False
    assert is_ignored_wallet_asset("LDUSDT") is False
