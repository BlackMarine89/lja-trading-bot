"""
Staged adaptive learning reactivation with sanity clamps.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def learning_phase() -> str:
    return str(getattr(config, "ADAPTIVE_LEARNING_PHASE", "A") or "A").upper()


def allows_expectancy_persistence() -> bool:
    if bool(getattr(config, "ACCOUNTING_FORENSIC_MODE", False)):
        return False
    return learning_phase() in ("A", "B", "C")


def allows_ranking_evolution() -> bool:
    if bool(getattr(config, "ACCOUNTING_FORENSIC_MODE", False)):
        return False
    return learning_phase() in ("B", "C")


def allows_full_adaptive_routing() -> bool:
    return learning_phase() == "C" and not bool(getattr(config, "ACCOUNTING_FORENSIC_MODE", False))


def ranking_read_only() -> bool:
    return not allows_ranking_evolution()


def clamp_expectancy_delta(
    prev: float,
    new: float,
    *,
    pair: str = "",
    policy: str = "",
) -> float:
    max_delta = float(getattr(config, "MAX_EXPECTANCY_DELTA_PER_TRADE", 0.15) or 0.15)
    if abs(new - prev) <= max_delta:
        return new
    clamped = prev + max(-max_delta, min(max_delta, new - prev))
    log.warning(
        "[EXPECTANCY_SANITY_CLAMP] pair=%s policy=%s prev=%.4f new=%.4f clamped=%.4f",
        pair,
        policy,
        prev,
        new,
        clamped,
    )
    return clamped


def should_quarantine_trade(trade: dict[str, Any], *, price: float = 0.0) -> tuple[bool, str]:
    from core.ml.synthetic_signal import is_synthetic_signal, synthetic_price_suspect

    if is_synthetic_signal(trade):
        return True, "synthetic"
    if trade.get("learning_excluded"):
        return True, str(trade.get("quarantine_reason") or "excluded")
    pnl = float(trade.get("pnl_pct") or trade.get("return_pct", 0) or 0)
    if abs(pnl) > float(getattr(config, "SHADOW_MAX_RETURN_PCT_SANITY", 50.0) or 50.0):
        return True, "pnl_anomaly"
    ep = float(trade.get("entry_price") or 0)
    if synthetic_price_suspect(ep or price, str(trade.get("pair") or "")):
        return True, "price_anomaly"
    notional = float(trade.get("notional_quote") or 0)
    max_n = float(getattr(config, "SHADOW_ACCOUNTING_MAX_NOTIONAL_QUOTE", 0) or 0)
    if max_n > 0 and notional > max_n * 2:
        return True, "qty_anomaly"
    return False, ""


def apply_quarantine(trade: dict[str, Any], reason: str) -> dict[str, Any]:
    trade = dict(trade)
    trade["learning_excluded"] = True
    trade["quarantine_reason"] = reason
    log.warning(
        "[LEARNING_QUARANTINE] pair=%s policy=%s reason=%s",
        trade.get("pair"),
        trade.get("policy_id") or trade.get("policy"),
        reason,
    )
    return trade
