"""
Live entry sizing helpers — pre-commit qty estimate for sanity checks.

LiveExecutionEngine sizes orders by IDR allocation internally; this module
produces a representative coin qty for notional sanity validation only.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def estimate_live_entry_qty_from_swing_risk(
    *,
    signal: Any,
    balance_quote: float,
    risk_pct: float | None = None,
    pair: str = "",
) -> dict[str, Any]:
    """
    Optional bridge: swing risk sizing dict for pre-commit sanity / logging.

    Does not replace LiveExecutionEngine allocation — observability + qty hint only.
    """
    from core.risk.swing_position_sizing import calculate_live_position_size

    entry = float(getattr(signal, "entry", 0) or 0)
    sl = float(getattr(signal, "stop_loss", 0) or 0)
    atr = float(getattr(signal, "atr", 0) or 0)
    rp = risk_pct
    if rp is None:
        rp = float(getattr(config, "RISK_PER_TRADE_PCT", 1.0) or 1.0) / 100.0
    return calculate_live_position_size(
        float(balance_quote or 0),
        float(rp),
        entry,
        sl,
        pair=pair or str(getattr(signal, "pair", "") or ""),
        atr_value=atr,
        direction=str(getattr(signal, "direction", "long") or "long"),
    )


def estimate_live_entry_qty(
    *,
    signal: Any,
    balance_quote: float,
    risk: Any | None = None,
    ask_price: float = 0.0,
) -> float:
    """
    Estimate coin quantity for live sanity (not sent to the exchange as final size).
    """
    px = float(ask_price or getattr(signal, "entry", 0) or 0)
    if px <= 0:
        return 0.0
    sl = float(getattr(signal, "stop_loss", 0) or 0)
    if risk is None:
        notional = float(balance_quote or 0) * 0.02
        return max(0.0, notional / px)
    try:
        mult = float(getattr(signal, "risk_compression_mult", 1.0) or 1.0)
        qty = float(risk.position_size(px, sl, float(balance_quote or 0)) or 0)
        return max(0.0, qty * mult)
    except Exception as exc:
        log.debug("[LIVE_SIZING] estimate failed: %s", exc)
        return 0.0
