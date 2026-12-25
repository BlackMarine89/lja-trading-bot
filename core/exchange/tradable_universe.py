"""
Tradable pair universe — intersection of execution exchange vs market-data source.

When screening on Binance but executing on Bybit, only pairs listed on BOTH
exchanges may be traded safely.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

import config
from core.exchange import wilayah

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, object] = {"ts": 0.0, "bases": set(), "by_execution": set(), "data_bases": set()}

_TTL_S = 6 * 3600.0


def _execution_exchange() -> str:
    return str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()


def _market_data_exchange() -> str:
    raw = str(getattr(config, "OHLCV_SOURCE", "") or getattr(config, "EXCHANGE", "bybit") or "bybit")
    return raw.strip().lower()


def hybrid_market_data_enabled() -> bool:
    return _market_data_exchange() != _execution_exchange()


def _fetch_usdt_bases_binance() -> set[str]:
    req = urllib.request.Request(
        "https://api.binance.com/api/v3/exchangeInfo",
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    out: set[str] = set()
    for row in raw.get("symbols") or []:
        if not isinstance(row, dict):
            continue
        if row.get("status") != "TRADING":
            continue
        if str(row.get("quoteAsset") or "").upper() != "USDT":
            continue
        base = str(row.get("baseAsset") or "").upper()
        if base:
            out.add(base)
    return out


def _fetch_usdt_bases_bybit() -> set[str]:
    out: set[str] = set()
    cursor = ""
    while True:
        url = wilayah.rest("/v5/market/instruments-info?category=spot&limit=1000")
        if cursor:
            url += f"&cursor={urllib.parse.quote(cursor)}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        try:
            api_ok = int(raw.get("retCode")) == 0
        except (TypeError, ValueError):
            api_ok = False
        if not api_ok:
            break
        result = raw.get("result") or {}
        rows = result.get("list") if isinstance(result, dict) else []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("quoteCoin") or "").upper() != "USDT":
                continue
            status = str(row.get("status") or "").lower()
            if status not in ("trading", "online"):
                continue
            base = str(row.get("baseCoin") or "").upper()
            if base:
                out.add(base)
        cursor = str(result.get("nextPageCursor") or "") if isinstance(result, dict) else ""
        if not cursor:
            break
    return out


def _fetch_usdt_bases(exchange: str) -> set[str]:
    ex = str(exchange or "").strip().lower()
    if ex == "binance":
        return _fetch_usdt_bases_binance()
    if ex == "bybit":
        return _fetch_usdt_bases_bybit()
    return set()


def _pair_base(pair: str) -> str:
    sym = str(pair or "").upper().strip()
    if "/" in sym:
        return sym.split("/", 1)[0].strip()
    if sym.endswith("USDT"):
        return sym[:-4]
    return sym


def refresh_universe_cache(*, force: bool = False) -> dict[str, int]:
    now = time.time()
    with _CACHE_LOCK:
        age = now - float(_CACHE.get("ts") or 0.0)
        if not force and age < _TTL_S and _CACHE.get("bases"):
            bases = _CACHE.get("bases")
            return {
                "execution": len(_CACHE.get("by_execution") or set()),
                "intersection": len(bases or set()),
                "cached": 1,
            }

    exec_ex = _execution_exchange()
    data_ex = _market_data_exchange()
    exec_bases = _fetch_usdt_bases(exec_ex)
    data_bases: set[str] = set()
    if hybrid_market_data_enabled():
        data_bases = _fetch_usdt_bases(data_ex)
        intersection = exec_bases & data_bases
    else:
        intersection = set(exec_bases)

    with _CACHE_LOCK:
        _CACHE["ts"] = now
        _CACHE["by_execution"] = set(exec_bases)
        _CACHE["bases"] = set(intersection)
        # PERBAIKAN-K: simpan data_bases supaya tidak diambil ulang dari jaringan.
        _CACHE["data_bases"] = set(data_bases)
    return {
        "execution": len(exec_bases),
        "intersection": len(intersection),
        # PERBAIKAN-K: pakai data_bases yang SUDAH diambil di atas.
        # Sebelumnya di sini ada _fetch_usdt_bases(data_ex) yang memanggil
        # API LAGI — sia-sia, dan itu penyebab utama 2.212 pembacaan SSL.
        "data_source": len(data_bases) if hybrid_market_data_enabled() else len(exec_bases),
        "cached": 0,
    }


def pair_base_on_execution_exchange(pair: str) -> bool:
    """True if pair base is listed on the execution exchange (ignores intersection)."""
    base = _pair_base(pair)
    if not base:
        return False
    with _CACHE_LOCK:
        age = time.time() - float(_CACHE.get("ts") or 0.0)
        exec_bases = _CACHE.get("by_execution")
    if not isinstance(exec_bases, set) or age >= _TTL_S or not exec_bases:
        refresh_universe_cache()
        with _CACHE_LOCK:
            exec_bases = _CACHE.get("by_execution")
    if not isinstance(exec_bases, set):
        return True
    return base in exec_bases


def pair_tradable_on_execution(pair: str) -> bool:
    """True if pair base is allowed on the execution exchange (and intersection when hybrid)."""
    if not bool(getattr(config, "TRADABLE_UNIVERSE_INTERSECTION", True)):
        return True
    if not hybrid_market_data_enabled():
        return True
    try:
        from core.intelligence.bybit_only_winners import (
            is_bybit_only_winner_pair,
            winner_screen_enabled,
        )

        if winner_screen_enabled() and is_bybit_only_winner_pair(pair):
            return pair_base_on_execution_exchange(pair)
    except Exception:
        pass
    base = _pair_base(pair)
    if not base:
        return False
    with _CACHE_LOCK:
        age = time.time() - float(_CACHE.get("ts") or 0.0)
        bases = _CACHE.get("bases")
    if not isinstance(bases, set) or age >= _TTL_S or not bases:
        refresh_universe_cache()
        with _CACHE_LOCK:
            bases = _CACHE.get("bases")
    if not isinstance(bases, set):
        return True
    return base in bases


def intersection_stats() -> dict[str, object]:
    with _CACHE_LOCK:
        bases = _CACHE.get("bases")
        exec_bases = _CACHE.get("by_execution")
    return {
        "hybrid": hybrid_market_data_enabled(),
        "execution_exchange": _execution_exchange(),
        "market_data_exchange": _market_data_exchange(),
        "intersection_count": len(bases) if isinstance(bases, set) else 0,
        "execution_count": len(exec_bases) if isinstance(exec_bases, set) else 0,
        "cache_age_s": max(0.0, time.time() - float(_CACHE.get("ts") or 0.0)),
    }
