"""System / cycle summary panel."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


def render(state: dict[str, Any]) -> Panel:
    api_ok = bool(state.get("api_healthy", True))
    mode = str(state.get("mode", "?")).upper()
    ex_ready = bool(state.get("exchange_ready"))
    uptime_s = float(state.get("bot_uptime_s", 0) or 0)
    cycle_dt = float(state.get("cycle_duration_s", 0) or 0)
    cycle = int(state.get("cycle", 0) or 0)

    hours = int(uptime_s // 3600)
    mins = int((uptime_s % 3600) // 60)
    secs = int(uptime_s % 60)
    uptime_fmt = f"{hours:02d}h {mins:02d}m {secs:02d}s"

    t = Table.grid(padding=(0, 2))

    t.add_row(Text("◈ Cycle", style="dim"), Text(f"#{cycle:,}", style="bold bright_cyan"))
    mode_color = "bold bright_green" if mode == "LIVE" else "bold bright_yellow"
    t.add_row(Text("◈ Mode", style="dim"), Text(f"● {mode}", style=mode_color))
    t.add_row(Text("◈ Uptime", style="dim"), Text(uptime_fmt, style="white"))
    dt_style = "bold red" if cycle_dt > 5 else "bright_yellow" if cycle_dt > 2 else "bright_green"
    t.add_row(Text("◈ Cycle Δt", style="dim"), Text(f"{cycle_dt:.2f}s", style=dt_style))
    t.add_row(
        Text("◈ API", style="dim"),
        Text("✓ HEALTHY", style="bold bright_green") if api_ok else Text("✗ DEGRADED", style="bold bright_red"),
    )
    t.add_row(
        Text("◈ Exchange", style="dim"),
        Text("✓ ready", style="bright_green") if ex_ready else Text("⚠ not ready", style="bright_yellow"),
    )
    ws_st = str(state.get("ws_status") or "off")
    ws_style = "bright_green" if ws_st == "connected" else "bright_yellow" if ws_st == "reconnecting" else "dim"
    ws_last = state.get("ws_last_event")
    ws_age = ""
    if ws_last:
        try:
            import time as _t

            ws_age = f" {_t.time() - float(ws_last):.0f}s ago"
        except Exception:
            ws_age = ""
    t.add_row(
        Text("◈ Private WS", style="dim"),
        Text(f"{ws_st}{ws_age} (r={int(state.get('ws_reconnects') or 0)})", style=ws_style),
    )

    return Panel(t, title="[bold bright_white]⚙  System[/]", border_style="bright_blue", box=box.ROUNDED, padding=(0, 1))
