"""
V3.1 — Reconcile risk/runtime counters from canonical shadow store on startup.

Operational only: does not change trading, sizing, or governance thresholds.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def shadow_position_snapshot(store: dict[str, Any]) -> dict[str, int | float]:
    """Count production + basement open positions and notionals."""
    from core.ml import shadow_parking_tower as spt
    from core.ml.shadow_policy_manager import POLICY_IDS

    prod_n = 0
    prod_notional = 0.0
    prod_equity = 0.0
    prod_cash = 0.0
    for pid in POLICY_IDS:
        port = (store.get("portfolios") or {}).get(pid) or {}
        positions = port.get("positions") or {}
        prod_n += len(positions)
        for pos in positions.values():
            if isinstance(pos, dict):
                prod_notional += _f(pos.get("notional_quote"))
        prod_equity += _f(port.get("equity_quote"))
        prod_cash += _f(port.get("cash_quote"))

    basement_n = spt.count_basement_open(store)
    basement_notional = 0.0
    basement_equity = 0.0
    basement_cash = 0.0
    pt = store.get("parking_tower") or {}
    by_pol = (pt.get("basement") or {}).get("by_policy") or {}
    for port in by_pol.values():
        if not isinstance(port, dict):
            continue
        for pos in (port.get("positions") or {}).values():
            if isinstance(pos, dict):
                basement_notional += _f(pos.get("notional_quote"))
        basement_equity += _f(port.get("equity_quote"))
        basement_cash += _f(port.get("cash_quote"))

    total_n = prod_n + basement_n
    return {
        "production_positions": prod_n,
        "production_notional": round(prod_notional, 2),
        "basement_positions": basement_n,
        "basement_notional": round(basement_notional, 2),
        "total_positions": total_n,
        "total_notional": round(prod_notional + basement_notional, 2),
        "production_equity": round(prod_equity, 2),
        "production_cash": round(prod_cash, 2),
        "basement_equity": round(basement_equity, 2),
        "basement_cash": round(basement_cash, 2),
        "total_equity": round(prod_equity + basement_equity, 2),
        "total_cash": round(prod_cash + basement_cash, 2),
    }


def reconcile_runtime_state_from_shadow_store(
    engine: Any,
    risk: Any | None = None,
    *,
    store: dict[str, Any] | None = None,
    persist: bool = False,
) -> dict[str, Any]:
    """
    Rebuild risk.state open count and shadow exposure mirrors from shadow_portfolios.json.
    """
    from core.ml import shadow_portfolio_engine as spe

    if not bool(getattr(config, "SHADOW_STARTUP_RECONCILE_ENABLED", True)):
        return {"skipped": True}

    store = store or spe.load_store(force=True)
    snap = shadow_position_snapshot(store)

    risk_before = {
        "open_positions": 0,
        "current_capital": 0.0,
    }
    cash_before = 0.0
    if risk is not None:
        st = getattr(risk, "state", None)
        if st is not None:
            risk_before["open_positions"] = int(getattr(st, "open_positions", 0) or 0)
            risk_before["current_capital"] = _f(getattr(st, "current_capital", 0))
            cash_before = _f(getattr(st, "current_capital", 0))

    total_pos = int(snap["total_positions"])
    total_eq = _f(snap["total_equity"])
    total_cash = _f(snap["total_cash"])
    total_exp = _f(snap["total_notional"])

    trading_mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    risk_after_open = total_pos

    if risk is not None:
        st = getattr(risk, "state", None)
        if st is not None:
            if trading_mode == "paper":
                from core.ops.trading_mode import count_book_positions

                risk_after_open = count_book_positions(engine)
                st.open_positions = int(risk_after_open)
            else:
                st.open_positions = total_pos
                risk_after_open = total_pos
            setattr(st, "shadow_reconciled", True)
            setattr(st, "shadow_deployed_notional", total_exp)
            setattr(st, "shadow_total_equity", total_eq)
            setattr(st, "shadow_total_cash", total_cash)
            prev_shadow_peak = _f(getattr(st, "shadow_peak_capital", 0))
            st.shadow_peak_capital = max(prev_shadow_peak, total_eq)
            # Never write shadow equity into live_peak_capital or current_capital.
            try:
                risk.emit_drawdown_domain_telemetry()
            except Exception:
                log.debug("[DRAWDOWN_DOMAIN] telemetry skipped", exc_info=True)

    setattr(engine, "_shadow_open_positions_total", total_pos)
    setattr(engine, "_shadow_production_positions", int(snap["production_positions"]))
    setattr(engine, "_shadow_basement_positions", int(snap["basement_positions"]))
    setattr(engine, "_shadow_state_synced", True)
    setattr(engine, "_shadow_reconcile_snap", snap)

    if persist:
        spe.persist_store(store)

    log.info(
        "[STARTUP_RECONCILE] production_positions=%s basement_positions=%s "
        "total_positions=%s risk_before_open=%s risk_after_open=%s "
        "cash_before=%.2f cash_after=%.2f equity_after=%.2f deployed=%.2f",
        snap["production_positions"],
        snap["basement_positions"],
        total_pos,
        risk_before["open_positions"],
        risk_after_open if trading_mode == "paper" else total_pos,
        cash_before,
        _f(getattr(getattr(risk, "state", None), "current_capital", 0)) if risk else cash_before,
        total_eq,
        total_exp,
    )

    return {
        "ok": True,
        "snapshot": snap,
        "risk_before": risk_before,
        "risk_after": {
            "open_positions": int(
                getattr(getattr(risk, "state", None), "open_positions", 0) or 0
            )
            if risk is not None
            else total_pos,
            "current_capital": _f(getattr(getattr(risk, "state", None), "current_capital", 0)),
        },
    }


def emit_state_health_if_due(
    store: dict[str, Any],
    *,
    cycle: int = 0,
    engine: Any = None,
    risk: Any | None = None,
) -> None:
    """V3.1 Patch E — periodic runtime vs shadow alignment telemetry."""
    every = int(getattr(config, "SHADOW_STATE_HEALTH_EVERY_N", 100) or 100)
    if cycle <= 0 or cycle % max(1, every) != 0:
        return
    from core.ml import shadow_parking_tower as spt
    from core.ml.shadow_learning_v3 import get_v3_state

    snap = shadow_position_snapshot(store)
    cap = spt.production_capacity_snapshot(store)
    shadow_pos = int(snap["total_positions"])
    runtime_pos = int(getattr(engine, "_runtime_open_positions", 0) or 0)
    if risk is not None:
        try:
            runtime_pos = int(getattr(getattr(risk, "state", None), "open_positions", 0) or 0)
        except Exception:
            pass
    engine_book = 0
    try:
        from core.ops.trading_mode import count_book_positions, is_live_trading

        if engine is not None:
            if is_live_trading():
                from core.recovery.position_recovery import count_live_open_positions

                engine_book = count_live_open_positions(engine)
            else:
                engine_book = count_book_positions(engine)
    except Exception:
        engine_book = runtime_pos

    v3 = get_v3_state(store)
    ctr = spt.get_cycle_counters()
    book_synced = runtime_pos == engine_book
    trading_mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    if trading_mode == "paper":
        state_synced = book_synced
    else:
        state_synced = book_synced and runtime_pos == int(snap.get("production_positions", 0))
    log.info(
        "[STATE_HEALTH] cycle=%s production_used=%s production_free=%s "
        "basement_used=%s basement_free=%s runtime_open_positions=%s "
        "engine_book_positions=%s shadow_open_positions=%s "
        "book_synced=%s state_synced=%s state_desync=%s "
        "research_attempt=%s research_success=%s rotation_count=%s",
        cycle,
        cap.get("production_used", 0),
        cap.get("production_free", 0),
        cap.get("basement_used", 0),
        cap.get("basement_free", 0),
        runtime_pos,
        engine_book,
        shadow_pos,
        book_synced,
        state_synced,
        not state_synced,
        ctr.get("research_attempt", 0),
        ctr.get("research_success", 0),
        int(v3.get("rotation_count") or 0),
    )
