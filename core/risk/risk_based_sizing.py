"""
Risk-based position sizing — the missing risk-per-trade control.

Problem this solves
───────────────────
Position size was decided by CAPITAL ALLOCATION only:

    alloc = min(per_slot, cap, remaining, deployable) x confidence_mult

The distance from entry to stop loss never entered the calculation. So two
trades with identical allocation but stops of 1.5% and 4.0% carried 2.7x
different downside risk, with no compensation. That is not risk management,
it is allocation management.

What this module does
─────────────────────
Computes the *risk-first* size (``risk_amount = equity x risk_fraction;
qty = risk_amount / stop_distance``) and reconciles it with the allocation
size. The result is always the SMALLER of the two, then clamped by optional
bounds:

    final_qty = min(allocation_qty, risk_qty)
                x clamp_multipliers            (never > 1.0)
                within [min_notional, max_notional]

Modes
─────
``RISK_SIZING_MODE``
  off     — no change (legacy allocation-only behaviour)
  cap     — risk size acts as a CEILING on allocation  <-- DEFAULT
  strict  — risk size IS the size (allocation ignored)

``cap`` is the default deliberately: it only ever *reduces* size, so it cannot
inflate exposure, and it immediately bounds the worst case where an allocation
size meets a tight stop. ``strict`` changes behaviour materially and should
only be enabled after measuring ``cap`` in paper/live for a while.

Never raises. Any failure returns the allocation size unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

VALID_MODES = ("off", "cap", "strict")


def _cfg(name: str, default: Any) -> Any:
    """Resolve config -> environment -> default (env must win over stale code)."""
    import os

    try:
        import config

        if hasattr(config, name):
            v = getattr(config, name)
            if v is not None and str(v).strip() != "":
                return v
    except Exception:
        pass
    v = os.environ.get(name)
    if v is not None and str(v).strip() != "":
        return v
    return default


def _f(name: str, default: float) -> float:
    try:
        return float(_cfg(name, default) or default)
    except (TypeError, ValueError):
        return default


def _b(name: str, default: bool) -> bool:
    v = _cfg(name, default)
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def mode() -> str:
    m = str(_cfg("RISK_SIZING_MODE", "cap") or "cap").strip().lower()
    return m if m in VALID_MODES else "cap"


def enabled() -> bool:
    return _b("RISK_SIZING_ENABLED", True) and mode() != "off"


def risk_fraction() -> float:
    """
    Fraction of equity risked per trade.

    Prefers RISK_PER_TRADE_PCT (percent, e.g. 1.0 = 1%). Clamped to
    [RISK_SIZING_MIN_PCT, RISK_SIZING_MAX_PCT] to keep a bad config from
    risking the account. Default 1.0% — i.e. 100 losing trades in a row
    would be needed to halve the account, ignoring compounding.
    """
    pct = _f("RISK_PER_TRADE_PCT", 1.0)
    lo = _f("RISK_SIZING_MIN_PCT", 0.25)
    hi = _f("RISK_SIZING_MAX_PCT", 2.0)
    if not (0 < pct <= 100):
        pct = 1.0
    pct = max(lo, min(hi, pct))
    return pct / 100.0


def stop_distance(entry: float, stop_loss: float) -> float:
    try:
        return abs(float(entry) - float(stop_loss))
    except (TypeError, ValueError):
        return 0.0


def compute_risk_qty(
    *,
    equity: float,
    entry: float,
    stop_loss: float,
    confidence_mult: float = 1.0,
) -> dict[str, Any]:
    """
    Risk-first quantity: the size where a stop-out costs exactly
    ``equity x risk_fraction``.

    ``confidence_mult`` scales the *risk taken* (0.5 = half risk), never up.
    """
    out: dict[str, Any] = {"ok": False, "qty": 0.0, "reason": ""}
    try:
        eq = float(equity or 0)
        ep = float(entry or 0)
        dist = stop_distance(ep, stop_loss)
        if eq <= 0 or ep <= 0 or dist <= 0:
            out["reason"] = "invalid_inputs"
            return out

        frac = risk_fraction()
        # Only permit shrinking of the intended risk, never enlarging it.
        try:
            cm = max(0.0, min(1.0, float(confidence_mult or 1.0)))
        except (TypeError, ValueError):
            cm = 1.0

        risk_amount = eq * frac * cm
        qty = risk_amount / dist
        out.update(
            {
                "ok": True,
                "qty": qty,
                "risk_amount": risk_amount,
                "risk_pct": frac * cm * 100.0,
                "stop_distance": dist,
                "stop_pct": (dist / ep) * 100.0,
            }
        )
    except Exception:
        out["reason"] = "unexpected"
    return out


def reconcile(
    *,
    allocation_notional: float,
    equity: float,
    entry: float,
    stop_loss: float,
    confidence_mult: float = 1.0,
    pair: str = "",
) -> dict[str, Any]:
    """
    Reconcile allocation-based notional with risk-based sizing.

    Returns a dict with the final notional and a full audit trail so the
    decision is inspectable in logs and on the dashboard.

    ``final_notional <= allocation_notional`` always holds in ``cap`` mode.
    """
    result: dict[str, Any] = {
        "ok": False,
        "mode": mode(),
        "allocation_notional": float(allocation_notional or 0),
        "final_notional": float(allocation_notional or 0),
        "capped": False,
        "reason": "skipped",
    }
    try:
        if not enabled():
            result["reason"] = "disabled"
            return result

        alloc = float(allocation_notional or 0)
        eq = float(equity or 0)
        ep = float(entry or 0)
        if alloc <= 0 or eq <= 0 or ep <= 0:
            result["reason"] = "invalid_inputs"
            return result

        rq = compute_risk_qty(
            equity=eq,
            entry=ep,
            stop_loss=stop_loss,
            confidence_mult=confidence_mult,
        )
        result["risk"] = rq
        if not rq.get("ok"):
            result["reason"] = f"risk_calc:{rq.get('reason')}"
            return result

        risk_notional = rq["qty"] * ep
        result["risk_notional"] = risk_notional

        m = mode()
        if m == "strict":
            final = risk_notional
        else:  # cap
            final = min(alloc, risk_notional)

        # Bounds — applied to the final notional, never to enlarge beyond alloc.
        min_notional = _f("MIN_ORDER_VALUE_QUOTE", 10.0)
        max_pct = _f("RISK_SIZING_MAX_POSITION_PCT", 0.0)
        if max_pct > 0:
            final = min(final, eq * max_pct)
        if final < min_notional:
            # Too small to trade: report rather than silently bumping (the
            # existing min-notional gate owns auto-upsizing).
            result.update(
                {
                    "ok": True,
                    "final_notional": final,
                    "capped": final < alloc,
                    "reason": "below_min_notional",
                    "below_min_notional": True,
                }
            )
            return result

        result.update(
            {
                "ok": True,
                "final_notional": final,
                "capped": final < alloc - 1e-9,
                "reason": "capped_by_risk" if final < alloc - 1e-9 else "allocation_binding",
                "reduction_pct": (
                    ((alloc - final) / alloc * 100.0) if alloc > 0 else 0.0
                ),
            }
        )
    except Exception:
        log.debug("[RISK_SIZING] reconcile failed — falling back to allocation", exc_info=True)
        result.update(
            {
                "ok": False,
                "final_notional": float(allocation_notional or 0),
                "reason": "exception_fallback",
            }
        )
    return result


def describe() -> dict[str, Any]:
    """Diagnostics for doctor CLI / dashboard."""
    return {
        "enabled": enabled(),
        "mode": mode(),
        "risk_pct": risk_fraction() * 100.0,
        "min_notional": _f("MIN_ORDER_VALUE_QUOTE", 10.0),
        "max_position_pct": _f("RISK_SIZING_MAX_POSITION_PCT", 0.0),
        "note": (
            "cap mode only ever reduces size; strict mode replaces allocation"
        ),
    }
