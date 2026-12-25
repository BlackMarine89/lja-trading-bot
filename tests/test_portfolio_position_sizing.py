"""Portfolio-first position sizing — regression vs ZKP-style concentration."""

from __future__ import annotations

from types import SimpleNamespace

import config
import pytest

from core.risk.portfolio_position_sizing import (
    compute_portfolio_normalized_allocation,
    portfolio_normalized_sizing_enabled,
    resolve_scanner_candidate_count,
    sum_open_notional_from_engine,
)


class _Pos:
    def __init__(self, pair: str, qty: float, entry: float):
        self.pair = pair
        self.qty = qty
        self.entry_price = entry
        self.real_qty = qty
        self.position_type = "live"

    @property
    def is_live(self) -> bool:
        return True


class _Engine:
    open_positions: list = []
    _dashboard_equity = 0.0
    _scanner_dashboard: dict = {}
    current_btc_bias = "neutral"

    def __init__(self, cash: float, equity: float | None = None, positions: list | None = None):
        self._cash = cash
        self._dashboard_equity = equity if equity is not None else cash
        self.open_positions = positions or []

    def get_balance(self) -> float:
        return self._cash


def test_portfolio_mode_enabled_by_default():
    assert portfolio_normalized_sizing_enabled()


def test_first_entry_not_dominant_zkp_regression(monkeypatch: pytest.MonkeyPatch):
    """First entry must not take a dominant share of the portfolio."""
    monkeypatch.setattr(config, "POSITION_SIZING_MODE", "portfolio_normalized")
    monkeypatch.setattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.40)
    monkeypatch.setattr(config, "MAX_POSITION_PCT", 0.12)
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 0)
    monkeypatch.setattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0)

    # Legacy bug: pool=880, pct=0.4, divisor=1 → 352
    legacy_first = 880 * 0.40 / 1
    assert legacy_first > 350

    result = compute_portfolio_normalized_allocation(
        equity_total=1080,
        free_cash=880,
        open_notional=0,
        n_open=0,
        candidate_count=12,
        portfolio_pct=0.40,
        position_pct_cap=0.12,
        min_order=10,
        confidence_mult=1.0,
    )
    assert result.ok
    assert result.allocation_usdt <= 1080 * 0.12 + 0.01
    assert result.allocation_usdt < 150
    assert result.allocation_usdt != pytest.approx(legacy_first, rel=0.05)


def test_no_position_exceeds_max_position_pct(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 0)
    monkeypatch.setattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0)

    equity = 1000.0
    cap_pct = 0.10
    for n_open, open_n in [(0, 0), (5, 200), (10, 500)]:
        cash = max(equity - open_n, 50)
        r = compute_portfolio_normalized_allocation(
            equity_total=equity,
            free_cash=cash,
            open_notional=open_n,
            n_open=n_open,
            candidate_count=12,
            portfolio_pct=0.80,
            position_pct_cap=cap_pct,
            min_order=10,
        )
        if r.ok:
            assert r.allocation_usdt <= equity * cap_pct + 0.01


def test_total_exposure_stays_within_portfolio_usage(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 0)
    monkeypatch.setattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0)

    equity = 1000.0
    portfolio_pct = 0.80
    cap_pct = 0.10
    max_alloc = equity * portfolio_pct
    open_n = 0.0
    n_open = 0
    cash = 1000.0
    allocations: list[float] = []

    for _ in range(20):
        r = compute_portfolio_normalized_allocation(
            equity_total=equity,
            free_cash=cash,
            open_notional=open_n,
            n_open=n_open,
            candidate_count=12,
            portfolio_pct=portfolio_pct,
            position_pct_cap=cap_pct,
            min_order=10,
        )
        if not r.ok:
            break
        allocations.append(r.allocation_usdt)
        open_n += r.allocation_usdt
        cash -= r.allocation_usdt
        n_open += 1

    assert sum(allocations) <= max_alloc + 0.5
    assert all(a <= equity * cap_pct + 0.01 for a in allocations)


def test_two_candidates_under_invested_not_concentrated(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 0)
    monkeypatch.setattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0)

    equity = 1000.0
    r1 = compute_portfolio_normalized_allocation(
        equity_total=equity,
        free_cash=1000,
        open_notional=0,
        n_open=0,
        candidate_count=2,
        portfolio_pct=0.80,
        position_pct_cap=0.10,
        min_order=10,
    )
    assert r1.ok
    assert r1.allocation_usdt == pytest.approx(100.0, rel=0.01)

    r2 = compute_portfolio_normalized_allocation(
        equity_total=equity,
        free_cash=900,
        open_notional=100,
        n_open=1,
        candidate_count=2,
        portfolio_pct=0.80,
        position_pct_cap=0.10,
        min_order=10,
    )
    assert r2.ok
    assert r2.allocation_usdt == pytest.approx(100.0, rel=0.01)
    assert r1.allocation_usdt + r2.allocation_usdt == pytest.approx(200.0, rel=0.01)


def test_proportional_distribution_many_candidates(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 0)
    monkeypatch.setattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0)

    equity = 1000.0
    per_expected = (equity * 0.80) / 12
    cap = equity * 0.10
    expected = min(per_expected, cap)

    r = compute_portfolio_normalized_allocation(
        equity_total=equity,
        free_cash=1000,
        open_notional=0,
        n_open=0,
        candidate_count=12,
        portfolio_pct=0.80,
        position_pct_cap=0.10,
        min_order=10,
    )
    assert r.ok
    assert r.allocation_usdt == pytest.approx(expected, rel=0.02)


def test_sum_open_notional_from_engine():
    eng = _Engine(100, positions=[_Pos("ZKP/USDT", 6149, 0.057), _Pos("ETH/USDT", 0.058, 1712)])
    total = sum_open_notional_from_engine(eng)
    assert 340 < total < 460


def test_scanner_candidate_count_dynamic():
    eng = _Engine(100)
    eng._scanner_dashboard = {"ranked_candidates": [{"pair": f"P{i}/USDT"} for i in range(8)]}
    n = resolve_scanner_candidate_count(eng, n_open=2)
    assert n >= 8


def test_compute_live_allocation_uses_portfolio_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "POSITION_SIZING_MODE", "portfolio_normalized")
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "MIN_ORDER_VALUE_QUOTE", 10)
    monkeypatch.setattr(config, "LIVE_MIN_NOTIONAL_QUOTE", 5)
    monkeypatch.setattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.80)
    monkeypatch.setattr(config, "MAX_POSITION_PCT", 0.10)
    monkeypatch.setattr(config, "MIN_FREE_QUOTE_FOR_NEW_ENTRY", 5)
    monkeypatch.setattr(config, "MIN_CASH_RESERVE_QUOTE", 0)
    monkeypatch.setattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 5.0, 5.0),
    )

    from execution import compute_live_allocation_usdt

    signal = SimpleNamespace(
        pair="BTC/USDT",
        final_score=0.65,
        regime="TREND",
        entry=60000,
        risk_compression_mult=1.0,
    )
    eng = _Engine(cash=1000, equity=1000)
    eng._scanner_dashboard = {"ranked_candidates": [{}] * 12}
    alloc, pool, block = compute_live_allocation_usdt(eng, signal)
    assert block == ""
    assert alloc <= 100.0 + 0.01
    assert pool >= 10
