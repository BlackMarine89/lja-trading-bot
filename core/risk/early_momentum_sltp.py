"""
EARLY_MOMENTUM SL/TP — aligned with MIN_RISK_REWARD and USDT price precision.
"""

from __future__ import annotations

import logging
from typing import Any

import config
from core.risk.signal_rr_guard import (
    long_planned_rr,
    min_risk_reward,
    round_signal_price,
)

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def build_early_momentum_sltp(
    *,
    pair: str,
    entry: float,
    atr: float,
    swing_low: float,
) -> tuple[float, float, float] | None:
    """
    Build long SL/TP for EARLY_MOMENTUM.

    - SL: tighter of swing vs ATR invalidation, capped by max SL width.
    - TP: entry + risk * MIN_RISK_REWARD (not fixed 3.5% cap alone).
    - Prices rounded via Bybit tick / magnitude decimals.

    Returns (stop_loss, take_profit, planned_rr) or None if reject.
    """
    entry = _f(entry)
    atr = _f(atr)
    if entry <= 0 or atr <= 0:
        return None

    min_rr = min_risk_reward()
    max_sl_pct = _f(getattr(config, "EARLY_MOMENTUM_MAX_SL_PCT", 0.025), 0.025)
    max_tp_pct = _f(getattr(config, "EARLY_MOMENTUM_MAX_TP_PCT", 0.05), 0.05)
    max_sl_pct = max(0.005, min(max_sl_pct, 0.15))
    max_tp_pct = max(min_rr * max_sl_pct, min(max_tp_pct, 0.25))

    atr_pct = atr / entry
    sl_atr = entry * (1.0 - max(atr_pct * 1.2, 0.008))
    sl_swing = _f(swing_low) * 0.998
    # Tighter stop = higher price (closer to entry) for longs.
    sl = max(sl_swing, sl_atr)
    sl_floor = entry * (1.0 - max_sl_pct)
    sl = max(sl, sl_floor)

    if sl >= entry * (1.0 - 1e-9):
        return None

    risk = entry - sl
    tp = entry + risk * min_rr

    sl_r = round_signal_price(pair, sl)
    risk = entry - sl_r
    if risk <= 0:
        return None
    tp_target = entry + risk * min_rr
    if (tp_target - entry) / entry > max_tp_pct + 1e-6:
        return None

    tp_r = round_signal_price(pair, tp_target)
    rr = long_planned_rr(entry, sl_r, tp_r)
    if rr + 1e-9 < min_rr:
        bump = 10 ** (-5) if entry < 1.0 else 10 ** (-4)
        tp_r = round_signal_price(pair, tp_target + bump)
        rr = long_planned_rr(entry, sl_r, tp_r)
    if rr + 1e-9 < min_rr:
        log.debug(
            "[EARLY_MOMENTUM_SLTP] reject post_round rr=%.3f < %.2f pair=%s",
            rr,
            min_rr,
            pair,
        )
        return None

    return sl_r, tp_r, rr
