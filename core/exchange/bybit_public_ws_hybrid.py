"""
Hybrid public websocket cache → REST fallback for realtime tickers and klines.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import config
import pandas as pd

from core.exchange.bybit_public_ws_cache import (
    apply_kline_row_to_df,
    bybit_interval_for_timeframe,
    kline_row_to_ohlcv_dict,
)
from core.exchange.bybit_public_ws_manager import get_public_manager

log = logging.getLogger(__name__)


def _max_cache_age_s(*, realtime: bool = False) -> float:
    if realtime:
        return float(getattr(config, "BYBIT_PUBLIC_WS_REALTIME_MAX_AGE_S", 2) or 2)
    return float(getattr(config, "BYBIT_PUBLIC_WS_MAX_CACHE_AGE_S", 5) or 5)


def _kline_max_age_s() -> float:
    return float(getattr(config, "BYBIT_PUBLIC_WS_KLINE_MAX_AGE_S", 8) or 8)


def _cache_fresh(updated_at: float, *, realtime: bool = False) -> bool:
    return (time.time() - float(updated_at)) <= _max_cache_age_s(realtime=realtime)


def _kline_fresh(updated_at: float) -> bool:
    return (time.time() - float(updated_at)) <= _kline_max_age_s()


def push_ticker_to_market_cache(pair: str, data: dict[str, Any]) -> None:
    """Keep REST market_cache hot with WS-fed prices."""
    try:
        from core.data import market_cache

        market_cache.set_ticker(str(pair or "").upper(), dict(data), exchange="bybit")
    except Exception:
        pass
    # Realtime exit bridge: wake main loop when stop/target breached (WS thread only).
    try:
        last = float(
            data.get("last")
            or data.get("lastPrice")
            or data.get("close")
            or 0.0
        )
        if last > 0:
            from core.exchange.realtime_exit_signal import on_realtime_price

            on_realtime_price(pair, last)
    except Exception:
        pass


def apply_kline_to_market_cache(pair: str, timeframe: str, row: dict[str, Any]) -> bool:
    """Patch cached OHLCV with the latest WS kline row."""
    try:
        from core.data import market_cache

        symbol = config.normalize_pair(pair)
        tf = str(timeframe or "").lower()
        existing = market_cache.get_ohlcv_stale(symbol, tf, max_age=3600.0)
        if existing is None or existing.empty:
            return False
        patched = apply_kline_row_to_df(existing, row)
        if patched is None or patched.empty:
            return False
        market_cache.set_ohlcv(symbol, tf, patched)
        # In-progress kline close is a live price for exit wake.
        try:
            close_px = float(row.get("close") or row.get("c") or 0.0)
            if close_px > 0:
                from core.exchange.realtime_exit_signal import on_realtime_price

                on_realtime_price(pair, close_px)
        except Exception:
            pass
        return True
    except Exception:
        return False


def patch_ohlcv_from_public_ws(pair: str, timeframe: str) -> Optional[pd.DataFrame]:
    """Return OHLCV dataframe patched from public WS kline cache when fresh."""
    if not bool(getattr(config, "BYBIT_PUBLIC_WS_KLINE_ENABLED", True)):
        return None
    if not bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True)):
        return None
    mgr = get_public_manager()
    if mgr is None or not mgr.is_connected():
        return None
    snap = mgr.cache.get_kline(pair, timeframe)
    if snap is None or not _kline_fresh(snap.updated_at):
        return None
    row = dict(snap.data)
    row.update(
        {
            "start": row.get("timestamp_ms"),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "volume": row.get("volume"),
        }
    )
    if apply_kline_to_market_cache(pair, timeframe, row):
        try:
            from core.data import market_cache

            symbol = config.normalize_pair(pair)
            tf = str(timeframe or "").lower()
            cached = market_cache.get_ohlcv(symbol, tf)
            if cached is not None and not cached.empty:
                return cached
            stale = market_cache.get_ohlcv_stale(symbol, tf, max_age=3600.0)
            return stale.copy() if stale is not None else None
        except Exception:
            pass
    return None


def fetch_ticker_from_public_ws(
    pair: str,
    *,
    realtime: bool = False,
) -> Optional[dict[str, float]]:
    """
    Return ticker dict from public WS cache when fresh; else None (caller uses REST).
    """
    if not bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True)):
        return None
    mgr = get_public_manager()
    if mgr is None or not mgr.is_connected():
        return None
    snap = mgr.cache.get_ticker(pair)
    if snap is None or not _cache_fresh(snap.updated_at, realtime=realtime):
        return None
    out = dict(snap.data)
    out["source"] = "public_websocket"
    return out


def collect_priority_pairs(
    *,
    engine: Any = None,
    watchlist: list[str] | None = None,
) -> list[str]:
    """
    Build subscription set: open live positions first, then watchlist, then BTC.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(pair: str) -> None:
        try:
            sym = config.normalize_pair(pair)
        except Exception:
            sym = str(pair or "").strip().upper()
        if not sym or sym in seen:
            return
        seen.add(sym)
        out.append(sym)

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

    _add(str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT"))

    try:
        from core.intelligence.bybit_radar_pairs import list_radar_pairs

        for pair in list_radar_pairs():
            _add(pair)
    except Exception:
        pass

    top_n = int(getattr(config, "BYBIT_PUBLIC_WS_WATCHLIST_TOP_N", 30) or 30)
    for pair in (watchlist or [])[:top_n]:
        _add(pair)

    cap = int(getattr(config, "BYBIT_PUBLIC_WS_MAX_SUBSCRIPTIONS", 50) or 50)
    return out[:cap]


def collect_kline_specs(
    *,
    engine: Any = None,
    watchlist: list[str] | None = None,
) -> list[tuple[str, str]]:
    """Pairs + timeframes for kline WS subscriptions."""
    if not bool(getattr(config, "BYBIT_PUBLIC_WS_KLINE_ENABLED", True)):
        return []

    primary = str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h").lower()
    trend = str(getattr(config, "TIMEFRAME_TREND", "4h") or "4h").lower()
    specs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(pair: str, tf: str) -> None:
        try:
            sym = config.normalize_pair(pair)
        except Exception:
            sym = str(pair or "").strip().upper()
        key = (sym, str(tf or "").lower())
        if not sym or key in seen:
            return
        seen.add(key)
        specs.append(key)

    held: list[str] = []
    if engine is not None:
        try:
            from core.ops.adaptive_cycle_focus import held_live_pairs

            held = held_live_pairs(engine)
        except Exception:
            held = []
        for p in held:
            _add(p, primary)
            _add(p, trend)

    _add(str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT"), primary)
    _add(str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT"), trend)

    top_n = int(getattr(config, "BYBIT_PUBLIC_WS_KLINE_TOP_N", 15) or 15)
    for pair in (watchlist or [])[:top_n]:
        _add(pair, primary)

    cap = int(getattr(config, "BYBIT_PUBLIC_WS_KLINE_MAX_SPECS", 40) or 40)
    return specs[:cap]


def build_subscription_topics(
    *,
    ticker_pairs: list[str],
    kline_specs: list[tuple[str, str]],
) -> list[str]:
    from core.exchange.bybit_public_ws_cache import ccxt_to_bybit_symbol

    topics: list[str] = []
    seen: set[str] = set()

    def _push(topic: str) -> None:
        if topic and topic not in seen:
            seen.add(topic)
            topics.append(topic)

    for pair in ticker_pairs:
        sym = ccxt_to_bybit_symbol(pair)
        if sym:
            _push(f"tickers.{sym}")

    if bool(getattr(config, "BYBIT_PUBLIC_WS_KLINE_ENABLED", True)):
        for pair, tf in kline_specs:
            sym = ccxt_to_bybit_symbol(pair)
            if not sym:
                continue
            interval = bybit_interval_for_timeframe(tf)
            _push(f"kline.{interval}.{sym}")

    cap = int(getattr(config, "BYBIT_PUBLIC_WS_MAX_TOTAL_SUBSCRIPTIONS", 120) or 120)
    return topics[:cap]


def sync_public_ws_subscriptions(
    *,
    engine: Any = None,
    watchlist: list[str] | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    """Refresh public WS ticker + kline subscriptions."""
    if not bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True)):
        return {"skipped": True}
    try:
        from core.exchange.bybit_public_ws_bootstrap import maybe_start_bybit_public_ws

        maybe_start_bybit_public_ws()
        from core.exchange.bybit_public_ws_manager import get_public_manager_or_create

        mgr = get_public_manager_or_create()
        ticker_pairs = collect_priority_pairs(engine=engine, watchlist=watchlist)
        kline_specs = collect_kline_specs(engine=engine, watchlist=watchlist)
        topics = build_subscription_topics(
            ticker_pairs=ticker_pairs,
            kline_specs=kline_specs,
        )
        delta = mgr.set_desired_topics(topics)
        delta["cycle"] = cycle
        delta["pairs"] = len(ticker_pairs)
        delta["kline_specs"] = len(kline_specs)
        delta["topics"] = len(topics)
        if delta.get("changed") or delta.get("added") or delta.get("removed"):
            log.info(
                "[BYBIT_PUBLIC_WS_SYNC] cycle=%s pairs=%s topics=%s added=%s removed=%s connected=%s",
                cycle,
                len(ticker_pairs),
                len(topics),
                delta.get("added"),
                delta.get("removed"),
                mgr.is_connected(),
            )
        return delta
    except Exception as e:
        log.warning("[BYBIT_PUBLIC_WS_SYNC] failed cycle=%s: %s", cycle, e)
        return {"ok": False, "error": str(e), "cycle": cycle}
