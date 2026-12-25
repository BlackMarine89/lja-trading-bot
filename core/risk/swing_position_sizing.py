"""
Mathematical live position sizing from stop distance — isolated risk helper.

Does NOT place orders. Applies mandatory SL floors before sizing.
"""

from __future__ import annotations

import logging
from typing import Any

import config

from core.ml.swing_atr_bounds import (
    infer_asset_tier_from_pair,
    minimum_invalidation_distance,
    normalize_asset_tier,
)

log = logging.getLogger(__name__)


def _clamp_risk_pct(risk_pct: float) -> float:
    lo = float(getattr(config, "SWING_RISK_PCT_MIN", 1.0) or 1.0) / 100.0
    hi = float(getattr(config, "SWING_RISK_PCT_MAX", 2.0) or 2.0) / 100.0
    if lo > hi:
        lo, hi = hi, lo
    r = float(risk_pct or 0.0)
    if r > 1.0:
        r = r / 100.0
    if r < lo:
        log.info("[RISK_ENGINE_INIT] risk_pct_clamped low=%.4f -> %.4f", r, lo)
        return lo
    if r > hi:
        log.info("[RISK_ENGINE_INIT] risk_pct_clamped high=%.4f -> %.4f", r, hi)
        return hi
    return r


def _normalize_direction(direction: str) -> str:
    d = str(direction or "long").strip().lower()
    return "short" if d in ("short", "sell", "bear") else "long"


def apply_stop_loss_floor(
    entry_price: float,
    stop_loss_price: float,
    *,
    asset_tier: str | None = None,
    pair: str | None = None,
    atr_value: float = 0.0,
    direction: str = "long",
) -> tuple[float, bool, float]:
    """
    Force stop to at least tier floor distance when ML stop is too tight.

    Returns (final_stop_loss, floor_triggered, min_distance).
    """
    if entry_price <= 0:
        return stop_loss_price, False, 0.0

    tier = infer_asset_tier_from_pair(pair or "") if asset_tier is None else asset_tier
    tier_norm = normalize_asset_tier(str(tier))
    min_dist, atr_mult, pct_floor = minimum_invalidation_distance(
        entry_price, atr_value, tier_norm
    )
    if min_dist <= 0:
        return stop_loss_price, False, 0.0

    log.info(
        "[RISK_ENGINE_ATR_VAL] tier=%s atr=%s mult=%s min_distance=%s pct_floor=%.2f%%",
        tier_norm,
        atr_value,
        atr_mult,
        min_dist,
        pct_floor * 100.0,
    )

    dir_norm = _normalize_direction(direction)
    sl = float(stop_loss_price or 0.0)
    triggered = False

    if dir_norm == "long":
        if sl <= 0:
            sl = entry_price - min_dist
            triggered = True
        elif (entry_price - sl) < min_dist:
            sl = entry_price - min_dist
            triggered = True
    else:
        if sl <= 0:
            sl = entry_price + min_dist
            triggered = True
        elif (sl - entry_price) < min_dist:
            sl = entry_price + min_dist
            triggered = True

    if triggered:
        log.warning(
            "[RISK_ENGINE_FLOOR_TRIGGERED] tier=%s entry=%s ml_sl=%s final_sl=%s "
            "min_distance=%s direction=%s",
            tier_norm,
            entry_price,
            stop_loss_price,
            sl,
            min_dist,
            dir_norm,
        )

    return sl, triggered, min_dist


def calculate_live_position_size(
    total_equity: float,
    risk_pct: float,
    entry_price: float,
    stop_loss_price: float,
    *,
    pair: str | None = None,
    asset_tier: str | None = None,
    atr_value: float = 0.0,
    direction: str = "long",
) -> dict[str, Any]:
    """
    Size position from fixed fractional risk:

      Size = (Total Equity * Risk Pct) / |Entry Price - Stop Loss Price|

    Returns:
      {position_size_crypto, final_stop_loss_price, risk_amount_usdt}

    ``risk_amount_usdt`` is quote-currency risk notional (IDR on Indodax).
    Optional kwargs support floor override without changing the core formula signature.
    """
    log.info(
        "[RISK_ENGINE_INIT] equity=%s risk_pct=%s entry=%s stop=%s pair=%s",
        total_equity,
        risk_pct,
        entry_price,
        stop_loss_price,
        pair or "-",
    )

    result: dict[str, Any] = {
        "position_size_crypto": 0.0,
        "final_stop_loss_price": float(stop_loss_price or 0.0),
        "risk_amount_usdt": 0.0,
        "floor_triggered": False,
        "ok": False,
        "error": "",
    }

    equity = float(total_equity or 0.0)
    entry = float(entry_price or 0.0)
    if equity <= 0 or entry <= 0:
        result["error"] = "invalid_equity_or_entry"
        log.warning("[RISK_ENGINE_SIZE_CALC] invalid equity=%s entry=%s", equity, entry)
        return result

    risk_fraction = _clamp_risk_pct(risk_pct)
    final_sl, floor_triggered, min_dist = apply_stop_loss_floor(
        entry,
        float(stop_loss_price or 0.0),
        asset_tier=asset_tier,
        pair=pair,
        atr_value=atr_value,
        direction=direction,
    )
    result["final_stop_loss_price"] = round(final_sl, 8)
    result["floor_triggered"] = floor_triggered

    stop_distance = abs(entry - final_sl)
    if stop_distance <= 0:
        result["error"] = "zero_stop_distance"
        log.warning(
            "[RISK_ENGINE_SIZE_CALC] zero_stop_distance entry=%s sl=%s",
            entry,
            final_sl,
        )
        return result

    risk_amount = equity * risk_fraction
    qty = risk_amount / stop_distance

    result.update(
        {
            "ok": True,
            "position_size_crypto": round(max(0.0, qty), 12),
            "risk_amount_usdt": round(risk_amount, 4),
            "risk_pct_applied": round(risk_fraction * 100.0, 4),
            "stop_distance": round(stop_distance, 8),
            "min_invalidation_distance": round(min_dist, 8),
        }
    )

    log.info(
        "[RISK_ENGINE_SIZE_CALC] equity=%s risk_pct=%.4f%% risk_amount=%s "
        "entry=%s final_sl=%s stop_distance=%s qty=%s floor=%s",
        equity,
        risk_fraction * 100.0,
        risk_amount,
        entry,
        final_sl,
        stop_distance,
        qty,
        floor_triggered,
    )
    return result
