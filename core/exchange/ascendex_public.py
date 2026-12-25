"""
AscendEX public market data — shadow lab primary lane + optional live screening backup.

Uses CCXT ascendex (public endpoints; keys optional for read-only market data).
Separate request budget from Binance weight / Bybit execution lanes.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)

_EXCHANGE: Any | None = None
_EX_LOCK = threading.Lock()
_USDT_BASES: set[str] | None = None
_USDT_BASES_TS: float = 0.0
_REQ_TIMES: deque[float] = deque()
_REQ_LOCK = threading.Lock()

_OHLCV_CACHE: dict[tuple[str, str, int], tuple[float, pd.DataFrame]] = {}
_TICKER_CACHE: dict[str, tuple[float, dict[str, float]]] = {}
_CACHE_LOCK = threading.Lock()


def _budget_limit() -> int:
    return max(10, int(getattr(config, "ASCENDEX_BUDGET_PER_MINUTE", 120) or 120))


def _cache_ttl_s() -> float:
    return float(getattr(config, "ASCENDEX_CACHE_TTL_S", 45) or 45)


def _prune_requests(now: float | None = None) -> None:
    now = now if now is not None else time.time()
    while _REQ_TIMES and now - _REQ_TIMES[0] > 60.0:
        _REQ_TIMES.popleft()


def can_request_ascendex() -> bool:
    with _REQ_LOCK:
        _prune_requests()
        return len(_REQ_TIMES) < _budget_limit()


def record_ascendex_request() -> None:
    with _REQ_LOCK:
        _REQ_TIMES.append(time.time())
        _prune_requests()


def ascendex_budget_stats() -> dict[str, int]:
    with _REQ_LOCK:
        _prune_requests()
        lim = _budget_limit()
        used = len(_REQ_TIMES)
        return {
            "limit_per_minute": lim,
            "used_last_minute": used,
            "remaining": max(0, lim - used),
        }


def get_public_exchange() -> Any:
    global _EXCHANGE
    with _EX_LOCK:
        if _EXCHANGE is not None:
            return _EXCHANGE
        import ccxt

        opts: dict[str, Any] = {
            "timeout": max(3000, int(getattr(config, "API_TIMEOUT", 10) or 10) * 1000),
            "enableRateLimit": True,
        }
        key = str(getattr(config, "ASCENDEX_API_KEY", "") or "").strip()
        secret = str(getattr(config, "ASCENDEX_SECRET_KEY", "") or "").strip()
        if key and secret:
            opts["apiKey"] = key
            opts["secret"] = secret
        _EXCHANGE = ccxt.ascendex(opts)
        try:
            _EXCHANGE.load_markets()
            log.info("[ASCENDEX] markets loaded count=%s", len(_EXCHANGE.markets or {}))
        except Exception as e:
            log.warning("[ASCENDEX] load_markets failed (non-fatal): %s", e)
        return _EXCHANGE


def normalize_pair(pair: str) -> str:
    return config.normalize_pair(pair)


def pair_listed(pair: str) -> bool:
    sym = normalize_pair(pair)
    ex = get_public_exchange()
    try:
        if sym in (ex.markets or {}):
            return True
        alt = sym.replace("/", "")
        return alt in (ex.markets or {})
    except Exception:
        return False


def fetch_usdt_bases(*, force: bool = False) -> set[str]:
    global _USDT_BASES, _USDT_BASES_TS
    now = time.time()
    ttl = float(getattr(config, "ASCENDEX_UNIVERSE_CACHE_TTL_S", 6 * 3600) or 6 * 3600)
    if not force and _USDT_BASES and (now - _USDT_BASES_TS) < ttl:
        return set(_USDT_BASES)
    bases: set[str] = set()
    ex = get_public_exchange()
    for _sym, m in (ex.markets or {}).items():
        if not isinstance(m, dict):
            continue
        if str(m.get("quote") or "").upper() != "USDT":
            continue
        if m.get("active") is False:
            continue
        base = str(m.get("base") or "").upper()
        if base:
            bases.add(base)
    _USDT_BASES = bases
    _USDT_BASES_TS = now
    return set(bases)


def fetch_ohlcv(
    pair: str,
    timeframe: str = "5m",
    limit: int = 100,
    *,
    bypass_cache: bool = False,
) -> pd.DataFrame:
    sym = normalize_pair(pair)
    tf = str(timeframe or "5m").lower()
    lim = max(10, int(limit or 100))
    key = (sym, tf, lim)
    if not bypass_cache:
        with _CACHE_LOCK:
            hit = _OHLCV_CACHE.get(key)
            if hit and (time.time() - hit[0]) <= _cache_ttl_s():
                return hit[1].copy()
    if not can_request_ascendex():
        with _CACHE_LOCK:
            hit = _OHLCV_CACHE.get(key)
            if hit:
                return hit[1].copy()
        log.debug("[ASCENDEX] ohlcv budget denied pair=%s", sym)
        return pd.DataFrame()
    ex = get_public_exchange()
    try:
        rows = ex.fetch_ohlcv(sym, timeframe=tf, limit=lim)
        record_ascendex_request()
    except Exception as e:
        log.warning("[ASCENDEX] fetch_ohlcv failed pair=%s tf=%s: %s", sym, tf, e)
        return pd.DataFrame()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    df.set_index("timestamp", inplace=True)
    out = df[["open", "high", "low", "close", "volume"]]
    with _CACHE_LOCK:
        _OHLCV_CACHE[key] = (time.time(), out.copy())
    return out


def fetch_ticker(pair: str, *, bypass_cache: bool = False) -> dict[str, float]:
    sym = normalize_pair(pair)
    default = dict(last=0.0, bid=0.0, ask=0.0, volume=0.0, high=0.0, low=0.0)
    if not bypass_cache:
        with _CACHE_LOCK:
            hit = _TICKER_CACHE.get(sym)
            if hit and (time.time() - hit[0]) <= _cache_ttl_s():
                return dict(hit[1])
    if not can_request_ascendex():
        with _CACHE_LOCK:
            hit = _TICKER_CACHE.get(sym)
            if hit:
                return dict(hit[1])
        return default
    ex = get_public_exchange()
    try:
        t = ex.fetch_ticker(sym)
        record_ascendex_request()
    except Exception as e:
        log.warning("[ASCENDEX] fetch_ticker failed pair=%s: %s", sym, e)
        return default
    if not t:
        return default
    out = {
        "last": float(t.get("last") or 0),
        "bid": float(t.get("bid") or 0),
        "ask": float(t.get("ask") or 0),
        "volume": float(t.get("baseVolume") or t.get("quoteVolume") or 0),
        "high": float(t.get("high") or 0),
        "low": float(t.get("low") or 0),
    }
    with _CACHE_LOCK:
        _TICKER_CACHE[sym] = (time.time(), dict(out))
    return out


def fetch_orderbook(pair: str, depth: int = 10) -> dict[str, list]:
    sym = normalize_pair(pair)
    default: dict[str, list] = {"bids": [], "asks": []}
    if not can_request_ascendex():
        return default
    ex = get_public_exchange()
    try:
        raw = ex.fetch_order_book(sym, limit=max(5, int(depth or 10)))
        record_ascendex_request()
    except Exception as e:
        log.warning("[ASCENDEX] fetch_orderbook failed pair=%s: %s", sym, e)
        return default
    return {
        "bids": [[float(p), float(q)] for p, q in raw.get("bids", [])],
        "asks": [[float(p), float(q)] for p, q in raw.get("asks", [])],
    }
