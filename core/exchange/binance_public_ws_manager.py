"""
Binance public spot websocket — realtime tickers for held pairs and watchlist.
"""

from __future__ import annotations

import json
import logging
import random
import ssl
import threading
import time
from typing import Any, Optional

import config
from core.exchange.binance_kline_ws_cache import BinanceKlineWsCache, parse_kline_stream_message
from core.exchange.binance_public_ws_cache import BinancePublicWsCache, ticker_from_binance_event
from core.exchange.binance_kline_ws_hybrid import kline_stream_name
from core.exchange.binance_symbols import pair_to_binance_symbol

log = logging.getLogger(__name__)

_MANAGER: Optional["BinancePublicWsManager"] = None
_MANAGER_LOCK = threading.Lock()


def _enabled() -> bool:
    try:
        from core.exchange.binance_public_ws_bootstrap import should_start_binance_public_ws

        return should_start_binance_public_ws()
    except Exception:
        raw = str(getattr(config, "OHLCV_SOURCE", "") or "").strip().lower()
        ex = str(getattr(config, "EXCHANGE", "binance") or "binance").lower()
        data_ex = raw if raw not in ("", "auto") else ex
        if data_ex != "binance":
            return False
        return bool(getattr(config, "BINANCE_PUBLIC_WS_ENABLED", True))


def get_public_manager() -> Optional["BinancePublicWsManager"]:
    return _MANAGER


def get_public_manager_or_create() -> "BinancePublicWsManager":
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = BinancePublicWsManager()
        return _MANAGER


