"""Hybrid Binance public websocket cache → REST fallback for realtime tickers."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import config
from core.exchange.binance_public_ws_manager import get_public_manager
from core.exchange.binance_symbols import pair_to_binance_symbol

log = logging.getLogger(__name__)


def _max_cache_age_s(*, realtime: bool = False) -> float:
    if realtime:
        return float(getattr(config, "BINANCE_PUBLIC_WS_REALTIME_MAX_AGE_S", 2) or 2)
    return float(getattr(config, "BINANCE_PUBLIC_WS_MAX_CACHE_AGE_S", 5) or 5)


def _cache_fresh(updated_at: float, *, realtime: bool = False) -> bool:
    return (time.time() - float(updated_at)) <= _max_cache_age_s(realtime=realtime)


def push_ticker_to_market_cache(pair: str, data: dict[str, Any]) -> None:
    try:
        from core.data import market_cache

        market_cache.set_ticker(str(pair or "").upper(), dict(data), exchange="binance")
    except Exception:
        pass
    # Hybrid: Binance tickers must not wake execution exits (different token risk).
    try:
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        if hybrid_market_data_enabled():
            exec_ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
            if exec_ex != "binance":
                return
    except Exception:
        pass
    try:
        last = float(data.get("last") or 0.0)
        if last > 0:
            from core.exchange.realtime_exit_signal import on_realtime_price

            on_realtime_price(pair, last)
    except Exception:
        pass


def fetch_ticker_from_public_ws(
    pair: str,
    *,
    realtime: bool = False,
) -> Optional[dict[str, float]]:
    if not bool(getattr(config, "BINANCE_PUBLIC_WS_ENABLED", True)):
        return None
    mgr = get_public_manager()
    if mgr is None or not mgr.is_connected():
        return None
    snap = mgr.cache.get_ticker(pair)
    if snap is None or not _cache_fresh(snap.updated_at, realtime=realtime):
        return None
    data = dict(snap.data)
    if float(data.get("last") or 0) <= 0:
        return None
    return data


def collect_priority_pairs(engine: Any, watchlist: list[str]) -> list[str]:
    pairs: set[str] = set()
    try:
        from execution import _unwrap_position

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            pair = str(getattr(pos, "pair", "") or "").strip().upper()
            if pair:
                pairs.add(pair)
    except Exception:
        pass
    if bool(getattr(config, "WS_SUBSCRIBE_MATERIAL_WALLET_PAIRS", True)):
        try:
            from core.ops.wallet_monitoring import active_ws_pairs

            for pr in active_ws_pairs(engine):
                if pr:
                    pairs.add(str(pr).upper())
        except Exception:
            pass
    for p in watchlist or []:
        ps = str(p or "").strip().upper()
        if ps:
            pairs.add(ps)
    try:
        from core.intelligence.bybit_radar_pairs import list_radar_pairs

        for p in list_radar_pairs():
            pairs.add(p)
    except Exception:
        pass
    btc = str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT").upper()
    pairs.add(btc)
    return sorted(pairs)


def sync_public_ws_subscriptions(
    engine: Any,
    *,
    watchlist: list[str] | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    if not bool(getattr(config, "BINANCE_PUBLIC_WS_ENABLED", True)):
        return {"skipped": True}
    from core.exchange.binance_public_ws_manager import get_public_manager_or_create

    mgr = get_public_manager_or_create()
    if not mgr.is_running():
        mgr.start()
    pairs = collect_priority_pairs(engine, list(watchlist or []))
    stats = mgr.set_desired_pairs(pairs)
    stats["cycle"] = cycle
    stats["pairs"] = len(pairs)
    try:
        from core.exchange.binance_kline_ws_hybrid import sync_kline_subscriptions

        kstats = sync_kline_subscriptions(engine, watchlist=list(watchlist or []), cycle=cycle)
        stats["kline"] = kstats
    except Exception as e:
        stats["kline"] = {"ok": False, "error": str(e)}
    if stats.get("changed"):
        log.info(
            "[BINANCE_PUBLIC_WS_SYNC] cycle=%s desired=%s added=%s removed=%s kline_specs=%s",
            cycle,
            stats.get("desired"),
            stats.get("added"),
            stats.get("removed"),
            (stats.get("kline") or {}).get("kline_specs"),
        )
    return stats
