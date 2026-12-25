"""Latest closed trades — exits with hold duration."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


def render(state: dict[str, Any]) -> Panel:
    rows = state.get("recent_trades") or []
    if not isinstance(rows, list):
        rows = []

    tbl = Table(show_header=True, header_style="bold dim", expand=True, padding=(0, 1), box=box.SIMPLE_HEAD)
    tbl.add_column("Pair", style="bright_cyan", no_wrap=True, min_width=8)
    tbl.add_column("Src", style="dim", max_width=6)
    tbl.add_column("Closed", style="dim", max_width=11)
    tbl.add_column("ID", style="dim", max_width=8)
    tbl.add_column("Exit", style="dim", max_width=14, overflow="ellipsis")
    tbl.add_column("PnL%", justify="right", max_width=9)
    tbl.add_column("Hold", justify="right", max_width=10)

    for r in rows[:5]:
        if not isinstance(r, dict):
            continue
        try:
            from core.persistence.dashboard_trade_events import normalize_event_row

            r = normalize_event_row(r)
        except Exception:
            pass
        pair = str(r.get("pair", ""))[:12]
        reason = str(r.get("exit_reason", "") or "—")
        pct = float(r.get("pnl_pct", 0) or 0)
        hold = str(r.get("hold_label", "") or "—")
        if not hold or hold == "—":
            hm = float(r.get("hold_minutes", 0) or 0)
            hold = f"{hm:.0f}m" if hm > 0 else "—"
        src = str(r.get("source", "PAPER"))[:6]
        closed = str(r.get("closed_at_display") or r.get("closed_at") or "—")[:11]
        cid = str(r.get("close_uuid_short") or r.get("close_uuid") or "—")[:8]

        res = str(r.get("result", "")).upper()
        if res == "WIN":
            ps = Text(f"▲ +{pct:.2f}%", style="bold bright_green")
        elif res == "LOSS":
            ps = Text(f"▼ {pct:.2f}%", style="bold bright_red")
        else:
            ps = Text(f"─ {pct:.2f}%", style="dim")

        tbl.add_row(pair, src, closed, cid, reason[:14], ps, hold[:10])

    if not rows:
        tbl.add_row("—", "—", "—", "—")

    return Panel(tbl, title="[bold bright_white]📊 Recent Exits[/] [dim](last 5)[/]", border_style="bright_blue", box=box.ROUNDED, padding=(0, 1))
