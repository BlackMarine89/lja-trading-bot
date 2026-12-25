"""Shadow ML observation panel (read-only from ``runtime_state.ml_shadow``)."""

from __future__ import annotations

from typing import Any

import rich.box as box
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text
from rich.console import Group


def render(state: dict[str, Any]) -> Panel:
    ml = state.get("ml_shadow") or {}
    if not isinstance(ml, dict):
        ml = {}

    if not ml.get("enabled"):
        hint = str(ml.get("learning_health") or "disabled")
        err = str(ml.get("last_error") or "")
        dr = str(ml.get("disabled_reason") or "")
        return Panel(
            Text.from_markup(
                "[bold bright_white]ML SHADOW ENGINE[/]  [dim](observation-only · no live orders)[/]\n"
                + (f"[bright_yellow]reason: {dr}[/]\n" if dr else "")
                + f"[dim]health: {hint}[/]"
                + (f"  [bright_red]{err}[/]" if err else "")
                + f"\n[dim]budget_s={ml.get('budget_s', '—')}  "
                f"max_cycle_ms={ml.get('max_cycle_ms', '—')}  "
                f"persistence={ml.get('persistence_ok', '—')}[/]"
            ),
            title="[bold bright_magenta]🤖 ML Shadow[/]",
            border_style="bright_magenta",
            box=box.ROUNDED,
            padding=(0, 1),
        )

    st = Table(show_header=False, box=None, padding=(0, 1), expand=True)
    st.add_column("k", style="dim", justify="left", max_width=22)
    st.add_column("v", justify="left")

    lh = str(ml.get("learning_health", "—"))
    lh_style = "bright_green" if lh.lower() == "healthy" else "bright_yellow"
    st.add_row("learning_cycles",      Text(str(ml.get("learning_cycles", "—")), style="bright_cyan"))
    st.add_row("samples_collected",    Text(str(ml.get("samples_collected", "—")), style="bright_cyan"))
    st.add_row("shadow_trades",        Text(str(ml.get("shadow_trades", "—")), style="bright_cyan"))
    st.add_row("evaluated_decisions",  Text(str(ml.get("evaluated_decisions", "—")), style="white"))
    st.add_row("learning_health",      Text(lh, style=lh_style))

    mk = ml.get("market_learning") or {}
    if isinstance(mk, dict):
        st.add_row("breakout_ok",   str(mk.get("breakout_success_rate", "—")))
        st.add_row("reversal_p",    str(mk.get("reversal_probability", "—")))
        st.add_row("tp_ext_win",    str(mk.get("tp_extension_win_rate", "—")))
        st.add_row("hold_eff",      str(mk.get("avg_hold_efficiency", "—")))
        st.add_row("best_regime",   str(mk.get("best_regime", "—"))[:20])

    cf = ml.get("confidence") or {}
    if isinstance(cf, dict):
        st.add_row("conf_regime",   str(cf.get("regime", "—")))
        st.add_row("conf_exit",     str(cf.get("exit", "—")))
        st.add_row("conf_cont",     str(cf.get("continuation", "—")))

    cmp_tbl = Table(
        show_header=True, header_style="bold dim", box=box.SIMPLE_HEAD,
        padding=(0, 0), expand=True,
    )
    cmp_tbl.add_column("Pair", style="bright_cyan", max_width=10, no_wrap=True)
    cmp_tbl.add_column("LIVE", max_width=12, no_wrap=True)
    cmp_tbl.add_column("ML", max_width=14, no_wrap=True)
    cmp_tbl.add_column("Result", max_width=28, overflow="ellipsis")

    for row in (ml.get("live_comparison") or [])[:8]:
        if not isinstance(row, dict):
            continue
        res = str(row.get("result", "—"))
        res_style = "bright_green" if "win" in res.lower() else "bright_red" if "loss" in res.lower() else "dim"
        cmp_tbl.add_row(
            str(row.get("pair", "—"))[:10],
            str(row.get("live", "—"))[:12],
            str(row.get("shadow", "—"))[:14],
            Text(res[:80], style=res_style),
        )
    if not (ml.get("live_comparison") or []):
        cmp_tbl.add_row("—", "—", "—", Text("no comparisons yet", style="dim"))

    body = Group(
        Text("Model status", style="bold bright_white"),
        st,
        Text(""),
        Text("Live vs Shadow", style="bold bright_white"),
        cmp_tbl,
    )

    return Panel(
        body,
        title="[bold bright_magenta]🤖 ML Shadow Engine[/]",
        border_style="bright_magenta",
        box=box.ROUNDED,
        padding=(0, 1),
    )
