"""Net-of-fee trade result classification."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.exchange.trade_result_accounting import (
    classify_trade_result,
    enrich_trade_fee_accounting,
    exit_net_profitable,
)
from execution import Position, check_consensus_micro_lock_exit


def test_classify_fee_churn_as_breakeven_not_win(monkeypatch) -> None:
    monkeypatch.setattr(config, "MIN_NET_WIN_QUOTE", 0.03, raising=False)
    assert classify_trade_result(0.01, notional_quote=20.0) == "breakeven"
    assert classify_trade_result(0.10, notional_quote=20.0) == "win"
    assert classify_trade_result(-0.10, notional_quote=20.0) == "loss"
    assert classify_trade_result(-0.01, notional_quote=20.0) == "loss"
    assert classify_trade_result(-0.001, notional_quote=20.0) == "loss"


def test_enrich_legacy_trade_relabels_gross_win_net_loss() -> None:
    row = enrich_trade_fee_accounting(
        {
            "pair": "IO/USDT",
            "entry_price": 100.0,
            "exit_price": 100.15,
            "qty": 0.2,
            "result": "win",
            "pnl_quote": 0.05,
        }
    )
    assert row["fee_included"] is True
    assert row["pnl_quote"] < 0.05
    assert row["result"] in ("breakeven", "loss")


def test_enrich_reads_quantity_field_not_only_qty() -> None:
    """trade_history.json stores size as ``quantity`` — must not infer huge qty."""
    row = enrich_trade_fee_accounting(
        {
            "pair": "ZBT/USDT",
            "entry_price": 0.12869987,
            "exit_price": 0.1287,
            "quantity": 77.5,
            "realized_pnl_quote": -0.02,
            "pnl_pct": -0.2004,
            "result": "loss",
        }
    )
    assert row["fee_included"] is True
    assert abs(row["pnl_quote"] - (-0.02)) < 0.05
    assert row["fee_total_quote"] < 1.0


def test_enrich_near_flat_without_qty_trusts_stored_net() -> None:
    """When size is unknown and move is ~flat, never explode fee estimate."""
    row = enrich_trade_fee_accounting(
        {
            "pair": "ZBT/USDT",
            "entry_price": 0.12869987,
            "exit_price": 0.1287,
            "realized_pnl_quote": -0.02,
            "pnl_pct": -0.2004,
            "result": "loss",
        }
    )
    assert abs(row["pnl_quote"] - (-0.02)) < 0.001
    assert row.get("fee_total_quote") is None or row.get("fee_total_quote", 0) < 1.0


def test_micro_lock_blocked_when_net_sub_breakeven(monkeypatch) -> None:
    monkeypatch.setattr(config, "FEE_ROUND_TRIP_TAKER", 0.002, raising=False)
    monkeypatch.setattr(config, "MIN_NET_WIN_QUOTE", 0.03, raising=False)
    pos = Position(
        id="t1",
        pair="NEAR/USDT",
        direction="long",
        entry_price=2.0,
        qty=10.0,
        real_qty=10.0,
        stop_loss=1.9,
        take_profit=2.2,
        atr=0.02,
        strategy_name="CONSENSUS_CONT",
        peak_profit_pct=0.006,
    )
    # Gross +0.3% but net below min win after 0.2% fees
    assert check_consensus_micro_lock_exit(pos, 2.006) == ""
    assert exit_net_profitable(pos, 2.006) is False
