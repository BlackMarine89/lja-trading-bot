"""Continuation-entry outcome rollups for online learning (shadow / observational)."""

from __future__ import annotations

import time
from typing import Any

from core.ml.learning_store import append_shadow_event, merge_learning_history


def record_continuation_trade_outcome(
    *,
    pair: str,
    result: str,
    exit_reason: str,
    pnl_quote: float,
    momentum_state: str = "",
    continuation_score: float = 0.0,
    rv_score: float = 0.0,
) -> None:
    """Append continuation metrics to ML stores (never blocks trading)."""
    win = result == "win"
    loss = result == "loss"
    tp_like = exit_reason in ("take_profit", "tp", "partial_tp", "trailing_tp")
    sl_like = exit_reason in ("stop_loss", "sl", "trailing_stop")

    patch: dict[str, Any] = {}
    if win:
        patch["continuation_wins"] = 1
    if loss:
        patch["continuation_losses"] = 1
    if tp_like:
        patch["continuation_tp"] = 1
    if sl_like:
        patch["continuation_sl"] = 1
    if momentum_state == "OVEREXTENDED" and loss:
        patch["overextension_reversals"] = 1
    if momentum_state in ("EARLY_CONTINUATION", "HEALTHY_RUNNER") and loss:
        patch["breakout_failures"] = 1

    if patch:
        merge_learning_history({"rolling": patch})

    append_shadow_event(
        {
            "event": "CONTINUATION_TRADE_OUTCOME",
            "observation_only": True,
            "pair": pair,
            "result": result,
            "exit_reason": exit_reason,
            "pnl_quote": round(float(pnl_quote or 0), 2),
            "momentum_state": momentum_state,
            "continuation_score": round(float(continuation_score or 0), 4),
            "rv_score": round(float(rv_score or 0), 4),
            "ts": time.time(),
        }
    )
