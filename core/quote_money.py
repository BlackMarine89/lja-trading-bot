"""
Quote-currency money helpers (USDT on Bybit, IDR on Indodax).

Canonical storage/log field suffix: ``_quote`` (see ``core.persistence.money_fields``).
Use ``quote_asset()`` and ``fmt_money()`` for display — never hardcode "IDR" in logs.
"""

from __future__ import annotations

from typing import Any

# Ordered longest-first for bulk rename scripts.
IDR_FIELD_TO_QUOTE: tuple[tuple[str, str], ...] = (
    ("total_realized_pnl_quote", "total_realized_pnl_quote"),
    ("total_unrealized_pnl_quote", "total_unrealized_pnl_quote"),
    ("initial_capital_quote", "initial_capital_quote"),
    ("worst_case_sl_loss_quote", "worst_case_sl_loss_quote"),
    ("SHADOW_ACCOUNTING_MAX_EXIT_CREDIT_QUOTE", "SHADOW_ACCOUNTING_MAX_EXIT_CREDIT_QUOTE"),
    ("SHADOW_ACCOUNTING_MAX_NOTIONAL_QUOTE", "SHADOW_ACCOUNTING_MAX_NOTIONAL_QUOTE"),
    ("SHADOW_ABSOLUTE_MIN_NOTIONAL_QUOTE", "SHADOW_ABSOLUTE_MIN_NOTIONAL_QUOTE"),
    ("SHADOW_SAFE_MIN_NOTIONAL_QUOTE", "SHADOW_SAFE_MIN_NOTIONAL_QUOTE"),
    ("ADAPTIVE_LIQ_EQUITY_REF_QUOTE", "ADAPTIVE_LIQ_EQUITY_REF_QUOTE"),
    ("ADAPTIVE_LIQ_CEILING_QUOTE", "ADAPTIVE_LIQ_CEILING_QUOTE"),
    ("UNIVERSE_AUTO_BALANCED_BELOW_QUOTE", "UNIVERSE_AUTO_BALANCED_BELOW_QUOTE"),
    ("EQUITY_SPREAD_TIER_SMALL_QUOTE", "EQUITY_SPREAD_TIER_SMALL_QUOTE"),
    ("PAPER_STARTING_BALANCE_QUOTE", "PAPER_STARTING_BALANCE_QUOTE"),
    ("SYNTHETIC_MIN_VALID_PRICE_QUOTE", "SYNTHETIC_MIN_VALID_PRICE_QUOTE"),
    ("SHADOW_INITIAL_CAPITAL_QUOTE", "SHADOW_INITIAL_CAPITAL_QUOTE"),
    ("MIN_FREE_QUOTE_FOR_NEW_ENTRY", "MIN_FREE_QUOTE_FOR_NEW_ENTRY"),
    ("MIN_ORPHAN_NOTIONAL_QUOTE", "MIN_ORPHAN_NOTIONAL_QUOTE"),
    ("UNIVERSE_AUTO_SAFE_BELOW_QUOTE", "UNIVERSE_AUTO_SAFE_BELOW_QUOTE"),
    ("DYNAMIC_MIN_VOLUME_QUOTE", "DYNAMIC_MIN_VOLUME_QUOTE"),
    ("ILLIQUID_MAX_VOLUME_QUOTE", "ILLIQUID_MAX_VOLUME_QUOTE"),
    ("MIN_ORDERBOOK_BID_VOL_QUOTE", "MIN_ORDERBOOK_BID_VOL_QUOTE"),
    ("SHADOW_MIN_NOTIONAL_QUOTE", "SHADOW_MIN_NOTIONAL_QUOTE"),
    ("EQUITY_SPREAD_TIER_MID_QUOTE", "EQUITY_SPREAD_TIER_MID_QUOTE"),
    ("MIN_POSITION_VALUE_QUOTE", "MIN_POSITION_VALUE_QUOTE"),
    ("ADAPTIVE_LIQ_FLOOR_QUOTE", "ADAPTIVE_LIQ_FLOOR_QUOTE"),
    ("SCANNER_SOFT_VOLUME_QUOTE", "SCANNER_SOFT_VOLUME_QUOTE"),
    ("SCANNER_DEAD_VOLUME_QUOTE", "SCANNER_DEAD_VOLUME_QUOTE"),
    ("LIVE_MAX_NOTIONAL_QUOTE", "LIVE_MAX_NOTIONAL_QUOTE"),
    ("MIN_CASH_RESERVE_QUOTE", "MIN_CASH_RESERVE_QUOTE"),
    ("LIVE_MIN_NOTIONAL_QUOTE", "LIVE_MIN_NOTIONAL_QUOTE"),
    ("MIN_ORDER_VALUE_QUOTE", "MIN_ORDER_VALUE_QUOTE"),
    ("OB_MIN_BID_VOL_QUOTE", "OB_MIN_BID_VOL_QUOTE"),
    ("LIVE_MAX_PRICE_QUOTE", "LIVE_MAX_PRICE_QUOTE"),
    ("LIVE_MIN_PRICE_QUOTE", "LIVE_MIN_PRICE_QUOTE"),
    ("MIN_VOLUME_QUOTE", "MIN_VOLUME_QUOTE"),
    ("open_notional_quote", "open_notional_quote"),
    ("total_open_risk_quote", "total_open_risk_quote"),
    ("peak_equity_quote", "peak_equity_quote"),
    ("realized_pnl_quote", "realized_pnl_quote"),
    ("unrealized_pnl_quote", "unrealized_pnl_quote"),
    ("spread_cost_quote", "spread_cost_quote"),
    ("trading_pnl_quote", "trading_pnl_quote"),
    ("crypto_mtm_quote", "crypto_mtm_quote"),
    ("avg_loss_quote", "avg_loss_quote"),
    ("best_trade_quote", "best_trade_quote"),
    ("last_equity_quote", "last_equity_quote"),
    ("worst_trade_quote", "worst_trade_quote"),
    ("notional_quote", "notional_quote"),
    ("balance_quote", "balance_quote"),
    ("friction_quote", "friction_quote"),
    ("true_pnl_quote", "true_pnl_quote"),
    ("avg_win_quote", "avg_win_quote"),
    ("floor_quote", "floor_quote"),
    ("equity_quote", "equity_quote"),
    ("capital_quote", "capital_quote"),
    ("deployed_quote", "deployed_quote"),
    ("fee_entry_quote", "fee_entry_quote"),
    ("fee_total_quote", "fee_total_quote"),
    ("fee_exit_quote", "fee_exit_quote"),
    ("unrealized_quote", "unrealized_quote"),
    ("net_capital_quote", "net_capital_quote"),
    ("cash_quote", "cash_quote"),
    ("pnl_quote", "pnl_quote"),
    ("quote_cash", "quote_cash"),
    ("quote_cash", "quote_cash"),
    ("_last_quote_cash", "_last_quote_cash"),
    ("_FLOW_THRESHOLD_QUOTE", "_FLOW_THRESHOLD_QUOTE"),
)


def quote_asset() -> str:
    try:
        import config

        return str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
    except Exception:
        return "USDT"


def fmt_money(value: Any, *, quote: str | None = None, precision: int | None = None) -> str:
    """Format a money amount with the active quote label (USDT / IDR)."""
    q = (quote or quote_asset()).upper()
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    if precision is None:
        precision = 2 if q == "USDT" else 0
    return f"{v:,.{precision}f} {q}"


def fmt_money_pair(field: str, value: Any, *, precision: int | None = None) -> str:
    """``equity_quote=1,076.28 USDT`` style telemetry."""
    q = quote_asset()
    label = field.replace("_quote", f"_{q.lower()}") if field.endswith("_quote") else field
    if precision is None:
        precision = 2 if q == "USDT" else 0
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    return f"{label}={v:,.{precision}f} {q}"
