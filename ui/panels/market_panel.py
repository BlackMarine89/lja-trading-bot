"""Market context (BTC bias, pair scan, reconciliation cadence)."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


def render(state: dict[str, Any]) -> Panel:
    bias = str(state.get("btc_bias", "neutral"))
    pairs = int(state.get("pairs_tracked", 0) or 0)
    nrec = int(state.get("reconcile_every_n_cycles", 0) or 0)
    cyc = int(state.get("cycle", 0) or 0)

    bias_map = {
        "bullish":  ("bold bright_green",  "₿ ▲ BULLISH"),
        "bearish":  ("bold bright_red",    "₿ ▼ BEARISH"),
        "neutral":  ("bold bright_yellow", "₿ ─ NEUTRAL"),
    }
    bias_style, bias_label = bias_map.get(bias.lower(), ("white", f"₿ {bias}"))

    t = Table.grid(padding=(0, 2))
    t.add_row(Text("◈ BTC bias", style="dim"), Text(bias_label, style=bias_style))
    t.add_row(Text("◈ Pairs tracked", style="dim"), Text(str(pairs), style="bright_cyan"))
    t.add_row(
        Text("◈ Reconcile", style="dim"),
        Text(
            str(state.get("reconcile_status") or "").strip()
            or (f"every {nrec} cycles" if nrec > 0 else "disabled"),
            style="bright_magenta",
        ),
    )
    t.add_row(Text("◈ Cycle", style="dim"), Text(str(cyc), style="dim"))

    return Panel(t, title="[bold bright_white]📡 Market[/]", border_style="bright_magenta", box=box.ROUNDED, padding=(0, 1))
