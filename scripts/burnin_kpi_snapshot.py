#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE_RT = ROOT / "data" / "live" / "runtime_state.json"
SHADOW_RT = ROOT / "data" / "shadow" / "runtime_state.json"
LEDGER = ROOT / "data" / "live" / "trade_ledger.jsonl"
LOG = ROOT / "logs" / "trading_bot.log"
OUT = ROOT / "data" / "live" / "burnin_kpi.jsonl"
SUMMARY = ROOT / "data" / "live" / "burnin_kpi_summary.json"

RE_VETO = re.compile(r"\[ENTRY_VETO_STATS\].*distribution=(\{.*\})")
RE_VETO_CYCLE = re.compile(r"\[ENTRY_VETO_STATS\].*cycle=([0-9]+).*distribution=(\{.*\})")
RE_FREQ = re.compile(r"\[ENTRY_FREQUENCY\].*veto_ratio=([0-9.]+).*approvals=([0-9]+)")
RE_QH = re.compile(
    r"\[SHADOW_QUEUE_HEALTH\].*queue_size=([0-9]+).*enqueue_ok=([0-9]+).*entries=([0-9]+).*stall_cycles=([0-9]+)"
)


def _load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _tail_lines(path: Path, n: int = 4000) -> list[str]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        return lines[-n:]
    except Exception:
        return []


def _last_match(lines: list[str], regex: re.Pattern[str]) -> re.Match[str] | None:
    for line in reversed(lines):
        m = regex.search(line)
        if m:
            return m
    return None


def _last_matches(lines: list[str], regex: re.Pattern[str], n: int = 2) -> list[re.Match[str]]:
    out: list[re.Match[str]] = []
    for line in reversed(lines):
        m = regex.search(line)
        if m:
            out.append(m)
            if len(out) >= n:
                break
    return list(reversed(out))


def _ledger_rows(limit: int = 1200) -> list[dict]:
    if not LEDGER.is_file():
        return []
    rows: list[dict] = []
    try:
        with LEDGER.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except Exception:
        return []
    return rows[-limit:]


def collect() -> dict:
    ts = time.time()
    live = _load_json(LIVE_RT)
    sh = _load_json(SHADOW_RT)
    lines = _tail_lines(LOG, n=6000)
    mv = _last_match(lines, RE_VETO)
    mf = _last_match(lines, RE_FREQ)
    mq = _last_match(lines, RE_QH)
    mv2 = _last_matches(lines, RE_VETO_CYCLE, n=2)
    mq2 = _last_matches(lines, RE_QH, n=2)
    veto_dist = {}
    if mv:
        try:
            veto_dist = json.loads(mv.group(1).replace("'", '"'))
        except Exception:
            veto_dist = {}
    veto_ratio = float(mf.group(1)) if mf else 0.0
    approvals = int(mf.group(2)) if mf else 0
    queue_size = int(mq.group(1)) if mq else 0
    enqueue_ok = int(mq.group(2)) if mq else 0
    entries = int(mq.group(3)) if mq else 0
    stall_cycles = int(mq.group(4)) if mq else 0
    capital_delta = 0
    weak_delta = 0
    if len(mv2) >= 2:
        try:
            prev = json.loads(mv2[-2].group(2).replace("'", '"'))
            curr = json.loads(mv2[-1].group(2).replace("'", '"'))
            capital_delta = int(curr.get("capital_insufficient", 0)) - int(prev.get("capital_insufficient", 0))
            weak_delta = int(curr.get("weak_expectancy", 0)) - int(prev.get("weak_expectancy", 0))
        except Exception:
            capital_delta = 0
            weak_delta = 0
    delta_enqueue_ok = 0
    if len(mq2) >= 2:
        try:
            delta_enqueue_ok = int(mq2[-1].group(2)) - int(mq2[-2].group(2))
        except Exception:
            delta_enqueue_ok = 0

    rows = _ledger_rows()
    cutoff = ts - (12 * 3600)
    recent = [r for r in rows if float(r.get("timestamp") or 0) >= cutoff]
    weak_exit = sum(1 for r in recent if "weak_expectancy" in str(r.get("exit_reason") or "").lower())
    holds = [float(r.get("hold_seconds") or 0) for r in recent if float(r.get("hold_seconds") or 0) > 0]
    avg_hold_seconds = (sum(holds) / len(holds)) if holds else 0.0
    pnl_series = [float(r.get("pnl") or 0) for r in recent]
    pnl_stability = 0.0
    if pnl_series:
        mean = sum(pnl_series) / len(pnl_series)
        var = sum((x - mean) ** 2 for x in pnl_series) / max(1, len(pnl_series))
        pnl_stability = var ** 0.5

    scanner = live.get("scanner_layer") if isinstance(live.get("scanner_layer"), dict) else {}
    ranked = scanner.get("ranked_candidates") if isinstance(scanner.get("ranked_candidates"), list) else []
    deep = scanner.get("deep_candidates") if isinstance(scanner.get("deep_candidates"), list) else []
    all_candidates = [r for r in (ranked + deep) if isinstance(r, dict)]
    trend_boosted = [
        r for r in all_candidates
        if isinstance(r, dict) and float(r.get("trending_boost_multiplier") or 1.0) > 1.0
    ]
    trend_attention_active = [
        r for r in all_candidates
        if float(r.get("trending_attention_score") or 0) > 0
    ]
    trend_attn_avg = (
        sum(float(r.get("trending_attention_score") or 0) for r in all_candidates)
        / max(1, len(all_candidates))
    )
    open_live = int(live.get("open_positions_engine") or 0)
    open_shadow = len((sh.get("shadow_positions") or [])) if isinstance(sh.get("shadow_positions"), list) else 0
    out = {
        "timestamp": round(ts, 3),
        "cycle": int(live.get("cycle") or 0),
        "veto_ratio": round(veto_ratio, 4),
        "approvals_per_cycle": approvals,
        "capital_insufficient_frequency": int(veto_dist.get("capital_insufficient", 0)),
        "capital_insufficient_delta_recent": int(capital_delta),
        "weak_expectancy_frequency": int(veto_dist.get("weak_expectancy", 0)),
        "weak_expectancy_delta_recent": int(weak_delta),
        "queue_size": queue_size,
        "enqueue_ok": enqueue_ok,
        "enqueue_ok_delta_recent": int(delta_enqueue_ok),
        "entries": entries,
        "stall_cycles": stall_cycles,
        "queue_flow_continuity": bool(enqueue_ok > 0 and entries > 0 and stall_cycles <= 1),
        "queue_conversion_blocked_recent": bool(delta_enqueue_ok > 0 and entries == 0),
        "average_hold_duration_seconds": round(avg_hold_seconds, 2),
        "weak_expectancy_exits_12h": weak_exit,
        "dashboard_history_rows": len(rows),
        "dashboard_history_integrity": bool(len(rows) >= len(recent)),
        "trending_boost_active_count": len(trend_boosted),
        "trending_attention_active_count": len(trend_attention_active),
        "scanner_candidate_count": len(all_candidates),
        "trending_attention_avg": round(trend_attn_avg, 4),
        "live_shadow_divergence_open_positions": abs(open_live - open_shadow),
        "realized_pnl_stability_std": round(pnl_stability, 2),
        "runtime_stale_seconds": round(time.time() - max(float(live.get("updated_at") or 0), float(sh.get("updated_at") or 0)), 2),
    }
    blockers: list[str] = []
    if out["entries"] == 0 and out["enqueue_ok"] > 0 and out["enqueue_ok_delta_recent"] > 0:
        blockers.append("enqueue_without_entries")
    if out["capital_insufficient_delta_recent"] > 0:
        blockers.append("capital_veto_rising")
    if out["weak_expectancy_delta_recent"] > 0:
        blockers.append("weak_expectancy_rising")
    if out["scanner_candidate_count"] > 0 and out["trending_attention_active_count"] <= 0:
        blockers.append("trending_inactive")
    if out["approvals_per_cycle"] > 0 and out["dashboard_history_rows"] <= 0:
        blockers.append("no_history_rows")
    if out["runtime_stale_seconds"] > 180:
        blockers.append("runtime_feed_stale")
    out["blockers"] = blockers
    out["status"] = "healthy" if not blockers else ("degraded" if len(blockers) <= 2 else "blocked")
    return out


