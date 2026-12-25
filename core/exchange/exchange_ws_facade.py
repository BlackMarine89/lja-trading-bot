"""
Exchange-agnostic websocket facade — routes to Binance or Bybit implementations.
"""

from __future__ import annotations

from typing import Any, Optional

import config


def _ex() -> str:
    return str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()


def _data_ex() -> str:
    raw = str(getattr(config, "OHLCV_SOURCE", "") or "").strip().lower()
    if raw in ("", "auto"):
        return _ex()
    return raw


def _is_hybrid() -> bool:
    try:
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        return hybrid_market_data_enabled()
    except Exception:
        return _data_ex() != _ex()


def _binance_ws_snapshot() -> dict[str, object]:
    try:
        from core.exchange.binance_public_ws_manager import get_ws_dashboard_snapshot as _snap

        snap = dict(_snap())
    except Exception:
        snap = {}
    snap.setdefault("exchange", "binance")
    pub_ok = bool(snap.get("public_ws_connected"))
    priv_ok = bool(snap.get("private_ws_connected"))
    snap.setdefault("ws_connected", pub_ok or priv_ok)
    snap.setdefault("ws_mode", "websocket" if (pub_ok or priv_ok) else "rest")
    snap.setdefault("ws_status", "connected" if (pub_ok or priv_ok) else "disconnected")
    return snap


def _bybit_ws_snapshot() -> dict[str, object]:
    pub_ok = False
    priv_ok = False
    merged: dict[str, object] = {"exchange": "bybit"}

    try:
        from core.exchange.bybit_public_ws_manager import get_public_manager

        pub_mgr = get_public_manager()
        if pub_mgr is not None:
            pub_snap = pub_mgr.dashboard_snapshot()
            if isinstance(pub_snap, dict):
                merged.update(pub_snap)
                pub_ok = bool(pub_snap.get("public_ws_connected"))
    except Exception:
        pass

    try:
        from core.exchange.bybit_ws_manager import get_manager as get_private_manager

        priv_mgr = get_private_manager()
        if priv_mgr is not None:
            priv_snap = priv_mgr.dashboard_snapshot()
            if isinstance(priv_snap, dict):
                merged.update(priv_snap)
                priv_ok = bool(priv_snap.get("ws_connected"))
    except Exception:
        pass

    merged.update(
        {
            "ws_connected": pub_ok or priv_ok,
            "public_ws_connected": pub_ok,
            "private_ws_connected": priv_ok,
            "ws_mode": "websocket" if (pub_ok or priv_ok) else "rest",
            "ws_status": "connected" if (pub_ok or priv_ok) else str(merged.get("ws_status") or "disconnected"),
        }
    )
    return merged


def maybe_start_private_ws(*, mode: str) -> None:
    if _ex() == "binance":
        from core.exchange.binance_ws_bootstrap import maybe_start_binance_private_ws

        maybe_start_binance_private_ws(mode=mode)
        return
    if _ex() == "bybit":
        from core.exchange.bybit_ws_bootstrap import maybe_start_bybit_private_ws

        maybe_start_bybit_private_ws(mode=mode)


def maybe_start_public_ws() -> None:
    if _is_hybrid():
        from core.exchange.binance_public_ws_bootstrap import maybe_start_binance_public_ws
        from core.exchange.bybit_public_ws_bootstrap import maybe_start_bybit_public_ws

        maybe_start_binance_public_ws()
        maybe_start_bybit_public_ws()
        return
    if _ex() == "binance":
        from core.exchange.binance_public_ws_bootstrap import maybe_start_binance_public_ws

        maybe_start_binance_public_ws()
        return
    if _ex() == "bybit":
        from core.exchange.bybit_public_ws_bootstrap import maybe_start_bybit_public_ws

        maybe_start_bybit_public_ws()


def ensure_private_ws_healthy(*, mode: str, cycle: int = 0) -> dict[str, object]:
    if _ex() == "binance":
        from core.exchange.binance_ws_bootstrap import ensure_binance_ws_healthy

        return ensure_binance_ws_healthy(mode=mode, cycle=cycle)
    if _ex() == "bybit":
        from core.exchange.bybit_ws_bootstrap import ensure_bybit_ws_healthy

        return ensure_bybit_ws_healthy(mode=mode, cycle=cycle)
    return {"ok": True, "skipped": True}


def ensure_public_ws_healthy(*, cycle: int = 0) -> dict[str, object]:
    if _is_hybrid():
        from core.exchange.binance_public_ws_bootstrap import ensure_binance_public_ws_healthy
        from core.exchange.bybit_public_ws_bootstrap import ensure_bybit_public_ws_healthy

        bn = ensure_binance_public_ws_healthy(cycle=cycle)
        bb = ensure_bybit_public_ws_healthy(cycle=cycle)
        ok = bool(bn.get("ok", True)) and bool(bb.get("ok", True))
        return {"ok": ok, "hybrid": True, "binance": bn, "bybit": bb, "cycle": cycle}
    if _ex() == "binance":
        from core.exchange.binance_public_ws_bootstrap import ensure_binance_public_ws_healthy

        return ensure_binance_public_ws_healthy(cycle=cycle)
    if _ex() == "bybit":
        from core.exchange.bybit_public_ws_bootstrap import ensure_bybit_public_ws_healthy

        return ensure_bybit_public_ws_healthy(cycle=cycle)
    return {"ok": True, "skipped": True}


