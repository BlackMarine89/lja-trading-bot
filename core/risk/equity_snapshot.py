"""Trusted equity snapshot — live-money guard against stale MTM / API ban."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def _live_open_count(engine: Any) -> int:
    try:
        from core.recovery.position_recovery import count_live_open_positions

        return int(count_live_open_positions(engine))
    except Exception:
        return len(getattr(engine, "open_positions", []) or [])


def _api_degraded() -> bool:
    try:
        from core.data.api_budget import get_budget_stats, is_ip_banned

        if is_ip_banned():
            return True
        stats = get_budget_stats() or {}
        if bool(stats.get("degraded_mode")):
            return True
        if int(stats.get("denied_last_minute") or stats.get("denied_count") or 0) > 0:
            return True
    except Exception:
        pass
    return False


def assess_equity_snapshot(
    engine: Any,
    *,
    quote_cash: float,
    crypto_mtm: float,
    total_equity: float,
) -> dict[str, Any]:
    """
    Validate cycle equity for capital flows and risk sizing.

    Returns adjusted totals when engine MTM fallback or last trusted snap is available.
    """
    open_n = _live_open_count(engine)
    raw_crypto = float(crypto_mtm or 0)
    raw_total = float(total_equity or 0)
    cash = float(quote_cash or 0)
    reasons: list[str] = []
    trusted = True

    adj_crypto = raw_crypto
    adj_total = raw_total

    if open_n > 0 and raw_crypto <= 0:
        trusted = False
        reasons.append("crypto_mtm_zero_with_open_positions")
        try:
            from core.persistence.open_positions_mtm import compute_unrealized_open_positions

            _, pos_mtm = compute_unrealized_open_positions(engine)
            pos_mtm = float(pos_mtm or 0)
            if pos_mtm > 0:
                adj_crypto = pos_mtm
                adj_total = cash + pos_mtm
                trusted = True
                reasons.append("fallback_engine_unrealized_mtm")
        except Exception:
            log.debug("[EQUITY_SNAPSHOT] engine MTM fallback failed", exc_info=True)

    if raw_crypto <= 0 and raw_total <= cash + 0.01 and open_n > 0 and not trusted:
        try:
            from binance_executor import peek_binance_balance_cache

            snap = peek_binance_balance_cache(max_age_s=3600.0)
            if snap and float(snap.get("crypto_mtm") or 0) > 0:
                adj_crypto = float(snap["crypto_mtm"])
                adj_total = max(raw_total, cash + adj_crypto)
                trusted = True
                reasons.append("fallback_binance_balance_cache")
        except Exception:
            log.debug("[EQUITY_SNAPSHOT] binance cache fallback failed", exc_info=True)

    if _api_degraded() and not trusted:
        if "api_degraded" not in reasons:
            reasons.append("api_budget_degraded")

    last_trusted = float(getattr(engine, "_last_trusted_total_equity", 0) or 0)
    last_crypto = float(getattr(engine, "_last_trusted_crypto_mtm", 0) or 0)

    if not trusted:
        if last_trusted > adj_total and last_trusted > cash:
            adj_total = last_trusted
            if last_crypto > 0:
                adj_crypto = last_crypto
            reasons.append("held_last_trusted_total")
        log.warning(
            "[EQUITY_SNAPSHOT] untrusted equity raw=%.2f adjusted=%.2f cash=%.2f "
            "crypto=%.2f open=%s reasons=%s",
            raw_total,
            adj_total,
            cash,
            adj_crypto,
            open_n,
            ",".join(reasons) or "unknown",
        )
    elif adj_total > 0:
        setattr(engine, "_last_trusted_total_equity", adj_total)
        setattr(engine, "_last_trusted_crypto_mtm", adj_crypto)
        setattr(engine, "_last_trusted_quote_cash", cash)

    ctx = {
        "trusted": trusted,
        "quote_cash": cash,
        "crypto_mtm": adj_crypto,
        "raw_crypto_mtm": raw_crypto,
        "total_equity": adj_total,
        "raw_total_equity": raw_total,
        "open_positions": open_n,
        "reasons": reasons,
        "api_degraded": _api_degraded(),
    }
    setattr(engine, "_equity_context", ctx)
    return ctx
