"""
Tier-3 REST fallback when public WS realtime is unavailable.

When WS is healthy → WS + normal cache TTLs.
When WS is down/stale → aggressive REST: short TTL, bulk ticker refresh, faster monitor sleep.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_HELD_PAIRS: set[str] = set()
_LAST_TIER3_LOG_TS: float = 0.0


def _tier3_enabled() -> bool:
    return bool(getattr(config, "TIER3_FALLBACK_ENABLED", True))


def _exchange() -> str:
    return str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()


def _ws_liveness_ok(mgr: Any, *, rt_max_s: float) -> bool:
    if mgr is None or not mgr.is_running() or not mgr.is_connected():
        return False
    grace = float(getattr(config, "TIER3_FALLBACK_WS_GRACE_S", 5) or 5)
    rt_max = float(rt_max_s or 2)
    return float(mgr.liveness_age_s()) <= max(grace, rt_max * 2.0)


def public_ws_realtime_available() -> bool:
    """True when the active exchange public WS is connected and recently alive."""
    ex = _exchange()
    if ex == "binance":
        if not bool(getattr(config, "BINANCE_PUBLIC_WS_ENABLED", True)):
            return False
        try:
            from core.exchange.binance_public_ws_manager import get_public_manager

            mgr = get_public_manager()
            rt_max = float(getattr(config, "BINANCE_PUBLIC_WS_REALTIME_MAX_AGE_S", 2) or 2)
            return _ws_liveness_ok(mgr, rt_max_s=rt_max)
        except Exception:
            return False
    if ex == "bybit":
        if not bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True)):
            return False
        try:
            from core.exchange.bybit_public_ws_manager import get_public_manager

            mgr = get_public_manager()
            rt_max = float(getattr(config, "BYBIT_PUBLIC_WS_REALTIME_MAX_AGE_S", 2) or 2)
            return _ws_liveness_ok(mgr, rt_max_s=rt_max)
        except Exception:
            return False
    return False


def tier3_fallback_active() -> bool:
    """REST tier-3 path should take over when WS realtime is not available."""
    if not _tier3_enabled():
        return False
    ex = _exchange()
    if ex == "binance":
        if not bool(getattr(config, "BINANCE_PUBLIC_WS_ENABLED", True)):
            return True
    elif ex == "bybit":
        if not bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True)):
            return True
    else:
        return True
    return not public_ws_realtime_available()


def set_cycle_priority_pairs(pairs: list[str]) -> None:
    global _HELD_PAIRS
    out: set[str] = set()
    for pair in pairs or []:
        try:
            out.add(config.normalize_pair(pair))
        except Exception:
            p = str(pair or "").strip().upper()
            if p:
                out.add(p)
    _HELD_PAIRS = out


def is_priority_pair(pair: str) -> bool:
    try:
        sym = config.normalize_pair(pair)
    except Exception:
        sym = str(pair or "").strip().upper()
    return sym in _HELD_PAIRS


def effective_cache_ttl_ticker() -> float:
    if tier3_fallback_active():
        return float(getattr(config, "TIER3_FALLBACK_CACHE_TTL_TICKER_SEC", 1) or 1)
    return float(getattr(config, "CACHE_TTL_TICKER_SEC", 4) or 4)


def effective_cache_ttl_orderbook() -> float:
    if tier3_fallback_active():
        return float(getattr(config, "TIER3_FALLBACK_CACHE_TTL_ORDERBOOK_SEC", 2) or 2)
    return float(getattr(config, "CACHE_TTL_ORDERBOOK_SEC", 6) or 6)


def effective_cache_ttl_ohlcv() -> float:
    if tier3_fallback_active():
        return float(getattr(config, "TIER3_FALLBACK_CACHE_TTL_OHLCV_SEC", 20) or 20)
    return float(getattr(config, "CACHE_TTL_OHLCV_SEC", 30) or 30)


def effective_monitor_sleep_sec(base: float, *, held_count: int = 0) -> float:
    if not tier3_fallback_active() or held_count <= 0:
        return float(base)
    fb = float(getattr(config, "TIER3_FALLBACK_MONITOR_SLEEP_SEC", 0.5) or 0.5)
    return min(float(base), fb)


def should_bypass_ticker_cache(pair: str, *, priority: int) -> bool:
    if not tier3_fallback_active():
        return False
    try:
        from core.data.api_budget import PRIORITY_HIGH

        if int(priority) <= int(PRIORITY_HIGH):
            return True
    except Exception:
        if int(priority) <= 1:
            return True
    return is_priority_pair(pair)


def refresh_priority_tickers_via_bulk(
    pairs: list[str],
    *,
    force: bool = False,
) -> int:
    """
    One bulk REST call; hydrate per-pair ticker cache for held/watchlist pairs.
    """
    if not tier3_fallback_active() and not force:
        return 0
    try:
        import data as d
        from core.data import market_cache
        from core.data.api_budget import PRIORITY_HIGH

        if force or tier3_fallback_active():
            market_cache.invalidate_bulk_tickers(
                exchange=str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
            )
        exec_ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
        bulk = d.fetch_all_tickers_quote(priority=PRIORITY_HIGH, force_refresh=force, exchange=exec_ex)
        if not bulk:
            return 0
        refreshed = 0
        targets = set()
        for pair in pairs or []:
            try:
                targets.add(config.normalize_pair(pair))
            except Exception:
                p = str(pair or "").strip().upper()
                if p:
                    targets.add(p)
        targets.add(config.normalize_pair(str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT")))
        for sym in targets:
            row = bulk.get(sym)
            if isinstance(row, dict) and float(row.get("last") or 0) > 0:
                market_cache.set_ticker(sym, dict(row), exchange=exec_ex)
                refreshed += 1
        return refreshed
    except Exception as e:
        log.debug("[TIER3_BULK_TICKER] failed: %s", e)
        return 0


def collect_pre_monitor_pairs(*, engine: Any = None, watchlist: list[str] | None = None) -> list[str]:
    pairs: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        try:
            sym = config.normalize_pair(p)
        except Exception:
            sym = str(p or "").strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            pairs.append(sym)

    if engine is not None:
        try:
            from core.ops.adaptive_cycle_focus import held_live_pairs

            for p in held_live_pairs(engine):
                _add(p)
        except Exception:
            pass
        for raw in getattr(engine, "open_positions", []) or []:
            try:
                from execution import _unwrap_position

                pos = _unwrap_position(raw)
                if pos is not None:
                    _add(str(getattr(pos, "pair", "") or ""))
            except Exception:
                pass
    for p in watchlist or []:
        _add(p)
    try:
        from core.intelligence.bybit_radar_pairs import list_radar_pairs

        for p in list_radar_pairs():
            _add(p)
    except Exception:
        pass
    _add(str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT"))
    return pairs


def run_tier3_pre_monitor_refresh(
    *,
    engine: Any = None,
    watchlist: list[str] | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    """Bulk REST refresh for priority pairs when WS realtime is down."""
    active = tier3_fallback_active()
    pairs = collect_pre_monitor_pairs(engine=engine, watchlist=watchlist)
    set_cycle_priority_pairs(pairs)
    if not active:
        return {"active": False, "cycle": cycle, "pairs": len(pairs)}

    every = int(getattr(config, "TIER3_FALLBACK_BULK_EVERY_N_CYCLES", 1) or 1)
    if every > 0 and int(cycle) % every != 0:
        return {"active": True, "skipped": True, "cycle": cycle, "pairs": len(pairs)}

    refreshed = refresh_priority_tickers_via_bulk(pairs, force=True)
    _log_tier3_active(cycle=cycle, refreshed=refreshed, pairs=len(pairs))
    return {
        "active": True,
        "cycle": cycle,
        "pairs": len(pairs),
        "refreshed": refreshed,
    }


def _log_tier3_active(*, cycle: int, refreshed: int, pairs: int) -> None:
    global _LAST_TIER3_LOG_TS
    now = time.time()
    if now - _LAST_TIER3_LOG_TS < 60.0:
        return
    _LAST_TIER3_LOG_TS = now
    log.warning(
        "[TIER3_FALLBACK] ws_realtime=0 active=1 cycle=%s pairs=%s bulk_refreshed=%s "
        "ticker_ttl=%.1fs monitor_sleep<=%.1fs",
        cycle,
        pairs,
        refreshed,
        effective_cache_ttl_ticker(),
        float(getattr(config, "TIER3_FALLBACK_MONITOR_SLEEP_SEC", 0.5) or 0.5),
    )


def status_snapshot() -> dict[str, Any]:
    return {
        "tier3_fallback_active": tier3_fallback_active(),
        "public_ws_realtime": public_ws_realtime_available(),
        "priority_pairs": len(_HELD_PAIRS),
        "ticker_ttl_sec": effective_cache_ttl_ticker(),
        "ohlcv_ttl_sec": effective_cache_ttl_ohlcv(),
    }