def maybe_stop_all_ws() -> None:
    if _ex() == "binance":
        from core.exchange.binance_public_ws_bootstrap import maybe_stop_binance_public_ws
        from core.exchange.binance_ws_bootstrap import maybe_stop_binance_private_ws

        maybe_stop_binance_private_ws()
        maybe_stop_binance_public_ws()
        return
    if _ex() == "bybit":
        from core.exchange.bybit_public_ws_bootstrap import maybe_stop_bybit_public_ws
        from core.exchange.bybit_ws_bootstrap import maybe_stop_bybit_private_ws

        maybe_stop_bybit_private_ws()
        maybe_stop_bybit_public_ws()


def get_ws_dashboard_snapshot() -> dict[str, object]:
    if _is_hybrid():
        bn = _binance_ws_snapshot()
        bb = _bybit_ws_snapshot()
        return {
            "hybrid": True,
            "exchange": _ex(),
            "screen_exchange": _data_ex(),
            "binance": bn,
            "bybit": bb,
            "ws_connected": bool(bb.get("ws_connected")),
            "public_ws_connected": bool(bb.get("public_ws_connected")),
            "private_ws_connected": bool(bb.get("private_ws_connected")),
            "ws_mode": bb.get("ws_mode") or "rest",
            "ws_status": bb.get("ws_status") or "disconnected",
            "public_ws_active_topics": bb.get("public_ws_active_topics") or 0,
            "ws_reconnects": int(bb.get("ws_reconnects") or bb.get("public_ws_reconnects") or 0),
        }
    if _ex() == "binance":
        from core.exchange.binance_public_ws_manager import get_ws_dashboard_snapshot as _snap

        return _snap()
    if _ex() == "bybit":
        return _bybit_ws_snapshot()
    return {"ws_connected": False, "ws_mode": "rest", "exchange": _ex()}


def sync_public_ws_subscriptions(
    engine: Any,
    *,
    watchlist: list[str] | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    if _is_hybrid():
        from core.exchange.binance_public_ws_hybrid import sync_public_ws_subscriptions as _bn_sync
        from core.exchange.bybit_public_ws_hybrid import sync_public_ws_subscriptions as _bb_sync

        bn = _bn_sync(engine, watchlist=watchlist, cycle=cycle)
        bb = _bb_sync(engine=engine, watchlist=watchlist, cycle=cycle)
        return {"hybrid": True, "binance": bn, "bybit": bb, "cycle": cycle}
    if _ex() == "binance":
        from core.exchange.binance_public_ws_hybrid import sync_public_ws_subscriptions as _sync

        return _sync(engine, watchlist=watchlist, cycle=cycle)
    if _ex() == "bybit":
        from core.exchange.bybit_public_ws_hybrid import sync_public_ws_subscriptions as _sync

        return _sync(engine=engine, watchlist=watchlist, cycle=cycle)
    return {"skipped": True}


def fetch_ticker_from_public_ws(pair: str, *, realtime: bool = False) -> Optional[dict[str, float]]:
    if _ex() == "binance":
        from core.exchange.binance_public_ws_hybrid import fetch_ticker_from_public_ws as _fn

        return _fn(pair, realtime=realtime)
    if _ex() == "bybit":
        from core.exchange.bybit_public_ws_hybrid import fetch_ticker_from_public_ws as _fn

        return _fn(pair, realtime=realtime)
    return None


def ws_ensure_every_n_cycles() -> int:
    if _ex() == "binance":
        return int(getattr(config, "BINANCE_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", 30) or 30)
    return int(getattr(config, "BYBIT_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", 5) or 5)


def public_ws_ensure_every_n_cycles() -> int:
    if _is_hybrid():
        bn = int(getattr(config, "BINANCE_PUBLIC_WS_ENSURE_EVERY_N_CYCLES", 15) or 15)
        bb = int(getattr(config, "BYBIT_PUBLIC_WS_ENSURE_EVERY_N_CYCLES", 15) or 15)
        return max(1, min(bn, bb))
    if _ex() == "binance":
        return int(getattr(config, "BINANCE_PUBLIC_WS_ENSURE_EVERY_N_CYCLES", 15) or 15)
    return int(getattr(config, "BYBIT_PUBLIC_WS_ENSURE_EVERY_N_CYCLES", 15) or 15)


def public_ws_sync_every_n_cycles() -> int:
    if _is_hybrid():
        bn = int(getattr(config, "BINANCE_PUBLIC_WS_SYNC_EVERY_N_CYCLES", 1) or 1)
        bb = int(getattr(config, "BYBIT_PUBLIC_WS_SYNC_EVERY_N_CYCLES", 1) or 1)
        return max(1, min(bn, bb))
    if _ex() == "binance":
        return int(getattr(config, "BINANCE_PUBLIC_WS_SYNC_EVERY_N_CYCLES", 1) or 1)
    return int(getattr(config, "BYBIT_PUBLIC_WS_SYNC_EVERY_N_CYCLES", 1) or 1)
