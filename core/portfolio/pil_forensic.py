"""PIL Phases 3-6 — historical analysis, replay simulation, GO/NO-GO."""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

from core.portfolio.pil_cascade import (
    _closed_ts,
    _is_hard_stop,
    _load_closed_trades,
    detect_sl_cluster_events,
)
from core.portfolio.pil_clusters import build_clusters
from core.portfolio.pil_sectors import classify_sector, sector_exposure_rows

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _fmt_ts(ts: float) -> str:
    if ts <= 0:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def analyze_cluster_loss_events(
    trades: list[dict[str, Any]],
    *,
    top_n: int = 20,
) -> list[dict[str, Any]]:
    """Phase 3 — cluster loss events from trade history."""
    events = detect_sl_cluster_events(trades, window_s=900, min_count=3)
    enriched: list[dict[str, Any]] = []
    for ev in events[:top_n]:
        pairs = list(ev.get("pairs") or [])
        sectors: dict[str, int] = defaultdict(int)
        for p in pairs:
            sectors[classify_sector(p)] += 1
        dom = max(sectors, key=sectors.get) if sectors else "OTHER"
        enriched.append(
            {
                **ev,
                "start_time": _fmt_ts(float(ev.get("start_ts") or 0)),
                "dominant_sector": dom,
                "sector_mix": dict(sectors),
            }
        )
    return enriched


def _trade_pnl(t: dict[str, Any]) -> float:
    return _f(t.get("realized_pnl_quote") or t.get("pnl_quote"))


def _simulate_cluster_cap(
    trades: list[dict[str, Any]],
    *,
    max_per_cluster: int | None,
    mode_name: str,
) -> dict[str, Any]:
    """
    Phase 4 — chronological replay with cluster cap at entry time.

    Cluster proxy: greedy sector+L1 grouping at simulated book state.
    """
    book: list[dict[str, Any]] = []
    taken: list[dict[str, Any]] = []
    skipped = 0
    pnl = 0.0
    wins = 0
    losses = 0
    hard_stops = 0
    peak = 0.0
    max_dd = 0.0
    equity = 0.0

    # Sort by open time
    ordered = sorted(trades, key=lambda t: _f(t.get("opened_at"), _closed_ts(t)))

    for t in ordered:
        pair = str(t.get("pair") or "")
        if not pair:
            continue
        opened = _f(t.get("opened_at"), _closed_ts(t))
        if opened <= 0:
            continue

        if max_per_cluster is not None:
            clusters = build_clusters(book)
            projected = 1
            from core.portfolio.pil_clusters import _pair_corr

            for cl in clusters.get("clusters") or []:
                if any(_pair_corr(pair, p) >= 0.72 for p in cl.get("pairs") or []):
                    projected = int(cl.get("size") or 0) + 1
                    break
            if projected > max_per_cluster:
                skipped += 1
                continue

        pnl_t = _trade_pnl(t)
        taken.append(t)
        book.append({"pair": pair, "qty": 1, "entry_price": 1, "current_price": 1})
        # Remove closed position from book at close time (simplified: pop after trade)
        book = [b for b in book if b.get("pair") != pair] if len(book) > 20 else book[-19:]

        pnl += pnl_t
        equity = pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        if pnl_t > 0:
            wins += 1
        elif pnl_t < 0:
            losses += 1
        if _is_hard_stop(str(t.get("exit_reason") or "")):
            hard_stops += 1

    n = len(taken)
    wr = wins / n * 100.0 if n else 0.0
    gross_win = sum(_trade_pnl(t) for t in taken if _trade_pnl(t) > 0)
    gross_loss = abs(sum(_trade_pnl(t) for t in taken if _trade_pnl(t) < 0))
    pf = gross_win / gross_loss if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)
    return {
        "mode": mode_name,
        "max_per_cluster": max_per_cluster,
        "trades_taken": n,
        "trades_skipped": skipped,
        "net_pnl_quote": round(pnl, 2),
        "win_rate_pct": round(wr, 2),
        "profit_factor": round(pf, 3),
        "max_drawdown_quote": round(max_dd, 2),
        "hard_stop_count": hard_stops,
    }


