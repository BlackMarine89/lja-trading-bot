"""Exchange-agnostic spot average-cost reconstruction from fill legs."""

from __future__ import annotations

from typing import Any


def compute_average_cost_from_executions(
    legs: list[dict[str, Any]],
) -> tuple[float, float]:
    """
    Weighted-average cost basis: buys accumulate, sells reduce at running avg.

    Each leg: side, execQty, execPrice, execTime.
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
