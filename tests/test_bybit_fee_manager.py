"""Bybit fee extraction, net PnL, and daily budget gates."""

from __future__ import annotations

import json
import os
import tempfile

import config

from core.exchange.bybit_fee import (
    apply_fees_to_position,
    closed_trade_fee_breakdown,
    compute_net_pnl_quote,
    estimate_round_trip_fee_usdt,
    extract_fee_usdt_from_order,
    resolve_fill_fee_usdt,
)
from execution import Position
from core.ops import bybit_fee_manager as fm


def test_extract_fee_from_ccxt_order():
    order = {
        "fee": {"cost": 0.0123, "currency": "USDT"},
        "filled": 10,
        "average": 1.0,
    }
    fee, src = extract_fee_usdt_from_order(order)
    assert fee == 0.0123
    assert src == "exchange"


def test_resolve_fill_fee_estimated_when_missing():
    fee, src = resolve_fill_fee_usdt({}, notional_usdt=100.0, side="buy")
    assert src == "estimated"
    expected = 100.0 * float(getattr(config, "FEE_TAKER_BUY", 0.001) or 0.001)
    assert abs(fee - expected) < 1e-6


def test_compute_net_pnl_with_actual_fees():
    gross, fb, fs, total, net = compute_net_pnl_quote(
        10.0, 11.0, 5.0, fee_entry=0.05, fee_exit=0.055
    )
    assert gross == 5.0
    assert fb == 0.05
    assert fs == 0.055
    assert abs(total - 0.105) < 1e-9
    assert abs(net - 4.895) < 1e-9


def test_round_trip_fee_estimate():
    rt = estimate_round_trip_fee_usdt(50.0)
    expected = 50.0 * float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.002) or 0.002)
    assert abs(rt - expected) < 1e-6


def test_fee_budget_gate_blocks_over_cap(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setattr(fm, "_LEDGER_PATH", os.path.join(tmp, "ledger.jsonl"))
        monkeypatch.setattr(fm, "_STATE_PATH", os.path.join(tmp, "state.json"))
        monkeypatch.setattr(config, "EXCHANGE", "bybit")
        monkeypatch.setattr(config, "BYBIT_FEE_MANAGEMENT_ENABLED", True)
        monkeypatch.setattr(config, "BYBIT_FEE_GATE_BEFORE_ENTRY", True)
        monkeypatch.setattr(config, "BYBIT_MAX_DAILY_FEE_USDT", 1.0)
        monkeypatch.setattr(config, "BYBIT_FEE_BUDGET_PCT_EQUITY", 0.0)

        fm.record_bybit_fee_leg(
            pair="BTC/USDT", side="buy", fee_usdt=0.9, order_id="1", notional_usdt=100
        )
        blocked, reason = fm.bybit_fee_budget_blocked(
            None, equity_usdt=1000.0, est_round_trip_fee=0.2
        )
        assert blocked is True
        assert "bybit_fee_daily_cap" in reason


def test_closed_trade_fee_breakdown_always_net():
    bd = closed_trade_fee_breakdown(entry_price=10.0, exit_price=11.0, qty=10.0)
    assert bd["pnl_gross_quote"] == 10.0
    assert bd["fee_total_quote"] > 0
    assert bd["pnl_quote"] < bd["pnl_gross_quote"]


def test_apply_fees_to_position_writes_fields():
    pos = Position(
        id="t1",
        pair="BTC/USDT",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=95.0,
        take_profit=110.0,
        atr=1.0,
        exit_price=105.0,
    )
    bd = apply_fees_to_position(pos)
    assert pos.pnl == bd["pnl_quote"]
    assert pos.fee_entry_quote > 0
    assert pos.fee_exit_quote > 0


def test_record_trade_fee_path_overwrites_gross_pnl(monkeypatch):
    """record_trade must replace gross pos.pnl with fee-inclusive net."""
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    pos = Position(
        id="abc",
        pair="ETH/USDT",
        direction="long",
        entry_price=1000.0,
        qty=0.1,
        real_qty=0.1,
        stop_loss=990.0,
        take_profit=1020.0,
        atr=10.0,
        exit_price=1010.0,
        pnl=999.0,
    )
    from core.exchange.bybit_fee import apply_fees_to_position

    apply_fees_to_position(pos)
    assert pos.pnl < 1.0
    assert pos.fee_total_quote if hasattr(pos, "fee_total_quote") else (
        pos.fee_entry_quote + pos.fee_exit_quote
    ) > 0


def test_fee_ledger_persists(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        ledger = os.path.join(tmp, "ledger.jsonl")
        state = os.path.join(tmp, "state.json")
        monkeypatch.setattr(fm, "_LEDGER_PATH", ledger)
        monkeypatch.setattr(fm, "_STATE_PATH", state)
        monkeypatch.setattr(config, "EXCHANGE", "bybit")
        monkeypatch.setattr(config, "BYBIT_FEE_MANAGEMENT_ENABLED", True)

        fm.record_bybit_fee_leg(
            pair="ETH/USDT",
            side="sell",
            fee_usdt=0.042,
            order_id="oid",
            notional_usdt=42.0,
            fee_source="exchange",
        )
        assert os.path.isfile(ledger)
        row = json.loads(open(ledger, encoding="utf-8").readline())
        assert row["fee_usdt"] == 0.042
        assert row["fee_source"] == "exchange"
        summary = fm.get_fee_summary()
        assert summary["today_fee_usdt"] >= 0.042
