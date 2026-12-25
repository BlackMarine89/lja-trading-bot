#!/usr/bin/env python3
"""
Entry + Exit forensic audit for the current settings epoch (post-reset batch).

Scopes trades to the active audit epoch (trade_audit_epoch.json skip counter).
Writes:
  ENTRY_EXIT_FORENSIC_AUDIT.md
  data/ops/entry_exit_forensic_latest.json

Usage:
  .venv/bin/python scripts/entry_exit_forensic_audit.py
  .venv/bin/python scripts/entry_exit_forensic_audit.py --complete-epoch
"""

from __future__ import annotations

import json
import statistics as st
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.analytics.edge_longevity_monitor import max_drawdown_pct, trade_metrics
from core.analytics.trade_audit_epoch import (
    complete_audit_cycle,
    load_epoch_state,
    slice_epoch_trades,
)
from core.execution.exit_failure_classifier import classify_trade_outcome
from core.persistence.trade_history_json import load_trade_history_json

OUT_MD = REPO / "laporan" / "01_entry_exit" / "ENTRY_EXIT_FORENSIC_AUDIT.md"
OUT_JSON = REPO / "data" / "ops" / "entry_exit_forensic_latest.json"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def _enrich(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    jsonl = {
        str(r.get("trade_id") or ""): r
        for r in _load_jsonl(REPO / "data" / "trades.jsonl")
        if r.get("trade_id")
    }
    out: list[dict[str, Any]] = []
    for t in trades:
        j = jsonl.get(str(t.get("trade_id") or ""), {})
        row = {**t}
        for k in (
            "final_score",
            "ml_confidence",
            "signal_score",
            "sl_pct",
            "atr_pct",
            "vol_ratio",
            "rsi_at_entry",
            "adx_at_entry",
            "regime_strength",
            "rebound_score",
            "mfe_pct",
            "mae_pct",
            "hold_quality",
            "trade_outcome_class",
            "system_failure_reason",
            "fee_total_quote",
            "pnl_gross_quote",
        ):
            if row.get(k) in (None, "", 0, 0.0) and k in j:
                row[k] = j.get(k)
        out.append(row)
    return out


def _pf(trades: list[dict[str, Any]]) -> float:
    m = trade_metrics(trades)
    p = m["pf"]
    return 99.0 if p == float("inf") else round(float(p), 3)


def _block(trades: list[dict[str, Any]], label: str) -> dict[str, Any]:
    m = trade_metrics(trades)
    holds = [_f(t.get("duration_minutes")) for t in trades if _f(t.get("duration_minutes")) > 0]
    return {
        "label": label,
        "n": m["n"],
        "wr": round(m["wr"], 2),
        "pf": _pf(trades),
        "exp_pct": round(m["expectancy_pct"], 4),
        "pnl_quote": round(m["pnl_quote"], 2),
        "wins": m["wins"],
        "losses": m["losses"],
        "avg_win_pct": round(m["avg_win_pct"], 4),
        "avg_loss_pct": round(m["avg_loss_pct"], 4),
        "hold_med_min": round(st.median(holds), 1) if holds else 0,
    }


def _strategy_rows(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        buckets[str(t.get("strategy") or "unknown").upper()].append(t)
    rows = []
    for s, chunk in sorted(buckets.items(), key=lambda x: -len(x[1])):
        rows.append({**_block(chunk, s), "strategy": s})
    return rows


def _regime_rows(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        buckets[str(t.get("regime") or "unknown").upper()].append(t)
    return [{**_block(chunk, r), "regime": r} for r, chunk in sorted(buckets.items(), key=lambda x: -len(x[1]))]


def _exit_rows(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        buckets[str(t.get("exit_reason") or "unknown").upper()].append(t)
    rows = []
    for er, chunk in sorted(buckets.items(), key=lambda x: -len(x[1])):
        mfe = [_f(t.get("mfe_pct")) for t in chunk if _f(t.get("mfe_pct")) != 0]
        rows.append(
            {
                **_block(chunk, er),
                "exit_reason": er,
                "avg_mfe_pct": round(st.mean(mfe), 3) if mfe else 0,
                "pnl_share_pct": round(
                    sum(_f(t.get("pnl_quote")) for t in chunk)
                    / (sum(_f(t.get("pnl_quote")) for t in trades) or 1)
                    * 100,
                    1,
                ),
            }
        )
    return rows


def _entry_feature_compare(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    feats = ["final_score", "signal_score", "ml_confidence", "sl_pct", "atr_pct", "rebound_score"]
    wins = [t for t in trades if str(t.get("result")).lower() == "win"]
    losses = [t for t in trades if str(t.get("result")).lower() == "loss"]
    rows = []
    for f in feats:
        wv = [_f(t.get(f)) for t in wins if _f(t.get(f)) != 0]
        lv = [_f(t.get(f)) for t in losses if _f(t.get(f)) != 0]
        if len(wv) < 5 or len(lv) < 5:
            continue
        rows.append(
            {
                "feature": f,
                "win_mean": round(st.mean(wv), 4),
                "loss_mean": round(st.mean(lv), 4),
                "delta": round(st.mean(wv) - st.mean(lv), 4),
            }
        )
    return rows


def _consensus_reject_summary() -> dict[str, Any]:
    try:
        from core.intelligence.consensus_rejection_forensic import read_recent_forensic, reject_reason_summary

        rows = read_recent_forensic(limit=500)
        return {"n_rows": len(rows), "summary": reject_reason_summary(rows)}
    except Exception as exc:
        return {"error": str(exc)[:200]}


def _load_exit_analytics() -> dict[str, Any]:
    p = REPO / "data" / "exit_analytics.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_entry_edge() -> dict[str, Any]:
    p = REPO / "data" / "analytics" / "entry_feature_edge.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _sl_forensics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    sl = [
        t
        for t in trades
        if "STOP" in str(t.get("exit_reason") or "").upper()
        and "PROFIT" not in str(t.get("exit_reason") or "").upper()
    ]
    mfe = [_f(t.get("mfe_pct")) for t in sl if _f(t.get("mfe_pct")) != 0]
    hq = Counter(str(t.get("hold_quality") or "unknown") for t in sl)
    return {
        "count": len(sl),
        "pnl_quote": round(sum(_f(t.get("pnl_quote")) for t in sl), 2),
        "top_pairs": Counter(str(t.get("pair")) for t in sl).most_common(8),
        "top_strategies": Counter(str(t.get("strategy")).upper() for t in sl).most_common(5),
        "avg_mfe_before_sl": round(st.mean(mfe), 3) if mfe else 0,
        "hold_quality": dict(hq),
        "system_failure": sum(
            1 for t in sl if classify_trade_outcome(t).get("trade_outcome_class") == "system_failure"
        ),
    }


def _go_verdict(entry: dict[str, Any], exit_: dict[str, Any], overall: dict[str, Any]) -> dict[str, Any]:
    issues = []
    recs = []
    if overall["pf"] < 1.0:
        issues.append("Profit factor < 1.0 pada batch ini")
    if overall["wr"] < 45:
        issues.append(f"Win rate rendah ({overall['wr']}%)")
    inv = [x for x in (entry.get("feature_edge") or {}).get("numeric", []) if x.get("edge") == "inverted"]
    if inv:
        issues.append(f"Entry feature terbalik: {', '.join(x['feature'] for x in inv)}")
    top_leak = (exit_.get("exit_reason_ranking") or [{}])[0]
    if _f(top_leak.get("profit_leakage_pct")) >= 80:
        issues.append(f"Exit leakage tinggi pada {top_leak.get('exit_reason')}")
    if overall["hard_stop_count"] >= 25:
        issues.append(f"Hard stop count tinggi ({overall['hard_stop_count']})")

    if inv:
        recs.append("Review bobot final_score — saat ini inverted vs outcome")
    if _f(top_leak.get("profit_leakage_pct")) >= 80:
        recs.append(f"Tuning exit {top_leak.get('exit_reason')} — leakage {top_leak.get('profit_leakage_pct')}%")
    cc = next((r for r in entry.get("strategy_rows", []) if r.get("strategy") == "CONSENSUS_CONT"), None)
    if cc and cc.get("pf", 1) < 0.8:
        recs.append("CONSENSUS_CONT underperform — pertahankan gate/stress filter")
    recs.append("PIL enforcement tetap OFF — gunakan shadow recommendations")

    return {
        "issues": issues,
        "recommendations": recs,
        "entry_quality_ok": len(inv) == 0,
        "exit_efficiency_ok": _f((exit_.get("summary") or {}).get("profit_leakage_pct")) < 50,
        "batch_profitable": overall["pnl_quote"] >= 0,
    }


def render_markdown(report: dict[str, Any]) -> str:
    o = report["overall"]
    entry = report["entry"]
    exit_ = report["exit"]
    go = report["go_no_go"]
    lines = [
        "# Entry & Exit Forensic Audit",
        "",
        f"Generated: {report['generated_at_str']}",
        f"Scope: **{report['scope_label']}** — {o['n']} closed trades",
        f"Period: {report['period_start']} → {report['period_end']}",
        "",
        "## Executive Summary",
        "",
        f"| Metric | Value |",
        f"|--------|-------|",
        f"| Net PnL | **{o['pnl_quote']} USDT** |",
        f"| Win rate | {o['wr']}% |",
        f"| Profit factor | {o['pf']} |",
        f"| Expectancy | {o['exp_pct']}% / trade |",
        f"| Max drawdown | {o['max_dd_pct']}% |",
        f"| Hard stops | {o['hard_stop_count']} |",
        "",
        "### GO / NO-GO",
        "",
    ]
    for issue in go.get("issues") or []:
        lines.append(f"- ⚠️ {issue}")
    if not go.get("issues"):
        lines.append("- ✅ Tidak ada red flag struktural mayor pada batch ini")
    lines.extend(["", "**Rekomendasi (belum auto-enforce):**", ""])
    for r in go.get("recommendations") or []:
        lines.append(f"- {r}")

    lines.extend(["", "---", "", "## ENTRY Forensic", ""])
    lines.extend(["### Performance by strategy", "", "| Strategy | n | WR% | PF | PnL | Exp% |", "|----------|---|-----|-----|-----|------|"])
    for r in entry.get("strategy_rows") or []:
        lines.append(
            f"| {r['strategy']} | {r['n']} | {r['wr']} | {r['pf']} | {r['pnl_quote']} | {r['exp_pct']} |"
        )
    lines.extend(["", "### Performance by regime", "", "| Regime | n | WR% | PF | PnL |", "|--------|---|-----|-----|-----|"])
    for r in entry.get("regime_rows") or []:
        lines.append(f"| {r['regime']} | {r['n']} | {r['wr']} | {r['pf']} | {r['pnl_quote']} |")

    lines.extend(["", "### Entry feature edge (ml_trade_learning)", ""])
    edge = entry.get("feature_edge") or {}
    lines.append(f"Base win rate: **{edge.get('base_win_rate', '—')}%** ({edge.get('n_trades', 0)} trades)")
    if edge.get("numeric"):
        lines.append("")
        lines.append("| Feature | AUC | Edge | Win med | Loss med |")
        lines.append("|---------|-----|------|---------|----------|")
        for a in edge["numeric"]:
            lines.append(
                f"| {a.get('feature')} | {a.get('auc', 0):.3f} | {a.get('edge')} | "
                f"{a.get('win_med', 0):.3f} | {a.get('loss_med', 0):.3f} |"
            )

    lines.extend(["", "### Win vs loss entry features (closed trades)", ""])
    for r in entry.get("feature_compare") or []:
        lines.append(
            f"- **{r['feature']}**: win={r['win_mean']} loss={r['loss_mean']} (Δ {r['delta']:+.4f})"
        )

    cr = entry.get("consensus_rejects") or {}
    summary = cr.get("summary") or {}
    if summary:
        lines.extend(["", "### Consensus rejection funnel (recent)", ""])
        if isinstance(summary, dict):
            for reason, count in list(summary.items())[:12]:
                lines.append(f"- {reason}: **{count}**")
        elif isinstance(summary, list):
            for row in summary[:12]:
                lines.append(f"- {row.get('reason', row)}: **{row.get('count', 0)}**")

    lines.extend(["", "---", "", "## EXIT Forensic", ""])
    exs = exit_.get("summary") or {}
    if exs:
        lines.extend(
            [
                "### Path-based exit efficiency (MFE/MAE replay)",
                "",
                f"| Metric | Value |",
                f"|--------|-------|",
                f"| Trades with path | {exs.get('paths_ok', 0)} / {exs.get('trade_count', 0)} |",
                f"| Avg MFE | {exs.get('avg_mfe_pct')}% |",
                f"| Avg MAE | {exs.get('avg_mae_pct')}% |",
                f"| Avg capture ratio | {exs.get('avg_capture_ratio')} |",
                f"| Profit leakage | **{exs.get('profit_leakage_pct')}%** |",
                f"| Runner loss >2% | {exs.get('runner_loss_rate_2pct')}% |",
                "",
            ]
        )

    lines.extend(["### Exit reason breakdown (full batch)", "", "| Exit | n | WR% | PF | PnL | Avg MFE |", "|------|---|-----|-----|-----|---------|"])
    for r in exit_.get("exit_rows") or []:
        lines.append(
            f"| {r['exit_reason']} | {r['n']} | {r['wr']} | {r['pf']} | {r['pnl_quote']} | {r.get('avg_mfe_pct', 0)} |"
        )

    sl = exit_.get("sl_forensics") or {}
    lines.extend(
        [
            "",
            "### Hard stop / SL forensics",
            "",
            f"- SL count: **{sl.get('count', 0)}**",
            f"- SL total PnL: **{sl.get('pnl_quote', 0)} USDT**",
            f"- Avg MFE before SL: {sl.get('avg_mfe_before_sl', 0)}%",
            f"- System failure classified: {sl.get('system_failure', 0)}",
            "",
        ]
    )
    if sl.get("top_pairs"):
        lines.append("Top SL pairs: " + ", ".join(f"{p}({c})" for p, c in sl["top_pairs"]))

    pw = exit_.get("profit_watch_audit") or {}
    if pw:
        lines.extend(
            [
                "",
                "### Profit-watch audit",
                "",
                f"- n={pw.get('n')} avg_capture={pw.get('avg_capture_ratio')} "
                f"trigger_too_fast={pw.get('trigger_too_fast_signal')} "
                f"retrace_too_tight={pw.get('retrace_too_tight_signal')}",
            ]
        )

    rank = exit_.get("exit_reason_ranking") or []
    if rank:
        lines.extend(["", "### Top exit leakage (path replay)", "", "| Exit | n | Leakage% | Capture |", "|------|---|----------|---------|"])
        for r in rank[:6]:
            lines.append(
                f"| {r.get('exit_reason')} | {r.get('n')} | {r.get('profit_leakage_pct')} | {r.get('avg_capture_ratio')} |"
            )

    lines.extend(
        [
            "",
            "## Operational notes",
            "",
            "- Audit ini **read-only** — tidak mengubah live trading.",
            "- `PIL_ENFORCEMENT_ENABLED=0` — portfolio layer tetap observasi.",
            "- Regenerasi: `.venv/bin/python scripts/entry_exit_forensic_audit.py`",
            "- Exit path replay: `.venv/bin/python scripts/mfe_mae_audit.py` (gunakan `--no-fetch` jika cache fresh)",
            "",
        ]
    )
    return "\n".join(lines)


def run_audit(*, complete_epoch: bool = False) -> dict[str, Any]:
    state = load_epoch_state()
    all_trades = load_trade_history_json()
    scoped = slice_epoch_trades(all_trades, state)
    trades = _enrich(scoped)

    cap = 101.0
    try:
        cap = _f(json.loads((REPO / "capital.json").read_text()).get("initial_capital"), 101.0)
    except Exception:
        pass

    overall_block = _block(trades, "epoch")
    dd = max_drawdown_pct(trades, initial_capital=cap)
    hard_stops = sum(
        1
        for t in trades
        if "HARD" in str(t.get("exit_reason") or "").upper()
        or str(t.get("exit_reason") or "").upper() in ("STOP LOSS", "HARD_STOP_LOSS")
    )

    exit_analytics = _load_exit_analytics()
    entry_edge = _load_entry_edge()

    report: dict[str, Any] = {
        "generated_at": time.time(),
        "generated_at_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scope_label": f"Epoch {state.get('epoch', 1)} (current settings)",
        "period_start": trades[0].get("closed_at_str") if trades else "—",
        "period_end": trades[-1].get("closed_at_str") if trades else "—",
        "epoch_state": state,
        "overall": {
            **overall_block,
            "max_dd_pct": round(dd["max_dd_pct"], 2),
            "hard_stop_count": hard_stops,
        },
        "entry": {
            "strategy_rows": _strategy_rows(trades),
            "regime_rows": _regime_rows(trades),
            "feature_compare": _entry_feature_compare(trades),
            "feature_edge": entry_edge,
            "consensus_rejects": _consensus_reject_summary(),
        },
        "exit": {
            "summary": exit_analytics.get("summary") or {},
            "exit_rows": _exit_rows(trades),
            "sl_forensics": _sl_forensics(trades),
            "profit_watch_audit": exit_analytics.get("profit_watch_audit") or {},
            "exit_reason_ranking": exit_analytics.get("exit_reason_ranking") or [],
            "config_recommendation": exit_analytics.get("config_recommendation") or {},
        },
    }
    report["go_no_go"] = _go_verdict(report["entry"], report["exit"], report["overall"])

    if complete_epoch and len(trades) >= 50:
        report["epoch_completed"] = complete_audit_cycle(
            total_trades_loaded=len(all_trades),
            epoch_metrics=report["overall"],
            note="entry_exit_forensic_audit.py",
        )

    return report


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Entry + Exit forensic audit")
    ap.add_argument("--complete-epoch", action="store_true", help="Archive epoch after audit")
    ap.add_argument("--out", default=str(OUT_MD))
    ap.add_argument("--json", default=str(OUT_JSON))
    args = ap.parse_args()

    report = run_audit(complete_epoch=args.complete_epoch)
    md = render_markdown(report)
    Path(args.out).write_text(md, encoding="utf-8")
    Path(args.json).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"Wrote {args.out}")
    print(f"Wrote {args.json}")
    o = report["overall"]
    print(f"Trades={o['n']} WR={o['wr']}% PF={o['pf']} PnL={o['pnl_quote']} USDT")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
