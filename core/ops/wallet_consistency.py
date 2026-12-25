"""
Wallet consistency layer — monitoring-only equity alignment checks.

Compares exchange wallet MTM, bot book equity, RiskManager MTM, and dashboard
equity each cycle. Does not affect trading, sizing, or risk gates.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d  # noqa: PLR0124 — NaN guard
    except (TypeError, ValueError):
        return d


def _max_spread_fraction(values: list[float]) -> float:
    """Peak-to-trough spread across positive equity readings (0..1)."""
    vals = [v for v in values if v > 0]
    if len(vals) < 2:
        return 0.0
    lo, hi = min(vals), max(vals)
    denom = hi if hi > 0 else 1.0
    return max(0.0, (hi - lo) / denom)


def _spot_wallet_mtm(engine: Any) -> float:
    """Exchange wallet equity: reported total when available, else USDT + ticker MTM."""
    ex = str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex == "binance":
        try:
            from binance_executor import fetch_binance_reported_equity

            reported = fetch_binance_reported_equity()
            if reported > 0:
                return round(reported, 4)
        except Exception:
            pass
        try:
            from binance_executor import _ws_wallet_equity_fallback

            ws_eq = _ws_wallet_equity_fallback()
            if ws_eq > 0:
                return round(ws_eq, 4)
        except Exception:
            pass
    if ex == "bybit":
        try:
            from bybit_executor import bybit_equity_use_reported_total, fetch_bybit_reported_equity

            if bybit_equity_use_reported_total():
                reported = fetch_bybit_reported_equity()
                if reported > 0:
                    return round(reported, 4)
        except Exception:
            pass

    from core.recovery.position_recovery import _flatten_exchange_balances
    import data as d

    usdt = 0.0
    crypto_mtm = 0.0

    # Prefer the same exchange-balance source used by live reconciliation to
    # avoid cash-only snapshots that would understate wallet equity.
    try:
        exb = _flatten_exchange_balances(
            engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
        )
    except Exception:
        exb = {}
    if exb:
        usdt = _f(exb.get("USDT"))
        for asset, qty in exb.items():
            a = str(asset).upper()
            if a in ("USDT", "USDC", "BUSD", "DAI", "FDUSD") or _f(qty) <= 0:
                continue
            if ex == "binance":
                try:
                    from core.exchange.binance_wallet import is_ignored_wallet_asset

                    if is_ignored_wallet_asset(a):
                        continue
                except Exception:
                    pass
            pair = config.normalize_pair(f"{a}/USDT")
            try:
                t = d.fetch_ticker(pair)
                px = _f(t.get("last") or t.get("bid"))
                if px > 0:
                    crypto_mtm += _f(qty) * px
            except Exception:
                continue
        if ex == "bybit":
            try:
                from bybit_executor import fetch_bybit_balance

                usdt = max(usdt, _f(fetch_bybit_balance().get("USDT")))
            except Exception:
                pass
        try:
            if hasattr(engine, "get_balance"):
                usdt = max(usdt, _f(engine.get_balance()))
        except Exception:
            pass
        return round(usdt + crypto_mtm, 4)

    if ex == "bybit":
        from bybit_executor import fetch_bybit_balance

        bal = fetch_bybit_balance()
        usdt = _f(bal.get("USDT"))
        totals = bal.get("total")
        if isinstance(totals, dict):
            for asset, qty in totals.items():
                a = str(asset).upper()
                if a in ("USDT", "USDC", "BUSD", "DAI", "FDUSD") or _f(qty) <= 0:
                    continue
                pair = config.normalize_pair(f"{a}/USDT")
                try:
                    t = d.fetch_ticker(pair)
                    px = _f(t.get("last") or t.get("bid"))
                    if px > 0:
                        crypto_mtm += _f(qty) * px
                except Exception:
                    continue
        return round(usdt + crypto_mtm, 4)

    try:
        from exchange_executor import fetch_balance

        bal = fetch_balance()
        usdt = _f(bal.get("USDT"))
    except Exception:
        usdt = _f(engine.get_balance()) if hasattr(engine, "get_balance") else 0.0
    return round(usdt + crypto_mtm, 4)


def _bybit_wallet_mtm(engine: Any) -> float:
    """Backward-compatible alias."""
    return _spot_wallet_mtm(engine)


def compute_exchange_wallet_equity(engine: Any) -> tuple[float, str]:
    """
    Exchange / virtual wallet total equity (source of truth for reconciliation).

    Returns (equity, source_label).
    """
    mode = str(getattr(engine, "mode", getattr(config, "TRADING_MODE", "paper")) or "paper").lower()
    if mode == "paper":
        if hasattr(engine, "paper_total_equity"):
            return round(_f(engine.paper_total_equity()), 4), "paper_virtual"
        cash = _f(engine.get_balance())
        open_val = 0.0
        if hasattr(engine, "paper_open_mtm"):
            try:
                open_val, _ = engine.paper_open_mtm()
            except Exception:
                open_val = 0.0
        return round(cash + open_val, 4), "paper_virtual"

    ex = str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()
    return _spot_wallet_mtm(engine), f"{ex}_exchange"


def compute_bot_equity(engine: Any, *, cycle_total_equity: float) -> float:
    """Bot book equity from the main loop MTM path (cash + open position value)."""
    if cycle_total_equity > 0:
        return round(cycle_total_equity, 4)
    if hasattr(engine, "paper_total_equity"):
        return round(_f(engine.paper_total_equity()), 4)
    return round(_f(engine.get_balance()), 4)


def compute_risk_equity(risk: Any | None) -> float:
    if risk is None:
        return 0.0
    st = getattr(risk, "state", None)
    if st is None:
        return 0.0
    return round(_f(getattr(st, "current_capital", 0)), 4)


def compute_dashboard_equity(engine: Any, *, cycle_total_equity: float) -> float:
    """Last equity written for the terminal dashboard (runtime_state.json)."""
    dash = getattr(engine, "_dashboard_equity", None)
    if dash is not None and _f(dash) > 0:
        return round(_f(dash), 4)
    return round(_f(cycle_total_equity), 4)


def emit_wallet_reconcile(
    engine: Any,
    risk: Any | None,
    *,
    cycle: int = 0,
    cycle_total_equity: float = 0.0,
) -> dict[str, float]:
    """
    Compare four equity domains and emit [WALLET_RECONCILE] / [WALLET_DESYNC_ALERT].

    Monitoring only — never raises to callers.
    """
    if not bool(getattr(config, "WALLET_CONSISTENCY_ENABLED", True)):
        return {"skipped": 1.0}

    wallet_eq, wallet_src = compute_exchange_wallet_equity(engine)
    bot_eq = compute_bot_equity(engine, cycle_total_equity=cycle_total_equity)
    risk_eq = compute_risk_equity(risk)
    dash_eq = compute_dashboard_equity(engine, cycle_total_equity=cycle_total_equity)

    readings = [wallet_eq, bot_eq, risk_eq, dash_eq]
    delta = _max_spread_fraction(readings)
    threshold = float(getattr(config, "WALLET_DESYNC_ALERT_PCT", 0.01) or 0.01)

    log.info(
        "[WALLET_RECONCILE] cycle=%s wallet_equity=%.4f bot_equity=%.4f "
        "risk_equity=%.4f dashboard_equity=%.4f delta=%.6f wallet_source=%s",
        cycle,
        wallet_eq,
        bot_eq,
        risk_eq,
        dash_eq,
        delta,
        wallet_src,
    )

    ex = str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex == "bybit":
        try:
            from bybit_executor import fetch_bybit_reported_equity

            reported = float(fetch_bybit_reported_equity() or 0)
            if reported > 0:
                gap = abs(wallet_eq - reported) / max(reported, 1e-9)
                log.info(
                    "[BYBIT_EQUITY_CROSSCHECK] reported_total=%.4f reconstructed=%.4f "
                    "gap_pct=%.4f",
                    reported,
                    wallet_eq,
                    gap * 100.0,
                )
                snap["bybit_reported_equity"] = reported
                snap["bybit_equity_gap_pct"] = round(gap * 100.0, 4)
        except Exception:
            log.debug("[BYBIT_EQUITY_CROSSCHECK] skipped", exc_info=True)

    if delta > threshold:
        log.warning(
            "[WALLET_DESYNC_ALERT] cycle=%s delta=%.4f threshold=%.4f "
            "wallet=%.4f bot=%.4f risk=%.4f dashboard=%.4f",
            cycle,
            delta,
            threshold,
            wallet_eq,
            bot_eq,
            risk_eq,
            dash_eq,
        )

    snap = {
        "wallet_equity": wallet_eq,
        "bot_equity": bot_eq,
        "risk_equity": risk_eq,
        "dashboard_equity": dash_eq,
        "delta": round(delta, 6),
        "wallet_source": wallet_src,
    }
    setattr(engine, "_last_wallet_reconcile", snap)
    return snap
