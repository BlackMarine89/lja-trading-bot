"""
Volume-tier adaptive orderbook TTL — high volume pairs refresh faster.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)

_ORDERBOOK_HITS = 0
_ORDERBOOK_MISSES = 0


def smart_orderbook_enabled() -> bool:
    return bool(getattr(config, "SMART_ORDERBOOK_CACHE_ENABLED", True))


def _quote_volume_24h(symbol: str) -> float:
    sym = str(symbol or "").upper()
    try:
        from core.data import market_cache

        exec_ex = market_cache.execution_exchange()
        bulk = market_cache.get_bulk_tickers(exchange=exec_ex) or market_cache.get_bulk_tickers_stale(
            max_age=300.0, exchange=exec_ex
        )
        if bulk and sym in bulk:
            row = bulk[sym]
            for key in ("quoteVolume", "quote_volume", "turnover24h", "turnover"):
                try:
                    v = float(row.get(key) or 0)
                    if v > 0:
                        return v
                except (TypeError, ValueError):
                    continue
        tick = market_cache.get_ticker_stale(sym, max_age=300.0, exchange=exec_ex)
        if tick:
            for key in ("quoteVolume", "quote_volume", "turnover24h"):
                try:
                    v = float(tick.get(key) or 0)
                    if v > 0:
                        return v
                except (TypeError, ValueError):
                    continue
    except Exception:
        pass
    return 0.0


def orderbook_ttl_for_symbol(symbol: str) -> float:
    if not smart_orderbook_enabled():
        return float(getattr(config, "CACHE_TTL_ORDERBOOK_SEC", 30) or 30)

    vol = _quote_volume_24h(symbol)
    high = float(getattr(config, "SMART_ORDERBOOK_HIGH_VOL_QUOTE", 50_000_000) or 50_000_000)
    med = float(getattr(config, "SMART_ORDERBOOK_MED_VOL_QUOTE", 5_000_000) or 5_000_000)
    ttl_high = float(getattr(config, "SMART_ORDERBOOK_TTL_HIGH_VOL", 10) or 10)
    ttl_med = float(getattr(config, "SMART_ORDERBOOK_TTL_MED_VOL", 20) or 20)
    ttl_low = float(getattr(config, "SMART_ORDERBOOK_TTL_LOW_VOL", 45) or 45)

    if vol >= high:
        return ttl_high
    if vol >= med:
        return ttl_med
    return ttl_low


def record_orderbook_hit() -> None:
    global _ORDERBOOK_HITS
    _ORDERBOOK_HITS += 1


def record_orderbook_miss() -> None:
    global _ORDERBOOK_MISSES
    _ORDERBOOK_MISSES += 1


def orderbook_cache_stats() -> dict[str, Any]:
    hits = int(_ORDERBOOK_HITS)
    misses = int(_ORDERBOOK_MISSES)
    total = hits + misses
    rate = (100.0 * hits / total) if total else 0.0
    return {
        "orderbook_hits": hits,
        "orderbook_misses": misses,
        "orderbook_hit_rate_pct": round(rate, 1),
    }
