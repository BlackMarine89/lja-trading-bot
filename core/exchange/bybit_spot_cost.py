"""
Bybit spot average cost (Spot Cost) from execution history.

Exchange is source of truth for wallet cost basis — bot entry must match.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_TTL_S = float(getattr(config, "BYBIT_SPOT_COST_CACHE_TTL_S", 300) or 300)

CONFIDENCE_BYBIT_SPOT_COST = 0.95
ENTRY_INFERENCE_TAG = "bybit_spot_cost"


def _is_bybit_live() -> bool:
    if "bybit".lower() != "bybit":
        return False
    return str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower() == "live"


def pair_to_bybit_symbol(pair: str) -> str:
    ps = str(pair or "").strip().upper()
    if "/" in ps:
        base, quote = ps.split("/", 1)
        return f"{base}{quote}"
    return ps.replace("/", "")


def compute_average_cost_from_executions(
    legs: list[dict[str, Any]],
) -> tuple[float, float]:
    """
    Reconstruct spot average cost from buy/sell fills (Bybit Spot Cost methodology).

    Returns (remaining_qty, average_cost).
    """
    ordered = sorted(legs, key=lambda x: int(x.get("execTime") or 0))
    qty = 0.0
    cost = 0.0
    for row in ordered:
        side = str(row.get("side") or "").lower()
        q = float(row.get("execQty") or 0)
        px = float(row.get("execPrice") or 0)
        if q <= 0 or px <= 0:
            continue
        if side == "buy":
            cost += q * px
            qty += q
        elif side == "sell" and qty > 0:
            avg = cost / qty
            sell = min(q, qty)
            cost -= avg * sell
            qty -= sell
    avg_cost = cost / qty if qty > 0 else 0.0
    return qty, avg_cost


def fetch_spot_executions(exchange: Any, symbol: str) -> list[dict[str, Any]]:
    """Paginated spot execution list for one symbol."""
    legs: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {
            "category": "spot",
            "symbol": str(symbol or "").upper(),
            "limit": 100,
        }
        if cursor:
            params["cursor"] = cursor
        raw = exchange.privateGetV5ExecutionList(params)
        result = raw.get("result") if isinstance(raw, dict) else {}
        batch = list((result or {}).get("list") or [])
        legs.extend(batch)
        cursor = (result or {}).get("nextPageCursor") or None
        if not cursor:
            break
    return legs


def _cache_get(symbol: str) -> dict[str, Any] | None:
    row = _CACHE.get(symbol)
    if not row:
        return None
    if time.time() - float(row.get("ts") or 0) > _CACHE_TTL_S:
        return None
    return row


def _cache_put(symbol: str, *, remaining_qty: float, avg_cost: float, legs_n: int) -> None:
    _CACHE[symbol] = {
        "ts": time.time(),
        "remaining_qty": remaining_qty,
        "avg_cost": avg_cost,
        "legs_n": legs_n,
    }


def resolve_bybit_spot_entry(
    pair: str,
    wallet_qty: float | None = None,
    *,
    exchange: Any | None = None,
) -> tuple[float | None, float, str]:
    """
    Resolve entry price from Bybit spot execution history (Spot Cost).

    Returns (entry_price_or_none, confidence, entry_inference_tag).
    """
    if not _is_bybit_live():
        return None, 0.0, ""
    if not bool(getattr(config, "BYBIT_ENTRY_AS_SOURCE_OF_TRUTH", True)):
        return None, 0.0, ""

    symbol = pair_to_bybit_symbol(pair)
    if not symbol:
        return None, 0.0, ""

    cached = _cache_get(symbol)
    if cached and float(cached.get("avg_cost") or 0) > 0:
        remaining = float(cached.get("remaining_qty") or 0)
        avg = float(cached.get("avg_cost") or 0)
    else:
        try:
            if exchange is None:
                from data import get_live_exchange_bybit

                exchange = get_live_exchange_bybit()
            legs = fetch_spot_executions(exchange, symbol)
            remaining, avg = compute_average_cost_from_executions(legs)
            if avg <= 0 or remaining <= 0:
                return None, 0.0, ""
            if not (wallet_qty is not None and wallet_qty > 0
                    and abs(remaining - wallet_qty) / max(wallet_qty, remaining, 1e-12) > 0.05):
                _cache_put(symbol, remaining_qty=remaining, avg_cost=avg, legs_n=len(legs))   # hasil tidak cocok dompet tidak disimpan
        except Exception as e:
            log.debug("[BYBIT_SPOT_COST] fetch failed pair=%s: %s", pair, e)
            return None, 0.0, ""

    if wallet_qty is not None and wallet_qty > 0 and remaining > 0:
        rel = abs(remaining - wallet_qty) / max(wallet_qty, remaining, 1e-12)
        if rel > 0.05:
            # 22 Okt 2026: sisa eksekusi tidak cocok dompet (mis. debu LINK dari posisi lama + beli baru belum muncul di riwayat)
            # -> rata-rata itu BUKAN harga posisi ini. Dulu tetap dipakai sehingga harga masuk salah dan trailing keluar terlalu dini.
            # Kini ditolak; harga isi order tetap jadi harga masuk.
            log.warning(
                "[BYBIT_SPOT_COST] qty_drift pair=%s exec_remaining=%.8f wallet=%.8f rel=%.4f -> diabaikan",
                pair,
                remaining,
                wallet_qty,
                rel,
            )
            return None, 0.0, ""

    return float(avg), float(CONFIDENCE_BYBIT_SPOT_COST), ENTRY_INFERENCE_TAG
