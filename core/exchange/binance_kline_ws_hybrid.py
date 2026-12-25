"""Binance kline WS hybrid — REST bootstrap + WS incremental OHLCV updates."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import pandas as pd

import config
from core.exchange.binance_kline_ws_cache import (
    SUPPORTED_KLINE_TFS,
    apply_kline_row_to_df,
    normalize_kline_tf,
)
from core.exchange.binance_symbols import pair_to_binance_symbol

log = logging.getLogger(__name__)

_OHLCV_WS_HITS = 0
_OHLCV_WS_MISSES = 0
_OHLCV_REST_BOOTSTRAP = 0


def kline_ws_enabled() -> bool:
    if not bool(getattr(config, "BINANCE_KLINE_WS_ENABLED", True)):
        return False
    try:
        from core.exchange.binance_public_ws_bootstrap import should_start_binance_public_ws

        return should_start_binance_public_ws()
    except Exception:
        raw = str(getattr(config, "OHLCV_SOURCE", "") or "").strip().lower()
        ex = str(getattr(config, "EXCHANGE", "binance") or "binance").lower()
        data_ex = raw if raw not in ("", "auto") else ex
        return data_ex == "binance"


def _max_kline_age_s() -> float:
    return float(getattr(config, "BINANCE_KLINE_WS_MAX_AGE_S", 120) or 120)


def _kline_fresh(updated_at: float) -> bool:
    return (time.time() - float(updated_at)) <= _max_kline_age_s()


def record_ws_hit() -> None:
    global _OHLCV_WS_HITS
    _OHLCV_WS_HITS += 1


def record_ws_miss() -> None:
    global _OHLCV_WS_MISSES
    _OHLCV_WS_MISSES += 1


def ohlcv_ws_stats() -> dict[str, int]:
    return {
        "ohlcv_ws_hits": int(_OHLCV_WS_HITS),
        "ohlcv_ws_misses": int(_OHLCV_WS_MISSES),
        "ohlcv_rest_bootstrap": int(_OHLCV_REST_BOOTSTRAP),
    }


def apply_kline_to_market_cache(pair: str, timeframe: str, row: dict[str, Any]) -> bool:
    try:
        from core.data import market_cache

        symbol = config.normalize_pair(pair)
        tf = normalize_kline_tf(timeframe)
        existing = market_cache.get_ohlcv_stale(symbol, tf, max_age=3600.0)
        if existing is None or existing.empty:
            return False
        patched = apply_kline_row_to_df(existing, row)
        if patched is None or patched.empty:
            return False
        market_cache.set_ohlcv(symbol, tf, patched)
        # Realtime exit bridge: the in-progress candle close is a live price too.
        try:
            close_px = float(row.get("close") or row.get("c") or 0.0)
            if close_px > 0:
                from core.exchange.realtime_exit_signal import on_realtime_price

                on_realtime_price(symbol, close_px)
        except Exception:
            pass
        return True
    except Exception:
        return False


def patch_ohlcv_from_kline_ws(pair: str, timeframe: str) -> Optional[pd.DataFrame]:
    """Return patched OHLCV when WS kline cache is fresh."""
    if not kline_ws_enabled():
        record_ws_miss()
        return None
    try:
        from core.exchange.binance_public_ws_manager import get_public_manager
    except Exception:
        record_ws_miss()
        return None
    mgr = get_public_manager()
    if mgr is None or not mgr.is_connected():
        record_ws_miss()
        return None
    snap = mgr.kline_cache.get_kline(pair, timeframe)
    if snap is None or not _kline_fresh(snap.updated_at):
        record_ws_miss()
        return None
    row = dict(snap.data)
    if apply_kline_to_market_cache(pair, timeframe, row):
        record_ws_hit()
        from core.data import market_cache

        symbol = config.normalize_pair(pair)
        tf = normalize_kline_tf(timeframe)
        cached = market_cache.get_ohlcv(symbol, tf)
        if cached is not None and not cached.empty:
            return cached
        stale = market_cache.get_ohlcv_stale(symbol, tf, max_age=3600.0)
        return stale
    record_ws_miss()
    return None


def bootstrap_ohlcv_rest_if_needed(pair: str, timeframe: str, limit: int) -> Optional[pd.DataFrame]:
    """One-time REST bootstrap when WS cache exists but market_cache is cold."""
    global _OHLCV_REST_BOOTSTRAP
    try:
        from core.data import market_cache

        symbol = config.normalize_pair(pair)
        tf = normalize_kline_tf(timeframe)
        if market_cache.get_ohlcv_stale(symbol, tf, max_age=3600.0) is not None:
            return market_cache.get_ohlcv(symbol, tf)
        import data as d

        df = d.bootstrap_ohlcv_rest(symbol, timeframe=tf, limit=limit)
        if df is not None and not df.empty:
            market_cache.set_ohlcv(symbol, tf, df)
            _OHLCV_REST_BOOTSTRAP += 1
            return df
    except Exception:
        log.debug("[BINANCE_KLINE_BOOTSTRAP] failed pair=%s tf=%s", pair, timeframe, exc_info=True)
    return None


def collect_kline_specs(
    *,
    engine: Any = None,
    watchlist: list[str] | None = None,
) -> list[tuple[str, str]]:
    tfs_raw = str(getattr(config, "BINANCE_KLINE_TIMEFRAMES", "1m,5m,15m,1h,4h") or "1m,5m,15m,1h,4h")
    tfs = [normalize_kline_tf(x.strip()) for x in tfs_raw.split(",") if x.strip()]
    tfs = [t for t in tfs if t in SUPPORTED_KLINE_TFS]
    primary = normalize_kline_tf(getattr(config, "TIMEFRAME_PRIMARY", "1h"))
    trend = normalize_kline_tf(getattr(config, "TIMEFRAME_TREND", "4h"))
    daily = normalize_kline_tf(getattr(config, "TIMEFRAME_DAILY", "1d"))
    for extra in (primary, trend, daily):
        if extra not in tfs:
            tfs.append(extra)

    pairs: set[str] = set()
    try:
        from core.exchange.binance_public_ws_hybrid import collect_priority_pairs

        pairs.update(collect_priority_pairs(engine, list(watchlist or [])))
    except Exception:
        pass
    for p in watchlist or []:
        ps = str(p or "").strip().upper()
        if ps:
            pairs.add(ps)
    cap_pairs = int(getattr(config, "BINANCE_KLINE_WS_MAX_PAIRS", 40) or 40)
    ordered = sorted(pairs)[:cap_pairs]
    return [(p, tf) for p in ordered for tf in tfs]


def kline_stream_name(pair: str, timeframe: str) -> str:
    sym = pair_to_binance_symbol(pair).lower()
    tf = normalize_kline_tf(timeframe)
    return f"{sym}@kline_{tf}"


def sync_kline_subscriptions(
    engine: Any,
    *,
    watchlist: list[str] | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    if not kline_ws_enabled():
        return {"skipped": True}
    try:
        from core.exchange.binance_public_ws_manager import get_public_manager_or_create

        mgr = get_public_manager_or_create()
        if not mgr.is_running():
            mgr.start()
        specs = collect_kline_specs(engine=engine, watchlist=watchlist)
        stats = mgr.set_desired_kline_specs(specs)
        stats["cycle"] = cycle
        stats["kline_specs"] = len(specs)
        if stats.get("changed"):
            log.info(
                "[BINANCE_KLINE_WS_SYNC] cycle=%s specs=%s added=%s removed=%s",
                cycle,
                len(specs),
                stats.get("added"),
                stats.get("removed"),
            )
        return stats
    except Exception as e:
        log.warning("[BINANCE_KLINE_WS_SYNC] failed: %s", e)
        return {"ok": False, "error": str(e)}
