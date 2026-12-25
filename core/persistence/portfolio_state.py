"""
portfolio_state.py — read-only portfolio snapshot (stabilization)

Single structured view of cash + open risk + equity for logging and future
centralization. Does not yet replace all writers; callers should treat this as
the canonical *summary* for dashboards and reconciliation logs.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core.quote_money import fmt_money

log = logging.getLogger("portfolio_state")


@dataclass
class PortfolioState:
    """Aggregated live portfolio snapshot (one point in time)."""
    ts: float = field(default_factory=time.time)
    cash_quote: float = 0.0
    portfolio_equity_quote: float = 0.0
    open_positions_engine: int = 0
    open_positions_risk: int = 0
    exposure_crypto_mtm_quote: float = 0.0
    realized_pnl_quote: float = 0.0
    unrealized_pnl_quote: float = 0.0
    net_capital_quote: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def summary_line(self) -> str:
        return (
            f"cash={fmt_money(self.cash_quote)} | equity={fmt_money(self.portfolio_equity_quote)} | "
            f"open_engine={self.open_positions_engine} open_risk={self.open_positions_risk} | "
            f"crypto_mtm={fmt_money(self.exposure_crypto_mtm_quote)} | "
            f"u_pnl≈{fmt_money(self.unrealized_pnl_quote)}"
        )


def build_portfolio_state(
    *,
    engine: Any,
    risk: Any,
    capital: Any,
    quote_cash: float,
    total_equity: float,
) -> PortfolioState:
    """Build PortfolioState from live engine + risk + capital tracker."""
    eng_n = len(getattr(engine, "open_positions", []) or [])
    risk_n = int(getattr(getattr(risk, "state", None), "open_positions", 0) or 0)
    crypto_mtm = max(0.0, float(total_equity or 0) - float(quote_cash or 0))
    u_pnl = 0.0
    try:
        pnl_quote, _ = capital.true_pnl(float(total_equity or 0))
        u_pnl = float(pnl_quote or 0)
    except Exception:
        pass
    nc = float(getattr(capital, "net_capital", 0) or 0)
    return PortfolioState(
        cash_quote=float(quote_cash or 0),
        portfolio_equity_quote=float(total_equity or 0),
        open_positions_engine=eng_n,
        open_positions_risk=risk_n,
        exposure_crypto_mtm_quote=crypto_mtm,
        realized_pnl_quote=float(getattr(getattr(risk, "state", None), "total_pnl", 0) or 0),
        unrealized_pnl_quote=u_pnl,
        net_capital_quote=nc,
    )


def log_portfolio_snapshot(
    *,
    engine: Any,
    risk: Any,
    capital: Any,
    quote_cash: float,
    total_equity: float,
) -> None:
    ps = build_portfolio_state(
        engine=engine,
        risk=risk,
        capital=capital,
        quote_cash=quote_cash,
        total_equity=total_equity,
    )
    log.info("[PORTFOLIO] %s", ps.summary_line())
