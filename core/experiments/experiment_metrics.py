"""Experiment metrics — PF, bootstrap, walk-forward, rolling stats."""

from __future__ import annotations

import math
import statistics as st
from typing import Any

import numpy as np

BOOTSTRAP_N = 1000


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def profit_factor(trades: list[dict]) -> float:
    wins = sum(_f(t.get("pnl_quote") or t.get("pnl")) for t in trades if _f(t.get("pnl_pct")) > 0)
    losses = abs(sum(_f(t.get("pnl_quote") or t.get("pnl")) for t in trades if _f(t.get("pnl_pct")) < 0))
    if losses <= 0:
        return 99.0 if wins > 0 else 0.0
    return round(wins / losses, 4)


def bucket_metrics(trades: list[dict]) -> dict[str, Any]:
    if not trades:
        return {
            "n": 0, "wr": 0.0, "pf": 0.0, "expectancy": 0.0, "avg_winner": 0.0, "avg_loser": 0.0,
            "hs_rate": 0.0, "doa_rate": 0.0, "max_dd_pct": 0.0, "sharpe": 0.0, "sortino": 0.0,
            "calmar": 0.0, "false_reject": 0, "false_accept": 0, "opportunity_cost_quote": 0.0,
        }
    pnls = [_f(t.get("pnl_pct")) for t in trades]
    winners = [p for p in pnls if p > 0]
    losers = [p for p in pnls if p < 0]
    hs = sum(1 for t in trades if t.get("is_hard_stop") or t.get("exit_class") == "hard_stop")
    doa = sum(1 for t in trades if t.get("is_doa"))
    eq = peak = 0.0
    max_dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)
    mean_r = st.mean(pnls)
    sd = st.pstdev(pnls) if len(pnls) > 1 else 0.0
    neg = [p for p in pnls if p < 0]
    down_sd = st.pstdev(neg) if len(neg) > 1 else (abs(st.mean(neg)) if neg else 0.0)
    return {
        "n": len(trades),
        "wr": round(len(winners) / len(pnls) * 100, 2),
        "pf": profit_factor(trades),
        "expectancy": round(mean_r, 4),
        "avg_winner": round(st.mean(winners), 4) if winners else 0.0,
        "avg_loser": round(st.mean(losers), 4) if losers else 0.0,
        "hs_rate": round(hs / len(trades) * 100, 2),
        "doa_rate": round(doa / len(trades) * 100, 2),
        "max_dd_pct": round(max_dd, 4),
        "sharpe": round(mean_r / sd, 4) if sd > 0 else 0.0,
        "sortino": round(mean_r / down_sd, 4) if down_sd > 0 else 0.0,
        "calmar": round(mean_r / max_dd, 4) if max_dd > 0 else 0.0,
        "false_reject": sum(1 for t in trades if t.get("outcome_type") == "false_reject"),
        "false_accept": sum(1 for t in trades if t.get("outcome_type") == "false_accept"),
        "opportunity_cost_quote": round(
            sum(_f(t.get("pnl_quote")) for t in trades if t.get("outcome_type") == "false_reject"), 2
        ),
    }


def bootstrap_pf(trades: list[dict], n: int = BOOTSTRAP_N) -> dict[str, float]:
    if len(trades) < 15:
        return {}
    rng = np.random.default_rng(42)
    idx = np.arange(len(trades))
    pfs = [profit_factor([trades[i] for i in rng.choice(idx, len(idx), replace=True)]) for _ in range(n)]
    baseline = profit_factor(trades)
    significant = float(np.percentile(pfs, 5)) > 1.0 if baseline > 1 else False
    return {
        "p5": round(float(np.percentile(pfs, 5)), 4),
        "p50": round(float(np.percentile(pfs, 50)), 4),
        "p95": round(float(np.percentile(pfs, 95)), 4),
        "significant_vs_1": significant,
    }


def walk_forward(trades: list[dict], train_ratio: float = 0.7) -> dict[str, Any]:
    if len(trades) < 20:
        return {"pass": False, "reason": "insufficient_trades"}
    ordered = sorted(trades, key=lambda t: _f(t.get("closed_ts") or t.get("timestamp")))
    cut = int(len(ordered) * train_ratio)
    is_trades, oos_trades = ordered[:cut], ordered[cut:]
    if len(oos_trades) < 5:
        return {"pass": False, "reason": "insufficient_oos"}
    is_pf = profit_factor(is_trades)
    oos_pf = profit_factor(oos_trades)
    ratio = oos_pf / is_pf if is_pf > 0 else 0.0
    return {
        "pass": oos_pf >= is_pf * 0.85,
        "is_pf": is_pf,
        "oos_pf": oos_pf,
        "generalization_ratio": round(ratio, 4),
        "is_n": len(is_trades),
        "oos_n": len(oos_trades),
    }


def rolling_series(trades: list[dict], window: int = 50) -> dict[str, Any]:
    ordered = sorted(trades, key=lambda t: _f(t.get("closed_ts") or t.get("timestamp")))
    if len(ordered) < window:
        return {"pf": [], "wr": [], "dd": []}
    pfs, wrs, dds = [], [], []
    for i in range(window, len(ordered) + 1):
        chunk = ordered[i - window : i]
        m = bucket_metrics(chunk)
        pfs.append(m["pf"])
        wrs.append(m["wr"])
        dds.append(m["max_dd_pct"])
    return {
        "pf": pfs[-20:],
        "wr": wrs[-20:],
        "dd": dds[-20:],
        "pf_std": round(st.pstdev(pfs), 4) if len(pfs) > 1 else 0.0,
    }


def compute_experiment_metrics(trades: list[dict], baseline_trades: list[dict] | None = None) -> dict[str, Any]:
    core = bucket_metrics(trades)
    core["bootstrap_pf"] = bootstrap_pf(trades)
    core["walk_forward"] = walk_forward(trades)
    core["rolling"] = rolling_series(trades)
    wf = core["walk_forward"]
    core["generalization_ratio"] = wf.get("generalization_ratio", 0.0) if isinstance(wf, dict) else 0.0
    if baseline_trades:
        base = bucket_metrics(baseline_trades)
        core["baseline_pf"] = base["pf"]
        core["pf_gain_pct"] = round(
            (core["pf"] - base["pf"]) / base["pf"] * 100, 2
        ) if base["pf"] > 0 else 0.0
        core["expectancy_delta"] = round(core["expectancy"] - base["expectancy"], 4)
        core["dd_delta"] = round(core["max_dd_pct"] - base["max_dd_pct"], 4)
    return core


def promotion_score(metrics: dict[str, Any]) -> float:
    """0–100 composite promotion score."""
    pf = _f(metrics.get("pf"))
    exp = _f(metrics.get("expectancy"))
    n = int(metrics.get("n") or 0)
    wf = metrics.get("walk_forward") if isinstance(metrics.get("walk_forward"), dict) else {}
    boot = metrics.get("bootstrap_pf") if isinstance(metrics.get("bootstrap_pf"), dict) else {}
    gen = _f(metrics.get("generalization_ratio"))
    score = 0.0
    score += min(pf, 2.0) / 2.0 * 30
    score += max(min(exp * 100, 10), -10) / 10 * 20 + 20
    score += min(n / 500, 1.0) * 20
    score += (10 if wf.get("pass") else 0)
    score += (10 if boot.get("significant_vs_1") else 0)
    score += min(gen, 1.0) * 10
    return round(min(max(score, 0), 100), 1)
