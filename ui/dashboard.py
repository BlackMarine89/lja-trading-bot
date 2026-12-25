#!/usr/bin/env python3
"""
Realtime terminal dashboard — LIVE feed (``data/live/runtime_state.json``).

Run from repository root (same cwd as the trading bot):

    python ui/dashboard.py

Requires: ``pip install rich`` (see requirements.txt).
"""

from __future__ import annotations

import time
from typing import Any

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.text import Text

from ui.panels import (
    alerts_panel,
    market_panel,
    ml_shadow_panel,
    performance_panel,
    positions_panel,
    recent_trades_panel,
    recovery_panel,
    risk_panel,
    system_panel,
)
from ui.utils.runtime_state import RUNTIME_STATE_PATH, load_runtime_state


def _build_layout(state: dict[str, Any]) -> Layout:
    root = Layout(name="root")
    root.split_column(
        Layout(_header(state), name="header", size=3),
        Layout(name="main"),
        Layout(_footer(), name="footer", size=2),
    )
    root["main"].split_row(
        Layout(
            Group(
                system_panel.render(state),
                performance_panel.render(state),
                risk_panel.render(state),
                recovery_panel.render(state),
                ml_shadow_panel.render(state),
            ),
            name="left",
            ratio=1,
        ),
        Layout(
            Group(
                positions_panel.render(state),
                recent_trades_panel.render(state),
                alerts_panel.render(state),
                market_panel.render(state),
            ),
            name="right",
            ratio=2,
        ),
    )
    return root


def _header(state: dict[str, Any]) -> Text:
    ts = float(state.get("updated_at", 0) or 0)
    ts_s = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "—"
    now = time.time()
    age = now - ts if ts > 0 else 9999.0
    stale = age > 120.0
    sync_icon = "🔴" if stale else "🟢"
    mode = str(state.get("mode", "?")).upper()
    cycle = state.get("cycle", 0)
    api_ok = bool(state.get("api_healthy", True))
    api_badge = "[bold green]API ✓[/]" if api_ok else "[bold red]API ✗[/]"
    paused = bool(state.get("trading_paused"))
    trade_badge = "[bold red]⏸ PAUSED[/]" if paused else "[bold green]▶ ACTIVE[/]"
    return Text.from_markup(
        f"[bold white on rgb(20,20,120)] ◆ JAVRIS CRYPTO OPS ◆ [/]  "
        f"[bold cyan]MODE:[/] [bold white]{mode}[/]  "
        f"[bold cyan]CYC:[/] [bold white]{cycle}[/]  "
        f"{api_badge}  {trade_badge}  "
        f"{sync_icon} [dim]synced {ts_s}[/]"
    )


def _footer() -> Text:
    return Text.from_markup(
        "[dim on rgb(15,15,40)]  ⌨  Ctrl+C exit  ·  1s refresh  ·  "
        "External cash flows excluded from performance  [/]"
    )


def main() -> None:
    console = Console()
    console.print(
        f"[bold green]Dashboard[/] watching [cyan]{RUNTIME_STATE_PATH}[/]\n",
        highlight=False,
    )
    refresh = 1.0
    initial = _build_layout(load_runtime_state())
    try:
        live_ctx = Live(
            initial,
            console=console,
            refresh_per_second=4,
            auto_refresh=True,
            screen=False,
        )
    except TypeError:
        live_ctx = Live(initial, console=console, screen=False)
    with live_ctx as live:
        try:
            while True:
                state = load_runtime_snapshot()
                live.update(_build_layout(state))
                live.refresh()
                time.sleep(refresh)
        except KeyboardInterrupt:
            console.print("\n[dim]Dashboard stopped.[/]")


if __name__ == "__main__":
    main()
