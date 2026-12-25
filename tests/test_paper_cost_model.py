"""Tests for paper execution cost model."""

from __future__ import annotations

import config

from core.execution.paper_cost_model import (
    paper_close_economics,
    paper_entry_fill,
    paper_exit_fill,
    resolve_slippage_pct,
)


def test_paper_entry_fill_worse_than_mid():
    ent = paper_entry_fill(100.0, 10.0)
    assert ent["effective_price"] > 100.0
    assert ent["fee_entry_quote"] > 0
    assert ent["slippage_cost_quote"] > 0
    assert ent["spread_cost_quote"] > 0


def test_paper_exit_fill_worse_than_mid():
    ex = paper_exit_fill(100.0, 10.0)
    assert ex["effective_price"] < 100.0
    assert ex["fee_exit_quote"] > 0


def test_paper_close_economics_net_below_mid_gross():
    bd = paper_close_economics(entry_mid=100.0, exit_mid=101.0, qty=10.0)
    assert bd["pnl_gross_mid_quote"] == 10.0
    assert bd["pnl_quote"] < bd["pnl_gross_mid_quote"]
    assert bd["fee_paid_quote"] > 0
    assert bd["total_execution_drag_quote"] > bd["fee_paid_quote"]


def test_illiquid_pair_higher_slippage(monkeypatch):
    monkeypatch.setattr(config, "PAPER_LIQ_VOLUME_24H_USDT", 500_000.0)
    low = resolve_slippage_pct("FOO/USDT", {"volume": 1.0, "last": 1.0})
    high = resolve_slippage_pct("FOO/USDT", {"quoteVolume": 9_000_000.0})
    assert low > high


def test_bybit_taker_fee_rate_default():
    assert float(getattr(config, "PAPER_FEE_RATE_TAKER", 0)) == 0.001
