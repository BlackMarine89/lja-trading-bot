"""Wallet balance dust filter — drop sub-1 USDT lines at fetch."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from core.recovery.position_recovery import filter_dust_wallet_balances


def test_filter_dust_drops_sub_usdt_keeps_material(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0, raising=False)
    monkeypatch.setattr(config, "WALLET_BALANCE_DUST_FILTER_ENABLED", True, raising=False)

    tradeable = {"DOGE/USDT", "IO/USDT", "SEI/USDT", "PEPE/USDT"}
    prices = {
        "DOGE/USDT": 0.1,
        "IO/USDT": 0.18,
        "SEI/USDT": 0.055,
        "PEPE/USDT": 0.00001,
    }
    balances = {
        "DOGE": 5.0,  # 0.5 USDT — dust
        "IO": 299.35,  # ~53 USDT — keep
        "SEI": 566.45,  # ~31 USDT — keep
        "PEPE": 1000.0,  # ~0.01 USDT — dust
    }
    with patch(
        "core.recovery.position_recovery._tradeable_pair_set",
        return_value=tradeable,
    ):
        kept, dropped = filter_dust_wallet_balances(
            balances,
            prices=prices,
            fetch_prices_if_missing=False,
        )
    assert "IO" in kept
    assert "SEI" in kept
    assert "DOGE" not in kept
    assert "PEPE" not in kept
    assert dropped == 2


def test_filter_dust_keeps_unknown_price_not_proven_dust(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0, raising=False)
    monkeypatch.setattr(config, "WALLET_BALANCE_DUST_FILTER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)

    with patch(
        "core.recovery.position_recovery._tradeable_pair_set",
        return_value={"BTC/USDT"},
    ):
        kept, dropped = filter_dust_wallet_balances(
            {"IO": 299.35},
            prices={},
            fetch_prices_if_missing=False,
        )
    assert "IO" in kept
    assert dropped == 0


def test_filter_dust_keeps_open_position_base(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0, raising=False)
    monkeypatch.setattr(config, "WALLET_BALANCE_DUST_FILTER_ENABLED", True, raising=False)

    eng = MagicMock()
    pos = MagicMock()
    pos.position_type = "live"
    pos.is_paper = False
    pos.pair = "DOGE/USDT"
    eng.open_positions = [pos]

    with patch(
        "core.recovery.position_recovery._engine_live_pairs",
        return_value={"DOGE/USDT"},
    ):
        kept, dropped = filter_dust_wallet_balances(
            {"DOGE": 5.0},
            prices={"DOGE/USDT": 0.1},
            engine=eng,
            fetch_prices_if_missing=False,
        )
    assert kept.get("DOGE") == 5.0
    assert dropped == 0


def test_filter_dust_adopt_manual_pair_not_in_tradeable(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0, raising=False)
    monkeypatch.setattr(config, "WALLET_BALANCE_DUST_FILTER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)

    with patch(
        "core.recovery.position_recovery._tradeable_pair_set",
        return_value={"BTC/USDT", "DOGE/USDT"},
    ):
        kept, dropped = filter_dust_wallet_balances(
            {"DOT": 49.18, "PEPE": 1000.0},
            prices={"DOT/USDT": 0.96, "PEPE/USDT": 0.00001},
            fetch_prices_if_missing=False,
        )
    assert "DOT" in kept
    assert "PEPE" not in kept
    assert dropped == 1
