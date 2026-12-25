"""Open positions + exit intelligence (compact tables + dim price ladder)."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from core.quote_price_format import format_idr_price


def _heat_style(zone: str) -> str:
    z = (zone or "").strip().lower()
    if z == "green":
        return "bold bright_green"
    if z == "red":
        return "bold bright_red"
    return "bright_yellow"


def _life_style(life: str) -> str:
    if life == "SAFE_MODE":
        return "bold bright_red"
    if life in ("EXIT_READY", "EXIT_PENDING", "EXIT_BLOCKED"):
        return "bright_yellow"
    if life == "HOLDING_TRAIL":
        return "bold bright_cyan"
    if life in ("HOLDING_TREND", "HOLDING_BREAKOUT"):
        return "bright_green"
    if life == "HOLDING_RECOVERY":
        return "bright_magenta"
    if life == "PARTIAL_TP":
        return "cyan"
    return "dim"


def _life_icon(life: str) -> str:
    if life == "SAFE_MODE":
        return "🔴"
    if life in ("EXIT_READY", "EXIT_PENDING"):
        return "🟡"
    if life == "HOLDING_TRAIL":
        return "〰"
    if life in ("HOLDING_TREND", "HOLDING_BREAKOUT"):
        return "🟢"
    return "·"


def render(state: dict[str, Any]) -> Panel:
    rows = state.get("positions") or []
    if not isinstance(rows, list):
        rows = []

    core = Table(
        show_header=True, header_style="bold dim", expand=True,
        padding=(0, 0), box=box.SIMPLE_HEAD,
    )
    core.add_column("Pair", style="bright_cyan", no_wrap=True, min_width=7, max_width=10)
    core.add_column("Now", justify="right", min_width=4, max_width=9)
    core.add_column("TP", justify="left", min_width=6, max_width=14)
    core.add_column("Dist", justify="right", max_width=5)
    core.add_column("u%", justify="right", max_width=6)
    core.add_column("Trail", max_width=6, no_wrap=True)
    core.add_column("Xc", justify="right", max_width=4)
    core.add_column("State", max_width=16, no_wrap=True)

    intel_tbl = Table(
        show_header=True, header_style="bold dim", expand=True,
        padding=(0, 0), box=box.SIMPLE_HEAD,
        title="[dim]── Exit Intelligence ──[/]",
    )
    intel_tbl.add_column("Pair", style="bright_cyan", max_width=9, no_wrap=True)
    intel_tbl.add_column("Plan", max_width=13, no_wrap=True)
    intel_tbl.add_column("Why holding", max_width=38, overflow="ellipsis")
    intel_tbl.add_column("!", max_width=3, justify="center")

    ladder = Table(show_header=False, box=None, padding=(0, 0), expand=True, show_edge=False)
    ladder.add_column(style="dim")

    for r in rows:
        if not isinstance(r, dict):
            continue
        pair = str(r.get("pair", ""))
        cur = float(r.get("current_price", 0) or 0)
        dist = str(r.get("dist_to_tp", "—") or "—")
        heat = str(r.get("heat_zone", "yellow") or "yellow")
        upct = float(r.get("unrealized_pnl_pct", 0) or 0)
        life = str(r.get("lifecycle", "—") or "—")
        tp_vis = str(r.get("tp_range", "—") or "—")[:14]
        tph = str(r.get("trail_phase", "OFF") or "OFF")
        xcf = float(r.get("exit_confidence", 0) or 0)
        plan = str(r.get("exit_plan", "—") or "—")
        why = str(r.get("why_holding", "") or "—")
        warns = r.get("hold_warnings") or []
        if not isinstance(warns, list):
            warns = []

        up_txt = Text(f"{upct:+.1f}%", style=_heat_style(heat))
        dist_txt = Text(dist, style=_heat_style(heat))
        wmark = Text("⚠", style="bold bright_red") if warns else Text("·", style="dim")
        icon = _life_icon(life)
        state_txt = Text(f"{icon} {life[:13]}", style=_life_style(life))

        core.add_row(
            pair[:10],
            format_idr_price(cur) if cur else "—",
            tp_vis,
            dist_txt,
            up_txt,
            tph[:6],
            f"{xcf:.2f}",
            state_txt,
        )
        intel_tbl.add_row(pair[:9], plan[:13], why, wmark)
        detail = str(r.get("price_detail") or "").strip()
        ladder.add_row(detail if detail else " ")

    if not rows:
        core.add_row("—", "—", "—", "—", "—", "—", "—", Text("· no positions", style="dim"))
        intel_tbl.add_row("—", "—", "—", "·")
        ladder.add_row(" ")

    eng = int(state.get("open_positions_engine", 0) or 0)
    rsk = int(state.get("open_positions_risk", 0) or 0)
    title = f"[bold bright_white]📈 Positions[/]  [dim](eng={eng}  risk={rsk})[/]"
    return Panel(
        Group(core, ladder, intel_tbl),
        title=title,
        border_style="bright_yellow",
        box=box.ROUNDED,
        padding=(0, 1),
    )
