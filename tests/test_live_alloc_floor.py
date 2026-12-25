"""Live allocation floor — Bybit min-notional bump."""

from __future__ import annotations

from types import SimpleNamespace

import config


class _Engine:
    open_positions = []

    def __init__(self, balance: float):
        self._balance = balance
        self.current_btc_bias = "bearish"

    def get_balance(self) -> float:
        return self._balance


def test_compute_live_allocation_bumps_sub_min_to_exchange_floor(monkeypatch):
    monkeypatch.setattr(config, "POSITION_SIZING_MODE", "legacy")
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 5)
    monkeypatch.setattr(config, "LIVE_MIN_NOTIONAL_QUOTE", 5)
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", True)
    monkeypatch.setattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.80)
    monkeypatch.setattr(config, "MIN_FREE_QUOTE_FOR_NEW_ENTRY", 5)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 5)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 5.0, 5.0),
    )
    monkeypatch.setattr(
        "core.risk.exposure_governance.sizing_divisor_for_live_entry",
        lambda n: 8,
    )
    monkeypatch.setattr(
        "execution.effective_entry_quote_pool",
        lambda bal, **_: bal,
    )
    monkeypatch.setattr(
        "execution.treasury_entry_blocked",
        lambda bal, **_: (False, ""),
    )

    from execution import compute_live_allocation_usdt

    signal = SimpleNamespace(
        pair="HOME/USDT",
        final_score=0.62,
        regime="TRENDING_VOLATILE",
        entry=0.05,
        risk_compression_mult=0.49,
    )
    eng = _Engine(94.0)
    alloc, pool, block = compute_live_allocation_usdt(eng, signal)
    assert block == ""
    assert alloc >= 5.0
    assert pool >= 5.0
