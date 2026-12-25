"""Equity floor incident classification tests."""

from __future__ import annotations

from core.execution.equity_floor_incident import (
    is_equity_floor_forced_liquidation_trade,
    tag_equity_floor_incident_trade,
)
from core.execution.exit_failure_classifier import classify_trade_outcome
from core.persistence.trade_history_json import trade_counts_toward_trading_history


def test_incident_trade_detected_by_id_and_window():
    t = {
        "trade_id": "f4ade943",
        "pair": "ADA/USDT",
        "exit_reason": "DEADLOCK TIME EXIT",
        "closed_at_str": "2026-06-18 17:59:10",
        "trade_outcome_class": "clean",
    }
    assert is_equity_floor_forced_liquidation_trade(t)


def test_incident_trade_not_in_trading_history():
    t = tag_equity_floor_incident_trade(
        {
            "trade_id": "f4ade943",
            "pair": "ADA/USDT",
            "exit_reason": "DEADLOCK TIME EXIT",
            "closed_at_str": "2026-06-18 17:59:10",
            "live_or_shadow": "live",
            "source": "LIVE",
        }
    )
    oc = classify_trade_outcome(t)
    assert oc["trade_outcome_class"] == "system_failure"
    assert oc["system_failure_reason"] == "equity_floor_forced_liquidation"
    assert oc["counts_toward_strategy_learning"] is False
    assert trade_counts_toward_trading_history(t) is False


def test_normal_deadlock_outside_incident_window_stays_clean():
    t = {
        "trade_id": "abc12345",
        "pair": "BTC/USDT",
        "exit_reason": "DEADLOCK TIME EXIT",
        "closed_at_str": "2026-06-10 12:00:00",
        "live_or_shadow": "live",
        "pnl_quote": -1.0,
        "hold_minutes": 2000,
    }
    assert not is_equity_floor_forced_liquidation_trade(t)
