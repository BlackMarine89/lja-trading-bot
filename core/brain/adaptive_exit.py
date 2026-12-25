"""
Adaptive Exit — bridge between adaptive_config and exit layers.

Membaca parameter override dari LLM dan menerapkan ke exit decisions.
Dipanggil dari execution.py saat menentukan exit.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def get_adaptive_profit_floor_pct(pair: str = "", fallback: float = 0.015) -> float:
    """Get profit floor % from adaptive config (per-pair or global)."""
    try:
        from core.brain.adaptive_config import get_param
        return get_param("profit_floor_pct", pair=pair, fallback=fallback)
    except Exception:
        return fallback


def get_adaptive_trailing_stop_pct(pair: str = "", fallback: float = 0.03) -> float:
    """Get trailing stop % from adaptive config."""
    try:
        from core.brain.adaptive_config import get_param
        return get_param("trailing_stop_pct", pair=pair, fallback=fallback)
    except Exception:
        return fallback


def get_adaptive_hard_stop_pct(pair: str = "", fallback: float = 0.08) -> float:
    """Get hard stop % from adaptive config."""
    try:
        from core.brain.adaptive_config import get_param
        return get_param("hard_stop_pct", pair=pair, fallback=fallback)
    except Exception:
        return fallback


def get_adaptive_hold_duration(pair: str = "", fallback: float = 120) -> float:
    """Get minimum hold duration in minutes from adaptive config."""
    try:
        from core.brain.adaptive_config import get_param
        return get_param("hold_duration_min", pair=pair, fallback=fallback)
    except Exception:
        return fallback


def get_adaptive_exit_aggressiveness(pair: str = "", fallback: float = 0.5) -> float:
    """Get exit aggressiveness (0=conservative, 1=aggressive)."""
    try:
        from core.brain.adaptive_config import get_param
        return get_param("exit_aggressiveness", pair=pair, fallback=fallback)
    except Exception:
        return fallback


def should_hold_longer(pair: str = "", current_pnl_pct: float = 0.0,
                       peak_pnl_pct: float = 0.0, hold_minutes: float = 0) -> bool:
    """
    LLM-driven hold decision. Returns True if LLM recommends holding longer.

    This is the KEY function that allows LLM to override Python exit logic.
    When Python wants to exit (profit floor, trailing), this function can
    veto the exit if LLM determines the position should be held.
    """
    try:
        from core.brain.adaptive_config import get_param, load_config

        cfg = load_config()
        aggressiveness = get_param("exit_aggressiveness", pair=pair)

        # Low aggressiveness = hold longer (conservative)
        # High aggressiveness = exit faster (aggressive)
        if aggressiveness < 0.3:
            # Very conservative — hold unless loss is significant
            if current_pnl_pct > -3.0:  # still within reasonable loss
                return True

        if aggressiveness < 0.5:
            # Somewhat conservative — hold if still profitable or small loss
            if current_pnl_pct > -1.5 and peak_pnl_pct > 1.0:
                return True

        # Check per-pair override
        pair_cfg = cfg.get("pairs", {}).get(pair, {})
        if pair_cfg.get("hold_override") is True:
            return True

    except Exception:
        pass

    return False


def get_effective_stop_loss(pair: str = "", entry_price: float = 0,
                            default_sl_pct: float = 0.08) -> float:
    """
    Get effective stop loss % considering adaptive config.
    Returns stop loss PRICE (not percentage).
    """
    sl_pct = get_adaptive_hard_stop_pct(pair=pair, fallback=default_sl_pct)
    if entry_price > 0:
        return entry_price * (1 - sl_pct)
    return sl_pct


def get_effective_profit_floor(pair: str = "", entry_price: float = 0,
                                peak_pnl_pct: float = 0,
                                default_floor_pct: float = 0.015) -> float:
    """
    Get effective profit floor PRICE considering adaptive config.
    Returns profit floor PRICE (not percentage).
    """
    floor_pct = get_adaptive_profit_floor_pct(pair=pair, fallback=default_floor_pct)
    if entry_price > 0:
        return entry_price * (1 + floor_pct)
    return floor_pct