"""
Thread-safe in-memory caches for Bybit V5 private websocket streams.

Infrastructure only — no strategy or risk logic.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def symbol_to_ccxt(symbol: str) -> str:
    s = str(symbol or "").upper().strip()
    if not s:
        return ""
    if "/" in s:
        return s
    if s.endswith("USDT"):
        return f"{s[:-4]}/USDT"
    if s.endswith("IDR"):
        return f"{s[:-3]}/IDR"
    return s


def ccxt_order_from_ws(row: dict[str, Any]) -> dict[str, Any]:
    """Map Bybit order row to CCXT-like dict for REST-compatible consumers."""
    raw_status = str(row.get("orderStatus") or row.get("status") or "")
    status_map = {
        "New": "open",
        "PartiallyFilled": "open",
        "Filled": "closed",
        "Cancelled": "canceled",
        "Rejected": "rejected",
        "Deactivated": "canceled",
    }
    st = status_map.get(raw_status, raw_status.lower() or "open")
    filled = _f(row.get("cumExecQty") or row.get("cumExecValue"))
    if filled <= 0:
        filled = _f(row.get("qty"))
    avg = _f(row.get("avgPrice") or row.get("price"))
    return {
        "id": str(row.get("orderId") or row.get("orderLinkId") or ""),
        "symbol": symbol_to_ccxt(str(row.get("symbol") or "")),
        "status": st,
        "filled": filled,
        "average": avg,
        "price": _f(row.get("price")),
        "amount": _f(row.get("qty")),
        "side": str(row.get("side") or "").lower(),
        "info": row,
        "ws_order_status": raw_status,
    }


@dataclass
class CachedSnapshot:
    data: dict[str, Any]
    updated_at: float = field(default_factory=time.time)

    @property
    def age_s(self) -> float:
        return max(0.0, time.time() - self.updated_at)


class BybitWsCache:
    """Orders, executions, and wallet snapshots from private WS."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._orders: dict[str, CachedSnapshot] = {}
        self._executions: deque[dict[str, Any]] = deque(maxlen=500)
        self._executions_by_order: dict[str, list[dict[str, Any]]] = {}
        self._wallet: CachedSnapshot | None = None
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._event_count = 0
        self._last_event_ts = 0.0

    def register_listener(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            self._listeners.append(cb)

    def _notify(self, kind: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._event_count += 1
            self._last_event_ts = time.time()
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(kind, payload)
            except Exception:
                pass

    def update_orders(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("orderId") or row.get("orderLinkId") or "")
            if not oid:
                continue
            snap = CachedSnapshot(data=ccxt_order_from_ws(row))
            with self._lock:
                self._orders[oid] = snap
            log_order = {
                "order_id": oid,
                "status": str(row.get("orderStatus") or ""),
                "symbol": symbol_to_ccxt(str(row.get("symbol") or "")),
            }
            self._notify("order", log_order)

    def update_executions(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("orderId") or "")
            exec_row = {
                "exec_id": str(row.get("execId") or ""),
                "order_id": oid,
                "symbol": symbol_to_ccxt(str(row.get("symbol") or "")),
                "side": str(row.get("side") or ""),
                "price": _f(row.get("execPrice")),
                "qty": _f(row.get("execQty")),
                "fee": _f(row.get("execFee")),
                "updated_at": time.time(),
                "raw": row,
            }
            with self._lock:
                self._executions.append(exec_row)
                if oid:
                    self._executions_by_order.setdefault(oid, []).append(exec_row)
            self._notify("execution", exec_row)

    def update_wallet(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        row = rows[0] if isinstance(rows[0], dict) else {}
        coin_rows = row.get("coin") or []
        usdt_free = 0.0
        usdt_wallet_balance = 0.0
        total_map: dict[str, float] = {}
        if isinstance(coin_rows, list):
            for c in coin_rows:
                if not isinstance(c, dict):
                    continue
                coin = str(c.get("coin") or "").upper()
                if not coin:
                    continue
                wallet = _f(c.get("walletBalance"))
                avail = _f(c.get("availableToWithdraw") or c.get("free"))
                usd_val = _f(c.get("usdValue"))
                if wallet > 0 or avail > 0:
                    total_map[coin] = wallet if wallet > 0 else avail
                if coin == "USDT":
                    try:
                        from bybit_executor import resolve_bybit_usdt_cash

                        usdt_free = resolve_bybit_usdt_cash(
                            wallet_balance=wallet,
                            usd_value=usd_val,
                            available=avail,
                        )
                    except Exception:
                        usdt_free = avail if avail > 0 else wallet
                    usdt_wallet_balance = wallet
        equity = _f(row.get("totalEquity"))
        available = _f(row.get("totalAvailableBalance"))
        wallet_bal = _f(row.get("totalWalletBalance"))
        if usdt_free <= 0 and available > 0:
            usdt_free = available
        snap = CachedSnapshot(
            data={
                "equity": equity,
                "available": available,
                "wallet": wallet_bal,
                "USDT": usdt_free,
                "usdt_wallet_balance": usdt_wallet_balance,
                "total": dict(total_map),
                "raw": row,
            }
        )
        with self._lock:
            self._wallet = snap
        self._notify("wallet", snap.data)

    def get_order(self, order_id: str) -> CachedSnapshot | None:
        with self._lock:
            return self._orders.get(str(order_id or ""))

    def get_wallet(self) -> CachedSnapshot | None:
        with self._lock:
            return self._wallet

    def get_executions_for_order(self, order_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._executions_by_order.get(str(order_id or ""), []))

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "orders_cached": len(self._orders),
                "executions_cached": len(self._executions),
                "event_count": self._event_count,
                "last_event_ts": self._last_event_ts,
            }
