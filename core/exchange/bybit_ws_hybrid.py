"""
Hybrid reconciliation: websocket cache → REST fallback.

When websocket is down or cache is stale, behavior matches pre-WS code paths.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import config

from core.exchange.bybit_ws_manager import get_manager

log = logging.getLogger(__name__)


def _max_cache_age_s() -> float:
    return float(getattr(config, "BYBIT_WS_MAX_CACHE_AGE_S", 120) or 120)


def _cache_fresh(updated_at: float) -> bool:
    return (time.time() - float(updated_at)) <= _max_cache_age_s()


def fetch_order_hybrid(ex: Any, pair: str, order_id: str) -> Optional[dict[str, Any]]:
    """
    Return order state: WS cache (if fresh) else REST fetch_order.
    """
    oid = str(order_id or "").strip()
    if not oid:
        return None
    mgr = get_manager()
    if mgr is not None and mgr.is_connected():
        snap = mgr.cache.get_order(oid)
        if snap is not None and _cache_fresh(snap.updated_at):
            return dict(snap.data)
    try:
        return ex.fetch_order(oid, pair)
    except Exception as e:
        log.debug("[BYBIT_WS_HYBRID] fetch_order REST failed order=%s: %s", oid, e)
        return None


def poll_order_terminal_from_ws(order_id: str) -> Optional[dict[str, Any]]:
    """Fast path for _poll_order when WS already shows terminal state."""
    mgr = get_manager()
    if mgr is None or not mgr.is_connected():
        return None
    snap = mgr.cache.get_order(str(order_id or ""))
    if snap is None or not _cache_fresh(snap.updated_at):
        return None
    order = dict(snap.data)
    st = str(order.get("status") or "").lower()
    ws_st = str(order.get("ws_order_status") or "")
    if st == "closed" or ws_st == "Filled":
        return order
    if st in ("canceled", "rejected") or ws_st in ("Cancelled", "Rejected"):
        return order
    return None


def fetch_wallet_hybrid() -> Optional[dict[str, float]]:
    """
    Wallet balance: WS cache (if fresh) else None (caller uses REST).
    Returns same shape as fetch_bybit_balance: {USDT, total}.
    """
    mgr = get_manager()
    if mgr is None or not mgr.is_connected():
        return None
    snap = mgr.cache.get_wallet()
    if snap is None or not _cache_fresh(snap.updated_at):
        return None
    d = snap.data
    usdt = float(d.get("USDT") or 0)
    total = d.get("total") if isinstance(d.get("total"), dict) else {}
    if usdt <= 0 and float(d.get("available") or 0) > 0:
        usdt = float(d.get("available") or 0)
    out: dict[str, float | dict] = {"USDT": usdt, "total": dict(total), "source": "websocket"}
    eq = float(d.get("equity") or 0)
    if eq > 0:
        out["equity"] = eq
    wb = float(d.get("usdt_wallet_balance") or 0)
    if wb > 0:
        out["usdt_wallet_balance"] = wb
    return out


def get_execution_fills_hybrid(order_id: str) -> list[dict[str, Any]]:
    """Execution rows from WS cache only (informational); REST not duplicated here."""
    mgr = get_manager()
    if mgr is None:
        return []
    return mgr.cache.get_executions_for_order(order_id)