class BinancePublicWsManager:
    """Public spot ticker stream with dynamic SUBSCRIBE/UNSUBSCRIBE."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache = BinancePublicWsCache()
        self._running = False
        self._connected = False
        self._thread: threading.Thread | None = None
        self._health_thread: threading.Thread | None = None
        self._ws_app: Any = None
        self._reconnect_count = 0
        self._backoff_s = 1.0
        self._rate_limited = False
        self._last_liveness_ts = 0.0
        self._connected_since = 0.0
        self._kline_cache = BinanceKlineWsCache()
        self._desired_ticker_streams: set[str] = set()
        self._desired_kline_streams: set[str] = set()
        # Accumulated all-market tickers (!ticker@arr pushes only CHANGED symbols
        # each second, so we merge into a persistent full-market snapshot).
        self._all_tickers: dict[str, dict] = {}
        self._desired_streams: set[str] = set()
        self._active_streams: set[str] = set()
        self._pending_subscribe: set[str] = set()
        self._pending_unsubscribe: set[str] = set()
        self._sub_id = 1

    @property
    def cache(self) -> BinancePublicWsCache:
        return self._cache

    @property
    def kline_cache(self) -> BinanceKlineWsCache:
        return self._kline_cache

    def start(self) -> None:
        if not _enabled():
            log.info("[BINANCE_PUBLIC_WS] disabled")
            return
        with self._lock:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="binance-public-ws", daemon=True)
        self._thread.start()
        self._health_thread = threading.Thread(
            target=self._health_loop, name="binance-public-ws-health", daemon=True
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
        log.info("[BINANCE_PUBLIC_WS_DISCONNECTED] reason=stop_requested")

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

    def _subscription_cap(self) -> int:
        kline_cap = int(getattr(config, "BINANCE_KLINE_WS_MAX_SUBSCRIPTIONS", 80) or 80)
        ticker_cap = int(getattr(config, "BINANCE_PUBLIC_WS_MAX_SUBSCRIPTIONS", 50) or 50)
        return max(ticker_cap, kline_cap, ticker_cap + kline_cap // 2)

    def _rebuild_desired_streams(self) -> set[str]:
        cap = self._subscription_cap()
        tickers = sorted(self._desired_ticker_streams)
        klines = sorted(self._desired_kline_streams)
        combined: list[str] = []
        for s in tickers:
            if len(combined) >= cap:
                break
            combined.append(s)
        for s in klines:
            if len(combined) >= cap:
                break
            combined.append(s)
        return set(combined)

    def _apply_desired_delta(self) -> dict[str, int]:
        with self._lock:
            old = set(self._desired_streams)
            self._desired_streams = self._rebuild_desired_streams()
            desired = set(self._desired_streams)
            to_add = desired - self._active_streams
            to_drop = self._active_streams - desired
            self._pending_subscribe |= to_add
            self._pending_unsubscribe |= to_drop
            ws = self._ws_app
            connected = self._connected
        if connected and ws is not None and (to_add or to_drop):
            self._flush_subscription_delta(ws)
        return {
            "desired": len(desired),
            "added": len(to_add),
            "removed": len(to_drop),
            "changed": int(desired != old),
        }

    def set_desired_pairs(self, pairs: list[str]) -> dict[str, int]:
        if bool(getattr(config, "BINANCE_PUBLIC_WS_ALL_MARKET_TICKER", True)):
            # One combined stream covers ALL symbols' tickers — replaces hundreds
            # of per-pair @ticker subscriptions AND the REST fetch_tickers bulk
            # call. Smaller SUBSCRIBE burst + realtime whole-market screening.
            with self._lock:
                self._desired_ticker_streams = {"!ticker@arr"}
            return self._apply_desired_delta()
        streams: set[str] = set()
        for pair in pairs:
            sym = pair_to_binance_symbol(pair).lower()
            if sym:
                streams.add(f"{sym}@ticker")
        with self._lock:
            self._desired_ticker_streams = streams
        return self._apply_desired_delta()

    def set_desired_kline_specs(self, specs: list[tuple[str, str]]) -> dict[str, int]:
        streams: set[str] = set()
        for pair, tf in specs or []:
            try:
                streams.add(kline_stream_name(pair, tf))
            except Exception:
                continue
        with self._lock:
            self._desired_kline_streams = streams
        return self._apply_desired_delta()

    def request_reconnect(self, reason: str = "") -> bool:
        with self._lock:
            if not self._running:
                return False
            ws = self._ws_app
        log.warning("[BINANCE_PUBLIC_WS_RECONNECT_REQUEST] reason=%s", reason or "manual")
        if ws is not None:
            try:
                ws.close()
                return True
            except Exception as e:
                log.warning("[BINANCE_PUBLIC_WS_RECONNECT_REQUEST] close failed: %s", e)
        return False

    def _touch_liveness(self) -> None:
        with self._lock:
            self._last_liveness_ts = time.time()

    def _next_sub_id(self) -> int:
        with self._lock:
            self._sub_id += 1
            return self._sub_id

    def _flush_subscription_delta(self, ws: Any) -> None:
        with self._lock:
            subs = sorted(self._pending_subscribe)
            unsubs = sorted(self._pending_unsubscribe)
            self._pending_subscribe.clear()
            self._pending_unsubscribe.clear()
        batch = int(getattr(config, "BINANCE_PUBLIC_WS_SUB_BATCH", 10) or 10)
        # Jeda antar PESAN kontrol (SUBSCRIBE maupun UNSUBSCRIBE). Dulu hanya
        # SUBSCRIBE yang diberi jeda; UNSUBSCRIBE dikirim burst (mis. 21 spec / 5
        # = 5 pesan sekaligus) lalu langsung diikuti SUBSCRIBE, melewati batas
        # ~5 pesan/detik Binance -> 'Too many requests' dan koneksi diputus
        # (terukur 3 Okt: tiap sinkron -21/+21 berakhir dengan error itu).
        _sub_gap = float(
            getattr(config, "BINANCE_PUBLIC_WS_SUB_GAP_S", 0.25) or 0.25
        )
        try:
            for i in range(0, len(unsubs), batch):
                chunk = unsubs[i : i + batch]
                if chunk:
                    ws.send(json.dumps({"method": "UNSUBSCRIBE", "params": chunk, "id": self._next_sub_id()}))
                    with self._lock:
                        self._active_streams -= set(chunk)
                    if _sub_gap > 0 and ((i + batch) < len(unsubs) or subs):
                        time.sleep(_sub_gap)
            # ── PERBAIKAN-W (19 Sep 2026): JEDA antar batch SUBSCRIBE ──
            # Temuan: tidak ada jeda -> 54-81 langganan dikirim BURST ->
            # Binance balas "Too many requests" LALU memutus koneksi 1 detik
            # setelah connect. Terbukti dari log:
            #   09:07:55 [BINANCE_PUBLIC_WS_CONNECTED]
            #   09:07:56 [BINANCE_PUBLIC_WS_ERROR] rate-limited by Binance
            #   09:07:56 Too many requests - goodbye
            # Jeda di bawah = ~4 pesan/detik (aman di bawah batas Binance).
            for i in range(0, len(subs), batch):
                chunk = subs[i : i + batch]
                if chunk:
                    ws.send(json.dumps({"method": "SUBSCRIBE", "params": chunk, "id": self._next_sub_id()}))
                    with self._lock:
                        self._active_streams |= set(chunk)
                    if _sub_gap > 0 and (i + batch) < len(subs):
                        time.sleep(_sub_gap)
            self._touch_liveness()
        except Exception as e:
            log.warning("[BINANCE_PUBLIC_WS] subscription delta failed: %s", e)

    def _subscribe_all_desired(self, ws: Any) -> None:
        with self._lock:
            self._pending_subscribe = set(self._desired_streams) - self._active_streams
            self._pending_unsubscribe = self._active_streams - self._desired_streams
        self._flush_subscription_delta(ws)

    def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        # All-market ticker (!ticker@arr) arrives as a JSON array on the raw /ws
        # endpoint, or wrapped in {"data":[...]} on a combined stream.
        if isinstance(msg, list):
            self._handle_ticker_array(msg)
            return
        if not isinstance(msg, dict):
            return
        if isinstance(msg.get("data"), list):
            self._handle_ticker_array(msg["data"])
            return

        if "result" in msg and "id" in msg:
            self._touch_liveness()
            return

        data = msg.get("data") if isinstance(msg.get("data"), dict) else msg
        if not isinstance(data, dict):
            return

        event = str(data.get("e") or "")
        if event == "kline":
            parsed = parse_kline_stream_message(msg if "data" in msg else {"data": data})
            if parsed:
                pair, tf, row = parsed
                self._kline_cache.update_kline(pair, tf, row)
                try:
                    from core.exchange.binance_kline_ws_hybrid import apply_kline_to_market_cache

                    apply_kline_to_market_cache(pair, tf, row)
                except Exception:
                    pass
            self._touch_liveness()
            return

        if event != "24hrTicker":
            return

        sym = str(data.get("s") or "")
        pair = self._cache.update_ticker(sym, data)
        if pair:
            try:
                from core.exchange.binance_public_ws_hybrid import push_ticker_to_market_cache

                snap = self._cache.get_ticker(pair)
                if snap is not None:
                    push_ticker_to_market_cache(pair, dict(snap.data))
            except Exception:
                pass
        self._touch_liveness()

    def _handle_ticker_array(self, arr: list) -> None:
        """All-market ticker (!ticker@arr): one stream covering every symbol.

        Populates the BULK ticker cache (screening Stage-1 reads it instead of the
        weight-80 REST fetch_tickers), the per-pair WS cache (held-pair price
        lookups), and fires realtime-exit checks. Zero REST.
        """
        changed = 0
        for item in arr:
            if not isinstance(item, dict):
                continue
            sym = str(item.get("s") or "")
            if not sym.endswith("USDT"):
                continue
            pair = self._cache.update_ticker(sym, item)
            if not pair:
                continue
            tk = ticker_from_binance_event(item)
            self._all_tickers[pair] = tk  # merge into full-market snapshot
            changed += 1
            last = float(tk.get("last") or 0)
            if last > 0:
                try:
                    from core.exchange.realtime_exit_signal import on_realtime_price

                    on_realtime_price(pair, last)
                except Exception:
                    pass
        if changed:
            try:
                from core.data import market_cache

                market_cache.set_bulk_tickers(dict(self._all_tickers), exchange="binance")   # 30 Okt 2026: tanpa label masuk ke wadah bursa eksekusi (Bybit) -> exit memakai harga Binance
            except Exception:
                pass
        self._touch_liveness()

    def _run_loop(self) -> None:
        try:
            import websocket
        except ImportError:
            log.error("[BINANCE_PUBLIC_WS] websocket-client not installed — disabled")
            with self._lock:
                self._running = False
            return

        url = str(
            getattr(config, "BINANCE_PUBLIC_WS_URL", "wss://stream.binance.com:9443/ws")
            or "wss://stream.binance.com:9443/ws"
        ).strip()
        max_backoff = float(getattr(config, "BINANCE_PUBLIC_WS_MAX_BACKOFF_S", 60) or 60)
        ping_iv = float(getattr(config, "BINANCE_PUBLIC_WS_PING_INTERVAL_S", 20) or 20)
        # A connection must survive at least this long before we treat it as
        # "stable" and reset the backoff. Without this, a connect that is
        # immediately closed by Binance ("Too many requests") keeps resetting
        # the backoff to 1s, producing a reconnect storm that trips Binance's
        # per-IP connection rate limit (~300 / 5min) — the death spiral.
        stable_reset_s = float(getattr(config, "BINANCE_PUBLIC_WS_STABLE_RESET_S", 30) or 30)
        # When Binance explicitly rate-limits us, back off hard regardless of
        # the normal exponential schedule.
        ratelimit_cooldown_s = float(
            getattr(config, "BINANCE_PUBLIC_WS_RATELIMIT_COOLDOWN_S", 120) or 120
        )

        while True:
            with self._lock:
                if not self._running:
                    break
                self._connected_since = 0.0
                self._rate_limited = False

            def on_open(ws: Any) -> None:
                with self._lock:
                    self._connected = True
                    self._connected_since = time.time()
                    self._ws_app = ws
                    # NOTE: backoff is intentionally NOT reset here. It is reset
                    # only after the connection proves stable (see below).
                self._touch_liveness()
                log.info("[BINANCE_PUBLIC_WS_CONNECTED]")
                self._subscribe_all_desired(ws)

            def on_message(_ws: Any, message: str) -> None:
                self._handle_message(message)

            def on_error(_ws: Any, error: Any) -> None:
                if "too many requests" in str(error).lower():
                    with self._lock:
                        self._rate_limited = True
                    log.warning("[BINANCE_PUBLIC_WS_ERROR] rate-limited by Binance — backing off")
                else:
                    log.warning("[BINANCE_PUBLIC_WS_ERROR] %s", error)

            def on_close(_ws: Any, code: Any, reason: Any) -> None:
                with self._lock:
                    self._connected = False
                    self._active_streams.clear()
                log.warning("[BINANCE_PUBLIC_WS_DISCONNECTED] code=%s reason=%s", code, reason)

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
                log.warning("[BINANCE_PUBLIC_WS] run_forever: %s", e)

            with self._lock:
                if not self._running:
                    break
                self._connected = False
                self._reconnect_count += 1
                uptime = (
                    time.time() - self._connected_since
                    if self._connected_since > 0
                    else 0.0
                )
                rate_limited = self._rate_limited
                if rate_limited:
                    # ── PERBAIKAN-X (19 Sep 2026): cooldown KHUSUS rate-limit ──
                    # Temuan: setelah "Too many requests", bot reconnect cepat
                    # (backoff awal 1 s) -> Binance masih rate-limit -> putus
                    # lagi. Terbukti dari urutan log:
                    #   09:07:55 CONNECTED -> 09:07:56 rate-limited + Too many
                    #   09:13:06 CONNECTED -> 09:13:07 rate-limited + Too many
                    # Lingkaran ini membuat WS tidak pernah sehat.
                    # Sekarang: pakai BINANCE_PUBLIC_WS_RATELIMIT_COOLDOWN_S
                    # (default 300 s) sebagai lantai backoff.
                    _rl_floor = float(
                        getattr(config, "BINANCE_PUBLIC_WS_RATELIMIT_COOLDOWN_S", 300.0)
                        or 300.0
                    )
                    backoff = min(max_backoff, max(_rl_floor, self._backoff_s))
                    self._backoff_s = min(max_backoff, backoff * 1.5)
                    self._rate_limited = False
                    log.warning(
                        "[BINANCE_PUBLIC_WS] rate-limit cooldown %.0fs "
                        "(putus->tunggu->sambung, bukan reconnect cepat)",
                        backoff,
                    )
                elif uptime >= stable_reset_s:
                    # Long, healthy session ended (transient drop) — reset.
                    self._backoff_s = 1.0
                    backoff = 1.0
                else:
                    # Short-lived connection — grow the backoff so rapid
                    # reconnects cannot trip Binance's rate limiter.
                    backoff = min(max_backoff, self._backoff_s)
                    self._backoff_s = min(max_backoff, self._backoff_s * 1.8)
                if rate_limited:
                    backoff = max(backoff, ratelimit_cooldown_s)
            # Full jitter avoids synchronized reconnects after an outage.
            time.sleep(backoff + random.uniform(0.0, max(1.0, backoff * 0.3)))

    def _health_loop(self) -> None:
        while True:
            time.sleep(float(getattr(config, "BINANCE_PUBLIC_WS_HEALTH_INTERVAL_S", 30) or 30))
            with self._lock:
                if not self._running:
                    break


def get_ws_dashboard_snapshot() -> dict[str, object]:
    mgr = get_public_manager()
    priv = None
    try:
        from core.exchange.binance_ws_manager import get_manager as get_private_manager

        priv = get_private_manager()
    except Exception:
        priv = None
    pub_ok = bool(mgr and mgr.is_connected())
    priv_ok = bool(priv and priv.is_connected())
    return {
        "ws_connected": pub_ok or priv_ok,
        "ws_mode": "websocket" if (pub_ok or priv_ok) else "rest",
        "ws_status": "connected" if (pub_ok or priv_ok) else "disconnected",
        "public_ws_connected": pub_ok,
        "private_ws_connected": priv_ok,
        "exchange": "binance",
    }
