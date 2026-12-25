from __future__ import annotations
"""
bybit_executor.py — Bybit Spot Order Execution
════════════════════════════════════════════════
PURPOSE:
  All Bybit-specific execution logic lives here.
  execution.py calls this module when EXCHANGE=bybit.

KEY FACTS about Bybit via CCXT:
  • Uses standard CCXT create_order() — much simpler than Indodax TAPI.
  • Spot pairs use USDT quote: BNB/USDT, SOL/USDT, ETH/USDT, etc.
  • Limit orders with aggressive price fill immediately at market.
  • Fee: 0.1% maker, 0.1% taker (much lower than Indodax 0.3-0.56%).
  • Minimum order size varies per pair — check via markets info.
  • Bybit V5 API via CCXT — unified spot + derivatives endpoint.

EXECUTION FLOW (buy):
  1. Fetch orderbook (best ask)
  2. Place limit buy at best_ask × (1 + small_offset) — fills immediately
  3. Poll fill status (max 30s, 3s interval)
  4. Return fill result

EXECUTION FLOW (sell):
  1. Fetch orderbook (best bid)
  2. Place limit sell at best_bid × (1 - small_offset)
  3. Poll fill status
  4. Return fill result
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import config
from core.exchange import wilayah

def _qty_valid(ex, pair: str, qty: float) -> tuple:
    """Periksa qty terhadap minimum bursa SEBELUM create_order.

    Diperbaiki 20 Sep 2026 (PATCH V5): sebelumnya create_order dipanggil
    tanpa cek minimum, sehingga sisa "debu" (0,000189 AVAX) memicu
    InvalidOrder 'must be greater than minimum amount precision'.

    FAIL-OPEN: kalau limit tidak bisa dibaca -> IZINKAN (jangan blokir
    order yang sah karena data bursa tidak tersedia).
    """
    try:
        q = float(qty or 0)
    except Exception:
        return False, "qty tidak valid"
    if q <= 0:
        return False, "qty nol/negatif"
    try:
        mk = ex.market(pair)
        lim = (mk or {}).get("limits") or {}
        min_amt = ((lim.get("amount") or {}).get("min")) if lim else None
        if min_amt:
            min_amt = float(min_amt)
            if q < min_amt:
                return False, f"qty {q:.8f} < minimum bursa {min_amt:.8f}"
    except Exception:
        pass
    return True, ""




@dataclass
class BuyResult:
    """Normalized live buy fill (USDT notional)."""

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
        """Deprecated alias for ``spent_quote``."""
        return self.spent_quote

log = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────
BUY_OFFSET_PCT  = 0.0005   # 0.05% above best ask — fills immediately
SELL_OFFSET_PCT = 0.0005   # 0.05% below best bid — fills immediately
POLL_INTERVAL_S = 3.0
POLL_MAX_S      = 30.0


def _taker_fee_rate() -> float:
    return float(getattr(config, "FEE_TAKER_BUY", 0.00075) or 0.001)


def _get_exchange() -> Any:
    """Get authenticated Bybit exchange instance via CCXT."""
    import ccxt
    ex = ccxt.bybit(wilayah.opsi_ccxt({
        "apiKey":  config.BYBIT_API_KEY,
        "secret":  config.BYBIT_SECRET_KEY,
        "timeout": int(getattr(config, "API_TIMEOUT", 6) * 1000),
        "enableRateLimit": True,
        "options": {
            "defaultType": "spot",
        },
    }))
    from data import _pastikan_demo_atau_izin
    _pastikan_demo_atau_izin(ex)                                   # 19 Okt 2026: demo -> api-demo.bybit.com; live uang asli butuh izin eksplisit
    return ex


def canonical_execution_pair(pair: str) -> str:
    """Normalize pair to Bybit format: BNB/USDT, SOL/USDT, etc."""
    p = str(pair or "").upper().strip()
    # If already has /USDT or /BTC etc, return as-is
    if "/" in p:
        return p
    # If ends with USDT, insert slash
    if p.endswith("USDT"):
        return p[:-4] + "/USDT"
    return p


def fetch_orderbook_bybit(pair: str) -> dict[str, Any]:
    """Fetch orderbook from Bybit."""
    from data import get_live_exchange_bybit
    ex = get_live_exchange_bybit()
    try:
        ob = ex.fetch_order_book(pair, limit=5)
        best_ask = ob["asks"][0][0] if ob.get("asks") else 0.0
        best_bid = ob["bids"][0][0] if ob.get("bids") else 0.0
        return {
            "best_ask": float(best_ask),
            "best_bid": float(best_bid),
            "spread_pct": (float(best_ask) - float(best_bid)) / float(best_ask) if best_ask > 0 else 0.0,
        }
    except Exception as e:
        log.error("[BYBIT_ORDERBOOK] pair=%s error=%s", pair, e)
        return {"best_ask": 0.0, "best_bid": 0.0, "spread_pct": 0.0}


def bybit_limit_buy(
    pair: str,
    usdt_amount: float,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Place aggressive limit buy on Bybit spot.

    Args:
        pair:        e.g. "BNB/USDT"
        usdt_amount: USDT to spend (notional)
        dry_run:     if True, simulate without placing order

    Returns:
        dict with filled_qty, fill_price, notional_usdt, fee_usdt, status
    """
    norm = canonical_execution_pair(pair)
    ob = fetch_orderbook_bybit(norm)
    best_ask = ob["best_ask"]

    if best_ask <= 0:
        return {"status": "error", "reason": "no_ask_price", "pair": norm}

    buy_price_raw = best_ask * (1 + BUY_OFFSET_PCT)
    qty_raw = usdt_amount / buy_price_raw if buy_price_raw > 0 else 0.0

    try:
        from data import get_live_exchange_bybit
        from core.exchange.bybit_market_meta import (
            apply_order_precision,
            resolve_effective_min_notional,
        )

        ex = get_live_exchange_bybit()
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
            qty, buy_price, _ = apply_order_precision(
                ex, norm, qty=qty, price=buy_price
            )
    except Exception:
        buy_price = round(buy_price_raw, 8)
        qty = round(qty_raw, 8)

    log.info(
        "[BYBIT_BUY] pair=%s usdt=%.2f price=%.6f qty=%.8f dry_run=%s",
        norm, usdt_amount, buy_price, qty, dry_run,
    )

    if dry_run:
        return {
            "status": "dry_run",
            "pair": norm,
            "fill_price": buy_price,
            "filled_qty": qty,
            "notional_usdt": usdt_amount,
            "fee_usdt": usdt_amount * _taker_fee_rate(),
            "order_id": "dry_run",
        }

    try:
        from data import get_live_exchange_bybit
        from core.exchange.bybit_market_meta import apply_order_precision

        ex = get_live_exchange_bybit()
        qty, buy_price, _ = apply_order_precision(ex, norm, qty=qty, price=buy_price)
        # 22 Okt 2026: qty di atas batas satu order limit bursa (maxLimitOrderQty) ditolak Bybit
        # (retCode 170382, MASK 23.902 > 12.753) lalu keputusan yang sama dicoba ulang tiap ~3 dtk.
        # Jepit ke batas bursa. FAIL-OPEN: limit tak terbaca -> qty apa adanya.
        try:
            _max_q = float((((ex.market(norm) or {}).get("limits") or {}).get("amount") or {}).get("max") or 0)
            if _max_q > 0 and qty > _max_q:
                _q_old = qty
                qty = float(ex.amount_to_precision(norm, _max_q))
                log.warning("[QTY_GUARD] %s buy qty %.8f > maksimum satu order bursa %.8f -> dijepit ke %.8f (~$%.2f)",
                            norm, _q_old, _max_q, qty, qty * buy_price)
        except Exception:
            pass
        _ok_q, _why_q = _qty_valid(ex, norm, qty)
        if not _ok_q:
            log.warning("[QTY_GUARD] %s %s DITOLAK: %s", norm, "buy", _why_q)
            return {"status": "error", "reason": f"qty_below_minimum: {_why_q}"}
        order = ex.create_order(norm, "limit", "buy", qty, buy_price)
        order_id = str(order.get("id") or "")

        # Poll for fill
        filled = _poll_order(ex, norm, order_id)
        status = str(filled.get("status") or "").lower()
        filled_qty = float(filled.get("filled") or 0)

        if status in ("canceled", "cancelled") and filled_qty <= 0:
            return {
                "status": "error",
                "reason": "order_canceled",
                "pair": norm,
                "order_id": order_id,
            }
        if status in ("unknown", "open", "expired") and filled_qty <= 0:
            log.warning(
                "[BYBIT_BUY_UNCONFIRMED] pair=%s order=%s status=%s — no fill confirmed",
                norm,
                order_id,
                status or "unknown",
            )
            return {
                "status": "error",
                "reason": "poll_timeout_unconfirmed",
                "pair": norm,
                "order_id": order_id,
            }
        if filled_qty <= 0:
            return {
                "status": "error",
                "reason": "zero_fill",
                "pair": norm,
                "order_id": order_id,
            }

        fill_price = float(filled.get("average") or buy_price)
        notional   = fill_price * filled_qty
        from core.exchange.bybit_fee import resolve_fill_fee_usdt

        fee, fee_source = resolve_fill_fee_usdt(
            filled, notional_usdt=notional, side="buy"
        )

        log.info(
            "[BYBIT_BUY_FILLED] pair=%s fill_price=%.6f qty=%.8f notional=%.2f USDT "
            "fee=%.4f source=%s",
            norm, fill_price, filled_qty, notional, fee, fee_source,
        )
        try:
            from core.ops.bybit_fee_manager import record_bybit_fee_leg

            record_bybit_fee_leg(
                pair=norm,
                side="buy",
                fee_usdt=fee,
                order_id=order_id,
                notional_usdt=notional,
                fee_source=fee_source,
            )
        except Exception:
            log.debug("[BYBIT_FEE] buy ledger skipped", exc_info=True)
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
        log.error("[BYBIT_BUY_ERROR] pair=%s error=%s", norm, e)
        return {"status": "error", "reason": str(e), "pair": norm}


