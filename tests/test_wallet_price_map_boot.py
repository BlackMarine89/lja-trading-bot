"""Boot wallet price map — bulk-first, no per-dust REST storm."""

from __future__ import annotations

from unittest.mock import MagicMock

import config
from core.recovery.position_recovery import build_wallet_price_map


def _bulk_tickers(*pairs: str) -> dict[str, dict]:
    return {p: {"last": 1.23, "bid": 1.22} for p in pairs}


def test_build_wallet_price_map_uses_bulk_not_per_asset(monkeypatch):
    calls: list[str] = []

    def _fake_bulk(*_a, **_k):
        return _bulk_tickers(
            "LTC/USDT",
            "BNB/USDT",
            "LA/USDT",
            "PUFFER/USDT",
            "BTC/USDT",
            "ETH/USDT",
            "SENT/USDT",
        )

    def _fake_ticker(pair: str, **_k):
        calls.append(pair)
        return {"last": 9.99}

    import data

    monkeypatch.setattr(data, "fetch_all_tickers_quote", _fake_bulk)
    monkeypatch.setattr(data, "fetch_ticker", _fake_ticker)
    monkeypatch.setattr(config, "WALLET_PRICE_BULK_FIRST_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "WALLET_PRICE_MAX_INDIVIDUAL_FETCH", 4, raising=False)
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)

    exb = {
        "LTC": 0.46,
        "BNB": 0.026,
        "LA": 600.0,
        "PUFFER": 900.0,
        "BTC": 0.0000003,
        "ETH": 0.000002,
        "SENT": 0.03,
        "USDT": 944.0,
    }
    prices = build_wallet_price_map(
        exb,
        extra_pairs=["LTC/USDT", "BNB/USDT", "LA/USDT", "PUFFER/USDT"],
    )

    assert prices["LTC/USDT"] == 1.23
    assert prices["BNB/USDT"] == 1.23
    assert len(calls) == 0


def test_build_wallet_price_map_caps_individual_fallback(monkeypatch):
    calls: list[str] = []

    def _empty_bulk(*_a, **_k):
        return {}

    def _fake_ticker(pair: str, **_k):
        calls.append(pair)
        return {"last": 2.5}

    import data

    monkeypatch.setattr(data, "fetch_all_tickers_quote", _empty_bulk)
    monkeypatch.setattr(data, "fetch_ticker", _fake_ticker)
    monkeypatch.setattr(config, "WALLET_PRICE_BULK_FIRST_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "WALLET_PRICE_MAX_INDIVIDUAL_FETCH", 2, raising=False)
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)

    exb = {"AAA": 1.0, "BBB": 1.0, "CCC": 1.0, "USDT": 100.0}
    eng = MagicMock()
    eng.open_positions = [MagicMock(pair="BBB/USDT", position_type="live", is_paper=False, venue="spot", direction="long")]

    prices = build_wallet_price_map(exb, engine=eng)

    assert len(calls) <= 2
    assert prices.get("BBB/USDT") == 2.5