def _simulate_cluster_weighted(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """MODE D — scale PnL down when cluster concentration at entry is high."""
    book: list[dict[str, Any]] = []
    taken: list[dict[str, Any]] = []
    pnl = 0.0
    wins = losses = hard_stops = 0
    peak = max_dd = equity = 0.0
    ordered = sorted(trades, key=lambda t: _f(t.get("opened_at"), _closed_ts(t)))
    from core.portfolio.pil_clusters import _pair_corr

    for t in ordered:
        pair = str(t.get("pair") or "")
        if not pair:
            continue
        clusters = build_clusters(book)
        cluster_size = 1
        for cl in clusters.get("clusters") or []:
            if any(_pair_corr(pair, p) >= 0.72 for p in cl.get("pairs") or []):
                cluster_size = int(cl.get("size") or 0) + 1
                break
        mult = 1.0 if cluster_size <= 1 else max(0.35, 1.0 - 0.2 * (cluster_size - 1))
        pnl_t = _trade_pnl(t) * mult
        taken.append(t)
        book.append({"pair": pair, "qty": 1, "entry_price": 1, "current_price": 1})
        if len(book) > 25:
            book = book[-20:]
        pnl += pnl_t
        equity = pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        if pnl_t > 0:
            wins += 1
        elif pnl_t < 0:
            losses += 1
        if _is_hard_stop(str(t.get("exit_reason") or "")):
            hard_stops += 1
    n = len(taken)
    wr = wins / n * 100.0 if n else 0.0
    gross_win = sum(max(0, _trade_pnl(t)) for t in taken)
    gross_loss = abs(sum(min(0, _trade_pnl(t)) for t in taken))
    pf = gross_win / gross_loss if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)
    return {
        "mode": "CLUSTER_RISK_WEIGHTED",
        "max_per_cluster": None,
        "trades_taken": n,
        "trades_skipped": 0,
        "net_pnl_quote": round(pnl, 2),
        "win_rate_pct": round(wr, 2),
        "profit_factor": round(pf, 3),
        "max_drawdown_quote": round(max_dd, 2),
        "hard_stop_count": hard_stops,
    }


