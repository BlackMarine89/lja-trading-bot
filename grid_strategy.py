"""
grid_strategy.py — Grid Trading Strategy (SIDEWAYS regime fallback)
────────────────────────────────────────────────────────────────────
Activates when:
  • Regime = SIDEWAYS
  • Standard trend/mean-reversion signal failed RR check
  • ATR is sufficient (>= GRID_MIN_ATR_PCT)

Grid logic:
  • Places N limit buy orders spaced ATR × GRID_SPACING_ATR_MULT apart
  • Each level targets TP = level_entry + ATR × GRID_TP_ATR_MULT
  • SL = lowest_level - ATR × 1.0  (hard stop below the grid)
  • Total exposure capped at GRID_MAX_EXPOSURE_PCT of balance

On Indodax spot: every grid level is a separate limit buy → separate Position.
Each Position uses the existing execution engine, risk manager, and exit logic.
This means:
  • Grid levels count toward MAX_OPEN_POSITIONS
  • Each level's TP/SL is monitored by _poll_position each cycle
  • No special close logic needed — standard exit applies

Disabled when:
  • Regime shifts to TRENDING (close_all flag returned)
  • HIGH_VOLATILITY detected (grid caught in fast move)
  • MAX_OPEN_POSITIONS already at limit

The module is stateless — it generates a list of GridLevel namedtuples
that main.py submits one by one via engine.open_position().
It does NOT place orders directly.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Optional

import config

log = logging.getLogger(__name__)


# ══════════════════════════════════════════════
# DATA TYPES
# ══════════════════════════════════════════════

@dataclass
class GridLevel:
    """
    One level of a grid deployment.
    Caller submits each level as a Signal-like object to engine.open_position().
    """
    pair:          str
    level_number:  int     # 1 = closest to entry (most likely to fill first)
    buy_price:     float   # limit buy price for this level (IDR)
    tp_price:      float   # take profit for this level (IDR)
    sl_price:      float   # shared stop loss for the whole grid (IDR)
    qty_fraction:  float   # fraction of total allocation (1/grid_levels)
    atr_pct:       float   # ATR / entry at time of grid creation


@dataclass
class GridPlan:
    """Complete grid deployment plan for one pair."""
    pair:        str
    levels:      list[GridLevel]
    entry_price: float   # reference price (current bid)
    grid_sl:     float   # stop loss below the lowest level
    atr_val:     float
    atr_pct:     float
    regime:      str     = "SIDEWAYS"
    reason:      str     = ""


# ══════════════════════════════════════════════
# MAIN FUNCTION
# ══════════════════════════════════════════════

def build_grid_plan(
    pair:          str,
    entry_price:   float,
    atr_val:       float,
    balance:       float,
    open_slots:    int,          # MAX_OPEN_POSITIONS - current_open_positions
) -> Optional[GridPlan]:
    """
    Build a grid plan for SIDEWAYS regime entry.

    Returns GridPlan (with levels list) or None if conditions not met.

    Design rules:
      1. Never exceeds GRID_MAX_EXPOSURE_PCT of balance across all levels
      2. Never uses more slots than open_slots (respects MAX_OPEN_POSITIONS)
      3. Level 1 is at current price, each lower level spaced ATR × spacing
      4. All levels share a single SL (ATR × 1.5 below the lowest level)
      5. TP per level = level_buy_price + ATR × GRID_TP_ATR_MULT

    Why SIDEWAYS only:
      In a trending market, a grid below price will fill levels as price
      drops — but in a trend, price may keep falling, triggering the grid
      SL before any TP is hit. Grids work best when price oscillates.
    """
    if entry_price <= 0 or atr_val <= 0 or balance <= 0:
        return None

    # ── Config ────────────────────────────────────────────────────
    grid_enabled    = getattr(config, "GRID_ENABLED",           True)
    max_levels      = getattr(config, "GRID_LEVELS",            3)
    spacing_mult    = getattr(config, "GRID_SPACING_ATR_MULT",  0.6)
    tp_mult         = getattr(config, "GRID_TP_ATR_MULT",       1.0)
    max_exposure_pct = getattr(config, "GRID_MAX_EXPOSURE_PCT", 0.30)
    min_atr_pct     = getattr(config, "GRID_MIN_ATR_PCT",       0.002)

    if not grid_enabled:
        log.info(f"[GRID] {pair} — GRID_ENABLED=False, skipping")
        return None

    atr_pct = atr_val / entry_price

    # ── Guard: minimum ATR ────────────────────────────────────────
    if atr_pct < min_atr_pct:
        log.info(
            f"[GRID] {pair} SKIP — ATR={atr_pct*100:.3f}% < "
            f"min={min_atr_pct*100:.2f}% (too tight to profit after fees)"
        )
        return None

    # ── Guard: available position slots ──────────────────────────
    if open_slots <= 0:
        log.info(f"[GRID] {pair} SKIP — no open position slots available")
        return None

    # Use fewer levels if constrained by open slots
    n_levels = min(max_levels, open_slots)

    # ── Exposure cap ──────────────────────────────────────────────
    max_total_cost  = balance * max_exposure_pct
    cost_per_level  = max_total_cost / n_levels
    qty_per_level   = cost_per_level / entry_price   # approx — actual fills may vary

    min_order_quote   = getattr(config, "MIN_ORDER_VALUE_QUOTE", 10_000)
    if cost_per_level < min_order_quote:
        log.info(
            f"[GRID] {pair} SKIP — cost_per_level={cost_per_level:,.0f} IDR < "
            f"exchange minimum {min_order_quote:,} IDR"
        )
        return None

    # ── Build levels ──────────────────────────────────────────────
    grid_spacing = atr_val * spacing_mult
    levels       = []

    for i in range(n_levels):
        level_price = entry_price - (i * grid_spacing)
        if level_price <= 0:
            break
        tp_price = level_price + atr_val * tp_mult
        levels.append(
            GridLevel(
                pair         = pair,
                level_number = i + 1,
                buy_price    = round(level_price),
                tp_price     = round(tp_price),
                sl_price     = 0,   # filled below (shared SL)
                qty_fraction = 1.0 / n_levels,
                atr_pct      = atr_pct,
            )
        )

    if not levels:
        return None

    # ── Shared SL below all levels ────────────────────────────────
    # Placed 1.5× ATR below the LOWEST level's buy price
    lowest_level_price = levels[-1].buy_price
    grid_sl = round(lowest_level_price - atr_val * 1.5)

    # Sanity: SL must be positive and below lowest level
    if grid_sl <= 0 or grid_sl >= lowest_level_price:
        log.warning(
            f"[GRID] {pair} invalid SL={grid_sl:,} — skipping grid"
        )
        return None

    # Apply shared SL to all levels
    for lvl in levels:
        lvl.sl_price = grid_sl

    reason = (
        f"GRID | SIDEWAYS regime | {n_levels} levels | "
        f"spacing={grid_spacing/entry_price*100:.2f}% ({spacing_mult}×ATR) | "
        f"ATR={atr_pct*100:.3f}%"
    )

    log.info(
        f"[GRID] {pair} Activated | "
        f"levels={n_levels}  spacing={grid_spacing:,.0f} IDR ({spacing_mult}×ATR) | "
        f"entry≈{entry_price:,.0f}  sl={grid_sl:,}  "
        f"cost_per_level={cost_per_level:,.0f} IDR"
    )
    for lvl in levels:
        log.info(
            f"[GRID] {pair} Level {lvl.level_number} | "
            f"buy={lvl.buy_price:,}  tp={lvl.tp_price:,}  sl={grid_sl:,} | "
            f"distance_from_entry={abs(lvl.buy_price - entry_price)/entry_price*100:.2f}%"
        )

    return GridPlan(
        pair        = pair,
        levels      = levels,
        entry_price = entry_price,
        grid_sl     = grid_sl,
        atr_val     = atr_val,
        atr_pct     = atr_pct,
        reason      = reason,
    )


def should_disable_grid(regime: str, atr_pct: float) -> tuple[bool, str]:
    """
    Returns (True, reason) when grid should be disabled/cancelled.

    Called each cycle from _monitor_positions when grid positions are open.
    Conditions:
      • Regime shifted to TRENDING → trend has started, grid fills below price
        will now be against the trend; cancel unfilled levels
      • HIGH_VOLATILITY → fast move may blow through SL before TP
    """
    if regime == "TRENDING":
        return True, "regime shifted to TRENDING — cancelling unfilled grid levels"

    if regime == "HIGH_VOLATILITY":
        high_vol_atr = getattr(config, "REGIME_ATR_HIGH_PCT", 0.025)
        if atr_pct >= high_vol_atr:
            return True, f"HIGH_VOLATILITY detected (atr={atr_pct*100:.2f}%) — grid unsafe"

    return False, ""


def grid_to_signal(level: GridLevel) -> object:
    """
    Convert a GridLevel into a Signal-compatible object for engine.open_position().

    The Signal class is in strategy.py — we avoid importing it here to
    prevent circular imports. Instead we return a SimpleNamespace that
    duck-types as a Signal for the fields execution.py reads.
    """
    from types import SimpleNamespace
    return SimpleNamespace(
        pair          = level.pair,
        direction     = "long",
        entry         = float(level.buy_price),   # proxy-scale same as IDR (no rescaling needed)
        stop_loss     = float(level.sl_price),
        take_profit   = float(level.tp_price),
        atr           = level.buy_price * level.atr_pct,
        reason        = f"GRID level {level.level_number}",
        strategy_name = "GRID",
        signal_score  = 3,   # baseline score for grid trades
        regime        = "SIDEWAYS",
    )
