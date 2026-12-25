"""Tests for counterfactual forensic export."""

from __future__ import annotations

from core.analytics.counterfactual_export import (
    classify_counterfactual,
    compute_summary,
    enrich_trade,
)


def test_classify_type_b_loss_then_rise():
    assert classify_counterfactual(pnl_pct=-2.0, post_24h_move=5.0) == "TYPE_B_RIGHT_DIR_BAD_TIMING"


def test_classify_type_a_loss_then_fall():
    assert classify_counterfactual(pnl_pct=-3.0, post_24h_move=-2.0) == "TYPE_A_WRONG_DIRECTION"


def test_classify_type_c_profit_left():
    assert classify_counterfactual(pnl_pct=1.5, post_24h_move=8.0) == "TYPE_C_EXIT_TOO_EARLY"


def test_summary_key_metric():
    rows = [
        {"pnl_pct": -1.0, "pnl_quote": -1, "move_pct_24h_after_exit": 3.0, "price_24h_status": "ok"},
        {"pnl_pct": -2.0, "pnl_quote": -2, "move_pct_24h_after_exit": -2.0, "price_24h_status": "ok"},
        {"pnl_pct": 1.0, "pnl_quote": 1, "move_pct_24h_after_exit": 1.0, "price_24h_status": "ok"},
    ]
    s = compute_summary(rows)
    assert s["losses_total"] == 2
    assert s["losses_with_24h_data"] == 2
    assert s["losses_rose_significantly_24h"] == 1
    assert s["pct_losses_rose_24h"] == 50.0


def test_enrich_adds_sector_and_confidence():
    tr = enrich_trade(
        {
            "trade_id": "abc",
            "pair": "BTC/USDT",
            "opened_at": "2026-06-01 10:00:00",
            "closed_at_str": "2026-06-01 12:00:00",
            "realized_pnl_pct": 0.5,
            "strategy_name": "CONSENSUS_CONT",
            "regime": "TRENDING",
        },
        {"abc": {"final_score": 0.77, "mfe_pct": 1.2}},
    )
    assert tr["symbol"] == "BTCUSDT"
    assert tr["sector"] == "STORE_OF_VALUE"
    assert tr["confidence"] == 0.77
    assert tr["entry_reason"] == "CONSENSUS_CONT"
