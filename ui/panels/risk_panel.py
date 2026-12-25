"""Open risk / capital utilization (from runtime_state.risk_exposure)."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ui.utils.currency_display import currency_label


def _util_bar(pct: float, width: int = 16) -> str:
    filled = int(min(pct, 100) / 100 * width)
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}] {pct:.1f}%"


def _amount_cell(v: float, *, signed: bool = False) -> str:
    ccy = currency_label()
    if ccy == "USDT":
        body = f"{v:+,.2f}" if signed else f"{v:,.2f}"
    else:
        body = f"{v:+,.0f}" if signed else f"{v:,.0f}"
    return f"{body}  {ccy}"


def render(state: dict[str, Any]) -> Panel:
    r = state.get("risk_exposure") or {}
    if not isinstance(r, dict):
        r = {}

    def _f(k: str, default: float = 0.0) -> float:
        try:
            return float(r.get(k, default) or default)
        except Exception:
            return default

    util_pct = _f("capital_utilization_pct")
    util_style = "bold bright_red" if util_pct > 80 else "bright_yellow" if util_pct > 50 else "bright_green"
    r_pnl = _f("realized_pnl_quote")
    u_pnl = _f("unrealized_pnl_quote")
    tot = abs(r_pnl) + abs(u_pnl)
    u_share = (100.0 * abs(u_pnl) / tot) if tot > 1e-6 else 0.0

    tbl = Table.grid(padding=(0, 2))
    tbl.add_row(Text("◈ Positions open", style="dim"), Text(str(int(_f("active_positions"))), style="bold bright_cyan"))
    tbl.add_row(Text("◈ Open notional", style="dim"), Text(_amount_cell(_f("open_notional_quote")), style="white"))
    tbl.add_row(Text("◈ Worst-case SL", style="dim"), Text(_amount_cell(_f("worst_case_sl_loss_quote")), style="bright_red"))
    tbl.add_row(
        Text("◈ Capital util.", style="dim"),
        Text(_util_bar(util_pct), style=util_style),
    )
    pnl_r_style = "bright_green" if r_pnl >= 0 else "bright_red"
    pnl_u_style = "bright_green" if u_pnl >= 0 else "bright_red"
    tbl.add_row(Text("◈ Realized PnL", style="dim"), Text(_amount_cell(r_pnl, signed=True), style=pnl_r_style))
    tbl.add_row(Text("◈ Unrealized PnL", style="dim"), Text(_amount_cell(u_pnl, signed=True), style=pnl_u_style))
    split = _f("realized_unrealized_split_pct")
    tbl.add_row(Text("◈ PnL R:U weight", style="dim"), Text(f"{split:.0f}% R  /  {u_share:.0f}% U", style="dim"))

    return Panel(tbl, title="[bold bright_white]⚡ Risk Exposure[/]", border_style="bright_magenta", box=box.ROUNDED, padding=(0, 1))
