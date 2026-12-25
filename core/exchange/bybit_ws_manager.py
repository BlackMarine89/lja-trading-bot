"""
Bybit V5 private websocket manager — order, execution, wallet streams.

Infrastructure-only; does not alter strategy, scanner, or order placement logic.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import ssl
import threading
import time
from typing import Any, Optional

import config

from core.exchange.bybit_ws_cache import BybitWsCache, symbol_to_ccxt
from core.exchange import wilayah

log = logging.getLogger(__name__)

_MANAGER: Optional["BybitWsManager"] = None
_MANAGER_LOCK = threading.Lock()


def _ws_enabled() -> bool:
    if False:
        return False
    return bool(getattr(config, "BYBIT_WS_ENABLED", True))


def get_manager() -> Optional["BybitWsManager"]:
    return _MANAGER


def get_manager_or_create() -> "BybitWsManager":
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = BybitWsManager()
        return _MANAGER


class BybitWsManager:
    """Authenticated Bybit V5 private stream with reconnect and heartbeat."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache = BybitWsCache()
        self._running = False
        self._connected = False
        self._auth_ok = False
        self._thread: threading.Thread | None = None
        self._health_thread: threading.Thread | None = None
        self._ws_app: Any = None
        self._reconnect_count = 0
        self._resubscribe_count = 0
        self._backoff_s = 1.0
        self._last_health_log = 0.0
        self._event_times: list[float] = []
        self._connected_since = 0.0
        self._last_disconnect_reason = ""
        self._last_subscribe_ts = 0.0
        self._reconnect_hour_bucket = 0
        self._reconnect_hour_count = 0
        self._last_liveness_ts = 0.0
        self._cache.register_listener(self._on_cache_event)

    def _touch_liveness(self) -> None:
        """Heartbeat for transport/auth/pong — private streams can be idle without data events."""
        with self._lock:
            self._last_liveness_ts = time.time()

    def liveness_age_s(self) -> float:
        """Seconds since last socket liveness signal (not order/wallet payload)."""
        now = time.time()
        with self._lock:
            if self._last_liveness_ts > 0:
                return max(0.0, now - self._last_liveness_ts)
            if self._connected and self._connected_since > 0:
                return max(0.0, now - self._connected_since)
        return 9999.0

    @property
    def cache(self) -> BybitWsCache:
        return self._cache

    def start(self) -> None:
        if not _ws_enabled():
            log.info("[BYBIT_WS] disabled (EXCHANGE!=bybit or BYBIT_WS_ENABLED=0)")
            return
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="bybit-ws", daemon=True)
        self._thread.start()
        self._health_thread = threading.Thread(target=self._health_loop, name="bybit-ws-health", daemon=True)
        self._health_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._connected = False
            self._auth_ok = False
            ws = self._ws_app
            self._ws_app = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        log.info("[BYBIT_WS_DISCONNECTED] reason=stop_requested")

    def is_connected(self) -> bool:
        with self._lock:
            return bool(self._running and self._connected and self._auth_ok)

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running)

    def request_reconnect(self, reason: str = "") -> bool:
        """Force socket close so the run loop reconnects (main-loop watchdog)."""
        with self._lock:
            if not self._running:
                return False
            ws = self._ws_app
        log.warning("[BYBIT_WS_RECONNECT_REQUEST] reason=%s", reason or "manual")
        try:
            from core.ops.runtime_incidents import record_incident

            record_incident(
                "ws_reconnect_request",
                detail=str(reason or "manual")[:200],
            )
        except Exception:
            pass
        if ws is not None:
            try:
                ws.close()
                return True
            except Exception as e:
                log.warning("[BYBIT_WS_RECONNECT_REQUEST] close failed: %s", e)
        return False

    def _on_cache_event(self, kind: str, payload: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            self._last_liveness_ts = now
            self._event_times.append(now)
            cutoff = now - 60.0
            self._event_times = [t for t in self._event_times if t >= cutoff]

    def _build_auth_message(self) -> dict[str, Any]:
        api_key = str(getattr(config, "BYBIT_API_KEY", "") or "")
        secret = str(getattr(config, "BYBIT_SECRET_KEY", "") or "")
        expires = int((time.time() + 10) * 1000)
        sign_payload = f"GET/realtime{expires}"
        signature = hmac.new(
            secret.encode("utf-8"),
            sign_payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return {"op": "auth", "args": [api_key, expires, signature]}

    def _subscribe_private(self, ws: Any) -> None:
        ws.send(json.dumps({"op": "subscribe", "args": ["order", "execution", "wallet", "position"]}))   # position: 19 Okt 2026 (short perpetual)
        with self._lock:
            self._resubscribe_count += 1
            self._last_subscribe_ts = time.time()
            self._last_liveness_ts = self._last_subscribe_ts

    def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return

        if not isinstance(msg, dict):
            return

        op = str(msg.get("op") or "")
        if op == "pong" or msg.get("ret_msg") == "pong":
            self._touch_liveness()
            return

        if op == "subscribe" and msg.get("success") is True:
            self._touch_liveness()
            return

        if op == "auth":
            if msg.get("success") is True:
                with self._lock:
                    self._auth_ok = True
                    self._last_liveness_ts = time.time()
                    ws = self._ws_app
                log.info("[BYBIT_WS_AUTH_OK]")
                if ws is not None:
                    try:
                        self._subscribe_private(ws)
                    except Exception as e:
                        log.warning("[BYBIT_WS] subscribe failed: %s", e)
            else:
                with self._lock:
                    self._auth_ok = False
                log.warning("[BYBIT_WS_AUTH_FAIL] ret_msg=%s", msg.get("ret_msg"))
            return

        topic = str(msg.get("topic") or "")
        data = msg.get("data")
        if not topic or data is None:
            return

        rows = data if isinstance(data, list) else [data]
        if topic == "position" or topic.startswith("position.") or (
                (topic == "execution" or topic.startswith("execution."))
                and any(isinstance(r, dict) and str(r.get("category") or "") == "linear" for r in rows)):
            try:                                                       # 19 Okt 2026: posisi perpetual berubah -> cache REST posisi short dibuang
                from core.exchange.bybit_linear_short import tandai_kotor
                tandai_kotor()
            except Exception:
                pass
            if topic.startswith("position"):
                for row in rows:
                    if isinstance(row, dict):
                        log.info("[WS_POSITION_EVENT] symbol=%s side=%s size=%s avg=%s sl=%s", symbol_to_ccxt(str(row.get("symbol") or "")),
                                 row.get("side"), row.get("size"), row.get("entryPrice") or row.get("avgPrice"), row.get("stopLoss"))
                return
        if topic == "order" or topic.startswith("order."):
            self._cache.update_orders(rows)
            for row in rows:
                if isinstance(row, dict):
                    log.info(
                        "[WS_ORDER_EVENT] order_id=%s status=%s symbol=%s",
                        row.get("orderId"),
                        row.get("orderStatus"),
                        symbol_to_ccxt(str(row.get("symbol") or "")),
                    )
        elif topic == "execution" or topic.startswith("execution."):
            self._cache.update_executions(rows)
            for row in rows:
                if isinstance(row, dict):
                    log.info(
                        "[WS_EXECUTION_EVENT] symbol=%s side=%s price=%s qty=%s fee=%s",
                        symbol_to_ccxt(str(row.get("symbol") or "")),
                        row.get("side"),
                        row.get("execPrice"),
                        row.get("execQty"),
                        row.get("execFee"),
                    )
        elif topic == "wallet" or topic.startswith("wallet."):
            self._cache.update_wallet(rows)
            snap = self._cache.get_wallet()
            if snap:
                d = snap.data
                log.info(
                    "[WS_WALLET_UPDATE] equity=%s available=%s wallet=%s",
                    d.get("equity"),
                    d.get("available"),
                    d.get("wallet"),
                )

    def _run_loop(self) -> None:
        try:
            import websocket  # websocket-client
        except ImportError:
            log.error("[BYBIT_WS] websocket-client not installed — private WS disabled")
            with self._lock:
                self._running = False
            return

        url = str(getattr(config, "BYBIT_WS_URL", "") or wilayah.ws("/v5/private")).strip()
        if getattr(config, "BYBIT_DEMO", False):                   # 19 Okt 2026: akun demo -> stream privat demo
            url = "wss://stream-demo.bybit.com/v5/private"
        max_backoff = float(getattr(config, "BYBIT_WS_MAX_BACKOFF_S", 60) or 60)
        ping_iv = float(getattr(config, "BYBIT_WS_PING_INTERVAL_S", 20) or 20)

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
                    log.info("[BYBIT_WS_CONNECTED] url=%s", url)
                    try:
                        ws.send(json.dumps(self._build_auth_message()))
                    except Exception as e:
                        log.warning("[BYBIT_WS_AUTH_FAIL] send_error=%s", e)

                def on_message(ws: Any, message: str) -> None:
                    self._handle_message(message)

                def on_error(ws: Any, error: Any) -> None:
                    log.debug("[BYBIT_WS] error=%s", error)

                def on_close(ws: Any, code: Any, reason: Any) -> None:
                    with self._lock:
                        self._connected = False
                        self._auth_ok = False
                        self._last_disconnect_reason = f"code={code} reason={reason}"
                    log.warning(
                        "[BYBIT_WS_DISCONNECTED] code=%s reason=%s",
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
                    self._auth_ok = False

                ws_app.run_forever(
                    ping_interval=ping_iv,
                    ping_timeout=10,
                    sslopt={"cert_reqs": ssl.CERT_REQUIRED},
                )
            except Exception as e:
                log.warning("[BYBIT_WS] run_forever exception: %s", e)
            finally:
                with self._lock:
                    self._connected = False
                    self._auth_ok = False
                    self._ws_app = None

            with self._lock:
                if not self._running:
                    break
                self._reconnect_count += 1
                hour = int(time.time() // 3600)
                if hour != self._reconnect_hour_bucket:
                    self._reconnect_hour_bucket = hour
                    self._reconnect_hour_count = 0
                self._reconnect_hour_count += 1
                wait = min(self._backoff_s, max_backoff)
                self._backoff_s = min(self._backoff_s * 2.0, max_backoff)
                hour_reconnects = self._reconnect_hour_count

            # ── PATCH-12: reset backoff setelah koneksi terbukti STABIL ──
            # Bug lama: _backoff_s naik 2x tiap reconnect TANPA reset, jadi
            # mentok di max_backoff (60s) SELAMANYA walau koneksi sudah sehat.
            # WS ini koneksi AKUN (private), dipakai memantau & menutup posisi.
            # Di LIVE: backoff 60s = posisi tidak bisa ditutup selama 60 detik.
            # Cermin binance_public_ws_manager.py:434-436 (sudah terbukti bekerja).
            _cs = float(getattr(self, "_connected_since", 0.0) or 0.0)
            _stable_reset_s = float(
                getattr(config, "BYBIT_PUBLIC_WS_STABLE_RESET_S", 30) or 30
            )
            if _cs > 0 and (time.time() - _cs) >= _stable_reset_s \
                    and self._backoff_s > 1.0:
                log.info(
                    "[BYBIT_WS_BACKOFF_RESET] uptime_s=%.1f backoff %.1fs -> 1.0s",
                    time.time() - _cs, self._backoff_s,
                )
                self._backoff_s = 1.0
            log.warning("[BYBIT_WS_RECONNECT] count=%s wait_s=%.1f", self._reconnect_count, wait)
            storm_thr = int(getattr(config, "BYBIT_WS_STORM_RECONNECTS_PER_HOUR", 20) or 20)
            if hour_reconnects > storm_thr:
                try:
                    from core.ops.runtime_incidents import record_incident

                    record_incident(
                        "ws_storm",
                        detail=f"reconnects_per_hour={hour_reconnects}",
                        reconnect_count=self._reconnect_count,
                    )
                except Exception:
                    pass
            time.sleep(wait)

        with self._lock:
            self._connected = False
            self._auth_ok = False

    def _health_loop(self) -> None:
        # 21 Okt 2026: Bybit V5 mewajibkan ping APLIKASI {"op":"ping"} (bukan ping protokol websocket) -> tanpa ini stream privat demo
        # diputus server tiap ~10-12 menit (113x/hari). Ping tiap BYBIT_WS_PING_INTERVAL_S; log kesehatan tetap tiap HEALTH_INTERVAL.
        interval = float(getattr(config, "BYBIT_WS_HEALTH_INTERVAL_S", 30) or 30)
        ping_iv = float(getattr(config, "BYBIT_WS_PING_INTERVAL_S", 20) or 20)
        terakhir_health = time.time()
        while True:
            time.sleep(min(ping_iv, interval))
            with self._lock:
                if not self._running:
                    break
                ws = self._ws_app if self._connected else None
            if ws is not None:
                try:
                    ws.send(json.dumps({"op": "ping", "req_id": str(int(time.time()))}))
                except Exception as e:                                 # noqa: BLE001
                    log.debug("[BYBIT_WS] ping aplikasi gagal: %s", e)
            if time.time() - terakhir_health >= interval:
                terakhir_health = time.time()
                self._emit_health()

    def _emit_health(self) -> None:
        st = self._cache.stats()
        now = time.time()
        last_ts = float(st.get("last_event_ts") or 0)
        data_age = (now - last_ts) if last_ts > 0 else -1.0
        liveness_age = self.liveness_age_s()
        with self._lock:
            rate = len(self._event_times)
            reconnects = self._reconnect_count
            resubs = self._resubscribe_count
            connected = self.is_connected()
            connected_since = self._connected_since
            disc_reason = self._last_disconnect_reason
            sub_age = (
                max(0.0, now - self._last_subscribe_ts) if self._last_subscribe_ts > 0 else -1.0
            )
        uptime = max(0.0, now - connected_since) if connected and connected_since > 0 else 0.0
        stale_s = float(getattr(config, "BYBIT_WS_MAX_CACHE_AGE_S", 120) or 120)
        log.warning(
            "[WS_HEALTH] connected=%s uptime=%.1f reconnects=%s data_age=%.1f "
            "liveness_age=%.1f reason=%s last_subscribe_age=%.1f event_rate=%s",
            connected,
            uptime,
            reconnects,
            data_age,
            liveness_age,
            disc_reason or "-",
            sub_age,
            rate,
        )
        if connected and liveness_age <= stale_s:
            return
        if liveness_age > stale_s and self._running:
            with self._lock:
                ws = self._ws_app
                auth_ok = self._auth_ok
            forced = False
            if ws is not None and auth_ok:
                try:
                    self._subscribe_private(ws)
                    forced = True
                    log.warning(
                        "[WS_FORENSIC] connected=%s liveness_age=%.1f data_age=%.1f reconnect_count=%s subscription_count=%s action=full_resubscribe",
                        connected,
                        liveness_age,
                        data_age,
                        reconnects,
                        resubs + 1,
                    )
                except Exception as e:
                    log.warning("[BYBIT_WS] resubscribe failed: %s", e)
            if not forced:
                log.warning(
                    "[WS_FORENSIC] connected=%s liveness_age=%.1f data_age=%.1f reconnect_count=%s subscription_count=%s action=reconnect_fallback",
                    connected,
                    liveness_age,
                    data_age,
                    reconnects,
                    resubs,
                )
                with self._lock:
                    ws = self._ws_app
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
        elif int(time.time()) % 120 < int(float(getattr(config, "BYBIT_WS_HEALTH_INTERVAL_S", 30) or 30)):
            log.info(
                "[WS_FORENSIC] connected=%s liveness_age=%.1f data_age=%.1f reconnect_count=%s subscription_count=%s",
                connected,
                liveness_age,
                data_age,
                reconnects,
                resubs,
            )

    def dashboard_snapshot(self) -> dict[str, Any]:
        st = self._cache.stats()
        last_ts = float(st.get("last_event_ts") or 0)
        age = max(0.0, time.time() - last_ts) if last_ts > 0 else None
        with self._lock:
            reconnects = self._reconnect_count
            connected = self.is_connected()
            rate = len(self._event_times)
            resubscribe_count = self._resubscribe_count
        if connected:
            status = "connected"
        elif self._running:
            status = "reconnecting"
        elif _ws_enabled():
            status = "disabled"
        else:
            status = "off"
        return {
            "ws_status": status,
            "ws_last_event": last_ts if last_ts > 0 else None,
            "ws_last_event_age_s": age,
            "ws_reconnects": reconnects,
            "ws_event_rate_60s": rate,
            "ws_connected": connected,
            "ws_subscription_count": resubscribe_count,
        }


def get_ws_dashboard_snapshot() -> dict[str, Any]:
    mgr = get_manager()
    if mgr is None:
        enabled = _ws_enabled()
        return {
            "ws_status": "off" if not enabled else "not_started",
            "ws_last_event": None,
            "ws_reconnects": 0,
            "ws_event_rate_60s": 0,
            "ws_connected": False,
        }
    return mgr.dashboard_snapshot()
