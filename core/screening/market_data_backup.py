"""
Live screening backup — AscendEX OHLCV when Binance primary lane is unhealthy.

Secondary to Binance; never used for execution or position monitoring.
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

import config

log = logging.getLogger(__name__)

_BACKUP_LOG_TS: float = 0.0


def screening_backup_enabled() -> bool:
    if not bool(getattr(config, "SCREENING_BACKUP_ENABLED", True)):
        return False
    src = str(getattr(config, "SCREENING_BACKUP_SOURCE", "ascendex") or "ascendex").strip().lower()
    return src in ("ascendex", "ascend")


def _binance_ws_down() -> bool:
    if not bool(getattr(config, "SCREENING_BACKUP_ON_BINANCE_WS_DOWN", True)):
        return False
    try:
        from core.exchange.binance_public_ws_bootstrap import should_start_binance_public_ws

        if not should_start_binance_public_ws():
            return False
        from core.exchange.binance_public_ws_manager import get_public_manager

        mgr = get_public_manager()
        if mgr is None or not mgr.is_running():
            return True
        return not mgr.is_connected()
    except Exception:
        return False


def _binance_ip_banned() -> bool:
    if not bool(getattr(config, "SCREENING_BACKUP_ON_BINANCE_IP_BAN", True)):
        return False
    try:
        from core.data import api_budget

        return bool(api_budget.is_ip_banned())
    except Exception:
        return False


def _binance_weight_pressure() -> bool:
    if not bool(getattr(config, "SCREENING_BACKUP_ON_WEIGHT_PRESSURE", True)):
        return False
    try:
        from core.data import api_budget

        stats = api_budget.get_budget_stats()
        wlim = int(stats.get("weight_limit_per_minute") or 0)
        wused = int(stats.get("weight_used_last_minute") or 0)
        if wlim <= 0:
            return False
        ratio = float(getattr(config, "SCREENING_BACKUP_WEIGHT_PRESSURE_RATIO", 0.85) or 0.85)
        return wused >= int(wlim * ratio)
    except Exception:
        return False


def should_use_screening_backup(*, primary_df: Any | None = None) -> bool:
    if not screening_backup_enabled():
        return False
    if primary_df is not None and hasattr(primary_df, "empty") and not primary_df.empty:
        return False
    if _binance_ws_down() or _binance_ip_banned() or _binance_weight_pressure():
        return True
    if bool(getattr(config, "SCREENING_BACKUP_ON_EMPTY_PRIMARY", True)):
        return primary_df is None or (hasattr(primary_df, "empty") and primary_df.empty)
    return False


def try_backup_ohlcv(pair: str, timeframe: str, limit: int) -> pd.DataFrame:
    """Fetch OHLCV from AscendEX backup lane (live screening only)."""
    global _BACKUP_LOG_TS
    if not should_use_screening_backup():
        return pd.DataFrame()
    try:
        from core.exchange import ascendex_public
        from core.exchange.tradable_universe import pair_tradable_on_execution

        if not ascendex_public.pair_listed(pair):
            return pd.DataFrame()
        if bool(getattr(config, "SCREENING_BACKUP_REQUIRE_BYBIT", True)):
            if not pair_tradable_on_execution(pair):
                return pd.DataFrame()
        df = ascendex_public.fetch_ohlcv(pair, timeframe=timeframe, limit=limit)
        if df is not None and not df.empty:
            import time

            now = time.time()
            if now - _BACKUP_LOG_TS > 60.0:
                _BACKUP_LOG_TS = now
                log.warning(
                    "[SCREENING_BACKUP] ascendex ohlcv pair=%s tf=%s rows=%s",
                    pair,
                    timeframe,
                    len(df),
                )
        return df if df is not None else pd.DataFrame()
    except Exception as exc:
        log.debug("[SCREENING_BACKUP] failed pair=%s: %s", pair, exc, exc_info=True)
        return pd.DataFrame()
