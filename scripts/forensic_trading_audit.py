#!/usr/bin/env python3
"""Forensic trading audit — epoch comparison, SL/breakeven/ops/feature drift."""

from __future__ import annotations

import json
import math
import re
import statistics as st
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.execution.exit_failure_classifier import classify_trade_outcome
from core.analytics.edge_longevity_monitor import (
    load_trades,
    max_drawdown_pct,
    rolling_windows,
    trade_metrics,
)

FEATURES = [
    "atr_pct",
    "vol_ratio",
    "rsi_at_entry",
    "adx_at_entry",
    "final_score",
    "ml_confidence",
    "signal_score",
    "sl_pct",
    "regime_strength",
    "rebound_score",
]


def load_jsonl(p: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not p.is_file():
        return rows
    with p.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return rows


def parse_ts(val: Any) -> float:
    if val is None:
        return 0.0
    try:
        t = float(val)
        return t if t > 1e9 else 0.0
    except (TypeError, ValueError):
        pass
    s = str(val).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def pf_val(trades: list[dict[str, Any]]) -> float:
    p = trade_metrics(trades)["pf"]
    return 99.0 if p == float("inf") else float(p)


def chi2_wr_sig(a_w: int, a_l: int, b_w: int, b_l: int) -> tuple[float | None, bool]:
    n = a_w + a_l + b_w + b_l
    if n < 10:
        return None, False
    row1, row2 = a_w + a_l, b_w + b_l
    col1, col2 = a_w + b_w, a_l + b_l
    if min(row1, row2, col1, col2) == 0:
        return None, False
    cells = [(a_w, row1 * col1 / n), (a_l, row1 * col2 / n), (b_w, row2 * col1 / n), (b_l, row2 * col2 / n)]
    chi = sum((o - e) ** 2 / e for o, e in cells if e > 0)
    return chi, chi > 3.84


def enrich(tr: dict[str, Any], jsonl: dict[str, dict]) -> dict[str, Any]:
    j = jsonl.get(str(tr.get("trade_id") or ""), {})
    out = {**tr}
    for k in FEATURES + [
        "strategy",
        "regime",
        "exit_reason",
        "trade_outcome_class",
        "system_failure_reason",
        "fee_total_quote",
        "pnl_gross_quote",
        "hold_quality",
        "mfe_pct",
        "mae_pct",
    ]:
        if out.get(k) in (None, "", 0, 0.0):
            out[k] = j.get(k, out.get(k))
    out["_closed_ts"] = parse_ts(tr.get("closed_at_str") or tr.get("closed_at"))
    return out


def block_metrics(trades: list[dict[str, Any]], label: str, cap: float) -> dict[str, Any]:
    m = trade_metrics(trades)
    holds = [float(t.get("duration_minutes") or 0) for t in trades if float(t.get("duration_minutes") or 0) > 0]
    ts = [t["_closed_ts"] for t in trades if t.get("_closed_ts", 0) > 0]
    freq = 0.0
    if len(ts) >= 2:
        span = (max(ts) - min(ts)) / 86400
        freq = len(trades) / span if span > 0 else 0.0
    dd = max_drawdown_pct(trades, initial_capital=cap)
    return {
        "label": label,
        "n": m["n"],
        "wr": round(m["wr"], 2),
        "pf": round(pf_val(trades), 2),
        "exp": round(m["expectancy_pct"], 4),
        "pnl": round(m["pnl_quote"], 4),
        "w": m["wins"],
        "l": m["losses"],
        "be": m["breakeven"],
        "avg_win_pct": round(m["avg_win_pct"], 4),
        "avg_loss_pct": round(m["avg_loss_pct"], 4),
        "hold_med_min": round(st.median(holds), 1) if holds else 0,
        "hold_mean_min": round(st.mean(holds), 1) if holds else 0,
        "trades_per_day": round(freq, 2),
        "max_dd_pct": round(dd["max_dd_pct"], 2),
        "period_start": trades[0].get("closed_at_str") if trades else "",
        "period_end": trades[-1].get("closed_at_str") if trades else "",
    }


def strat_attr(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        buckets[str(t.get("strategy") or "unknown").lower()].append(t)
    rows: list[dict[str, Any]] = []
    tot_pnl = sum(float(t.get("pnl_quote") or 0) for t in trades) or 1.0
    for s, chunk in sorted(buckets.items(), key=lambda x: -len(x[1])):
        m = trade_metrics(chunk)
        rows.append(
            {
                "strategy": s,
                "n": m["n"],
                "wr": round(m["wr"], 2),
                "pf": round(pf_val(chunk), 2),
                "exp": round(m["expectancy_pct"], 4),
                "pnl": round(m["pnl_quote"], 4),
                "avg_win_pct": round(m["avg_win_pct"], 4),
                "avg_loss_pct": round(m["avg_loss_pct"], 4),
                "pnl_contrib_pct": round(m["pnl_quote"] / tot_pnl * 100, 1),
            }
        )
    return rows


def regime_attr(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        buckets[str(t.get("regime") or "unknown").lower()].append(t)
    rows: list[dict[str, Any]] = []
    for r, chunk in sorted(buckets.items(), key=lambda x: -len(x[1])):
        m = trade_metrics(chunk)
        rows.append(
            {
                "regime": r,
                "n": m["n"],
                "wr": round(m["wr"], 2),
                "pf": round(pf_val(chunk), 2),
                "exp": round(m["expectancy_pct"], 4),
                "pnl": round(m["pnl_quote"], 4),
            }
        )
    return rows


def sl_trades(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in trades:
        er = str(t.get("exit_reason") or "").upper()
        if "STOP" in er and "LOSS" in er:
            out.append(t)
    return out


def micro_trades(trades: list[dict[str, Any]], lo: float = -0.10, hi: float = 0.10) -> list[dict[str, Any]]:
    return [t for t in trades if lo <= float(t.get("pnl_quote") or 0) <= hi]


def feat_stats(trades: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for f in FEATURES:
        vals = [
            float(t.get(f) or 0)
            for t in trades
            if t.get(f) not in (None, "") and float(t.get(f) or 0) != 0
        ]
        if len(vals) >= 5:
            out[f] = {"mean": round(st.mean(vals), 4), "med": round(st.median(vals), 4), "n": len(vals)}
    return out


def entry_quality(trades: list[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    wins = [t for t in trades if t.get("result") == "win"]
    losses = [t for t in trades if t.get("result") == "loss"]

    def avg_feat(arr: list[dict], f: str) -> float | None:
        v = [float(t.get(f) or 0) for t in arr if float(t.get(f) or 0) != 0]
        return round(st.mean(v), 4) if v else None

    return {f: {"win": avg_feat(wins, f), "loss": avg_feat(losses, f)} for f in FEATURES}


def parse_restarts() -> list[float]:
    p = REPO / "logs" / "startup.log"
    if not p.is_file():
        return []
    out: list[float] = []
    for line in p.read_text(errors="ignore").splitlines():
        if "startup validated" in line:
            m = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
            if m:
                out.append(parse_ts(m.group(1)))
    return out


def near_restart(t: dict, restarts: list[float], window: float = 7200) -> bool:
    ts = float(t.get("_closed_ts") or 0)
    return any(abs(ts - r) < window for r in restarts)


def scan_log_incidents() -> list[dict[str, str]]:
    incidents: list[dict[str, str]] = []
    patterns = [
        (r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?(SAFE_MODE|CYCLE_DURATION)", "safe_mode"),
        (r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?(WS_HEALTH|reconnect)", "ws"),
        (r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?(UNTRACKED_ASSET|WALLET_ORPHAN|orphan)", "wallet"),
        (r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?(RECOVERY_FAILSAFE|STALE_CLEANUP)", "recovery"),
    ]
    for logname in ("logs/stdout.log", "logs/startup.log"):
        p = REPO / logname
        if not p.is_file():
            continue
        text = p.read_text(errors="ignore")[-800000:]
        for pat, kind in patterns:
            for m in re.finditer(pat, text, re.I):
                incidents.append({"ts": m.group(1), "kind": kind, "snippet": m.group(0)[:100]})
    return incidents


def find_edge_timing(all_trades: list[dict], epoch2_start: float) -> dict[str, Any]:
    rw = rolling_windows(all_trades, window=25)
    collapse = None
    recovery = None
    for w in rw:
        if w.get("end_ts", 0) < epoch2_start:
            continue
        if w["wr"] < 55 and collapse is None:
            collapse = w
        if collapse and w["wr"] >= 75 and recovery is None and w["end_ts"] > collapse["end_ts"]:
            recovery = w
    return {"collapse": collapse, "recovery": recovery, "windows": len(rw)}


def main() -> int:
    all_norm = load_trades(scope="full_trade", learning_only=True, live_only=True)
    jsonl = {str(r.get("trade_id")): r for r in load_jsonl(REPO / "data" / "trades.jsonl") if r.get("trade_id")}
    epoch_file = json.loads((REPO / "data" / "ops" / "trade_audit_epoch.json").read_text())
    e1_n = int(epoch_file["audit_history"][0]["trade_count"])
    e2_n = int(epoch_file["audit_history"][1]["trade_count"])

    cap = 101.0
    try:
        cap = float(json.loads((REPO / "capital.json").read_text()).get("initial_capital", 101))
    except Exception:
        pass

    E1 = [enrich(t, jsonl) for t in all_norm[:e1_n]]
    E2 = [enrich(t, jsonl) for t in all_norm[e1_n : e1_n + e2_n]]
    e2_start = E2[0]["_closed_ts"] if E2 else 0

    m1 = block_metrics(E1, "Epoch Profit", cap)
    m2 = block_metrics(E2, "Epoch Degradasi", cap)
    chi, wr_sig = chi2_wr_sig(m1["w"], m1["l"], m2["w"], m2["l"])

    sl1, sl2 = sl_trades(E1), sl_trades(E2)
    micro1, micro2 = micro_trades(E1), micro_trades(E2)
    f1, f2 = feat_stats(E1), feat_stats(E2)
    drifts = []
    for f in FEATURES:
        if f in f1 and f in f2:
            a, b = f1[f]["mean"], f2[f]["mean"]
            pct = (b - a) / abs(a) * 100 if a else (100 if b else 0)
            drifts.append({"feature": f, "e1": a, "e2": b, "delta_pct": round(pct, 1)})
    drifts.sort(key=lambda x: -abs(x["delta_pct"]))

    restarts = parse_restarts()
    incidents = scan_log_incidents()
    near_ops = [t for t in E2 if near_restart(t, restarts)]
    jun13 = [t for t in E2 if str(t.get("closed_at_str", "")).startswith("2026-06-13")]
    total_loss_e2 = sum(float(t.get("pnl_quote") or 0) for t in E2 if float(t.get("pnl_quote") or 0) < 0)

    cc_e1 = [t for t in E1 if "consensus" in str(t.get("strategy", "")).lower()]
    cc_e2 = [t for t in E2 if "consensus" in str(t.get("strategy", "")).lower()]
    cc_tv_e1 = [t for t in cc_e1 if "volatile" in str(t.get("regime", "")).lower()]
    cc_tv_e2 = [t for t in cc_e2 if "volatile" in str(t.get("regime", "")).lower()]

    sf = [
        r
        for r in load_jsonl(REPO / "data" / "trades.jsonl")
        if classify_trade_outcome(r).get("trade_outcome_class") == "system_failure"
    ]

    recent25 = all_norm[-25:]
    recent50 = all_norm[-50:]
    recent100 = all_norm[-100:]
    edge_timing = find_edge_timing(all_norm, e2_start)

    sl_mfe = [float(t.get("mfe_pct") or 0) for t in sl2]
    sl_sl_pct = [float(t.get("sl_pct") or 0) for t in sl2 if float(t.get("sl_pct") or 0) > 0]

    report = {
        "epoch_compare": {"profit": m1, "degradation": m2, "wr_chi2": chi, "wr_change_significant": wr_sig},
        "strategy": {"epoch1": strat_attr(E1), "epoch2": strat_attr(E2)},
        "regime": {"epoch1": regime_attr(E1), "epoch2": regime_attr(E2)},
        "consensus_volatile": {
            "e1": block_metrics(cc_tv_e1, "cc_tv_e1", cap) if cc_tv_e1 else {},
            "e2": block_metrics(cc_tv_e2, "cc_tv_e2", cap) if cc_tv_e2 else {},
        },
        "sl_forensics": {
            "count_e1": len(sl1),
            "count_e2": len(sl2),
            "pnl_e2": round(sum(float(t.get("pnl_quote") or 0) for t in sl2), 4),
            "top_pairs": Counter(t.get("pair") for t in sl2).most_common(10),
            "top_strategies": Counter(str(t.get("strategy")).lower() for t in sl2).most_common(6),
            "top_regimes": Counter(str(t.get("regime")).lower() for t in sl2).most_common(6),
            "sl_mfe_mean": round(st.mean(sl_mfe), 4) if sl_mfe else 0,
            "sl_pct_mean_e2": round(st.mean(sl_sl_pct), 4) if sl_sl_pct else 0,
            "sl_pct_mean_e1": round(
                st.mean([float(t.get("sl_pct") or 0) for t in sl1 if float(t.get("sl_pct") or 0) > 0]),
                4,
            )
            if sl1
            else 0,
        },
        "breakeven": {
            "micro_e1": len(micro1),
            "micro_e2": len(micro2),
            "micro_pnl_e2": round(sum(float(t.get("pnl_quote") or 0) for t in micro2), 4),
            "strategies": Counter(str(t.get("strategy")).lower() for t in micro2).most_common(),
            "regimes": Counter(str(t.get("regime")).lower() for t in micro2).most_common(),
            "exits": Counter(str(t.get("exit_reason")) for t in micro2).most_common(),
            "fee_bound": sum(
                1
                for t in micro2
                if float(t.get("fee_total_quote") or 0) > 0
                and abs(float(t.get("pnl_gross_quote") or 0)) <= float(t.get("fee_total_quote") or 0) * 2
            ),
        },
        "operational": {
            "restarts": len(restarts),
            "incidents_sampled": len(incidents),
            "incidents_by_kind": Counter(i["kind"] for i in incidents).most_common(),
            "jun13_trades": len(jun13),
            "jun13_pnl": round(sum(float(t.get("pnl_quote") or 0) for t in jun13), 4),
            "near_restart_trades_e2": len(near_ops),
            "near_restart_pnl_e2": round(sum(float(t.get("pnl_quote") or 0) for t in near_ops), 4),
            "ops_loss_pct": (
                round(
                    abs(sum(float(t.get("pnl_quote") or 0) for t in near_ops)) / total_loss_e2 * 100,
                    1,
                )
                if total_loss_e2
                else 0
            ),
            "system_failure_archived": len(sf),
        },
        "feature_drift": drifts,
        "entry_quality_e2": entry_quality(E2),
        "rolling": {
            "r25": block_metrics(recent25, "last25", cap),
            "r50": block_metrics(recent50, "last50", cap),
            "r100": block_metrics(recent100, "last100", cap),
            "edge_timing": edge_timing,
        },
        "estimates": {
            "wr_50": round(trade_metrics(recent50)["wr"], 2),
            "pf_50": round(pf_val(recent50), 2),
            "wr_25": round(trade_metrics(recent25)["wr"], 2),
            "pf_25": round(pf_val(recent25), 2),
        },
    }

    out = REPO / "data" / "ops" / "forensic_audit_latest.json"
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