def simulate_circuit_breaker(
    trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """Phase 5 — pause entry after SL clusters."""
    ordered = sorted(trades, key=lambda t: _f(t.get("opened_at"), _closed_ts(t)))
    pause_until = 0.0
    paused_entries = 0
    saved_pnl = 0.0
    missed_pnl = 0.0
    triggers = 0

    stops_by_time = [
        (_closed_ts(t), str(t.get("pair") or ""))
        for t in trades
        if _is_hard_stop(str(t.get("exit_reason") or "")) and _closed_ts(t) > 0
    ]
    stops_by_time.sort()

    for t in ordered:
        opened = _f(t.get("opened_at"), _closed_ts(t))
        if opened <= 0:
            continue
        # Check if pause active
        if opened < pause_until:
            paused_entries += 1
            missed_pnl += _trade_pnl(t)
            continue
        pnl_t = _trade_pnl(t)
        # After taking trade, check if this close triggers pause for future entries
        closed = _closed_ts(t)
        if _is_hard_stop(str(t.get("exit_reason") or "")):
            # Rule 1: 3 hard stops in 15m → pause 45m
            recent_15 = sum(1 for ts, _ in stops_by_time if closed - 900 <= ts <= closed)
            recent_60 = sum(1 for ts, _ in stops_by_time if closed - 3600 <= ts <= closed)
            if recent_15 >= 3:
                pause_until = max(pause_until, closed + 45 * 60)
                triggers += 1
            elif recent_60 >= 5:
                pause_until = max(pause_until, closed + 120 * 60)
                triggers += 1
        if pnl_t < 0 and opened < pause_until:
            saved_pnl += abs(pnl_t)

    return {
        "pause_triggers": triggers,
        "entries_paused": paused_entries,
        "missed_pnl_quote": round(missed_pnl, 2),
        "estimated_saved_pnl_quote": round(saved_pnl, 2),
        "opportunity_cost_quote": round(missed_pnl, 2),
    }


def build_go_no_go_report(
    trades: list[dict[str, Any]],
    *,
    replay_results: list[dict[str, Any]],
    cascade_events: list[dict[str, Any]],
    circuit_sim: dict[str, Any],
) -> dict[str, Any]:
    """Phase 6 — structured answers."""
    total_loss = sum(_trade_pnl(t) for t in trades if _trade_pnl(t) < 0)
    cluster_loss = sum(float(ev.get("total_pnl_quote") or 0) for ev in cascade_events)
    cluster_pct = abs(cluster_loss / total_loss * 100.0) if total_loss < 0 else 0.0

    current = next((r for r in replay_results if r.get("mode") == "CURRENT"), {})
    cap2 = next((r for r in replay_results if r.get("max_per_cluster") == 2), {})
    cap3 = next((r for r in replay_results if r.get("max_per_cluster") == 3), {})

    pf_improved_2 = _f(cap2.get("profit_factor")) > _f(current.get("profit_factor"))
    pf_improved_3 = _f(cap3.get("profit_factor")) > _f(current.get("profit_factor"))
    cb_helps = _f(circuit_sim.get("estimated_saved_pnl_quote")) > abs(
        _f(circuit_sim.get("opportunity_cost_quote"))
    )

    cascade_exists = len(cascade_events) >= 1
    recommend_enforcement = (
        cascade_exists
        and cluster_pct >= 15.0
        and (pf_improved_2 or pf_improved_3 or cb_helps)
    )

    return {
        "cascade_exists": cascade_exists,
        "cascade_event_count": len(cascade_events),
        "cluster_loss_pct_of_total_losses": round(cluster_pct, 2),
        "cluster_cap_improves_pf_2": pf_improved_2,
        "cluster_cap_improves_pf_3": pf_improved_3,
        "circuit_breaker_net_positive": cb_helps,
        "recommend_enforcement": recommend_enforcement,
        "recommendation": "GO_SHADOW_ENFORCEMENT_TRIAL" if recommend_enforcement else "STAY_OBSERVER_ONLY",
        "notes": [
            "Enforcement must remain OFF until operator approves after reviewing this report.",
            "Replay uses cluster proxy from correlation/sector — not tick-perfect historical correlation.",
        ],
    }


def run_full_forensic_audit(*, trades_path: str | None = None) -> dict[str, Any]:
    path = trades_path or os.path.join(_REPO, "data", "trades.jsonl")
    trades = _load_closed_trades(path)
    cascade_events = analyze_cluster_loss_events(trades)
    replay = [
        _simulate_cluster_cap(trades, max_per_cluster=None, mode_name="CURRENT"),
        _simulate_cluster_cap(trades, max_per_cluster=2, mode_name="MAX_2_PER_CLUSTER"),
        _simulate_cluster_cap(trades, max_per_cluster=3, mode_name="MAX_3_PER_CLUSTER"),
        _simulate_cluster_weighted(trades),
    ]
    circuit = simulate_circuit_breaker(trades)
    go = build_go_no_go_report(trades, replay_results=replay, cascade_events=cascade_events, circuit_sim=circuit)

    # Sector breakdown on losses
    loss_by_sector: dict[str, float] = defaultdict(float)
    for t in trades:
        p = _trade_pnl(t)
        if p < 0:
            loss_by_sector[classify_sector(str(t.get("pair") or ""))] += p

    return {
        "generated_at": time.time(),
        "trade_count": len(trades),
        "cascade_events_top20": cascade_events,
        "sector_loss_breakdown": dict(loss_by_sector),
        "replay_simulation": replay,
        "circuit_breaker_simulation": circuit,
        "go_no_go": go,
    }


def render_forensic_markdown(report: dict[str, Any]) -> str:
    """Render PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md content."""
    go = report.get("go_no_go") or {}
    lines = [
        "# Portfolio Intelligence Forensic Audit",
        "",
        f"Generated: {_fmt_ts(float(report.get('generated_at') or 0))}",
        f"Trades analyzed: {report.get('trade_count', 0)}",
        "",
        "## Executive Summary",
        "",
        f"- **Correlation cascade detected:** {'YES' if go.get('cascade_exists') else 'NO'} ({go.get('cascade_event_count', 0)} events)",
        f"- **Cluster losses as % of total losses:** {go.get('cluster_loss_pct_of_total_losses', 0)}%",
        f"- **Recommendation:** `{go.get('recommendation', 'STAY_OBSERVER_ONLY')}`",
        f"- **Enforcement auto-enable:** {'NOT YET' if not go.get('recommend_enforcement') else 'CANDIDATE — operator approval required'}",
        "",
        "## Correlation / Cascade Analysis",
        "",
    ]
    events = report.get("cascade_events_top20") or []
    if not events:
        lines.append("_No SL cluster events (≥3 hard stops in 15m) found in trade history._")
    else:
        lines.append("| Time | Stops | Pairs | PnL | Dominant sector |")
        lines.append("|------|-------|-------|-----|-----------------|")
        for ev in events[:20]:
            pairs = ", ".join((ev.get("pairs") or [])[:5])
            if len(ev.get("pairs") or []) > 5:
                pairs += "…"
            lines.append(
                f"| {ev.get('start_time', '—')} | {ev.get('count', 0)} | {pairs} | "
                f"{ev.get('total_pnl_quote', 0)} | {ev.get('dominant_sector', '—')} |"
            )

    lines.extend(["", "## Sector Loss Breakdown", ""])
    sbd = report.get("sector_loss_breakdown") or {}
    if sbd:
        for sec, pnl in sorted(sbd.items(), key=lambda x: x[1]):
            lines.append(f"- **{sec}:** {pnl:.2f} USDT")
    else:
        lines.append("_No loss data._")

    lines.extend(["", "## Replay Simulation (Phase 4)", ""])
    lines.append("| Mode | Trades | Skipped | Net PnL | WR% | PF | Max DD | Hard stops |")
    lines.append("|------|--------|---------|---------|-----|-----|--------|------------|")
    for r in report.get("replay_simulation") or []:
        lines.append(
            f"| {r.get('mode')} | {r.get('trades_taken')} | {r.get('trades_skipped')} | "
            f"{r.get('net_pnl_quote')} | {r.get('win_rate_pct')} | {r.get('profit_factor')} | "
            f"{r.get('max_drawdown_quote')} | {r.get('hard_stop_count')} |"
        )

    cb = report.get("circuit_breaker_simulation") or {}
    lines.extend(
        [
            "",
            "## Circuit Breaker Simulation (Phase 5)",
            "",
            f"- Pause triggers: {cb.get('pause_triggers', 0)}",
            f"- Entries paused: {cb.get('entries_paused', 0)}",
            f"- Missed PnL (opportunity cost): {cb.get('opportunity_cost_quote', 0)} USDT",
            f"- Estimated saved PnL: {cb.get('estimated_saved_pnl_quote', 0)} USDT",
            "",
            "## GO / NO-GO (Phase 6)",
            "",
            f"1. Cascade exists? **{'Yes' if go.get('cascade_exists') else 'No'}**",
            f"2. Cluster loss % of total losses: **{go.get('cluster_loss_pct_of_total_losses')}%**",
            f"3. Max-2 cluster cap improves PF? **{'Yes' if go.get('cluster_cap_improves_pf_2') else 'No'}**",
            f"4. Max-3 cluster cap improves PF? **{'Yes' if go.get('cluster_cap_improves_pf_3') else 'No'}**",
            f"5. Circuit breaker net positive? **{'Yes' if go.get('circuit_breaker_net_positive') else 'No'}**",
            "",
            "## Recommended Enforcement Rules (NOT ACTIVE)",
            "",
            "These rules are **simulation-derived only**. `PIL_ENFORCEMENT_ENABLED=0` must remain until operator sign-off.",
            "",
            "1. **Cluster cap:** max 2-3 positions per correlation cluster",
            "2. **Circuit breaker:** 3 hard stops in 15m → pause entries 45m; 5 in 60m → pause 2h",
            "3. **Sector cap:** caution above 35% notional per sector; shadow flag above 45%",
            "",
            "## Operational Status",
            "",
            "- Phase 1: PIL Observer — `PIL_OBSERVER_ENABLED=1` (read-only)",
            "- Phase 2: Shadow recommendations — `PIL_SHADOW_RECOMMENDATIONS_ENABLED=1` (log only)",
            "- Phase 3-6: This report — run `python scripts/pil_forensic_audit.py` after material trade sample",
            "",
        ]
    )
    for note in go.get("notes") or []:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)
