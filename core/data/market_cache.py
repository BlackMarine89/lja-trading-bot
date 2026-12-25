"""
TTL cache for market data — cache-first, stale fallback on pressure.

Ticker/bulk caches are namespaced by exchange so hybrid mode (e.g. Binance OHLCV +
Bybit execution) cannot overwrite execution marks with a different token at the
same pair symbol (LIT/USDT Litentry vs Lighter).
"""

from __future__ import annotations

import time
from typing import Any, Optional

import pandas as pd

import config

# Legacy flat ticker map (deprecated — reads fall back here only when exchange bucket empty)
_ticker: dict[str, tuple[float, dict]] = {}
_bulk_tickers: Optional[tuple[float, dict[str, dict]]] = None
_bulk_tickers_ex = ""   # bursa asal _bulk_tickers: permintaan yang menyebut bursa lain tidak boleh menerima harganya (30 Okt 2026)

# exchange -> symbol -> (ts, dict)
_ticker_by_exchange: dict[str, dict[str, tuple[float, dict]]] = {}
# exchange -> (ts, dict[symbol, dict])
_bulk_by_exchange: dict[str, tuple[float, dict[str, dict]]] = {}

_orderbook: dict[str, tuple[float, dict]] = {}
_ohlcv: dict[tuple[str, str], tuple[float, pd.DataFrame]] = {}


def execution_exchange() -> str:
    return str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()


def market_data_exchange() -> str:
    raw = str(getattr(config, "OHLCV_SOURCE", "") or "").strip().lower()
    if raw in ("", "auto"):
        return execution_exchange()
    return raw


def _norm_exchange(exchange: str | None) -> str:
    if exchange:
        return str(exchange).strip().lower()
    return execution_exchange()


def _norm_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper()


def _ttl_ticker() -> float:
    try:
        from core.exchange.realtime_tier3_fallback import effective_cache_ttl_ticker

        return effective_cache_ttl_ticker()
    except Exception:
        return float(getattr(config, "CACHE_TTL_TICKER_SEC", 45) or 45)


def _ttl_orderbook(symbol: str | None = None) -> float:
    try:
        from core.data.smart_orderbook_cache import orderbook_ttl_for_symbol, smart_orderbook_enabled

        if symbol and smart_orderbook_enabled():
            return orderbook_ttl_for_symbol(symbol)
    except Exception:
        pass
    try:
        from core.exchange.realtime_tier3_fallback import effective_cache_ttl_orderbook

        return effective_cache_ttl_orderbook()
    except Exception:
        return float(getattr(config, "CACHE_TTL_ORDERBOOK_SEC", 15) or 15)


def _ttl_ohlcv() -> float:
    try:
        from core.exchange.realtime_tier3_fallback import effective_cache_ttl_ohlcv

        return effective_cache_ttl_ohlcv()
    except Exception:
        return float(getattr(config, "CACHE_TTL_OHLCV_SEC", 120) or 120)


def invalidate_bulk_tickers(exchange: str | None = None) -> None:
    global _bulk_tickers
    if exchange is None:
        _bulk_tickers = None
        _bulk_by_exchange.clear()
        return
    ex = _norm_exchange(exchange)
    _bulk_by_exchange.pop(ex, None)
    if ex == execution_exchange():
        _bulk_tickers = None


def _fresh(ts: float, ttl: float) -> bool:
    return (time.time() - ts) < ttl


def _ticker_bucket(exchange: str) -> dict[str, tuple[float, dict]]:
    ex = _norm_exchange(exchange)
    bucket = _ticker_by_exchange.get(ex)
    if bucket is None:
        bucket = {}
        _ticker_by_exchange[ex] = bucket
    return bucket


def get_ticker(symbol: str, *, exchange: str | None = None) -> Optional[dict]:
    sym = _norm_symbol(symbol)
    ex = _norm_exchange(exchange)
    row = _ticker_bucket(ex).get(sym)
    if row and _fresh(row[0], _ttl_ticker()):
        return dict(row[1])
    if ex == execution_exchange():
        legacy = _ticker.get(sym)
        if legacy and _fresh(legacy[0], _ttl_ticker()):
            return dict(legacy[1])
    return None


