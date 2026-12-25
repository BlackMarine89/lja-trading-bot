"""Per-pair watcher — WS cache → indicator buffer → event detector."""

from __future__ import annotations

import logging
import time
from typing import Any

import config

from core.events.event_detector import EventDetector
from core.events.event_object import MarketEvent
from core.events.indicator_buffer import PairIndicatorBuffer

log = logging.getLogger(__name__)


class PairWatcher:
    def __init__(self, pair: str) -> None:
        self.pair = str(pair or "").strip()
        self.buffer = PairIndicatorBuffer(pair=self.pair)
        self.detector = EventDetector()
        self.last_tick_ts = 0.0
        self.last_event_ts = 0.0
        self.events_emitted = 0
        self.status = "idle"
        self._last_error = ""

    def tick(self, *, btc_bias: str = "neutral", regime: str = "") -> list[MarketEvent]:
        if not self.pair:
            return []
        self.last_tick_ts = time.time()
        try:
            self._ingest_ws()
            snap = self.buffer.snapshot()
            if snap.last_close <= 0 and snap.pct_change_24h == 0:
                self.status = "no_data"
                return []
            events = self.detector.detect(
                self.pair,
                snap,
                btc_bias=btc_bias,
                regime=regime,
            )
            if events:
                self.last_event_ts = time.time()
                self.events_emitted += len(events)
            self.status = "active"
            return events
        except Exception as exc:
            self.status = "error"
            self._last_error = str(exc)[:120]
            log.debug("[PAIR_WATCHER] tick failed pair=%s", self.pair, exc_info=True)
            return []

    def _ingest_ws(self) -> None:
        tf = str(getattr(config, "EVENT_WATCHER_KLINE_TF", "5m") or "5m")
        try:
            from core.exchange.bybit_public_ws_manager import get_public_manager

            mgr = get_public_manager()
            if mgr is None:
                return
            cache = mgr.cache
            tick = cache.get_ticker(self.pair)
            if tick is not None:
                d = tick.data
                self.buffer.update_ticker(
                    last=float(d.get("last") or 0),
                    bid=float(d.get("bid") or 0),
                    ask=float(d.get("ask") or 0),
                    pct_change=float(d.get("percentage") or 0),
                    volume=float(d.get("volume") or 0),
                )
            kl = cache.get_kline(self.pair, tf)
            if kl is not None:
                row = kl.data
                self.buffer.append_bar(
                    open_=float(row.get("open") or 0),
                    high=float(row.get("high") or 0),
                    low=float(row.get("low") or 0),
                    close=float(row.get("close") or 0),
                    volume=float(row.get("volume") or 0),
                )
        except Exception:
            log.debug("[PAIR_WATCHER] ws ingest skipped pair=%s", self.pair, exc_info=True)

    def dashboard_row(self) -> dict[str, Any]:
        age = time.time() - self.last_tick_ts if self.last_tick_ts else None
        return {
            "pair": self.pair,
            "status": self.status,
            "last_tick_age_s": round(age, 1) if age is not None else None,
            "events_emitted": self.events_emitted,
            "last_event_age_s": round(time.time() - self.last_event_ts, 1)
            if self.last_event_ts
            else None,
            "bars": len(self.buffer.bars),
            "error": self._last_error or None,
        }
