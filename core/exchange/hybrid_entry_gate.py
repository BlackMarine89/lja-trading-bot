"""
Hybrid mode entry gates — Binance signal data, Bybit execution.

Mitigations:
  1. Intersection-only pairs (Binance ∩ Bybit)
  2. Bybit live price + spread check before commit
  3. Max deviation between signal price (screen) vs Bybit last
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def hybrid_entry_gate_enabled() -> bool:
    if not bool(getattr(config, "HYBRID_ENTRY_GATE_ENABLED", True)):
        return False
    try:
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        return hybrid_market_data_enabled()
    except Exception:
        return False


def check_intersection(pair: str) -> tuple[bool, str]:
    try:
        from core.exchange.tradable_universe import pair_tradable_on_execution

        if pair_tradable_on_execution(pair):
            return True, ""
        return False, "hybrid_intersection_only"
    except Exception:
        return True, ""


def _spread_pct(bid: float, ask: float, last: float) -> float:
    if bid > 0 and ask > 0 and ask >= bid:
        mid = (bid + ask) / 2.0
        if mid > 0:
            return (ask - bid) / mid * 100.0
    if last > 0 and bid > 0:
        return abs(last - bid) / last * 100.0
    return 999.0


def check_execution_venue_liquidity(
    pair: str,
    *,
    signal_price: float = 0.0,
) -> tuple[bool, str]:
    """Confirm Bybit (execution venue) has usable price/spread."""
    try:
        import data as market_data
        from core.data.api_budget import PRIORITY_HIGH

        ticker = market_data.fetch_ticker(pair, priority=PRIORITY_HIGH)
    except Exception as exc:
        return False, f"hybrid_bybit_ticker_error:{exc.__class__.__name__}"

    last = float(ticker.get("last") or 0.0)
    bid = float(ticker.get("bid") or 0.0)
    ask = float(ticker.get("ask") or 0.0)
    if last <= 0 and bid <= 0 and ask <= 0:
        return False, "hybrid_bybit_no_price"

    ref = last if last > 0 else (bid + ask) / 2.0 if bid > 0 and ask > 0 else 0.0
    if ref <= 0:
        return False, "hybrid_bybit_no_price"

    max_spread = float(getattr(config, "HYBRID_MAX_EXEC_SPREAD_PCT", 0.25) or 0.25)
    spread = _spread_pct(bid, ask, ref)
    if spread > max_spread:
        return False, f"hybrid_bybit_spread_{spread:.3f}pct"

    sig = float(signal_price or 0.0)
    if sig > 0:
        max_dev = float(getattr(config, "HYBRID_MAX_SIGNAL_VS_EXEC_PRICE_PCT", 0.40) or 0.40)
        dev = abs(ref - sig) / sig * 100.0
        if dev > max_dev:
            return False, f"hybrid_price_dev_{dev:.2f}pct"

    return True, ""


def hybrid_entry_allowed(
    pair: str,
    *,
    signal_price: float = 0.0,
) -> tuple[bool, str]:
    """Full hybrid gate for live entry (intersection + Bybit liquidity)."""
    if not hybrid_entry_gate_enabled():
        return True, ""
    ok, reason = check_intersection(pair)
    if not ok:
        return ok, reason
    return check_execution_venue_liquidity(pair, signal_price=signal_price)


def filter_tradable_pairs(pairs: list[str]) -> list[str]:
    """Keep only intersection pairs when hybrid filtering is active."""
    out: list[str] = []
    for pair in pairs:
        ok, _ = check_intersection(pair)
        if ok:
            out.append(pair)
    return out
