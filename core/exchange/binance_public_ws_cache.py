"""Thread-safe cache for Binance public spot ticker websocket."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from core.exchange.binance_symbols import binance_symbol_to_pair


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def ticker_from_binance_event(row: dict[str, Any]) -> dict[str, float]:
    last = _f(row.get("c") or row.get("lastPrice"))
    bid = _f(row.get("b") or row.get("bidPrice"))
    ask = _f(row.get("a") or row.get("askPrice"))
    vol = _f(row.get("q") or row.get("volume"))
    pct_raw = _f(row.get("P") or row.get("priceChangePercent"))
    return {
        "last": last,
        "bid": bid,
        "ask": ask,
        "volume": vol,
        "high": _f(row.get("h") or row.get("highPrice")),
        "low": _f(row.get("l") or row.get("lowPrice")),
        "percentage": pct_raw,
        "change": _f(row.get("p") or row.get("priceChange")),
    }


@dataclass
class CachedSnapshot:
    data: dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0


class BinancePublicWsCache:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tickers: dict[str, CachedSnapshot] = {}
        self._last_event_ts = 0.0

    def update_ticker(self, symbol: str, row: dict[str, Any]) -> str:
        pair = binance_symbol_to_pair(symbol)
        if not pair:
            return ""
        data = ticker_from_binance_event(row)
        now = time.time()
        with self._lock:
            self._tickers[pair] = CachedSnapshot(data=data, updated_at=now)
            self._last_event_ts = now
        return pair

    def get_ticker(self, pair: str) -> CachedSnapshot | None:
        with self._lock:
            return self._tickers.get(str(pair or "").upper())

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tickers": len(self._tickers),
                "last_event_ts": self._last_event_ts,
            }
