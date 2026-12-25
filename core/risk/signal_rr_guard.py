"""
Signal SL/TP helpers — planned RR and live entry guard (MIN_RISK_REWARD aligned).
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def min_risk_reward() -> float:
    return max(0.5, _f(getattr(config, "MIN_RISK_REWARD", 2.0), 2.0))


def live_rr_guard_enabled() -> bool:
    """When off: fixed SL risk floor + market-adaptive TP; no min RR at live commit."""
    return bool(getattr(config, "LIVE_RR_GUARD_ENABLED", False))


def entry_min_rr_for_strategy(strategy_name: str = "") -> float:
    """
    Strategy-specific RR floor at live commit.

    CONSENSUS_CONT is built with CONSENSUS_FALLBACK_MIN_RR (~1.35); global
    MIN_RISK_REWARD (2.0) applies to TREND / EARLY_MOMENTUM / other handlers.
    """
    strat = str(strategy_name or "").strip().upper()
    if strat == "CONSENSUS_CONT":
        try:
            from core.intelligence.consensus_signal_fallback import consensus_fallback_min_rr

            return max(0.5, _f(consensus_fallback_min_rr(), 1.35))
        except Exception:
            return max(0.5, _f(getattr(config, "CONSENSUS_FALLBACK_MIN_RR", 1.35), 1.35))
    if strat == "TREND":
        return max(0.5, _f(getattr(config, "TREND_LIVE_MIN_RR", None), min_risk_reward()))
    return min_risk_reward()


def entry_min_rr_with_context(
    strategy_name: str = "",
    *,
    regime: str = "",
    atr_pct: float = 0.0,
) -> float:
    """RR floor including volatile-regime bump (audit P1)."""
    floor = entry_min_rr_for_strategy(strategy_name)
    if not live_rr_guard_enabled():
        return floor
    vol_thr = float(getattr(config, "VOLATILE_ATR_PCT_THRESHOLD", 0.025) or 0.025)
    vol_min = float(getattr(config, "VOLATILE_MIN_RR", min_risk_reward()) or min_risk_reward())
    regime_u = str(regime or "").upper()
    volatile = "VOLATILE" in regime_u
    if not volatile and atr_pct > 0 and vol_thr > 0:
        volatile = atr_pct >= vol_thr
    if volatile:
        floor = max(floor, vol_min)
    return floor


def round_signal_price(pair: str, price: float) -> float:
    """
    Pair-aware price rounding — exchange tick when available; else magnitude decimals.
    Avoids round(x, 2) on USDT micro prices (e.g. HBAR ~0.087).
    """
    px = _f(price)
    if px <= 0:
        return px
    norm = str(pair or "").strip().upper()
    if "/USDT" in norm or norm.endswith("USDT"):
        try:
            from data import get_live_exchange

            ex = get_live_exchange()
            return float(ex.price_to_precision(norm, px))
        except Exception:
            log.debug("[SIGNAL_PRICE_ROUND] exchange precision fallback", exc_info=True)

    if px >= 100:
        decimals = 2
    elif px >= 1:
        decimals = 4
    elif px >= 0.01:
        decimals = 5
    else:
        decimals = 6
    return round(px, decimals)


def long_planned_rr(entry: float, stop_loss: float, take_profit: float) -> float:
    entry = _f(entry)
    sl = _f(stop_loss)
    tp = _f(take_profit)
    if entry <= 0 or sl >= entry or tp <= entry:
        return 0.0
    risk = entry - sl
    if risk <= 0:
        return 0.0
    return (tp - entry) / risk


def validate_long_entry_rr(
    *,
    pair: str,
    entry: float,
    stop_loss: float,
    take_profit: float,
    min_rr: float | None = None,
    strategy_name: str = "",
    regime: str = "",
    atr_pct: float = 0.0,
) -> tuple[bool, float, str]:
    """
    Final defense before open — reject if planned RR below strategy/global floor.

    Disabled when LIVE_RR_GUARD_ENABLED=0 (adaptive reward: SL risk capped, TP from market).
    """
    if not live_rr_guard_enabled():
        rr = long_planned_rr(entry, stop_loss, take_profit)
        if rr <= 0:
            return False, 0.0, "invalid_sl_tp_or_rr"
        return True, rr, "adaptive_reward"
    floor = (
        entry_min_rr_with_context(strategy_name, regime=regime, atr_pct=atr_pct)
        if min_rr is None
        else max(0.5, float(min_rr))
    )
    entry = _f(entry)
    sl = _f(stop_loss)
    tp = _f(take_profit)
    if entry <= 0:
        return False, 0.0, "invalid_entry"
    if sl <= 0 or tp <= 0:
        return False, 0.0, "invalid_sl_tp"
    if sl >= entry:
        return False, 0.0, "sl_not_below_entry"
    if tp <= entry:
        return False, 0.0, "tp_not_above_entry"

    rr = long_planned_rr(entry, sl, tp)
    if rr + 1e-9 < floor:
        log.warning(
            "[LIVE_RR_GUARD] REJECT pair=%s strategy=%s entry=%.8f sl=%.8f tp=%.8f "
            "planned_rr=%.3f min_rr=%.2f (floor=%s)",
            pair,
            strategy_name or "-",
            entry,
            sl,
            tp,
            rr,
            floor,
            "consensus" if str(strategy_name or "").upper() == "CONSENSUS_CONT" else "global",
        )
        return False, rr, f"planned_rr_{rr:.3f}_lt_{floor:.2f}"

    return True, rr, "ok"


def sl_tp_pct_long(entry: float, stop_loss: float, take_profit: float) -> tuple[float, float, float]:
    entry = _f(entry)
    if entry <= 0:
        return 0.0, 0.0, 0.0
    sl_pct = max(0.0, (entry - _f(stop_loss)) / entry * 100.0)
    tp_pct = max(0.0, (_f(take_profit) - entry) / entry * 100.0)
    rr = long_planned_rr(entry, stop_loss, take_profit)
    return sl_pct, tp_pct, rr
