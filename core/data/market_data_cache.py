"""
Unified market data cache facade — REST bootstrap + WS incremental updates.

Screening reads OHLCV through this layer before falling back to REST fetch_ohlcv.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)


def _market_data_exchange() -> str:
    """OHLCV/WS screening venue — OHLCV_SOURCE in hybrid, else EXCHANGE."""
    try:
        from core.exchange.tradable_universe import _market_data_exchange as mde

        return mde()
    except Exception:
        raw = str(getattr(config, "OHLCV_SOURCE", "") or "").strip().lower()
        if raw in ("", "auto"):
            return str(getattr(config, "EXCHANGE", "binance") or "binance").lower()
        return raw


class MarketDataCache:
    """OHLCV cache-first accessor (Binance kline WS + market_cache TTL)."""

    @staticmethod
    def get_ohlcv(
        pair: str,
        timeframe: str,
        *,
        limit: int = 100,
        min_bars: int | None = None,
    ) -> Optional[pd.DataFrame]:
        symbol = config.normalize_pair(pair)
        tf = str(timeframe or "1h").lower()
        mb = min_bars if min_bars is not None else min(int(limit or 50) // 2, 30)

        from core.data import market_cache

        cached = market_cache.get_ohlcv(symbol, tf)
        if cached is not None and len(cached) >= mb:
            patched = MarketDataCache.patch_from_ws(symbol, tf)
            if patched is not None and len(patched) >= mb:
                return patched
            return cached

        if _market_data_exchange() == "binance":
            try:
                from core.exchange.binance_kline_ws_hybrid import (
                    bootstrap_ohlcv_rest_if_needed,
                    kline_ws_enabled,
                    patch_ohlcv_from_kline_ws,
                )

                if kline_ws_enabled():
                    boot = bootstrap_ohlcv_rest_if_needed(symbol, tf, limit)
                    if boot is not None and len(boot) >= mb:
                        return boot
                    patched = patch_ohlcv_from_kline_ws(symbol, tf)
                    if patched is not None and len(patched) >= mb:
                        return patched
            except Exception:
                log.debug("[MarketDataCache] binance ws path failed %s %s", symbol, tf, exc_info=True)

        stale = market_cache.get_ohlcv_stale(symbol, tf)
        if stale is not None and len(stale) >= mb:
            patched = MarketDataCache.patch_from_ws(symbol, tf)
            return patched if patched is not None else stale
        return None

    @staticmethod
    def patch_from_ws(pair: str, timeframe: str) -> Optional[pd.DataFrame]:
        data_ex = _market_data_exchange()
        tf = str(timeframe or "1h").lower()
        try:
            if data_ex == "binance":
                from core.exchange.binance_kline_ws_hybrid import patch_ohlcv_from_kline_ws

                return patch_ohlcv_from_kline_ws(pair, tf)
            if data_ex == "bybit":
                from core.exchange.bybit_public_ws_hybrid import patch_ohlcv_from_public_ws

                return patch_ohlcv_from_public_ws(pair, tf)
        except Exception:
            return None
        return None

    @staticmethod
    def stats() -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            from core.exchange.binance_kline_ws_hybrid import ohlcv_ws_stats

            out.update(ohlcv_ws_stats())
        except Exception:
            pass
        try:
            from core.data.smart_orderbook_cache import orderbook_cache_stats

            out.update(orderbook_cache_stats())
        except Exception:
            pass
        return out
