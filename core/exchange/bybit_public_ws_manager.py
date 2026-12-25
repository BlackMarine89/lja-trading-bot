"""
Bybit V5 public spot websocket — realtime tickers for held pairs and watchlist.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from typing import Any, Optional

import config

from core.exchange.bybit_public_ws_cache import (
    BybitPublicWsCache,
    ccxt_to_bybit_symbol,
    timeframe_from_bybit_interval,
)
from core.exchange import wilayah

log = logging.getLogger(__name__)

_MANAGER: Optional["BybitPublicWsManager"] = None
_MANAGER_LOCK = threading.Lock()


def _enabled() -> bool:
    if str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower() != "bybit":
        return False
    return bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True))


def get_public_manager() -> Optional["BybitPublicWsManager"]:
    return _MANAGER


def get_public_manager_or_create() -> "BybitPublicWsManager":
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = BybitPublicWsManager()
        return _MANAGER


class BybitPublicWsManager:
    """Public spot ticker stream with dynamic subscribe/unsubscribe."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache = BybitPublicWsCache()
        self._running = False
        self._connected = False
        self._thread: threading.Thread | None = None
        self._health_thread: threading.Thread | None = None
        self._ws_app: Any = None
        self._reconnect_count = 0
        self._resubscribe_count = 0
        self._backoff_s = 1.0
        self._last_liveness_ts = 0.0
        self._connected_since = 0.0
        self._last_disconnect_reason = ""
        self._last_subscribe_ts = 0.0
        self._desired_topics: set[str] = set()
        self._active_topics: set[str] = set()
        self._pending_subscribe: set[str] = set()
        self._pending_unsubscribe: set[str] = set()

    @property
    def cache(self) -> BybitPublicWsCache:
        return self._cache

    def start(self) -> None:
        if not _enabled():
            log.info("[BYBIT_PUBLIC_WS] disabled")
            return
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(
            target=self._run_loop, name="bybit-public-ws", daemon=True
        )
        self._thread.start()
        self._health_thread = threading.Thread(
            target=self._health_loop, name="bybit-public-ws-health", daemon=True
        )
        self._health_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._connected = False
            ws = self._ws_app
            self._ws_app = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        log.info("[BYBIT_PUBLIC_WS_DISCONNECTED] reason=stop_requested")

    def is_connected(self) -> bool:
        with self._lock:
            return bool(self._running and self._connected)

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running)

    def liveness_age_s(self) -> float:
        now = time.time()
        with self._lock:
            if self._last_liveness_ts > 0:
                return max(0.0, now - self._last_liveness_ts)
            if self._connected and self._connected_since > 0:
                return max(0.0, now - self._connected_since)
        return 9999.0

    def set_desired_topics(self, topics: list[str]) -> dict[str, int]:
        """Update subscription targets (tickers + klines)."""
        cap = int(getattr(config, "BYBIT_PUBLIC_WS_MAX_TOTAL_SUBSCRIPTIONS", 120) or 120)
        desired = set(str(t or "").strip() for t in topics if str(t or "").strip())
        ordered = sorted(desired)[:cap]
        desired = set(ordered)
        with self._lock:
            old = set(self._desired_topics)
            self._desired_topics = desired
            active = set(self._active_topics)
            to_add = desired - active
            to_drop = active - desired
            self._pending_subscribe |= to_add
            self._pending_unsubscribe |= to_drop
            ws = self._ws_app
            connected = self._connected
        if connected and ws is not None:
            if to_add or to_drop:
                self._flush_subscription_delta(ws)
            elif desired != active:
                self._subscribe_all_desired(ws)
        return {
            "desired": len(desired),
            "added": len(to_add),
            "removed": len(to_drop),
            "changed": int(desired != old),
        }

    def set_desired_pairs(self, pairs: list[str]) -> dict[str, int]:
        """Backward-compatible ticker-only subscription."""
        topics = []
        for pair in pairs:
            sym = ccxt_to_bybit_symbol(pair)
            if sym:
                topics.append(f"tickers.{sym}")
        return self.set_desired_topics(topics)

    def request_reconnect(self, reason: str = "") -> bool:
        with self._lock:
            if not self._running:
                return False
            ws = self._ws_app
        log.warning("[BYBIT_PUBLIC_WS_RECONNECT_REQUEST] reason=%s", reason or "manual")
        if ws is not None:
            try:
                ws.close()
                return True
            except Exception as e:
                log.warning("[BYBIT_PUBLIC_WS_RECONNECT_REQUEST] close failed: %s", e)
        return False

    def _touch_liveness(self) -> None:
        with self._lock:
            self._last_liveness_ts = time.time()

    def _flush_subscription_delta(self, ws: Any) -> None:
        with self._lock:
            subs = sorted(self._pending_subscribe)
            unsubs = sorted(self._pending_unsubscribe)
            self._pending_subscribe.clear()
            self._pending_unsubscribe.clear()
        batch = int(getattr(config, "BYBIT_PUBLIC_WS_SUB_BATCH", 10) or 10)
        try:
            for i in range(0, len(unsubs), batch):
                chunk = unsubs[i : i + batch]
                if chunk:
                    ws.send(json.dumps({"op": "unsubscribe", "args": chunk}))
                    with self._lock:
                        self._active_topics -= set(chunk)
            for i in range(0, len(subs), batch):
                chunk = subs[i : i + batch]
                if chunk:
                    ws.send(json.dumps({"op": "subscribe", "args": chunk}))
                    with self._lock:
                        self._active_topics |= set(chunk)
            with self._lock:
                self._resubscribe_count += 1
                self._last_subscribe_ts = time.time()
                self._last_liveness_ts = self._last_subscribe_ts
        except Exception as e:
            log.warning("[BYBIT_PUBLIC_WS] subscription delta failed: %s", e)

    def _subscribe_all_desired(self, ws: Any) -> None:
        with self._lock:
            self._pending_subscribe = set(self._desired_topics) - self._active_topics
            self._pending_unsubscribe = self._active_topics - self._desired_topics
        self._flush_subscription_delta(ws)

    def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return

        op = str(msg.get("op") or "")
        if op in ("pong",) or msg.get("ret_msg") == "pong":
            self._touch_liveness()
            return
        if op == "subscribe" and msg.get("success") is True:
            self._touch_liveness()
            return

        topic = str(msg.get("topic") or "")
        data = msg.get("data")
        if data is None:
            return
        rows = data if isinstance(data, list) else [data]
        is_delta = str(msg.get("type") or "").lower() == "delta"

        if topic.startswith("tickers."):
            for row in rows:
                if isinstance(row, dict):
                    sym = self._cache.update_ticker(row, is_delta=is_delta)
                    if sym:
                        try:
                            from core.exchange.bybit_public_ws_hybrid import push_ticker_to_market_cache

                            snap = self._cache.get_ticker(sym)
                            if snap is not None:
                                push_ticker_to_market_cache(sym, dict(snap.data))
                        except Exception:
                            pass
            return

        if topic.startswith("kline."):
            parts = topic.split(".")
            if len(parts) < 3:
                return
            interval = parts[1]
            tf = timeframe_from_bybit_interval(interval)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                sym_raw = str(row.get("symbol") or parts[2] or "")
                from core.exchange.bybit_ws_cache import symbol_to_ccxt

                pair = symbol_to_ccxt(sym_raw)
                if not pair:
                    continue
                self._cache.update_kline(pair, tf, row)
                try:
                    from core.exchange.bybit_public_ws_hybrid import apply_kline_to_market_cache

                    apply_kline_to_market_cache(pair, tf, row)
                except Exception:
                    pass
            return

    def _run_loop(self) -> None:
        try:
            import websocket  # websocket-client
        except ImportError:
            log.error("[BYBIT_PUBLIC_WS] websocket-client not installed — disabled")
            with self._lock:
                self._running = False
            return

        url = str(
            getattr(config, "BYBIT_PUBLIC_WS_URL", "")
            or wilayah.ws("/v5/public/spot")
        ).strip()
        max_backoff = float(getattr(config, "BYBIT_PUBLIC_WS_MAX_BACKOFF_S", 60) or 60)
        ping_iv = float(getattr(config, "BYBIT_PUBLIC_WS_PING_INTERVAL_S", 20) or 20)

        while True:
            with self._lock:
                if not self._running:
                    break

            try:
                def on_open(ws: Any) -> None:
                    with self._lock:
                        self._connected = True
                        self._connected_since = time.time()
                        self._last_liveness_ts = self._connected_since
                        self._ws_app = ws
                        self._active_topics.clear()
                    log.info("[BYBIT_PUBLIC_WS_CONNECTED] url=%s", url)
                    self._subscribe_all_desired(ws)

                def on_message(ws: Any, message: str) -> None:
                    self._touch_liveness()
                    self._handle_message(message)

                def on_error(ws: Any, error: Any) -> None:
                    log.debug("[BYBIT_PUBLIC_WS] error=%s", error)

                def on_close(ws: Any, code: Any, reason: Any) -> None:
                    with self._lock:
                        self._connected = False
                        self._ws_app = None
                        self._last_disconnect_reason = f"code={code} reason={reason}"
                    log.warning(
                        "[BYBIT_PUBLIC_WS_DISCONNECTED] code=%s reason=%s",
                        code,
                        reason,
                    )

                def on_pong(ws: Any, _message: Any) -> None:
                    self._touch_liveness()

                ws_app = websocket.WebSocketApp(
                    url,
                    on_open=on_open,
                    on_message=on_message,
                    on_error=on_error,
                    on_close=on_close,
                    on_pong=on_pong,
                )
                with self._lock:
                    self._ws_app = ws_app

                ws_app.run_forever(
                    ping_interval=ping_iv,
                    ping_timeout=10,
                    sslopt={"cert_reqs": ssl.CERT_REQUIRED},
                )
            except Exception as e:
                log.warning("[BYBIT_PUBLIC_WS] run_forever exception: %s", e)
            finally:
                with self._lock:
                    self._connected = False
                    self._ws_app = None

            with self._lock:
                if not self._running:
                    break
                self._reconnect_count += 1
                wait = min(self._backoff_s, max_backoff)
                self._backoff_s = min(self._backoff_s * 2.0, max_backoff)
            log.warning(
                "[BYBIT_PUBLIC_WS_RECONNECT] count=%s wait_s=%.1f",
                self._reconnect_count,
                wait,
            )
            time.sleep(wait)

        with self._lock:
            self._connected = False

    def _health_loop(self) -> None:
        interval = float(getattr(config, "BYBIT_PUBLIC_WS_HEALTH_INTERVAL_S", 30) or 30)
        stale_s = float(getattr(config, "BYBIT_PUBLIC_WS_MAIN_LOOP_STALE_S", 120) or 120)
        while True:
            time.sleep(interval)
            with self._lock:
                if not self._running:
                    break
                connected = self._connected
                reconnects = self._reconnect_count
                active = len(self._active_topics)
            liveness_age = self.liveness_age_s()
            st = self._cache.stats()
            log.info(
                "[PUBLIC_WS_HEALTH] connected=%s liveness_age=%.1f tickers=%s klines=%s "
                "reconnects=%s active_topics=%s",
                connected,
                liveness_age,
                st.get("ticker_count"),
                st.get("kline_count"),
                reconnects,
                active,
            )
            if connected and liveness_age > stale_s:
                self.request_reconnect(f"stale_liveness age={liveness_age:.0f}s")

    def dashboard_snapshot(self) -> dict[str, Any]:
        st = self._cache.stats()
        with self._lock:
            return {
                "public_ws_status": "connected" if self._connected else (
                    "reconnecting" if self._running else "off"
                ),
                "public_ws_connected": self._connected,
                "public_ws_reconnects": self._reconnect_count,
                "public_ws_ticker_count": st.get("ticker_count"),
                "public_ws_kline_count": st.get("kline_count"),
                "public_ws_active_topics": len(self._active_topics),
                "public_ws_last_event_ts": st.get("last_event_ts"),
            }
