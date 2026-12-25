"""Persistence / recovery flags (runtime_state + file freshness)."""

from __future__ import annotations

import time
from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


def render(state: dict[str, Any]) -> Panel:
    rec = state.get("recovery_status") or {}
    if not isinstance(rec, dict):
        rec = {}

    ts = float(state.get("updated_at", 0) or 0)
    now = time.time()
    age = now - ts if ts > 0 else 9999.0
    health = "STALE" if age > 120.0 else "OK"
    health_st = "bold bright_red" if health == "STALE" else "bold bright_green"
    health_icon = "⚠" if health == "STALE" else "✓"

    meta = bool(rec.get("metadata_restored_any"))
    safe = bool(rec.get("safe_mode_any"))
    hint = str(rec.get("reconcile_hint", "") or "")[:60]

    tbl = Table.grid(padding=(0, 2))
    tbl.add_row(Text("◈ Persistence", style="dim"), Text(f"{health_icon} {health}", style=health_st))
    age_style = "bright_red" if age > 120 else "bright_yellow" if age > 60 else "bright_green"
    tbl.add_row(Text("◈ State age", style="dim"), Text(f"{age:.0f}s", style=age_style))
    tbl.add_row(
        Text("◈ Metadata", style="dim"),
        Text("⚠ restored", style="bright_yellow") if meta else Text("✓ clean", style="dim"),
    )
    tbl.add_row(
        Text("◈ Safe mode", style="dim"),
        Text("🔴 ACTIVE", style="bold bright_red") if safe else Text("✓ off", style="bright_green"),
    )
    last = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "—"
    tbl.add_row(Text("◈ Last sync", style="dim"), Text(last, style="white"))
    if hint:
        tbl.add_row(Text("◈ Reconcile", style="dim"), Text(hint, style="dim"))

    return Panel(tbl, title="[bold bright_white]🔄 Recovery[/]", border_style="bright_cyan", box=box.ROUNDED, padding=(0, 1))
