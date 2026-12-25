"""
Binance spot average cost from account trade history (myTrades).

Aligns bot entry_price with Binance wallet cost basis.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config
from core.exchange.binance_symbols import pair_to_binance_symbol
from core.exchange.spot_cost_common import compute_average_cost_from_executions

log = logging.getLogger(__name__)

_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_TTL_S = float(getattr(config, "BINANCE_SPOT_COST_CACHE_TTL_S", 300) or 300)

CONFIDENCE_BINANCE_SPOT_COST = 0.95
ENTRY_INFERENCE_TAG = "binance_spot_cost"


def _is_binance_live() -> bool:
    if str(getattr(config, "EXCHANGE", "") or "").lower() != "binance":
        return False
    return str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower() == "live"


def fetch_spot_executions(exchange: Any, pair: str) -> list[dict[str, Any]]:
    """Paginated Binance spot fills via CCXT fetch_my_trades."""
    symbol = pair if "/" in str(pair or "") else pair_to_binance_symbol(pair)
    legs: list[dict[str, Any]] = []
    since: int | None = None
    while True:
        batch = exchange.fetch_my_trades(symbol, since=since, limit=1000)
        if not batch:
            break
        for t in batch:
            legs.append(
                {
                    "side": str(t.get("side") or "").lower(),
                    "execQty": str(t.get("amount") or 0),
                    "execPrice": str(t.get("price") or 0),
                    "execTime": str(int(t.get("timestamp") or 0)),
                }
            )
        if len(batch) < 1000:
            break
        since = int(batch[-1].get("timestamp") or 0) + 1
    return legs


def _cache_get(symbol: str) -> dict[str, Any] | None:
    row = _CACHE.get(symbol)
    if not row:
        return None
    if time.time() - float(row.get("ts") or 0) > _CACHE_TTL_S:
        return None
    return row


def _cache_put(symbol: str, *, remaining_qty: float, avg_cost: float, legs_n: int) -> None:
    _CACHE[symbol] = {
        "ts": time.time(),
        "remaining_qty": remaining_qty,
        "avg_cost": avg_cost,
        "legs_n": legs_n,
    }


def resolve_binance_spot_entry(
    pair: str,
    wallet_qty: float | None = None,
    *,
    exchange: Any | None = None,
) -> tuple[float | None, float, str]:
    """
    Resolve entry price from Binance spot trade history.

    Returns (entry_price_or_none, confidence, entry_inference_tag).
    """
    if not _is_binance_live():
        return None, 0.0, ""
    if not bool(getattr(config, "BINANCE_ENTRY_AS_SOURCE_OF_TRUTH", True)):
        return None, 0.0, ""

    symbol = pair_to_binance_symbol(pair)
    if not symbol:
        return None, 0.0, ""

    cached = _cache_get(symbol)
    if cached and float(cached.get("avg_cost") or 0) > 0:
        remaining = float(cached.get("remaining_qty") or 0)
        avg = float(cached.get("avg_cost") or 0)
    else:
        try:
            if exchange is None:
                from data import get_live_exchange_binance

                exchange = get_live_exchange_binance()
            legs = fetch_spot_executions(exchange, pair)
            remaining, avg = compute_average_cost_from_executions(legs)
            if avg <= 0 or remaining <= 0:
                return None, 0.0, ""
            _cache_put(symbol, remaining_qty=remaining, avg_cost=avg, legs_n=len(legs))
        except Exception as e:
            log.debug("[BINANCE_SPOT_COST] fetch failed pair=%s: %s", pair, e)
            return None, 0.0, ""

    if wallet_qty is not None and wallet_qty > 0 and remaining > 0:
        rel = abs(remaining - wallet_qty) / max(wallet_qty, remaining, 1e-12)
        if rel > 0.05:
            log.warning(
                "[BINANCE_SPOT_COST] qty_drift pair=%s exec_remaining=%.8f wallet=%.8f rel=%.4f",
                pair,
                remaining,
                wallet_qty,
                rel,
            )

    return float(avg), float(CONFIDENCE_BINANCE_SPOT_COST), ENTRY_INFERENCE_TAG
