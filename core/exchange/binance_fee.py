"""Binance spot fee helpers — exchange metadata only."""

from __future__ import annotations

from typing import Any

FEE_TAKER = 0.001


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def resolve_fill_fee_usdt(
    filled: dict[str, Any],
    *,
    notional_usdt: float,
    side: str = "",
) -> tuple[float, str]:
    fee_info = filled.get("fee") if isinstance(filled, dict) else None
    if isinstance(fee_info, dict):
        cost = _f(fee_info.get("cost"))
        if cost > 0:
            cur = str(fee_info.get("currency") or "").upper()
            if cur in ("USDT", "BUSD", "USDC", "FDUSD", "BNB"):
                return cost, "exchange_fee"
    est = max(_f(notional_usdt), 0.0) * FEE_TAKER
    return est, "estimated_taker"


def estimate_round_trip_fee_usdt(notional_usdt: float) -> float:
    return max(_f(notional_usdt), 0.0) * FEE_TAKER * 2.0
