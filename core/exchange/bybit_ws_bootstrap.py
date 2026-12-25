"""
Start/stop Bybit private websocket from main — optional, non-blocking.
"""

from __future__ import annotations

import logging
import time

import config

log = logging.getLogger(__name__)


def should_start_bybit_ws(*, mode: str) -> bool:
    if not bool(getattr(config, "BYBIT_WS_ENABLED", True)):
        return False
    if str(mode or "").strip().lower() != "live":
        return False
    if not (getattr(config, "BYBIT_API_KEY", "") and getattr(config, "BYBIT_SECRET_KEY", "")):
        log.info("[BYBIT_WS] skip start — Bybit credentials missing")
        return False
    return True


def maybe_start_bybit_private_ws(*, mode: str) -> None:
    if not should_start_bybit_ws(mode=mode):
        return
    try:
        from core.exchange.bybit_ws_manager import get_manager_or_create

        from core.exchange.bybit_ws_wallet_writer import register as _reg_wallet_writer

        mgr = get_manager_or_create()
        # Flush every WS wallet event to data/live/ws_wallet_state.json
        # so the Streamlit dashboard can display realtime equity.
        _reg_wallet_writer(mgr.cache)
        mgr.start()
        log.info("[BYBIT_WS] private stream start requested (order/execution/wallet)")
    except Exception as e:
        log.warning("[BYBIT_WS] start failed (non-fatal, REST continues): %s", e)


def ensure_bybit_ws_healthy(*, mode: str, cycle: int = 0) -> dict[str, object]:
    """
    Main-loop watchdog: start WS if missing, request reconnect if disconnected.

    Complements the internal health thread (stale message resubscribe).
    """
    if not should_start_bybit_ws(mode=mode):
        return {"ok": True, "skipped": True}
    try:
        from core.exchange.bybit_ws_manager import get_manager, get_manager_or_create

        mgr = get_manager()
        if mgr is None or not mgr.is_running():
            maybe_start_bybit_private_ws(mode=mode)
            return {"ok": True, "action": "started", "cycle": cycle}

        st = mgr.cache.stats()
        last_data_ts = float(st.get("last_event_ts") or 0)
        data_age = (time.time() - last_data_ts) if last_data_ts > 0 else None
        liveness_age = float(mgr.liveness_age_s())
        stale_s = float(getattr(config, "BYBIT_WS_MAIN_LOOP_STALE_S", 300) or 300)
        connected = mgr.is_connected()

        if connected and liveness_age < stale_s:
            return {
                "ok": True,
                "connected": True,
                "liveness_age": liveness_age,
                "data_age": data_age,
                "cycle": cycle,
            }

        if not connected or liveness_age >= stale_s:
            data_age_s = -1.0 if data_age is None else float(data_age)
            mgr.request_reconnect(
                f"main_loop_cycle={cycle} connected={connected} "
                f"liveness_age={liveness_age:.0f}s data_age={data_age_s:.0f}s"
            )
            return {
                "ok": False,
                "action": "reconnect_requested",
                "connected": connected,
                "liveness_age": liveness_age,
                "data_age": data_age,
                "cycle": cycle,
            }
        return {
            "ok": True,
            "connected": connected,
            "liveness_age": liveness_age,
            "data_age": data_age,
            "cycle": cycle,
        }
    except Exception as e:
        log.warning("[BYBIT_WS_ENSURE] failed: %s", e)
        return {"ok": False, "error": str(e), "cycle": cycle}


def maybe_stop_bybit_private_ws() -> None:
    try:
        from core.exchange.bybit_ws_manager import get_manager

        mgr = get_manager()
        if mgr is not None:
            mgr.stop()
    except Exception:
        log.debug("[BYBIT_WS] stop skipped", exc_info=True)
