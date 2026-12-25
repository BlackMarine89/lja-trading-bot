"""
Start/stop Bybit public spot websocket from main — optional, non-blocking.
"""

from __future__ import annotations

import logging
import time

import config

log = logging.getLogger(__name__)


def should_start_bybit_public_ws() -> bool:
    if not bool(getattr(config, "BYBIT_PUBLIC_WS_ENABLED", True)):
        return False
    if str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower() != "bybit":
        return False
    return True


def maybe_start_bybit_public_ws() -> None:
    if not should_start_bybit_public_ws():
        return
    try:
        from core.exchange.bybit_public_ws_manager import get_public_manager_or_create

        mgr = get_public_manager_or_create()
        if not mgr.is_running():
            mgr.start()
            log.info("[BYBIT_PUBLIC_WS] public ticker stream start requested")
    except Exception as e:
        log.warning("[BYBIT_PUBLIC_WS] start failed (non-fatal, REST continues): %s", e)


def ensure_bybit_public_ws_healthy(*, cycle: int = 0) -> dict[str, object]:
    """Main-loop watchdog for public WS."""
    if not should_start_bybit_public_ws():
        return {"ok": True, "skipped": True}
    try:
        from core.exchange.bybit_public_ws_manager import get_public_manager, get_public_manager_or_create

        mgr = get_public_manager()
        if mgr is None or not mgr.is_running():
            maybe_start_bybit_public_ws()
            return {"ok": True, "action": "started", "cycle": cycle}

        stale_s = float(getattr(config, "BYBIT_PUBLIC_WS_MAIN_LOOP_STALE_S", 120) or 120)
        liveness_age = float(mgr.liveness_age_s())
        connected = mgr.is_connected()

        if connected and liveness_age < stale_s:
            return {
                "ok": True,
                "connected": True,
                "liveness_age": liveness_age,
                "cycle": cycle,
            }

        if not connected or liveness_age >= stale_s:
            mgr.request_reconnect(
                f"main_loop_cycle={cycle} connected={connected} "
                f"liveness_age={liveness_age:.0f}s"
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
        log.warning("[BYBIT_PUBLIC_WS_ENSURE] failed: %s", e)
        return {"ok": False, "error": str(e), "cycle": cycle}


def maybe_stop_bybit_public_ws() -> None:
    try:
        from core.exchange.bybit_public_ws_manager import get_public_manager

        mgr = get_public_manager()
        if mgr is not None:
            mgr.stop()
    except Exception:
        pass
