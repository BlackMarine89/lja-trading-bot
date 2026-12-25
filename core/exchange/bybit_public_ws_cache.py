"""
Thread-safe cache for Bybit V5 public spot websocket streams (tickers + klines).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from core.exchange.bybit_ws_cache import symbol_to_ccxt

BYBIT_TF_TO_INTERVAL: dict[str, str] = {
    "1m": "1",
    "3m": "3",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "2h": "120",
    "4h": "240",
    "6h": "360",
    "1d": "D",
    "1w": "W",
    "1M": "M",
}

BYBIT_INTERVAL_TO_TF: dict[str, str] = {v: k for k, v in BYBIT_TF_TO_INTERVAL.items()}


def bybit_interval_for_timeframe(timeframe: str) -> str:
    tf = str(timeframe or "").lower()
    return BYBIT_TF_TO_INTERVAL.get(tf, "60")


def timeframe_from_bybit_interval(interval: str) -> str:
    iv = str(interval or "").strip()
    return BYBIT_INTERVAL_TO_TF.get(iv, "1h")


def kline_row_to_ohlcv_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp_ms": int(_f(row.get("start"))),
        "open": _f(row.get("open")),
        "high": _f(row.get("high")),
        "low": _f(row.get("low")),
        "close": _f(row.get("close")),
        "volume": _f(row.get("volume")),
        "confirm": bool(row.get("confirm")),
    }


def apply_kline_row_to_df(df: pd.DataFrame, row: dict[str, Any]) -> pd.DataFrame:
    """Merge one WS kline row into an existing OHLCV dataframe."""
    if df is None or df.empty:
        return df
    parsed = kline_row_to_ohlcv_dict(row)
    ts_ms = int(parsed["timestamp_ms"] or 0)
    if ts_ms <= 0:
        return df
    ts = pd.to_datetime(ts_ms, unit="ms")
    out = df.copy()
    values = [
        float(parsed["open"]),
        float(parsed["high"]),
        float(parsed["low"]),
        float(parsed["close"]),
        float(parsed["volume"]),
    ]
    if ts in out.index:
        out.loc[ts, ["open", "high", "low", "close", "volume"]] = values
        return out
    last_ts = out.index[-1]
    if ts > last_ts:
        new_row = pd.DataFrame(
            [values],
            index=[ts],
            columns=["open", "high", "low", "close", "volume"],
        )
        return pd.concat([out, new_row])
    if ts == last_ts or abs((ts - last_ts).total_seconds()) < 1:
        out.iloc[-1] = values
    return out


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def ccxt_to_bybit_symbol(pair: str) -> str:
    s = str(pair or "").upper().strip()
    if not s:
        return ""
    if "/" in s:
        base, quote = s.split("/", 1)
        return f"{base}{quote}"
    return s


def ticker_from_bybit_row(row: dict[str, Any]) -> dict[str, float]:
    """Map Bybit V5 ticker row to data.fetch_ticker shape."""
    last = _f(row.get("lastPrice"))
    bid = _f(row.get("bid1Price"))
    ask = _f(row.get("ask1Price"))
    vol = _f(row.get("turnover24h") or row.get("volume24h"))
    pct_raw = _f(row.get("price24hPcnt"))
    pct = pct_raw * 100.0 if abs(pct_raw) <= 1.5 else pct_raw
    return {
        "last": last,
        "bid": bid,
        "ask": ask,
        "volume": vol,
        "high": _f(row.get("highPrice24h")),
        "low": _f(row.get("lowPrice24h")),
        "percentage": pct,
        "change": pct_raw * last if last > 0 else 0.0,
    }


def merge_ticker_rows(existing: dict[str, float], patch: dict[str, float]) -> dict[str, float]:
    merged = dict(existing)
    for key, val in patch.items():
        if key in ("last", "bid", "ask") and float(val or 0) <= 0:
            continue
        if float(val or 0) != 0.0 or key in ("last", "bid", "ask", "percentage", "change"):
            merged[key] = val
    return merged


@dataclass
class CachedSnapshot:
    data: dict[str, Any]
    updated_at: float = field(default_factory=time.time)

    @property
    def age_s(self) -> float:
        return max(0.0, time.time() - self.updated_at)


class BybitPublicWsCache:
    """Public ticker + kline snapshots keyed by CCXT pair."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tickers: dict[str, CachedSnapshot] = {}
        self._klines: dict[tuple[str, str], CachedSnapshot] = {}
        self._event_count = 0
        self._last_event_ts = 0.0

    def update_ticker(self, row: dict[str, Any], *, is_delta: bool = False) -> str:
        sym = symbol_to_ccxt(str(row.get("symbol") or ""))
        if not sym:
            return ""
        with self._lock:
            existing = self._tickers.get(sym)
            if is_delta and existing is not None:
                merged = merge_ticker_rows(dict(existing.data), ticker_from_bybit_row(row))
                snap = CachedSnapshot(data=merged, updated_at=time.time())
            else:
                snap = CachedSnapshot(data=ticker_from_bybit_row(row), updated_at=time.time())
            self._tickers[sym] = snap
            self._event_count += 1
            self._last_event_ts = snap.updated_at
        return sym

    def get_ticker(self, pair: str) -> CachedSnapshot | None:
        sym = symbol_to_ccxt(str(pair or ""))
        if not sym:
            return None
        with self._lock:
            return self._tickers.get(sym)

    def update_kline(self, pair: str, timeframe: str, row: dict[str, Any]) -> str:
        sym = symbol_to_ccxt(str(pair or ""))
        tf = str(timeframe or "").lower()
        if not sym or not tf:
            return ""
        with self._lock:
            snap = CachedSnapshot(data=kline_row_to_ohlcv_dict(row), updated_at=time.time())
            self._klines[(sym, tf)] = snap
            self._event_count += 1
            self._last_event_ts = snap.updated_at
        return sym

    def get_kline(self, pair: str, timeframe: str) -> CachedSnapshot | None:
        sym = symbol_to_ccxt(str(pair or ""))
        tf = str(timeframe or "").lower()
        if not sym or not tf:
            return None
        with self._lock:
            return self._klines.get((sym, tf))

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ticker_count": len(self._tickers),
                "kline_count": len(self._klines),
                "event_count": self._event_count,
                "last_event_ts": self._last_event_ts,
            }
