"""Sector Rotation forensic — trade performance grouped by sector."""

from __future__ import annotations

import time
from typing import Any

from core.sector_map import SECTORS, resolve_sector
from core.sector_rotation import _sector_trade_metrics


def run_sector_performance_audit(
    trades: list[dict[str, Any]],
    *,
    min_trades_for_proof: int = 100,
) -> dict[str, Any]:
    rows = _sector_trade_metrics(trades)
    n_total = len(trades or [])
    strongest = rows[0] if rows else None
    weakest = rows[-1] if rows else None
    by_pf = sorted(rows, key=lambda x: float(x.get("profit_factor") or 0), reverse=True)
    return {
        "generated_at": time.time(),
        "trade_count": n_total,
        "min_trades_for_proof": min_trades_for_proof,
        "proof_ready": n_total >= min_trades_for_proof,
        "sectors": rows,
        "strongest": strongest,
        "weakest": weakest,
        "by_profit_factor": by_pf,
        "by_win_rate": sorted(rows, key=lambda x: float(x.get("win_rate") or 0), reverse=True),
    }


def render_sector_forensic_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Sector Performance Audit",
        "",
        f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(report.get('generated_at') or time.time()))}",
        f"Trades in scope: **{report.get('trade_count', 0)}**",
        f"Proof threshold: **{report.get('min_trades_for_proof', 100)}** trades",
        f"Proof ready: **{'YES' if report.get('proof_ready') else 'NO — collect more data'}**",
        "",
        "## Sector Performance",
        "",
        "| Sector | n | WR% | PF | Net PnL | Exp% |",
        "|--------|---|-----|-----|---------|------|",
    ]
    for r in report.get("sectors") or []:
        lines.append(
            f"| {r.get('sector')} | {r.get('n')} | {r.get('win_rate')} | {r.get('profit_factor')} | "
            f"{r.get('net_pnl_quote')} | {r.get('expectancy_pct')} |"
        )
    lines.extend(["", "## Strongest sector (PF)", ""])
    s = report.get("strongest")
    if s:
        lines.append(
            f"- **{s.get('sector')}** — n={s.get('n')} WR={s.get('win_rate')}% PF={s.get('profit_factor')}"
        )
    else:
        lines.append("- (no data)")
    lines.extend(["", "## Weakest sector (PF)", ""])
    w = report.get("weakest")
    if w:
        lines.append(
            f"- **{w.get('sector')}** — n={w.get('n')} WR={w.get('win_rate')}% PF={w.get('profit_factor')}"
        )
    else:
        lines.append("- (no data)")
    lines.extend(
        [
            "",
            "## Observer mode note",
            "",
            "Sector strength does **not** filter entries. Use this report to decide if sector",
            "rotation has predictive edge before enabling Phase 3 adaptive weighting.",
            "",
        ]
    )
    return "\n".join(lines)
