"""
Derived dashboard metrics (risk / recovery) from runtime position rows.

Used by ``main._try_emit_runtime_dashboard_state`` — pure functions, no I/O.
"""

from __future__ import annotations

from typing import Any


def _f(x: Any) -> float:
    try:
        return float(x or 0)
    except Exception:
        return 0.0


def format_age_label(duration_minutes: float) -> str:
    """Compact age: 45m, 2h15m, 3d2h."""
    m = max(0.0, float(duration_minutes or 0))
    if m < 60:
        return f"{m:.0f}m"
    h = int(m // 60)
    rm = int(round(m - h * 60))
    if h < 48:
        return f"{h}h{rm:02d}m" if rm else f"{h}h"
    d = h // 24
    rh = h % 24
    return f"{d}d{rh}h"


def format_hold_label(duration_minutes: float) -> str:
    """Same as age for closed-trade hold display."""
    return format_age_label(duration_minutes)


def compute_risk_exposure(
    pos_rows: list[dict[str, Any]],
    *,
    equity_quote: float,
    total_unrealized_quote: float,
    total_realized_quote: float,
    exposure_snapshot: dict[str, Any] | None = None,
    untracked_wallet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Open risk snapshot for dashboard (long-only geometry; shorts approximate).

    - ``worst_case_sl_loss_quote``: sum of (entry - SL) * qty for longs when SL < entry.
    - ``capital_utilization_pct``: open notional / equity.
    """
    worst = 0.0
    notional = 0.0
    n = 0
    for r in pos_rows or []:
        if not isinstance(r, dict):
            continue
        n += 1
        entry = _f(r.get("entry"))
        sl = _f(r.get("stop_loss"))
        qty = abs(_f(r.get("qty")))
        notional += qty * max(entry, 0)
        direction = str(r.get("direction", "long") or "long").lower()
        if direction == "short":
            risk_leg = max(0.0, (sl - entry) * qty) if sl > entry else 0.0
        else:
            risk_leg = max(0.0, (entry - sl) * qty) if entry > sl else 0.0
        worst += risk_leg
    untracked_n = 0.0
    untracked_rows: list[dict[str, Any]] = []
    if isinstance(untracked_wallet, dict):
        untracked_n = _f(untracked_wallet.get("untracked_notional_quote"))
        raw_rows = untracked_wallet.get("untracked_pairs")
        if isinstance(raw_rows, list):
            untracked_rows = [r for r in raw_rows if isinstance(r, dict)]

    eq = max(_f(equity_quote), 1.0)
    tracked_util = (notional / eq) * 100.0 if eq > 0 else 0.0
    wallet_notional = notional + untracked_n
    wallet_util = (wallet_notional / eq) * 100.0 if eq > 0 else 0.0
    ru = _f(total_realized_quote)
    uu = _f(total_unrealized_quote)
    tot = ru + uu
    out = {
        "active_positions": int(n),
        "open_notional_quote": round(notional, 0),
        "worst_case_sl_loss_quote": round(worst, 0),
        "total_open_risk_quote": round(worst, 0),
        "capital_utilization_pct": round(tracked_util, 2),
        "exposure_pct": round(wallet_util, 2),
        "tracked_exposure_pct": round(tracked_util, 2),
        "untracked_wallet_notional_quote": round(untracked_n, 2),
        "untracked_wallet_pairs": untracked_rows,
        "wallet_exposure_pct": round(wallet_util, 2),
        "realized_pnl_quote": round(ru, 2),
        "unrealized_pnl_quote": round(uu, 2),
        "realized_unrealized_split_pct": round(
            (100.0 * ru / tot) if abs(tot) > 1e-6 else 0.0,
            1,
        ),
    }
    if isinstance(exposure_snapshot, dict) and exposure_snapshot:
        out["effective_exposure"] = int(exposure_snapshot.get("effective_exposure", n) or n)
        out["target_limit"] = int(exposure_snapshot.get("target_limit", 0) or 0)
        out["soft_limit"] = int(exposure_snapshot.get("soft_limit", 0) or 0)
        out["hard_limit"] = int(exposure_snapshot.get("hard_limit", 0) or 0)
        out["exposure_pressure"] = str(exposure_snapshot.get("exposure_pressure", "") or "")
        out["exposure_pressure_ratio"] = float(
            exposure_snapshot.get("exposure_pressure_ratio", 0.0) or 0.0
        )
        out["distinct_pairs_open"] = int(exposure_snapshot.get("distinct_pairs_open", n) or n)
        out["recovered_positions"] = int(exposure_snapshot.get("recovered_positions", 0) or 0)
    return out


def compute_recovery_flags(
    pos_rows: list[dict[str, Any]],
    reconcile_status: str = "",
) -> dict[str, Any]:
    """Position-derived recovery flags (staleness is computed in the dashboard reader)."""
    any_safe = any(
        bool(isinstance(r, dict) and r.get("safe_mode")) for r in (pos_rows or [])
    )
    any_meta = any(
        bool(
            isinstance(r, dict)
            and (r.get("metadata_reconstructed") or r.get("metadata_restored"))
        )
        for r in (pos_rows or [])
    )
    any_orphan = any(
        bool(isinstance(r, dict) and r.get("recovered")) for r in (pos_rows or [])
    )
    protected = [
        r
        for r in (pos_rows or [])
        if isinstance(r, dict) and bool(r.get("recovery_protected"))
    ]
    grace_pairs = [
        str(r.get("pair", ""))
        for r in protected
        if isinstance(r, dict) and float(r.get("recovery_grace_remaining") or 0) > 0
    ]
    failsafe_any = any(
        isinstance(r, dict) and r.get("recovery_failsafe_active") for r in (pos_rows or [])
    )
    suppressed_total = sum(
        int(r.get("suppressed_exit_count") or r.get("recovery_suppressed_exit_count") or 0)
        for r in (pos_rows or [])
        if isinstance(r, dict)
    )
    max_elapsed = max(
        (
            float(r.get("recovery_elapsed_seconds") or 0)
            for r in (pos_rows or [])
            if isinstance(r, dict) and r.get("recovered")
        ),
        default=0.0,
    )
    return {
        "metadata_restored_any": bool(any_meta),
        "safe_mode_any": bool(any_safe),
        "reconcile_hint": str(reconcile_status or "")[:80],
        "recovered_orphan_any": bool(any_orphan),
        "recovery_protected_count": len(protected),
        "recovery_protected": len(protected) > 0,
        "recovery_grace_pairs": grace_pairs[:8],
        "recovery_failsafe_active": bool(failsafe_any),
        "recovery_elapsed_seconds": round(max_elapsed, 1),
        "total_suppressed_exits": suppressed_total,
        "market_revalidated_all": bool(
            pos_rows
            and all(
                not isinstance(r, dict)
                or not r.get("recovered")
                or r.get("market_revalidated")
            )
            for r in pos_rows
        ),
    }
