from __future__ import annotations
"""
binance_executor.py — Binance Spot Order Execution
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import config
from core.data import api_budget

log = logging.getLogger(__name__)

_LAST_BALANCE_SNAPSHOT: dict[str, float] = {}
_LAST_BALANCE_TS: float = 0.0
_BALANCE_CACHE_TTL_S: float = 45.0

BUY_OFFSET_PCT = 0.0005
SELL_OFFSET_PCT = 0.0005
POLL_INTERVAL_S = 3.0
POLL_MAX_S = 30.0
FEE_TAKER = 0.001


@dataclass
class BuyResult:
    success: bool = False
    order_id: str = ""
    filled_qty: float = 0.0
    fill_price: float = 0.0
    spent_quote: float = 0.0
    partial: bool = False
    detail: str = ""
    raw_order: dict[str, Any] = field(default_factory=dict)

    @property
    def spent_idr(self) -> float:
        return self.spent_quote


def canonical_execution_pair(pair: str) -> str:
    p = str(pair or "").upper().strip()
    if "/" in p:
        return p
    if p.endswith("USDT"):
        return p[:-4] + "/USDT"
    return p


def fetch_orderbook_binance(pair: str) -> dict[str, Any]:
    from data import get_live_exchange_binance

    ex = get_live_exchange_binance()
    norm = canonical_execution_pair(pair)
    try:
        ob = ex.fetch_order_book(norm, limit=5)
        best_ask = ob["asks"][0][0] if ob.get("asks") else 0.0
        best_bid = ob["bids"][0][0] if ob.get("bids") else 0.0
        return {
            "best_ask": float(best_ask),
            "best_bid": float(best_bid),
            "spread_pct": (float(best_ask) - float(best_bid)) / float(best_ask) if best_ask > 0 else 0.0,
        }
    except Exception as e:
        log.error("[BINANCE_ORDERBOOK] pair=%s error=%s", norm, e)
        return {"best_ask": 0.0, "best_bid": 0.0, "spread_pct": 0.0}


def _ws_wallet_equity_fallback(*, max_age_s: float = 7200.0) -> float:
    """Last-resort equity when REST balance is rate-limited (read-only)."""
    try:
        from pathlib import Path

        path = Path(__file__).resolve().parent / "data" / "live" / "ws_wallet_state.json"
        if not path.is_file():
            return 0.0
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - float(data.get("ts") or 0.0)
        eq = float(data.get("equity") or 0.0)
        if eq > 0 and age <= max_age_s:
            return round(eq, 4)
    except Exception:
        pass
    return 0.0


def peek_binance_balance_cache(*, max_age_s: float = 3600.0) -> dict[str, float] | None:
    """Last good REST balance snap (equity + crypto_mtm) without new API calls."""
    if not _LAST_BALANCE_SNAPSHOT:
        return None
    age = time.time() - float(_LAST_BALANCE_TS or 0)
    if age > max(30.0, float(max_age_s)):
        return None
    return dict(_LAST_BALANCE_SNAPSHOT)


def fetch_binance_balance(*, force: bool = False) -> dict[str, float]:
    global _LAST_BALANCE_SNAPSHOT, _LAST_BALANCE_TS
    now = time.time()
    if (
        not force
        and _LAST_BALANCE_SNAPSHOT
        and (now - _LAST_BALANCE_TS) < _BALANCE_CACHE_TTL_S
    ):
        return dict(_LAST_BALANCE_SNAPSHOT)

    try:
        from data import get_live_exchange_binance, mark_to_market_crypto_usdt

        if not force and api_budget.is_ip_banned() and _LAST_BALANCE_SNAPSHOT:
            age = now - _LAST_BALANCE_TS
            log.warning(
                "[BINANCE_BALANCE] IP banned — cached snapshot age=%.0fs equity=%.4f",
                age,
                float(_LAST_BALANCE_SNAPSHOT.get("equity") or 0),
            )
            return dict(_LAST_BALANCE_SNAPSHOT)

        ex = get_live_exchange_binance()
        bal = ex.fetch_balance()
        free = bal.get("free") or {}
        total = bal.get("total") or {}
        usdt = float(total.get("USDT") or free.get("USDT") or 0)
        crypto_mtm, _ = mark_to_market_crypto_usdt(bal)
        equity = round(usdt + crypto_mtm, 4)
        snap = {"USDT": usdt, "total": total, "equity": equity, "crypto_mtm": crypto_mtm}
        _LAST_BALANCE_SNAPSHOT = snap
        _LAST_BALANCE_TS = now
        log.info(
            "[BINANCE_BALANCE] USDT=%.4f crypto_mtm=%.4f equity=%.4f source=rest",
            usdt,
            crypto_mtm,
            equity,
        )
        return snap
    except Exception as e:
        log.error("[BINANCE_BALANCE_ERROR] %s", e)
        try:
            from data import _binance_retry_after_seconds, _is_rate_limit_error

            if _is_rate_limit_error(e):
                retry_s = _binance_retry_after_seconds(e)
                if "418" in str(e) or "ip banned" in str(e).lower():
                    api_budget.record_ip_ban(retry_s)
                else:
                    api_budget.record_throttle(retry_s)
        except Exception:
            pass
        if _LAST_BALANCE_SNAPSHOT:
            age = now - _LAST_BALANCE_TS
            log.warning(
                "[BINANCE_BALANCE] using cached snapshot age=%.0fs equity=%.4f",
                age,
                float(_LAST_BALANCE_SNAPSHOT.get("equity") or 0),
            )
            return dict(_LAST_BALANCE_SNAPSHOT)
        ws_eq = _ws_wallet_equity_fallback()
        if ws_eq > 0:
            log.warning("[BINANCE_BALANCE] using ws_wallet fallback equity=%.4f", ws_eq)
            return {"USDT": ws_eq, "equity": ws_eq, "crypto_mtm": 0.0, "total": {}}
        return {"USDT": 0.0, "total": {}}


def fetch_binance_reported_equity() -> float:
    bal = fetch_binance_balance()
    return float(bal.get("equity") or bal.get("USDT") or 0)


def binance_limit_buy(
    pair: str,
    usdt_amount: float,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    norm = canonical_execution_pair(pair)
    ob = fetch_orderbook_binance(norm)
    best_ask = ob["best_ask"]
    if best_ask <= 0:
        return {"status": "error", "reason": "no_ask_price", "pair": norm}

    buy_price_raw = best_ask * (1 + BUY_OFFSET_PCT)
    qty_raw = usdt_amount / buy_price_raw if buy_price_raw > 0 else 0.0

    try:
        from data import get_live_exchange_binance
        from core.exchange.binance_market_meta import (
            apply_order_precision,
            resolve_effective_min_notional,
        )

        ex = get_live_exchange_binance()
        _, _, eff_min = resolve_effective_min_notional(norm, price=best_ask)
        if eff_min > 0 and usdt_amount < eff_min:
            return {
                "status": "error",
                "reason": "below_min_notional",
                "pair": norm,
                "usdt_amount": usdt_amount,
                "effective_min": eff_min,
            }
        buy_price, qty = buy_price_raw, qty_raw
        if qty > 0:
            qty, buy_price, _ = apply_order_precision(ex, norm, qty=qty, price=buy_price)
    except Exception:
        buy_price = round(buy_price_raw, 8)
        qty = round(qty_raw, 8)

    log.info(
        "[BINANCE_BUY] pair=%s usdt=%.2f price=%.6f qty=%.8f dry_run=%s",
        norm,
        usdt_amount,
        buy_price,
        qty,
        dry_run,
    )

    if dry_run:
        return {
            "status": "dry_run",
            "pair": norm,
            "fill_price": buy_price,
            "filled_qty": qty,
            "notional_usdt": usdt_amount,
            "fee_usdt": usdt_amount * FEE_TAKER,
            "order_id": "dry_run",
        }

    try:
        from data import get_live_exchange_binance
        from core.exchange.binance_market_meta import apply_order_precision

        ex = get_live_exchange_binance()
        qty, buy_price, _ = apply_order_precision(ex, norm, qty=qty, price=buy_price)
        order = ex.create_order(norm, "limit", "buy", qty, buy_price)
        order_id = str(order.get("id") or "")
        filled = _poll_order(ex, norm, order_id)
        status = str(filled.get("status") or "").lower()
        filled_qty = float(filled.get("filled") or 0)

        if status in ("canceled", "cancelled") and filled_qty <= 0:
            return {"status": "error", "reason": "order_canceled", "pair": norm, "order_id": order_id}
        if status in ("unknown", "open", "expired") and filled_qty <= 0:
            return {
                "status": "error",
                "reason": "poll_timeout_unconfirmed",
                "pair": norm,
                "order_id": order_id,
            }
        if filled_qty <= 0:
            return {"status": "error", "reason": "zero_fill", "pair": norm, "order_id": order_id}

        fill_price = float(filled.get("average") or buy_price)
        notional = fill_price * filled_qty
        from core.exchange.binance_fee import resolve_fill_fee_usdt

        fee, fee_source = resolve_fill_fee_usdt(filled, notional_usdt=notional, side="buy")
        log.info(
            "[BINANCE_BUY_FILLED] pair=%s fill_price=%.6f qty=%.8f notional=%.2f fee=%.4f",
            norm,
            fill_price,
            filled_qty,
            notional,
            fee,
        )
        return {
            "status": "filled",
            "pair": norm,
            "fill_price": fill_price,
            "filled_qty": filled_qty,
            "notional_usdt": notional,
            "fee_usdt": fee,
            "fee_source": fee_source,
            "order_id": order_id,
        }
    except Exception as e:
        log.error("[BINANCE_BUY_ERROR] pair=%s error=%s", norm, e)
        return {"status": "error", "reason": str(e), "pair": norm}


def binance_limit_sell(
    pair: str,
    qty: float,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    norm = canonical_execution_pair(pair)
    ob = fetch_orderbook_binance(norm)
    best_bid = ob["best_bid"]
    if best_bid <= 0:
        return {"status": "error", "reason": "no_bid_price", "pair": norm}

    sell_price_raw = best_bid * (1 - SELL_OFFSET_PCT)
    sell_price = sell_price_raw
    try:
        from data import get_live_exchange_binance
        from core.exchange.binance_market_meta import resolve_sell_qty_from_wallet

        ex = get_live_exchange_binance()
        qty, sell_price, _ = resolve_sell_qty_from_wallet(ex, norm, qty=qty, price=sell_price_raw)
    except Exception:
        sell_price = round(sell_price_raw, 8)
        qty = round(qty, 8)

    if qty <= 0:
        return {"status": "error", "reason": "sell_qty_zero_after_clamp", "pair": norm}

    log.info(
        "[BINANCE_SELL] pair=%s qty=%.8f price=%.6f dry_run=%s",
        norm,
        qty,
        sell_price,
        dry_run,
    )

    if dry_run:
        notional = sell_price * qty
        return {
            "status": "dry_run",
            "pair": norm,
            "fill_price": sell_price,
            "filled_qty": qty,
            "notional_usdt": notional,
            "fee_usdt": notional * FEE_TAKER,
            "order_id": "dry_run",
        }

    try:
        from data import get_live_exchange_binance
        from core.exchange.binance_market_meta import resolve_sell_qty_from_wallet

        ex = get_live_exchange_binance()
        qty, sell_price, _ = resolve_sell_qty_from_wallet(ex, norm, qty=qty, price=sell_price_raw)
        if qty <= 0:
            return {"status": "error", "reason": "sell_qty_zero_after_clamp", "pair": norm}
        order = ex.create_order(norm, "limit", "sell", qty, sell_price)
        order_id = str(order.get("id") or "")
        filled = _poll_order(ex, norm, order_id)
        status = str(filled.get("status") or "").lower()
        filled_qty = float(filled.get("filled") or 0)

        if status in ("unknown", "open", "expired") and filled_qty <= 0:
            return {
                "status": "error",
                "reason": "poll_timeout_unconfirmed",
                "pair": norm,
                "order_id": order_id,
            }
        if filled_qty <= 0:
            return {"status": "error", "reason": "zero_fill", "pair": norm, "order_id": order_id}

        fill_price = float(filled.get("average") or sell_price)
        notional = fill_price * filled_qty
        from core.exchange.binance_fee import resolve_fill_fee_usdt

        fee, fee_source = resolve_fill_fee_usdt(filled, notional_usdt=notional, side="sell")
        order_trades = filled.get("trades") if isinstance(filled.get("trades"), list) else []
        fill_count = len(order_trades) if order_trades else (1 if filled_qty > 0 else 0)
        return {
            "status": "filled",
            "pair": norm,
            "fill_price": fill_price,
            "filled_qty": filled_qty,
            "notional_usdt": notional,
            "fee_usdt": fee,
            "fee_source": fee_source,
            "order_id": order_id,
            "fill_count": fill_count,
        }
    except Exception as e:
        log.error("[BINANCE_SELL_ERROR] pair=%s error=%s", norm, e)
        return {"status": "error", "reason": str(e), "pair": norm}


def _poll_order(ex: Any, pair: str, order_id: str) -> dict[str, Any]:
    deadline = time.time() + POLL_MAX_S
    while time.time() < deadline:
        try:
            order = ex.fetch_order(order_id, pair)
            if not order:
                time.sleep(POLL_INTERVAL_S)
                continue
            status = str(order.get("status") or "").lower()
            if status == "closed":
                return order
            if status == "canceled":
                log.warning("[BINANCE_POLL] order=%s canceled", order_id)
                return order
        except Exception as e:
            log.warning("[BINANCE_POLL] order=%s poll_error=%s", order_id, e)
        time.sleep(POLL_INTERVAL_S)

    log.warning("[BINANCE_POLL_TIMEOUT] order=%s pair=%s", order_id, pair)
    try:
        order = ex.fetch_order(order_id, pair)
        if order:
            return order
    except Exception:
        pass
    return {"id": order_id, "status": "unknown", "filled": 0}
