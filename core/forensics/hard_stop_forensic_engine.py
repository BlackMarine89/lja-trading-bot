"""
Hard Stop Forensic Engine — record, daily report, rolling learning, auto defense, dashboard.

Parts 1, 4, 5, 6, 7 orchestration.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

from core.forensics.hard_stop_causes import ALL_CAUSES, CAUSE_WEIGHTS
from core.forensics.hard_stop_classifier import classify_hard_stop, is_hard_stop_forensic_reason

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_FORENSIC_JSONL = _REPO / "data" / "analytics" / "hard_stop_forensics.jsonl"
_STATE_PATH = _REPO / "data" / "ops" / "hard_stop_forensic_state.json"
_DAILY_REPORT_PATH = _REPO / "data" / "analytics" / "hard_stop_daily_report.json"
_JSONL_CAP = 5000


def _enabled() -> bool:
    return bool(getattr(config, "HARD_STOP_FORENSIC_ENABLED", True))


def _dominance_pct() -> float:
    return float(getattr(config, "HARD_STOP_FORENSIC_DOMINANCE_PCT", 25.0) or 25.0)


def _defense_score_boost() -> float:
    return float(getattr(config, "HARD_STOP_FORENSIC_DEFENSE_SCORE_BOOST", 5.0) or 5.0)


def _defense_cooldown_mult() -> float:
    return float(getattr(config, "HARD_STOP_FORENSIC_DEFENSE_COOLDOWN_MULT", 1.5) or 1.5)


def _defense_quarantine_hours() -> float:
    return float(getattr(config, "HARD_STOP_FORENSIC_DEFENSE_QUARANTINE_HOURS", 12.0) or 12.0)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "records_total": 0,
        "rolling": {"7d": {}, "30d": {}, "90d": {}},
        "defense": {"active": False},
        "daily_report": {},
        "top_killers_30d": [],
        "updated_at": 0.0,
    }


def load_state(path: Path | None = None) -> dict[str, Any]:
    p = path or _STATE_PATH
    if not p.is_file():
        return _default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        base = _default_state()
        base.update(raw)
        return base
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _STATE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _append_jsonl(row: dict[str, Any]) -> None:
    _FORENSIC_JSONL.parent.mkdir(parents=True, exist_ok=True)
    with _FORENSIC_JSONL.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")
    if _FORENSIC_JSONL.stat().st_size > 4_000_000:
        lines = _FORENSIC_JSONL.read_text(encoding="utf-8").splitlines()
        if len(lines) > _JSONL_CAP:
            _FORENSIC_JSONL.write_text("\n".join(lines[-_JSONL_CAP:]) + "\n", encoding="utf-8")


def _load_records(*, days: float | None = None) -> list[dict[str, Any]]:
    if not _FORENSIC_JSONL.is_file():
        return []
    cutoff = time.time() - days * 86400 if days else 0.0
    out: list[dict[str, Any]] = []
    try:
        for line in _FORENSIC_JSONL.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            ts = _f(row.get("timestamp") or row.get("closed_at"))
            if cutoff > 0 and ts > 0 and ts < cutoff:
                continue
            out.append(row)
    except Exception:
        log.debug("[HS_FORENSIC] load records failed", exc_info=True)
    return out


def _aggregate_window(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_cause: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "loss_usdt": 0.0, "wins_after": 0, "losses_after": 0}
    )
    by_sector: dict[str, float] = defaultdict(float)
    by_strategy: dict[str, float] = defaultdict(float)
    by_regime: dict[str, float] = defaultdict(float)
    by_pair: dict[str, float] = defaultdict(float)
    total_loss = 0.0
    total_count = len(records)

    for row in records:
        pnl = _f(row.get("pnl"))
        if pnl >= 0:
            continue
        loss = abs(pnl)
        total_loss += loss
        primary = str(row.get("primary_cause") or "UNKNOWN")
        bucket = by_cause[primary]
        bucket["count"] += 1
        bucket["loss_usdt"] = round(bucket["loss_usdt"] + loss, 4)
        for cause in row.get("forensic_causes") or []:
            c = str(cause)
            if c in ALL_CAUSES and c != primary:
                sub = by_cause[c]
                sub["count"] += 1
        sector = str(row.get("sector") or "OTHER")
        by_sector[sector] += loss
        strategy = str(row.get("strategy") or "UNKNOWN")
        by_strategy[strategy] += loss
        regime = str(row.get("regime") or "UNKNOWN")
        by_regime[regime] += loss
        pair = str(row.get("pair") or "")
        if pair:
            by_pair[pair] += loss

    expectancy_impact = {}
    for cause, data in by_cause.items():
        cnt = int(data.get("count") or 0)
        if cnt <= 0:
            continue
        expectancy_impact[cause] = round(-data["loss_usdt"] / cnt, 4)

    pf_by_cause: dict[str, float | None] = {}
    for cause, data in by_cause.items():
        wins = _f(data.get("wins_after"))
        losses = abs(_f(data.get("losses_after")))
        if losses <= 0:
            pf_by_cause[cause] = None
        else:
            pf_by_cause[cause] = round(wins / losses, 3)

    return {
        "count": total_count,
        "total_loss_usdt": round(total_loss, 2),
        "by_cause": dict(by_cause),
        "loss_by_cause": {k: round(v["loss_usdt"], 2) for k, v in by_cause.items()},
        "expectancy_impact": expectancy_impact,
        "profit_factor_by_cause": pf_by_cause,
        "loss_by_sector": {k: round(v, 2) for k, v in sorted(by_sector.items(), key=lambda x: -x[1])},
        "loss_by_strategy": {k: round(v, 2) for k, v in sorted(by_strategy.items(), key=lambda x: -x[1])},
        "loss_by_regime": {k: round(v, 2) for k, v in sorted(by_regime.items(), key=lambda x: -x[1])},
        "loss_by_pair": {k: round(v, 2) for k, v in sorted(by_pair.items(), key=lambda x: -x[1])[:25]},
    }


def _build_daily_report(records_today: list[dict[str, Any]]) -> dict[str, Any]:
    root_counts: dict[str, int] = defaultdict(int)
    loss_by_cause: dict[str, float] = defaultdict(float)
    total_loss = 0.0
    for row in records_today:
        pnl = _f(row.get("pnl"))
        if pnl >= 0:
            continue
        loss = abs(pnl)
        total_loss += loss
        primary = str(row.get("primary_cause") or "UNKNOWN")
        loss_by_cause[primary] += loss
        for cause in row.get("forensic_causes") or [primary]:
            root_counts[str(cause)] += 1
    root_counts_sorted = dict(sorted(root_counts.items(), key=lambda x: -x[1]))
    return {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "hard_stops_today": len(records_today),
        "root_causes": root_counts_sorted,
        "loss_by_cause": {k: round(v, 2) for k, v in sorted(loss_by_cause.items(), key=lambda x: -x[1])},
        "total_loss_usdt": round(total_loss, 2),
        "generated_at": time.time(),
    }


def _compute_defense(rolling_30d: dict[str, Any]) -> dict[str, Any]:
    by_cause = rolling_30d.get("by_cause") or {}
    total = int(rolling_30d.get("count") or 0)
    if total <= 0:
        return {"active": False, "reason": "insufficient_data", "sample_n": 0}

    dominance = _dominance_pct() / 100.0
    best_cause = ""
    best_share = 0.0
    for cause in ALL_CAUSES:
        cnt = int((by_cause.get(cause) or {}).get("count") or 0)
        share = cnt / total if total > 0 else 0.0
        if share > best_share:
            best_share = share
            best_cause = cause

    if best_share < dominance or not best_cause:
        return {
            "active": False,
            "dominant_cause": best_cause or None,
            "dominant_share_pct": round(best_share * 100, 1),
            "sample_n": total,
        }

    boost = _defense_score_boost()
    if best_cause == "REENTRY_AFTER_LOSS":
        boost += 3.0
    elif best_cause == "LOW_CONSENSUS_ENTRY":
        boost += 2.0

    return {
        "active": True,
        "dominant_cause": best_cause,
        "dominant_share_pct": round(best_share * 100, 1),
        "sample_n": total,
        "score_boost": round(boost, 2),
        "cooldown_mult": round(_defense_cooldown_mult(), 2),
        "quarantine_extra_hours": round(_defense_quarantine_hours(), 1),
        "threshold_pct": _dominance_pct(),
    }


def _top_killers(rolling_30d: dict[str, Any]) -> list[dict[str, Any]]:
    killers: list[dict[str, Any]] = []
    for cause, loss in (rolling_30d.get("loss_by_cause") or {}).items():
        killers.append({"label": cause, "kind": "cause", "loss_usdt": loss})
    for regime, loss in (rolling_30d.get("loss_by_regime") or {}).items():
        killers.append({"label": regime, "kind": "regime", "loss_usdt": loss})
    killers.sort(key=lambda x: -_f(x.get("loss_usdt")))
    return killers[:5]


def refresh_analytics_state() -> dict[str, Any]:
    """Recompute rolling stats, daily report, defense (Parts 4–6)."""
    state = load_state()
    records_7 = _load_records(days=7)
    records_30 = _load_records(days=30)
    records_90 = _load_records(days=90)

    today = datetime.now().strftime("%Y-%m-%d")
    records_today = [
        r
        for r in records_30
        if datetime.fromtimestamp(_f(r.get("timestamp"))).strftime("%Y-%m-%d") == today
    ]

    rolling_7 = _aggregate_window(records_7)
    rolling_30 = _aggregate_window(records_30)
    rolling_90 = _aggregate_window(records_90)

    daily = _build_daily_report(records_today)
    defense = _compute_defense(rolling_30)
    killers = _top_killers(rolling_30)

    state["records_total"] = len(_load_records())
    state["rolling"] = {"7d": rolling_7, "30d": rolling_30, "90d": rolling_90}
    state["daily_report"] = daily
    state["defense"] = defense
    state["top_killers_30d"] = killers
    save_state(state)
    _DAILY_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    _DAILY_REPORT_PATH.write_text(json.dumps(daily, indent=2), encoding="utf-8")
    return state


def record_hard_stop_forensic(pos: Any, rec: dict[str, Any]) -> dict[str, Any] | None:
    """Part 1 — append structured forensic record on hard-stop close."""
    if not _enabled():
        return None
    reason = str(getattr(pos, "exit_reason", "") or rec.get("exit_reason") or "")
    if not is_hard_stop_forensic_reason(reason):
        return None

    pair = str(getattr(pos, "pair", "") or rec.get("pair") or "")
    sector = "OTHER"
    try:
        from core.dynamic_sector_classifier import resolve_sector

        sector = resolve_sector(pair)
    except Exception:
        pass

    classification = classify_hard_stop(pos, rec)
    now = time.time()
    row: dict[str, Any] = {
        "timestamp": now,
        "closed_at": _f(getattr(pos, "closed_at", 0) or rec.get("closed_at") or now),
        "pair": pair,
        "sector": sector,
        "strategy": str(getattr(pos, "strategy_name", "") or rec.get("strategy") or "UNKNOWN"),
        "regime": str(getattr(pos, "regime", "") or rec.get("regime") or "UNKNOWN"),
        "entry_price": _f(getattr(pos, "entry_price", 0) or rec.get("entry_price")),
        "exit_price": _f(getattr(pos, "exit_price", 0) or rec.get("exit_price")),
        "pnl": _f(rec.get("pnl_quote") or rec.get("realized_pnl_quote") or getattr(pos, "pnl", 0)),
        "exit_reason": reason,
        "forensic_causes": classification.get("forensic_causes") or [],
        "cause_scores": classification.get("cause_scores") or {},
        "primary_cause": classification.get("primary_cause") or "UNKNOWN",
        "confidence": classification.get("confidence") or 0.0,
        "cause_evidence": classification.get("cause_evidence") or {},
        "signal_score": _f(getattr(pos, "signal_score", 0) or rec.get("signal_score")),
        "final_score": _f(getattr(pos, "final_score", 0) or rec.get("final_score")),
        "hold_minutes": _f(rec.get("hold_minutes")),
    }

    _append_jsonl(row)
    state = refresh_analytics_state()

    log.info(
        "[HS_FORENSIC] pair=%s primary=%s confidence=%.2f causes=%s pnl=%.2f",
        pair,
        row["primary_cause"],
        row["confidence"],
        row["forensic_causes"],
        row["pnl"],
    )
    if state.get("defense", {}).get("active"):
        log.warning(
            "[HS_FORENSIC_DEFENSE] active dominant=%s share=%s%% score_boost=+%s cooldown_mult=%sx",
            state["defense"].get("dominant_cause"),
            state["defense"].get("dominant_share_pct"),
            state["defense"].get("score_boost"),
            state["defense"].get("cooldown_mult"),
        )
    return row


def forensic_score_boost() -> float:
    """Part 6 — extra min-score when a cause dominates rolling window."""
    if not _enabled():
        return 0.0
    defense = load_state().get("defense") or {}
    if not defense.get("active"):
        return 0.0
    return _f(defense.get("score_boost"))


def forensic_cooldown_multiplier() -> float:
    if not _enabled():
        return 1.0
    defense = load_state().get("defense") or {}
    if not defense.get("active"):
        return 1.0
    return max(1.0, _f(defense.get("cooldown_mult"), 1.0))


def forensic_quarantine_extra_hours() -> float:
    if not _enabled():
        return 0.0
    defense = load_state().get("defense") or {}
    if not defense.get("active"):
        return 0.0
    return max(0.0, _f(defense.get("quarantine_extra_hours")))


def build_dashboard_payload() -> dict[str, Any]:
    """Part 7 — dashboard API payload."""
    state = load_state()
    rolling_30 = state.get("rolling", {}).get("30d") or {}
    daily = state.get("daily_report") or {}
    defense = state.get("defense") or {}
    return {
        "enabled": _enabled(),
        "ts": time.time(),
        "daily": daily,
        "defense": defense,
        "rolling_7d": state.get("rolling", {}).get("7d") or {},
        "rolling_30d": rolling_30,
        "rolling_90d": state.get("rolling", {}).get("90d") or {},
        "top_killers_30d": state.get("top_killers_30d") or [],
        "cause_weights": CAUSE_WEIGHTS,
        "records_total": int(state.get("records_total") or 0),
        "recent": _load_records(days=7)[-15:],
    }