def main() -> None:
    snap = collect()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("a", encoding="utf-8") as f:
        f.write(json.dumps(snap, ensure_ascii=True) + "\n")
    _write_summary()
    print("BURNIN_KPI_SNAPSHOT", json.dumps(snap, ensure_ascii=True))


def _mean(values: list[float]) -> float:
    return sum(values) / max(1, len(values))


def _write_summary() -> None:
    if not OUT.is_file():
        return
    rows: list[dict] = []
    try:
        with OUT.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except Exception:
        return
    if not rows:
        return
    now = time.time()
    win_6h = [r for r in rows if float(r.get("timestamp") or 0) >= now - 6 * 3600]
    win_12h = [r for r in rows if float(r.get("timestamp") or 0) >= now - 12 * 3600]
    active = win_6h if win_6h else rows[-24:]

    def _series(name: str, src: list[dict]) -> list[float]:
        out = []
        for r in src:
            try:
                out.append(float(r.get(name) or 0))
            except Exception:
                out.append(0.0)
        return out

    summary = {
        "updated_at": now,
        "total_snapshots": len(rows),
        "window_snapshots_6h": len(win_6h),
        "window_snapshots_12h": len(win_12h),
        "latest": rows[-1],
        "rolling_6h": {
            "veto_ratio_avg": round(_mean(_series("veto_ratio", active)), 4),
            "approvals_avg": round(_mean(_series("approvals_per_cycle", active)), 3),
            "capital_insufficient_avg": round(_mean(_series("capital_insufficient_frequency", active)), 3),
            "weak_expectancy_avg": round(_mean(_series("weak_expectancy_frequency", active)), 3),
            "stall_cycles_avg": round(_mean(_series("stall_cycles", active)), 3),
            "queue_flow_continuity_rate": round(
                _mean([1.0 if bool(r.get("queue_flow_continuity")) else 0.0 for r in active]),
                4,
            ),
            "avg_hold_seconds_avg": round(_mean(_series("average_hold_duration_seconds", active)), 2),
            "trending_boost_active_avg": round(_mean(_series("trending_boost_active_count", active)), 3),
            "dashboard_history_rows_latest": int(rows[-1].get("dashboard_history_rows") or 0),
        },
        "health": {
            "status": str(rows[-1].get("status") or "unknown"),
            "blockers": list(rows[-1].get("blockers") or []),
        },
    }
    SUMMARY.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY.write_text(json.dumps(summary, indent=2, ensure_ascii=True), encoding="utf-8")


if __name__ == "__main__":
    main()

