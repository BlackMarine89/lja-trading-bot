"""
Portfolio-first position sizing (Jarvis).

Equity-based allocation with per-position cap and portfolio headroom — not
free-balance / entry-order sequencing.

Design:
  max_allocatable = equity × MAX_PORTFOLIO_USAGE_PCT
  per_slot        = max_allocatable / effective_candidate_slots
  position_cap    = equity × MAX_POSITION_PCT
  allocation      = min(per_slot, position_cap, remaining_headroom, deployable_cash)
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def portfolio_sizing_mode() -> str:
    return str(getattr(config, "POSITION_SIZING_MODE", "portfolio_normalized") or "portfolio_normalized").strip().lower()


def portfolio_normalized_sizing_enabled() -> bool:
    return portfolio_sizing_mode() in ("portfolio_normalized", "portfolio_first", "portfolio")


def confidence_multiplier(
    final_score: float,
    *,
    btc_bias: str = "neutral",
    vol_ratio: float = 1.0,
    spread_pct: float = 0.0,
    regime: str = "UNKNOWN",
) -> float:
    """Bounded quality modifier (does not drive sizing — portfolio caps dominate)."""
    if final_score >= 0.70:
        mult = 1.20
    elif final_score >= 0.58:
        mult = 1.00
    elif final_score >= 0.52:
        mult = 0.80
    else:
        mult = 0.65

    if btc_bias == "bullish":
        mult *= 1.10
    elif btc_bias == "bearish":
        mult *= 0.85
    if vol_ratio < 0.70:
        mult *= 0.85
    if spread_pct > 0.40:
        mult *= 0.90
    if regime == "SIDEWAYS":
        mult *= 0.90
    return max(0.50, min(mult, 1.30))


def sum_open_notional_from_engine(engine: Any) -> float:
    """Cost-basis notional for open live positions (qty × entry)."""
    total = 0.0
    try:
        from execution import _unwrap_position

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            if pos is None:
                continue
            if hasattr(pos, "is_live") and not pos.is_live:
                continue
            entry = _f(getattr(pos, "entry_price", 0))
            qty = abs(_f(getattr(pos, "qty", 0) or getattr(pos, "real_qty", 0)))
            if entry > 0 and qty > 0:
                total += entry * qty
    except Exception:
        log.debug("[PORTFOLIO_SIZING] open notional sum failed", exc_info=True)
    return total


def resolve_equity_total(engine: Any, *, equity_hint: float = 0.0) -> float:
    """
    Total portfolio equity for sizing (cash + crypto MTM).

    Prefer dashboard/risk snapshot; fall back to cash + open cost basis.
    """
    hint = _f(equity_hint)
    if hint > 0:
        return hint

    for attr in ("_dashboard_equity", "_last_total_equity", "_equity_quote"):
        cached = _f(getattr(engine, attr, 0))
        if cached > 0:
            return cached

    cash = _f(getattr(engine, "get_balance", lambda: 0)())
    open_n = sum_open_notional_from_engine(engine)
    return max(cash + open_n, cash, 0.0)


def resolve_scanner_candidate_count(engine: Any, *, n_open: int) -> int:
    """
    Dynamic slot count from scanner + book state.

    Uses ranked/display candidates when available; capped at hybrid comfort hard max.
    """
    scan = getattr(engine, "_scanner_dashboard", None) or {}
    if not isinstance(scan, dict):
        scan = {}

    counts: list[int] = []
    for key in ("display_candidates", "ranked_candidates", "deep_candidates"):
        bucket = scan.get(key)
        if isinstance(bucket, list):
            counts.append(len(bucket))

    sentiment = getattr(engine, "_market_sentiment", None) or {}
    if isinstance(sentiment, dict):
        sc = int(sentiment.get("candidate_count") or 0)
        if sc > 0:
            counts.append(sc)

    dynamic = max(counts) if counts else 0

    try:
        from core.risk.exposure_governance import sizing_slot_target

        target = int(sizing_slot_target())
    except Exception:
        target = int(getattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 12) or 12)

    floor = int(getattr(config, "PORTFOLIO_SIZING_MIN_SLOTS", 0) or 0)
    if floor <= 0:
        floor = max(target, n_open + 1, 1)

    override = int(getattr(config, "TARGET_POSITION_COUNT", 0) or 0)
    if override > 0:
        raw = max(dynamic, override, n_open + 1, 1)
    else:
        raw = max(dynamic, floor, n_open + 1, 1)

    cap = int(getattr(config, "PORTFOLIO_SIZING_MAX_SLOTS", 0) or 0)
    if cap <= 0:
        cap = int(getattr(config, "HYBRID_COMFORT_HARD_SLOTS", 18) or 18)
    return max(1, min(raw, cap))


@dataclass(frozen=True)
class PortfolioSizingResult:
    allocation_usdt: float
    equity_total: float
    max_allocatable: float
    open_notional: float
    remaining_headroom: float
    per_slot: float
    position_cap: float
    effective_slots: int
    deployable_cash: float
    blocked_reason: str = ""

    @property
    def ok(self) -> bool:
        return self.allocation_usdt > 0 and not self.blocked_reason


def compute_portfolio_normalized_allocation(
    *,
    equity_total: float,
    free_cash: float,
    open_notional: float,
    n_open: int,
    candidate_count: int,
    portfolio_pct: float | None = None,
    position_pct_cap: float | None = None,
    min_order: float | None = None,
    confidence_mult: float = 1.0,
) -> PortfolioSizingResult:
    """
    Portfolio-first USDT allocation for one new entry.

    Returns allocation clamped by per-position cap, portfolio headroom, and cash.
    """
    eq = max(0.0, _f(equity_total))
    cash = max(0.0, _f(free_cash))
    open_n = max(0.0, _f(open_notional))
    pct_port = _f(
        portfolio_pct if portfolio_pct is not None else getattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.80),
        0.80,
    )
    pct_pos = _f(
        position_pct_cap if position_pct_cap is not None else getattr(config, "MAX_POSITION_PCT", 0.10),
        0.10,
    )
    min_ord = _f(
        min_order if min_order is not None else getattr(config, "MIN_ORDER_VALUE_QUOTE", 10),
        10.0,
    )

    empty = PortfolioSizingResult(
        0.0, eq, 0.0, open_n, 0.0, 0.0, 0.0, 0, 0.0, "no_equity"
    )
    if eq <= 0:
        return empty

    max_allocatable = eq * pct_port
    position_cap = eq * pct_pos
    remaining = max(0.0, max_allocatable - open_n)

    slots = max(int(candidate_count), int(n_open) + 1, 1)
    per_slot = max_allocatable / slots

    try:
        from execution import effective_entry_quote_pool

        deployable = effective_entry_quote_pool(cash)
    except Exception:
        reserve = _f(getattr(config, "MIN_CASH_RESERVE_QUOTE", 0))
        ratio = _f(getattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 0.80), 0.80)
        deployable = max(0.0, min(max(cash - reserve, 0.0), cash * ratio))

    base = min(per_slot, position_cap, remaining, deployable)
    conf = max(0.50, min(_f(confidence_mult, 1.0), 1.30))
    alloc = min(base * conf, position_cap, remaining, deployable)

    meta = PortfolioSizingResult(
        allocation_usdt=0.0,
        equity_total=eq,
        max_allocatable=max_allocatable,
        open_notional=open_n,
        remaining_headroom=remaining,
        per_slot=per_slot,
        position_cap=position_cap,
        effective_slots=slots,
        deployable_cash=deployable,
    )

    if remaining < min_ord:
        return PortfolioSizingResult(
            0.0,
            eq,
            max_allocatable,
            open_n,
            remaining,
            per_slot,
            position_cap,
            slots,
            deployable,
            "portfolio_headroom_exhausted",
        )

    if deployable < min_ord:
        return PortfolioSizingResult(
            0.0,
            eq,
            max_allocatable,
            open_n,
            remaining,
            per_slot,
            position_cap,
            slots,
            deployable,
            "insufficient_deployable_cash",
        )

    if alloc < min_ord:
        if deployable >= min_ord and remaining >= min_ord:
            alloc = min(min_ord, position_cap, remaining, deployable)
        else:
            return PortfolioSizingResult(
                0.0,
                eq,
                max_allocatable,
                open_n,
                remaining,
                per_slot,
                position_cap,
                slots,
                deployable,
                "below_min_order",
            )

    log.info(
        "[PORTFOLIO_SIZING] alloc=%.2f eq=%.2f max_alloc=%.2f open=%.2f "
        "headroom=%.2f per_slot=%.2f cap=%.2f slots=%s deployable=%.2f conf=%.2f",
        alloc,
        eq,
        max_allocatable,
        open_n,
        remaining,
        per_slot,
        position_cap,
        slots,
        deployable,
        conf,
    )

    return PortfolioSizingResult(
        allocation_usdt=round(alloc, 4),
        equity_total=eq,
        max_allocatable=max_allocatable,
        open_notional=open_n,
        remaining_headroom=remaining,
        per_slot=per_slot,
        position_cap=position_cap,
        effective_slots=slots,
        deployable_cash=deployable,
    )


def compute_live_portfolio_allocation(
    engine: Any,
    signal: Any,
) -> PortfolioSizingResult:
    """Engine-aware wrapper for live entry sizing."""
    n_open = len(getattr(engine, "open_positions", []) or [])
    equity = resolve_equity_total(
        engine,
        equity_hint=_f(getattr(signal, "equity_quote", 0)),
    )
    cash = _f(getattr(engine, "get_balance", lambda: 0)())
    open_n = sum_open_notional_from_engine(engine)

    cand = int(getattr(signal, "portfolio_candidate_count", 0) or 0)
    if cand <= 0:
        cand = resolve_scanner_candidate_count(engine, n_open=n_open)

    conf = confidence_multiplier(
        _f(getattr(signal, "final_score", 0.55), 0.55),
        btc_bias=str(getattr(engine, "current_btc_bias", "neutral") or "neutral"),
        regime=str(getattr(signal, "regime", "UNKNOWN") or "UNKNOWN"),
    )

    try:
        conf *= _f(getattr(signal, "risk_compression_mult", 1.0), 1.0)
    except Exception:
        pass
    try:
        from core.intelligence.market_conviction_engine import conviction_position_size_mult

        conf *= conviction_position_size_mult(engine)
    except Exception:
        pass
    conf = max(0.45, min(conf, 1.30))

    return compute_portfolio_normalized_allocation(
        equity_total=equity,
        free_cash=cash,
        open_notional=open_n,
        n_open=n_open,
        candidate_count=cand,
        confidence_mult=conf,
    )
