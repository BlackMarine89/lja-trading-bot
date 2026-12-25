"""Performance: equity, net invested, realized vs unrealized PnL."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ui.utils.currency_display import currency_label


def _pnl_style(v: float) -> str:
    return "bold bright_green" if v > 0 else "bold bright_red" if v < 0 else "dim"


def _pnl_icon(v: float) -> str:
    return "▲" if v > 0 else "▼" if v < 0 else "─"


def _amount_cell(v: float, *, signed: bool = False) -> str:
    ccy = currency_label()
    if ccy == "USDT":
        body = f"{v:+,.2f}" if signed else f"{v:,.2f}"
    else:
        body = f"{v:+,.0f}" if signed else f"{v:,.0f}"
    return f"{body}  {ccy}"


def render(state: dict[str, Any]) -> Panel:
    eq = float(state.get("current_equity", state.get("equity_quote", 0)) or 0)
    net = float(state.get("net_invested_capital", 0) or 0)
    r_idr = float(state.get("total_realized_pnl_quote", 0) or 0)
    r_pct = float(state.get("realized_pnl_pct_vs_net", 0) or 0)
    u_idr = float(state.get("total_unrealized_pnl_quote", 0) or 0)
    u_pct = float(state.get("unrealized_pnl_pct_vs_net", 0) or 0)
    cash = float(state.get("cash_quote", 0) or 0)
    crypto = float(state.get("crypto_mtm_quote", 0) or 0)
    ccy = currency_label()

    t = Table.grid(padding=(0, 2))

    t.add_row(Text("◈ Equity", style="dim"), Text(_amount_cell(eq), style="bold bright_white"))
    t.add_row(Text("◈ Net invested", style="dim"), Text(_amount_cell(net), style="bright_cyan"))
    t.add_row(
        Text("◈ Realized PnL", style="dim"),
        Text(
            f"{_pnl_icon(r_idr)} {_amount_cell(r_idr, signed=True)}  ({r_pct:+.2f}%)",
            style=_pnl_style(r_idr),
        ),
    )
    t.add_row(
        Text("◈ Unrealized PnL", style="dim"),
        Text(
            f"{_pnl_icon(u_idr)} {_amount_cell(u_idr, signed=True)}  ({u_pct:+.2f}%)",
            style=_pnl_style(u_idr),
        ),
    )
    t.add_row(Text(f"◈ Cash {ccy}", style="dim"), Text(_amount_cell(cash), style="bright_cyan"))
    t.add_row(Text("◈ Crypto MTM", style="dim"), Text(_amount_cell(crypto), style="bright_magenta"))

    rs = state.get("realized_stats") or {}
    if isinstance(rs, dict) and int(rs.get("total_trades", 0) or 0) > 0:
        wr = float(rs.get("win_rate", 0) or 0)
        st = str(rs.get("streak_type", "none"))
        sc = int(rs.get("streak_count", 0) or 0)
        wr_style = "bright_green" if wr >= 55 else "bright_yellow" if wr >= 45 else "bright_red"
        streak_icon = "🔥" if st == "win" and sc >= 3 else "❄" if st == "loss" and sc >= 3 else ""
        t.add_row(
            Text("◈ Win rate", style="dim"),
            Text(f"{wr:.1f}%  {streak_icon} {st} ×{sc}", style=wr_style),
        )

    return Panel(t, title="[bold bright_white]💰 Performance[/]", border_style="bright_green", box=box.ROUNDED, padding=(0, 1))
