"""
Detect hybrid symbol collisions — same pair string, different tokens/prices per exchange.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_CACHE: dict[str, tuple[float, bool, str]] = {}
_KNOWN_COLLISIONS: frozenset[str] | None = None


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _enabled() -> bool:
    return bool(getattr(config, "HYBRID_PAIR_COLLISION_ENABLED", True))


def _max_frac() -> float:
    return float(getattr(config, "HYBRID_PAIR_COLLISION_MAX_FRAC", 0.25) or 0.25)


def _cache_ttl_s() -> float:
    return float(getattr(config, "HYBRID_PAIR_COLLISION_CACHE_TTL_S", 3600) or 3600)


def _known_collision_pairs() -> frozenset[str]:
    global _KNOWN_COLLISIONS
    if _KNOWN_COLLISIONS is not None:
        return _KNOWN_COLLISIONS
    raw = str(getattr(config, "HYBRID_PAIR_COLLISION_KNOWN", "LIT/USDT") or "").strip()
    out: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        token = part.strip().upper()
        if not token:
            continue
        if "/" in token:
            out.add(config.normalize_pair(token))
        else:
            out.add(config.normalize_pair(f"{token}/USDT"))
    _KNOWN_COLLISIONS = frozenset(out)
    return _KNOWN_COLLISIONS


def hybrid_mode_active() -> bool:
    try:
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        return hybrid_market_data_enabled()
    except Exception:
        exec_ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
        data_ex = str(getattr(config, "OHLCV_SOURCE", "") or exec_ex).strip().lower()
        return data_ex not in ("", "auto") and data_ex != exec_ex


def _fetch_last(pair: str, exchange: str) -> float:
    try:
        import data as d

        if exchange == "bybit":
            ex = d.get_public_exchange_bybit()
        elif exchange == "binance":
            ex = d.get_public_exchange_binance()
        else:
            return 0.0
        t = ex.fetch_ticker(config.normalize_pair(pair))
        return _f(t.get("last") or t.get("bid") or t.get("ask"))
    except Exception:
        return 0.0


def pair_cross_exchange_collision(pair: str) -> tuple[bool, str]:
    """
    Return (collision, reason) when exec vs data exchange prices diverge beyond threshold.
    """
    if not _enabled() or not hybrid_mode_active() or not pair:
        return False, ""

    try:
        norm = config.normalize_pair(str(pair))
    except Exception:
        norm = str(pair or "").strip().upper()

    if norm in _known_collision_pairs():
        return True, f"known_collision:{norm}"

    now = time.time()
    cached = _CACHE.get(norm)
    if cached and (now - cached[0]) < _cache_ttl_s():
        return cached[1], cached[2]

    exec_ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    data_ex = str(getattr(config, "OHLCV_SOURCE", "") or exec_ex).strip().lower()
    if data_ex in ("", "auto") or data_ex == exec_ex:
        _CACHE[norm] = (now, False, "")
        return False, ""

    px_exec = _fetch_last(norm, exec_ex)
    px_data = _fetch_last(norm, data_ex)
    if px_exec <= 0 or px_data <= 0:
        _CACHE[norm] = (now, False, "")
        return False, ""

    rel = abs(px_exec - px_data) / max(min(px_exec, px_data), 1e-12)
    if rel > _max_frac():
        reason = (
            f"cross_exchange_collision:{norm}:{data_ex}={px_data:.6g}"
            f":{exec_ex}={px_exec:.6g}:frac={rel:.3f}"
        )
        log.warning("[HYBRID_COLLISION] pair=%s %s", norm, reason)
        _CACHE[norm] = (now, True, reason)
        return True, reason

    _CACHE[norm] = (now, False, "")
    return False, ""


def entry_blocked_by_collision(pair: str) -> tuple[bool, str]:
    hit, reason = pair_cross_exchange_collision(pair)
    if hit:
        return True, reason
    return False, ""


def clear_collision_cache() -> None:
    _CACHE.clear()
    global _KNOWN_COLLISIONS
    _KNOWN_COLLISIONS = None
