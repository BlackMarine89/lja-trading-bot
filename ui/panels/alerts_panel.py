"""Alerts and trading pause status."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


def render(state: dict[str, Any]) -> Panel:
    paused = bool(state.get("trading_paused"))
    reason = str(state.get("trading_pause_reason") or "")
    alerts = state.get("alerts") or []
    if not isinstance(alerts, list):
        alerts = []

    t = Table.grid(padding=(0, 1))
    if paused:
        t.add_row(Text("⏸ TRADING", style="bold bright_red on red"), Text(f" PAUSED — {reason}", style="bright_red"))
    else:
        t.add_row(Text("▶ TRADING", style="bold bright_green"), Text(" active", style="bright_green"))

    t.add_row(Text("", style="dim"), Text("", style="dim"))

    icons = ["🔴", "🟠", "🟡", "⚪", "⚪", "⚪", "⚪", "⚪"]
    for i, a in enumerate(alerts[-8:]):
        icon = icons[i] if i < len(icons) else "⚪"
        t.add_row(Text(f"{icon}", style="dim"), Text(str(a), style="white"))

    if not alerts:
        t.add_row(Text("✓", style="bright_green"), Text("No alerts this cycle", style="dim"))

    border = "bright_red" if paused else "bright_white"
    icon = "🚨" if paused else "🔔"
    return Panel(t, title=f"[bold bright_white]{icon} Alerts[/]", border_style=border, box=box.ROUNDED, padding=(0, 1))
