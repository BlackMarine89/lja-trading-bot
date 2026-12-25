"""Start/stop Binance private websocket from main — optional, non-blocking."""

from __future__ import annotations

import logging
import time

import config

log = logging.getLogger(__name__)


def should_start_binance_ws(*, mode: str) -> bool:
    if not bool(getattr(config, "BINANCE_WS_ENABLED", True)):
        return False
    if str(getattr(config, "EXCHANGE", "") or "").lower() != "binance":
        return False
    if str(mode or "").strip().lower() != "live":
        return False
    if not (getattr(config, "BINANCE_API_KEY", "") and getattr(config, "BINANCE_SECRET_KEY", "")):
        log.info("[BINANCE_WS] skip start — credentials missing")
        return False
    return True


def maybe_start_binance_private_ws(*, mode: str) -> None:
    if not should_start_binance_ws(mode=mode):
        return
    try:
        from core.exchange.binance_ws_manager import get_manager_or_create
        from core.exchange.binance_ws_wallet_writer import register as _reg_wallet_writer

        mgr = get_manager_or_create()
        _reg_wallet_writer(mgr.cache)
        mgr.start()
        log.info("[BINANCE_WS] user-data stream start requested")
    except Exception as e:
        log.warning("[BINANCE_WS] start failed (non-fatal, REST continues): %s", e)


def ensure_binance_ws_healthy(*, mode: str, cycle: int = 0) -> dict[str, object]:
    if not should_start_binance_ws(mode=mode):
        return {"ok": True, "skipped": True}
    try:
        from core.exchange.binance_ws_manager import get_manager, get_manager_or_create

        mgr = get_manager()
        if mgr is None or not mgr.is_running():
            maybe_start_binance_private_ws(mode=mode)
            return {"ok": True, "action": "started", "cycle": cycle}

        liveness_age = float(mgr.liveness_age_s())
        stale_s = float(getattr(config, "BINANCE_WS_MAIN_LOOP_STALE_S", 300) or 300)
        connected = mgr.is_connected()

        if connected and liveness_age < stale_s:
            return {"ok": True, "connected": True, "liveness_age": liveness_age, "cycle": cycle}

        if not connected or liveness_age >= stale_s:
            mgr.request_reconnect(
                f"main_loop_cycle={cycle} connected={connected} liveness_age={liveness_age:.0f}s"
            )
            return {
                "ok": False,
                "action": "reconnect_requested",
                "connected": connected,
                "liveness_age": liveness_age,
                "cycle": cycle,
            }
        return {"ok": True, "connected": connected, "cycle": cycle}
    except Exception as e:
        log.warning("[BINANCE_WS_ENSURE] failed: %s", e)
        return {"ok": False, "error": str(e), "cycle": cycle}


def maybe_stop_binance_private_ws() -> None:
    try:
        from core.exchange.binance_ws_manager import get_manager

        mgr = get_manager()
        if mgr is not None:
            mgr.stop()
    except Exception:
        log.debug("[BINANCE_WS] stop skipped", exc_info=True)