def bybit_limit_sell(
    pair: str,
    qty: float,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Place aggressive limit sell on Bybit spot.

    Args:
        pair: e.g. "BNB/USDT"
        qty:  quantity of base asset to sell
        dry_run: if True, simulate without placing order

    Returns:
        dict with filled_qty, fill_price, notional_usdt, fee_usdt, status
    """
    norm = canonical_execution_pair(pair)
    ob = fetch_orderbook_bybit(norm)
    best_bid = ob["best_bid"]

    if best_bid <= 0:
        return {"status": "error", "reason": "no_bid_price", "pair": norm}

    sell_price_raw = best_bid * (1 - SELL_OFFSET_PCT)
    sell_price = sell_price_raw
    try:
        from data import get_live_exchange_bybit
        from core.exchange.bybit_market_meta import resolve_sell_qty_from_wallet

        ex = get_live_exchange_bybit()
        qty, sell_price, _ = resolve_sell_qty_from_wallet(
            ex, norm, qty=qty, price=sell_price_raw
        )
    except Exception:
        sell_price = round(sell_price_raw, 8)
        qty = round(qty, 8)

    if qty <= 0:
        return {"status": "error", "reason": "sell_qty_zero_after_clamp", "pair": norm}

    log.info(
        "[BYBIT_SELL] pair=%s qty=%.8f price=%.6f dry_run=%s",
        norm, qty, sell_price, dry_run,
    )

    if dry_run:
        notional = sell_price * qty
        return {
            "status": "dry_run",
            "pair": norm,
            "fill_price": sell_price,
            "filled_qty": qty,
            "notional_usdt": notional,
            "fee_usdt": notional * _taker_fee_rate(),
            "order_id": "dry_run",
        }

    try:
        from data import get_live_exchange_bybit
        from core.exchange.bybit_market_meta import resolve_sell_qty_from_wallet

        ex = get_live_exchange_bybit()
        qty, sell_price, _ = resolve_sell_qty_from_wallet(
            ex, norm, qty=qty, price=sell_price_raw
        )
        if qty <= 0:
            return {"status": "error", "reason": "sell_qty_zero_after_clamp", "pair": norm}
        _ok_q, _why_q = _qty_valid(ex, norm, qty)
        if not _ok_q:
            log.warning("[QTY_GUARD] %s %s DITOLAK: %s", norm, "sell", _why_q)
            return {"status": "error", "reason": f"qty_below_minimum: {_why_q}"}
        order = ex.create_order(norm, "limit", "sell", qty, sell_price)
        order_id = str(order.get("id") or "")

        filled = _poll_order(ex, norm, order_id)
        status = str(filled.get("status") or "").lower()
        filled_qty = float(filled.get("filled") or 0)

        if status in ("unknown", "open", "expired") and filled_qty <= 0:
            log.warning(
                "[BYBIT_SELL_UNCONFIRMED] pair=%s order=%s status=%s",
                norm,
                order_id,
                status or "unknown",
            )
            return {
                "status": "error",
                "reason": "poll_timeout_unconfirmed",
                "pair": norm,
                "order_id": order_id,
            }
        if filled_qty <= 0:
            return {
                "status": "error",
                "reason": "zero_fill",
                "pair": norm,
                "order_id": order_id,
            }

        fill_price = float(filled.get("average") or sell_price)
        notional   = fill_price * filled_qty
        from core.exchange.bybit_fee import resolve_fill_fee_usdt

        fee, fee_source = resolve_fill_fee_usdt(
            filled, notional_usdt=notional, side="sell"
        )
        order_trades = filled.get("trades") if isinstance(filled.get("trades"), list) else []
        fill_count = len(order_trades) if order_trades else (1 if filled_qty > 0 else 0)

        log.info(
            "[BYBIT_SELL_FILLED] pair=%s fill_price=%.6f qty=%.8f notional=%.2f USDT "
            "fee=%.4f source=%s",
            norm, fill_price, filled_qty, notional, fee, fee_source,
        )
        try:
            from core.ops.bybit_fee_manager import record_bybit_fee_leg

            record_bybit_fee_leg(
                pair=norm,
                side="sell",
                fee_usdt=fee,
                order_id=order_id,
                notional_usdt=notional,
                fee_source=fee_source,
            )
        except Exception:
            log.debug("[BYBIT_FEE] sell ledger skipped", exc_info=True)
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
        log.error("[BYBIT_SELL_ERROR] pair=%s error=%s", norm, e)
        return {"status": "error", "reason": str(e), "pair": norm}


def _poll_order(ex: Any, pair: str, order_id: str) -> dict[str, Any]:
    """Poll order until filled or timeout (WS cache first, REST fallback)."""
    from core.exchange.bybit_ws_hybrid import (
        fetch_order_hybrid,
        poll_order_terminal_from_ws,
    )

    ws_terminal = poll_order_terminal_from_ws(order_id)
    if ws_terminal is not None:
        return ws_terminal

    deadline = time.time() + POLL_MAX_S
    while time.time() < deadline:
        ws_terminal = poll_order_terminal_from_ws(order_id)
        if ws_terminal is not None:
            return ws_terminal
        try:
            order = fetch_order_hybrid(ex, pair, order_id)
            if not order:
                time.sleep(POLL_INTERVAL_S)
                continue
            status = str(order.get("status") or "").lower()
            if status == "closed":
                return order
            if status == "canceled":
                log.warning("[BYBIT_POLL] order=%s canceled", order_id)
                return order
        except Exception as e:
            log.warning("[BYBIT_POLL] order=%s poll_error=%s", order_id, e)
        time.sleep(POLL_INTERVAL_S)

    log.warning("[BYBIT_POLL_TIMEOUT] order=%s pair=%s", order_id, pair)
    try:
        order = fetch_order_hybrid(ex, pair, order_id)
        if order:
            return order
    except Exception:
        pass
    return {"id": order_id, "status": "unknown", "filled": 0}


def _f(x, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def bybit_cash_use_usd_value() -> bool:
    return bool(getattr(config, "BYBIT_CASH_USE_USD_VALUE", True))


def bybit_equity_use_reported_total() -> bool:
    return bool(getattr(config, "BYBIT_EQUITY_USE_REPORTED_TOTAL", True))


def resolve_bybit_usdt_cash(
    *,
    wallet_balance: float = 0.0,
    usd_value: float = 0.0,
    available: float = 0.0,
) -> float:
    """Tradable USDT cash — prefer Bybit usdValue when alignment is enabled."""
    wb = _f(wallet_balance)
    uv = _f(usd_value)
    av = _f(available)
    if bybit_cash_use_usd_value() and uv > 0:
        return uv
    if av > 0:
        return av
    return wb


def parse_bybit_account_wallet(row: dict) -> dict[str, float]:
    """
    Extract aligned cash/equity from Bybit UNIFIED wallet row.

    Returns keys: USDT, equity, usdt_wallet_balance, available.
    """
    if not isinstance(row, dict):
        return {"USDT": 0.0, "equity": 0.0, "usdt_wallet_balance": 0.0, "available": 0.0}
    equity = _f(row.get("totalEquity"))
    available = _f(row.get("totalAvailableBalance"))
    usdt_wallet = 0.0
    usdt_usd = 0.0
    usdt_avail = 0.0
    for c in row.get("coin") or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("coin") or "").upper() != "USDT":
            continue
        usdt_wallet = _f(c.get("walletBalance"))
        usdt_usd = _f(c.get("usdValue"))
        usdt_avail = _f(c.get("availableToWithdraw") or c.get("free"))
        break
    usdt_cash = resolve_bybit_usdt_cash(
        wallet_balance=usdt_wallet,
        usd_value=usdt_usd,
        available=usdt_avail or available,
    )
    if bybit_cash_use_usd_value() and usdt_wallet > 0 and usdt_usd > 0:
        gap = usdt_wallet - usdt_usd
        if abs(gap) >= 0.25:
            log.info(
                "[BYBIT_CASH_ALIGN] walletBalance=%.4f usdValue=%.4f gap=%.4f using=%.4f",
                usdt_wallet,
                usdt_usd,
                gap,
                usdt_cash,
            )
    return {
        "USDT": round(usdt_cash, 8),
        "equity": round(equity, 8),
        "usdt_wallet_balance": round(usdt_wallet, 8),
        "available": round(available, 8),
    }


def fetch_bybit_reported_equity() -> float:
    """Bybit ``totalEquity`` (UNIFIED wallet) for cross-check vs bot MTM."""
    try:
        from core.exchange.bybit_ws_manager import get_manager

        mgr = get_manager()
        snap = mgr.cache.get_wallet() if (mgr is not None and mgr.is_connected()) else None
        # 22 Okt 2026: topik wallet WS hanya dikirim saat SALDO berubah (trade/biaya), bukan saat harga bergerak -> totalEquity
        # di cache membeku selama tidak ada trade (05:24-05:37 tetap 184.185,89 padahal unrealized berubah). Pakai hanya bila segar.
        _umur_maks = float(getattr(config, "BYBIT_EQUITY_WS_MAX_AGE_S", 60) or 60)
        if snap is not None and time.time() - float(getattr(snap, "updated_at", 0) or 0) <= _umur_maks:
            d = snap.data or {}
            eq = _f(d.get("equity"))
            if eq > 0:
                return round(eq, 4)
    except Exception:
        pass
    try:
        from data import get_live_exchange_bybit

        ex = get_live_exchange_bybit()
        rows = (ex.privateGetV5AccountWalletBalance({"accountType": "UNIFIED"}).get("result") or {}).get("list") or []
        if not rows:
            info = (ex.fetch_balance() or {}).get("info") or {}
            rows = info.get("result", {}).get("list") or []
        if rows and isinstance(rows[0], dict):
            parsed = parse_bybit_account_wallet(rows[0])
            eq = _f(parsed.get("equity"))
            if eq > 0:
                return round(eq, 4)
    except Exception:
        log.debug("[BYBIT_EQUITY] fetch failed", exc_info=True)
    return 0.0


def fetch_bybit_balance() -> dict[str, float]:
    """Fetch USDT cash and spot balances from Bybit (WS cache first, REST fallback).

    USDT cash uses Bybit ``usdValue`` when BYBIT_CASH_USE_USD_VALUE=1 (matches UI equity).
    ``total`` still holds wallet quantities for orphan/qty reconciliation.
    """
    try:
        from core.exchange.bybit_ws_hybrid import fetch_wallet_hybrid

        ws_bal = fetch_wallet_hybrid()
        if ws_bal is not None:
            usdt = _f(ws_bal.get("USDT"))
            if usdt <= 0:
                usdt = _f(ws_bal.get("available") or 0)
            # Stale/empty WS wallet must not shadow REST — zero USDT falls through.
            if usdt > 0:
                out: dict[str, float] = {
                    "USDT": usdt,
                    "total": ws_bal.get("total") if isinstance(ws_bal.get("total"), dict) else {},
                }
                if _f(ws_bal.get("equity")) > 0:
                    out["equity"] = _f(ws_bal.get("equity"))
                if _f(ws_bal.get("usdt_wallet_balance")) > 0:
                    out["usdt_wallet_balance"] = _f(ws_bal.get("usdt_wallet_balance"))
                log.debug("[BYBIT_BALANCE] USDT=%.4f source=websocket", usdt)
                return out
    except Exception:
        log.debug("[BYBIT_BALANCE] websocket path skipped", exc_info=True)

    try:
        from data import get_live_exchange_bybit
        ex = get_live_exchange_bybit()
        bal = ex.fetch_balance()
        total = bal.get("total") or {}
        info = bal.get("info") or {}
        rows = info.get("result", {}).get("list") or []
        parsed = (
            parse_bybit_account_wallet(rows[0])
            if rows and isinstance(rows[0], dict)
            else {}
        )
        usdt = _f(parsed.get("USDT"))
        if usdt <= 0:
            usdt = _f(total.get("USDT"))
        out = {
            "USDT": usdt,
            "total": total,
        }
        if _f(parsed.get("equity")) > 0:
            out["equity"] = _f(parsed.get("equity"))
        if _f(parsed.get("usdt_wallet_balance")) > 0:
            out["usdt_wallet_balance"] = _f(parsed.get("usdt_wallet_balance"))
        log.info("[BYBIT_BALANCE] USDT=%.4f source=rest aligned=%s", usdt, bybit_cash_use_usd_value())
        return out
    except Exception as e:
        log.error("[BYBIT_BALANCE_ERROR] %s", e)
        return {"USDT": 0.0, "total": {}}


def bybit_pair_to_idr_equivalent(pair_usdt: str, qty: float, usdt_rate: float) -> float:
    """Convert USDT notional to IDR equivalent for internal accounting."""
    return qty * usdt_rate
