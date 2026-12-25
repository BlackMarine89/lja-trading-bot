"""
Dynamic ATR swing invalidation bounds for ML / signal generation.

Isolated utility — no order placement, no persistence, no event-loop coupling.
Call from inference paths before emitting stop-loss levels to execution.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

import pandas as pd

import config

log = logging.getLogger(__name__)

AssetTier = Literal["tier1", "tier2"]
Direction = Literal["long", "short"]

_TIER1_BASES = frozenset({"BTC", "ETH"})


def infer_asset_tier_from_pair(pair: str) -> AssetTier:
    """Map trading pair to tier1 (BTC/ETH) or tier2 (altcoins)."""
    base = str(pair or "").strip().upper().split("/")[0]
    if base in _TIER1_BASES:
        return "tier1"
    return "tier2"


def normalize_asset_tier(asset_tier: str) -> AssetTier:
    t = str(asset_tier or "tier2").strip().lower()
    if t in ("tier1", "1", "major", "btc_eth", "btc", "eth"):
        return "tier1"
    return "tier2"


def _normalize_direction(direction: str) -> Direction:
    d = str(direction or "long").strip().lower()
    if d in ("short", "sell", "bear"):
        return "short"
    return "long"


def _tier_params(asset_tier: AssetTier) -> tuple[float, float]:
    """Return (atr_multiplier, pct_floor_decimal)."""
    if asset_tier == "tier1":
        atr_mult = float(getattr(config, "SWING_TIER1_ATR_MULT", 1.5) or 1.5)
        pct_floor = float(getattr(config, "SWING_TIER1_SL_PCT_FLOOR", 5.0) or 5.0) / 100.0
    else:
        atr_mult = float(getattr(config, "SWING_TIER2_ATR_MULT", 2.0) or 2.0)
        pct_floor = float(getattr(config, "SWING_TIER2_SL_PCT_FLOOR", 10.0) or 10.0) / 100.0
    return atr_mult, pct_floor


def compute_true_atr(dataframe: pd.DataFrame, period: int | None = None) -> float:
    """
    Wilder-style True Range ATR (EMA-smoothed), last bar value in price units.
    """
    period = int(period or getattr(config, "SWING_ATR_PERIOD", 14) or 14)
    if dataframe is None or dataframe.empty or len(dataframe) < period + 2:
        return 0.0
    required = ("high", "low", "close")
    if not all(c in dataframe.columns for c in required):
        return 0.0
    df = dataframe
    prev = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev).abs(),
            (df["low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(span=period, adjust=False).mean().iloc[-1]
    return float(atr) if pd.notna(atr) else 0.0


def minimum_invalidation_distance(
    entry_price: float,
    atr_value: float,
    asset_tier: AssetTier,
) -> tuple[float, float, float]:
    """
    Safer (wider) invalidation distance: max(atr_mult * ATR, pct_floor * entry).
    Returns (distance, atr_mult, pct_floor_decimal).
    """
    if entry_price <= 0:
        return 0.0, 0.0, 0.0
    atr_mult, pct_floor = _tier_params(asset_tier)
    atr_component = atr_mult * max(0.0, float(atr_value or 0.0))
    pct_component = pct_floor * entry_price
    return max(atr_component, pct_component), atr_mult, pct_floor


def calculate_ml_swing_bounds(
    dataframe: pd.DataFrame,
    asset_tier: str,
    direction: str,
) -> dict[str, Any]:
    """
    Compute ML swing invalidation from operational OHLCV (H4/D1/primary).

    Returns payload fields required by inference consumers:
      - predicted_direction
      - entry_price_target
      - suggested_stop_loss
    Plus diagnostic fields (atr_value, multipliers, distances).
    """
    tier = normalize_asset_tier(asset_tier)
    dir_norm = _normalize_direction(direction)
    period = int(getattr(config, "SWING_ATR_PERIOD", 14) or 14)

    out: dict[str, Any] = {
        "ok": False,
        "predicted_direction": dir_norm,
        "entry_price_target": 0.0,
        "suggested_stop_loss": 0.0,
        "atr_value": 0.0,
        "atr_period": period,
        "atr_multiplier": 0.0,
        "pct_floor": 0.0,
        "min_invalidation_distance": 0.0,
        "asset_tier": tier,
        "error": "",
    }

    if dataframe is None or dataframe.empty:
        out["error"] = "empty_dataframe"
        log.warning("[ML_SWING_BOUNDS] empty_dataframe tier=%s direction=%s", tier, dir_norm)
        return out

    if "close" not in dataframe.columns:
        out["error"] = "missing_close_column"
        log.warning("[ML_SWING_BOUNDS] missing_close tier=%s", tier)
        return out

    entry = float(dataframe["close"].iloc[-1])
    if entry <= 0:
        out["error"] = "invalid_entry_price"
        log.warning("[ML_SWING_BOUNDS] invalid_entry tier=%s entry=%s", tier, entry)
        return out

    atr_val = compute_true_atr(dataframe, period=period)
    distance, atr_mult, pct_floor = minimum_invalidation_distance(entry, atr_val, tier)

    if distance <= 0:
        out["error"] = "zero_invalidation_distance"
        log.warning(
            "[ML_SWING_BOUNDS] zero_distance tier=%s entry=%s atr=%s",
            tier,
            entry,
            atr_val,
        )
        return out

    if dir_norm == "long":
        suggested_sl = entry - distance
    else:
        suggested_sl = entry + distance

    out.update(
        {
            "ok": True,
            "entry_price_target": round(entry, 8),
            "suggested_stop_loss": round(suggested_sl, 8),
            "atr_value": round(atr_val, 8),
            "atr_multiplier": atr_mult,
            "pct_floor": pct_floor,
            "min_invalidation_distance": round(distance, 8),
        }
    )

    log.info(
        "[ML_SWING_BOUNDS] tier=%s direction=%s entry=%s atr=%s mult=%s "
        "distance=%s suggested_sl=%s",
        tier,
        dir_norm,
        entry,
        atr_val,
        atr_mult,
        distance,
        suggested_sl,
    )
    if atr_val <= 0 and pct_floor * entry >= distance:
        log.info(
            "[ML_SWING_FLOOR_TRIGGERED] tier=%s pct_floor=%.2f%% used (atr_unavailable)",
            tier,
            pct_floor * 100.0,
        )
    elif atr_mult * atr_val < pct_floor * entry:
        log.info(
            "[ML_SWING_FLOOR_TRIGGERED] tier=%s pct_floor=%.2f%% wider_than_atr",
            tier,
            pct_floor * 100.0,
        )

    return out


def enrich_ml_signal_payload(
    payload: dict[str, Any],
    dataframe: pd.DataFrame,
    *,
    pair: str = "",
    asset_tier: str | None = None,
    direction: str = "long",
) -> dict[str, Any]:
    """
    Merge swing bounds into an existing ML inference dict (non-destructive).

    Manual integration helper — call after model scoring, before execution handoff.
    """
    tier = asset_tier or infer_asset_tier_from_pair(pair)
    bounds = calculate_ml_swing_bounds(dataframe, tier, direction)
    merged = dict(payload)
    merged["swing_bounds"] = bounds
    if bounds.get("ok"):
        merged["predicted_direction"] = bounds["predicted_direction"]
        merged["entry_price_target"] = bounds["entry_price_target"]
        merged["suggested_stop_loss"] = bounds["suggested_stop_loss"]
        merged["atr_value"] = bounds["atr_value"]
    return merged
