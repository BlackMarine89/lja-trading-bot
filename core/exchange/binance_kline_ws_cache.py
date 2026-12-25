"""Binance public kline websocket cache — OHLCV row merge (Bybit-parity)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from core.exchange.binance_symbols import binance_symbol_to_pair

SUPPORTED_KLINE_TFS = frozenset({"1m", "5m", "15m", "1h", "4h", "1d"})


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def normalize_kline_tf(timeframe: str) -> str:
    tf = str(timeframe or "1h").lower()
    return tf if tf in SUPPORTED_KLINE_TFS else "1h"


def kline_row_from_binance_event(data: dict[str, Any]) -> dict[str, Any]:
    k = data.get("k") if isinstance(data.get("k"), dict) else data
    return {
        "timestamp_ms": int(_f(k.get("t"))),
        "open": _f(k.get("o")),
        "high": _f(k.get("h")),
        "low": _f(k.get("l")),
        "close": _f(k.get("c")),
        "volume": _f(k.get("v")),
        "closed": bool(k.get("x")),
        "interval": str(k.get("i") or ""),
    }


def apply_kline_row_to_df(df: pd.DataFrame, row: dict[str, Any]) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    ts_ms = int(row.get("timestamp_ms") or 0)
    if ts_ms <= 0:
        return df
    ts = pd.to_datetime(ts_ms, unit="ms")
    values = [
        float(row.get("open") or 0),
        float(row.get("high") or 0),
        float(row.get("low") or 0),
        float(row.get("close") or 0),
        float(row.get("volume") or 0),
    ]
    out = df.copy()
    if ts in out.index:
        out.loc[ts, ["open", "high", "low", "close", "volume"]] = values
        return out
    last_ts = out.index[-1]
    if ts > last_ts:
        new_row = pd.DataFrame([values], index=[ts], columns=["open", "high", "low", "close", "volume"])
        return pd.concat([out, new_row]).sort_index()
    return out


@dataclass
class CachedKlineSnapshot:
    data: dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0


class BinanceKlineWsCache:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._klines: dict[tuple[str, str], CachedKlineSnapshot] = {}
        self._hits = 0
        self._updates = 0

    def update_kline(self, pair: str, timeframe: str, row: dict[str, Any]) -> str:
        sym = str(pair or "").upper()
        if "timestamp_ms" in row:
            parsed = dict(row)
            tf = normalize_kline_tf(timeframe or parsed.get("interval", ""))
        else:
            parsed = kline_row_from_binance_event(row)
            tf = normalize_kline_tf(timeframe or parsed.get("interval", ""))
        now = time.time()
        with self._lock:
            self._klines[(sym, tf)] = CachedKlineSnapshot(data=parsed, updated_at=now)
            self._updates += 1
        return sym

    def get_kline(self, pair: str, timeframe: str) -> CachedKlineSnapshot | None:
        sym = str(pair or "").upper()
        tf = normalize_kline_tf(timeframe)
        with self._lock:
            snap = self._klines.get((sym, tf))
            if snap is not None:
                self._hits += 1
            return snap

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "kline_count": len(self._klines),
                "hits": self._hits,
                "updates": self._updates,
            }


def parse_kline_stream_message(msg: dict[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    """Return (pair, timeframe, kline_row) from combined or raw stream message."""
    data = msg.get("data") if isinstance(msg.get("data"), dict) else msg
    if not isinstance(data, dict):
        return None
    if str(data.get("e") or "") != "kline":
        return None
    sym = str(data.get("s") or "")
    pair = binance_symbol_to_pair(sym)
    if not pair:
        return None
    k = data.get("k") if isinstance(data.get("k"), dict) else {}
    tf = normalize_kline_tf(str(k.get("i") or ""))
    return pair, tf, kline_row_from_binance_event(data)
