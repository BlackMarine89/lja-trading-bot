"""
Binance WebSocket API v3 — user data stream (account / execution reports).

Uses userDataStream.subscribe.signature (listenKey REST removed Feb 2026).
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from typing import Any, Optional

import config
from core.exchange.binance_symbols import binance_symbol_to_pair
from core.exchange.binance_ws_cache import BinanceWsCache
from core.exchange.binance_ws_signing import signed_subscribe_message

log = logging.getLogger(__name__)

_MANAGER: Optional["BinanceWsManager"] = None
_MANAGER_LOCK = threading.Lock()


def _ws_enabled() -> bool:
    if str(getattr(config, "EXCHANGE", "binance") or "binance").lower() != "binance":
        return False
    return bool(getattr(config, "BINANCE_WS_ENABLED", True))


def get_manager() -> Optional["BinanceWsManager"]:
    return _MANAGER


def get_manager_or_create() -> "BinanceWsManager":
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = BinanceWsManager()
        return _MANAGER


class BinanceWsManager:
    """Authenticated Binance user-data stream via WebSocket API."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache = BinanceWsCache()
        self._running = False
        self._connected = False
        self._subscribed = False
        self._thread: threading.Thread | None = None
        self._ws_app: Any = None
        self._backoff_s = 1.0
        self._last_liveness_ts = 0.0
        self._connected_since = 0.0
        self._cache.register_listener(self._on_cache_event)

    @property
    def cache(self) -> BinanceWsCache:
        return self._cache

    def liveness_age_s(self) -> float:
        now = time.time()
        with self._lock:
            if self._last_liveness_ts > 0:
                return max(0.0, now - self._last_liveness_ts)
            if self._connected and self._connected_since > 0:
                return max(0.0, now - self._connected_since)
        return 9999.0

    def start(self) -> None:
        if not _ws_enabled():
            log.info("[BINANCE_WS] disabled")
            return
        if not (getattr(config, "BINANCE_API_KEY", "") and getattr(config, "BINANCE_SECRET_KEY", "")):
            log.info("[BINANCE_WS] skip start — credentials missing")
            return
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="binance-ws", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._connected = False
            self._subscribed = False
            ws = self._ws_app
            self._ws_app = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        log.info("[BINANCE_WS_DISCONNECTED] reason=stop_requested")

    def is_connected(self) -> bool:
        with self._lock:
            return bool(self._running and self._connected and self._subscribed)

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running)

    def request_reconnect(self, reason: str = "") -> bool:
        with self._lock:
            if not self._running:
                return False
            ws = self._ws_app
        log.warning("[BINANCE_WS_RECONNECT_REQUEST] reason=%s", reason or "manual")
        if ws is not None:
            try:
                ws.close()
                return True
            except Exception as e:
                log.warning("[BINANCE_WS_RECONNECT_REQUEST] close failed: %s", e)
        return False

    def _touch_liveness(self) -> None:
        with self._lock:
            self._last_liveness_ts = time.time()

    def _on_cache_event(self, kind: str, payload: dict[str, Any]) -> None:
        self._touch_liveness()

    def _wallet_from_balances(self, balances: list[dict[str, Any]]) -> dict[str, Any]:
        total: dict[str, float] = {}
        usdt_free = 0.0
        for row in balances:
            asset = str(row.get("a") or row.get("asset") or "").upper()
            if not asset:
                continue
            free = float(row.get("f") or row.get("free") or 0)
            locked = float(row.get("l") or row.get("locked") or 0)
            qty = free + locked
            if qty > 0:
                total[asset] = qty
            if asset == "USDT":
                usdt_free = free
        return {
            "total": total,
            "USDT": usdt_free,
            "equity": 0.0,
            "available": usdt_free,
            "wallet": usdt_free,
        }

    def _handle_event(self, msg: dict[str, Any]) -> None:
        event = msg.get("event") if isinstance(msg.get("event"), dict) else msg
        if not isinstance(event, dict):
            return

        ev = str(event.get("e") or "")
        if ev == "outboundAccountPosition":
            balances = list(event.get("B") or [])
            wallet = self._wallet_from_balances(balances)
            self._cache.update_wallet(wallet)
            log.info(
                "[BINANCE_WS_WALLET] assets=%d usdt=%.4f",
                len(wallet.get("total") or {}),
                wallet.get("USDT", 0),
            )
            return

        if ev == "balanceUpdate":
            asset = str(event.get("a") or "").upper()
            delta = float(event.get("d") or 0)
            snap = self._cache.get_wallet()
            wallet = dict(snap.data) if snap else {"total": {}, "USDT": 0.0}
            totals = dict(wallet.get("total") or {})
            totals[asset] = max(0.0, float(totals.get(asset) or 0) + delta)
            wallet["total"] = totals
            if asset == "USDT":
                wallet["USDT"] = float(totals.get("USDT") or 0)
                wallet["available"] = wallet["USDT"]
            self._cache.update_wallet(wallet)
            return

        if ev == "executionReport":
            self._cache.update_order(event)
            self._cache.update_execution(event)
            pair = binance_symbol_to_pair(str(event.get("s") or ""))
            log.info(
                "[BINANCE_WS_EXECUTION] pair=%s side=%s status=%s price=%s qty=%s",
                pair,
                event.get("S"),
                event.get("X"),
                event.get("L") or event.get("p"),
                event.get("l") or event.get("q"),
            )

    def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return

        if "status" in msg:
            status = int(msg.get("status") or 0)
            if status == 200:
                with self._lock:
                    self._subscribed = True
                self._touch_liveness()
                log.info("[BINANCE_WS_SUBSCRIBED] result=%s", msg.get("result"))
            else:
                log.warning("[BINANCE_WS_SUBSCRIBE_FAIL] status=%s error=%s", status, msg.get("error"))
            return

        if "event" in msg or msg.get("e"):
            self._handle_event(msg)
            self._touch_liveness()

    def _run_loop(self) -> None:
        try:
            import websocket
        except ImportError:
            log.error("[BINANCE_WS] websocket-client not installed — disabled")
            with self._lock:
                self._running = False
            return

        url = str(
            getattr(config, "BINANCE_WS_API_URL", "wss://ws-api.binance.com:443/ws-api/v3")
            or "wss://ws-api.binance.com:443/ws-api/v3"
        ).strip()
        max_backoff = float(getattr(config, "BINANCE_WS_MAX_BACKOFF_S", 60) or 60)
        ping_iv = float(getattr(config, "BINANCE_WS_PING_INTERVAL_S", 20) or 20)
        api_key = str(getattr(config, "BINANCE_API_KEY", "") or "")
        secret = str(getattr(config, "BINANCE_SECRET_KEY", "") or "")

        while True:
            with self._lock:
                if not self._running:
                    break

            def on_open(ws: Any) -> None:
                with self._lock:
                    self._connected = True
                    self._subscribed = False
                    self._connected_since = time.time()
                    self._backoff_s = 1.0
                self._touch_liveness()
                log.info("[BINANCE_WS_CONNECTED]")
                try:
                    ws.send(json.dumps(signed_subscribe_message(api_key, secret)))
                except Exception as e:
                    log.warning("[BINANCE_WS] subscribe send failed: %s", e)

            def on_message(_ws: Any, message: str) -> None:
                self._handle_message(message)

            def on_error(_ws: Any, error: Any) -> None:
                log.warning("[BINANCE_WS_ERROR] %s", error)

            def on_close(_ws: Any, code: Any, reason: Any) -> None:
                with self._lock:
                    self._connected = False
                    self._subscribed = False
                log.warning("[BINANCE_WS_DISCONNECTED] code=%s reason=%s", code, reason)

            ws_app = websocket.WebSocketApp(
                url,
                on_open=on_open,
                on_message=on_message,
                on_error=on_error,
                on_close=on_close,
            )
            with self._lock:
                self._ws_app = ws_app
            try:
                ws_app.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE}, ping_interval=ping_iv)
            except Exception as e:
                log.warning("[BINANCE_WS] run_forever: %s", e)

            with self._lock:
                if not self._running:
                    break
                self._connected = False
                self._subscribed = False
                backoff = min(max_backoff, self._backoff_s)
                self._backoff_s = min(max_backoff, self._backoff_s * 1.8)
            time.sleep(backoff)
