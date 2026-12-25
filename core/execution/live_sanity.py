"""
Live trading readiness — price/qty/pnl sanity before order commit.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def validate_live_price(
    pair: str,
    price: float,
    *,
    stale_ts: float = 0.0,
    bid: float = 0.0,
    ask: float = 0.0,
    spread_pct: float | None = None,
) -> tuple[bool, str]:
    from core.ml.price_sanity import (
        is_invalid_market_price,
        log_price_sanity_ok,
        log_price_sanity_reject,
    )

    tick_ts = stale_ts if stale_ts > 0 else 0.0
    if tick_ts <= 0 and stale_ts > 0:
        tick_ts = stale_ts
    invalid, reason = is_invalid_market_price(
        float(price),
        pair=str(pair or ""),
        bid=float(bid or 0),
        ask=float(ask or 0),
        tick_ts=float(tick_ts or 0),
        spread_pct=spread_pct,
    )
    if invalid:
        log_price_sanity_reject(pair=pair, reason=reason, price=float(price))
        return False, reason
    age_ms = max(0.0, (time.time() - tick_ts) * 1000.0) if tick_ts > 0 else 0.0
    log_price_sanity_ok(
        pair=pair,
        price=float(price),
        spread_pct=float(spread_pct or 0),
        tick_age_ms=age_ms,
    )
    return True, "ok"


def validate_live_qty(
    pair: str,
    qty: float,
    price: float,
    *,
    engine_sized: bool = False,
) -> tuple[bool, str]:
    if qty <= 0:
        if engine_sized:
            return True, "engine_sized"
        log.warning("[LIVE_QTY_REJECT] pair=%s qty=%s", pair, qty)
        return False, "zero_qty"
    notional = qty * price
    max_n = float(getattr(config, "LIVE_MAX_NOTIONAL_QUOTE", 500_000_000) or 500_000_000)
    if notional > max_n:
        log.warning(
            "[LIVE_QTY_REJECT] pair=%s notional=%.0f max=%.0f",
            pair,
            notional,
            max_n,
        )
        return False, "notional_explosion"
    min_n = float(getattr(config, "LIVE_MIN_NOTIONAL_QUOTE", 10_000) or 10_000)
    if engine_sized and notional < min_n:
        log.warning(
            "[LIVE_QTY_REJECT] pair=%s estimated_notional=%.0f below_min=%.0f",
            pair,
            notional,
            min_n,
        )
        return False, "below_min_notional"
    return True, "ok"


def validate_live_pnl_context(
    *,
    pair: str,
    expected_move_pct: float = 0.0,
) -> tuple[bool, str]:
    if abs(expected_move_pct) > float(getattr(config, "LIVE_MAX_EXPECTED_MOVE_PCT", 25.0) or 25.0):
        log.warning(
            "[LIVE_PNL_REJECT] pair=%s move_pct=%.2f",
            pair,
            expected_move_pct,
        )
        return False, "implausible_move"
    return True, "ok"


def live_entry_sanity_check(
    *,
    pair: str,
    price: float,
    qty: float,
    decision_trace: dict[str, Any] | None = None,
    engine_sized_order: bool = False,
) -> tuple[bool, str]:
    """Combined gate — False blocks live order."""
    from core.ml.synthetic_signal import is_synthetic_signal

    trace = decision_trace or {}
    if is_synthetic_signal(trace):
        log.warning("[LIVE_SANITY_BLOCK] pair=%s reason=synthetic_signal", pair)
        return False, "synthetic_signal"

    ok, reason = validate_live_price(pair, price)
    if not ok:
        log.warning("[LIVE_SANITY_BLOCK] pair=%s reason=%s", pair, reason)
        return False, reason

    ok, reason = validate_live_qty(
        pair,
        qty,
        price,
        engine_sized=engine_sized_order or qty <= 0,
    )
    if not ok:
        log.warning("[LIVE_SANITY_BLOCK] pair=%s reason=%s", pair, reason)
        return False, reason

    if isinstance(trace, dict):
        if not trace.get("execution_allowed") and not trace.get("live_allow"):
            return False, "execution_not_allowed"
        if trace.get("live_allow"):
            return True, "ok"
        mq = _f(trace.get("market_quality_score"))
        if mq <= 0:
            mq = _f(trace.get("final_mq_score"))
        if not trace.get("governance_finalized") and mq <= 0:
            return False, "governance_not_finalized"

    return True, "ok"