def get_ticker_stale(symbol: str, max_age: float = 300.0, *, exchange: str | None = None) -> Optional[dict]:
    sym = _norm_symbol(symbol)
    ex = _norm_exchange(exchange)
    row = _ticker_bucket(ex).get(sym)
    if row and (time.time() - row[0]) < max_age:
        return dict(row[1])
    if ex == execution_exchange():
        legacy = _ticker.get(sym)
        if legacy and (time.time() - legacy[0]) < max_age:
            return dict(legacy[1])
    return None


def set_ticker(symbol: str, data: dict, *, exchange: str | None = None) -> None:
    sym = _norm_symbol(symbol)
    ex = _norm_exchange(exchange)
    payload = (time.time(), dict(data))
    _ticker_bucket(ex)[sym] = payload
    if ex == execution_exchange():
        _ticker[sym] = payload


def get_bulk_tickers(*, exchange: str | None = None) -> Optional[dict[str, dict]]:
    ex = _norm_exchange(exchange)
    scoped = _bulk_by_exchange.get(ex)
    if scoped and _fresh(scoped[0], _ttl_ticker()):
        return dict(scoped[1])
    if (ex == execution_exchange() or ex == market_data_exchange()) and (exchange is None or _bulk_tickers_ex in ("", ex)):
        global _bulk_tickers
        if _bulk_tickers and _fresh(_bulk_tickers[0], _ttl_ticker()):
            return dict(_bulk_tickers[1])
    return None


def get_bulk_tickers_stale(max_age: float = 120.0, *, exchange: str | None = None) -> Optional[dict[str, dict]]:
    ex = _norm_exchange(exchange)
    scoped = _bulk_by_exchange.get(ex)
    if scoped and (time.time() - scoped[0]) < max_age:
        return dict(scoped[1])
    if (ex == execution_exchange() or ex == market_data_exchange()) and (exchange is None or _bulk_tickers_ex in ("", ex)):
        global _bulk_tickers
        if _bulk_tickers and (time.time() - _bulk_tickers[0]) < max_age:
            return dict(_bulk_tickers[1])
    return None


def set_bulk_tickers(data: dict[str, dict], *, exchange: str | None = None) -> None:
    ex = _norm_exchange(exchange)
    payload = (time.time(), dict(data))
    _bulk_by_exchange[ex] = payload
    if ex == market_data_exchange() or ex == execution_exchange():
        global _bulk_tickers, _bulk_tickers_ex
        _bulk_tickers = payload
        _bulk_tickers_ex = ex


def get_orderbook(symbol: str) -> Optional[dict]:
    sym = symbol.upper()
    row = _orderbook.get(sym)
    if row and _fresh(row[0], _ttl_orderbook(sym)):
        try:
            from core.data.smart_orderbook_cache import record_orderbook_hit

            record_orderbook_hit()
        except Exception:
            pass
        return dict(row[1])
    try:
        from core.data.smart_orderbook_cache import record_orderbook_miss

        record_orderbook_miss()
    except Exception:
        pass
    return None


def get_orderbook_stale(symbol: str, max_age: float = 60.0) -> Optional[dict]:
    row = _orderbook.get(symbol.upper())
    if row and (time.time() - row[0]) < max_age:
        return dict(row[1])
    return None


def set_orderbook(symbol: str, data: dict) -> None:
    _orderbook[symbol.upper()] = (time.time(), dict(data))


def get_ohlcv(symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
    key = (symbol.upper(), str(timeframe).lower())
    row = _ohlcv.get(key)
    if row and _fresh(row[0], _ttl_ohlcv()):
        return row[1].copy()
    return None


def get_ohlcv_stale(symbol: str, timeframe: str, max_age: float = 600.0) -> Optional[pd.DataFrame]:
    key = (symbol.upper(), str(timeframe).lower())
    row = _ohlcv.get(key)
    if row and (time.time() - row[0]) < max_age:
        return row[1].copy()
    return None


def set_ohlcv(symbol: str, timeframe: str, df: pd.DataFrame) -> None:
    if df is None or df.empty:
        return
    key = (symbol.upper(), str(timeframe).lower())
    _ohlcv[key] = (time.time(), df.copy())
