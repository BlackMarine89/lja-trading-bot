"""Experiment Center dashboard data builder."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.experiments.experiment_manager import EXP_DIR, LOG_PATH, OUTCOMES_PATH, get_metrics_snapshot
from core.experiments.experiment_registry import get_registry

_REPO = Path(__file__).resolve().parents[2]


def _read_jsonl(path: Path, limit: int = 200) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except Exception:
        return []
    return rows[-limit:]


def _equity_curve(outcomes: list[dict]) -> list[dict]:
    eq = 0.0
    curve = []
    for row in sorted(outcomes, key=lambda r: float(r.get("closed_ts") or r.get("timestamp") or 0)):
        pnl = float(row.get("pnl_quote_adjusted") or row.get("pnl_quote") or 0)
        eq += pnl
        curve.append({"ts": row.get("closed_ts") or row.get("timestamp"), "equity": round(eq, 2), "pnl": pnl})
    return curve[-100:]


def _confusion_matrix(outcomes: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in outcomes:
        ot = str(row.get("outcome_type") or "unknown")
        counts[ot] = counts.get(ot, 0) + 1
    return counts


def build_experiment_center_panel() -> dict[str, Any]:
    registry = get_registry()
    snapshot = get_metrics_snapshot()
    experiments_meta = snapshot.get("experiments") if isinstance(snapshot.get("experiments"), dict) else {}

    table = []
    for exp in registry.list_all():
        meta = experiments_meta.get(exp.id, {})
        metrics = meta.get("metrics") if isinstance(meta.get("metrics"), dict) else {}
        table.append(
            {
                "id": exp.id,
                "name": exp.name,
                "status": exp.status,
                "enabled": exp.enabled,
                "trades": metrics.get("n", 0),
                "pf": metrics.get("pf", 0),
                "wr": metrics.get("wr", 0),
                "expectancy": metrics.get("expectancy", 0),
                "hs_rate": metrics.get("hs_rate", 0),
                "doa_rate": metrics.get("doa_rate", 0),
                "max_dd_pct": metrics.get("max_dd_pct", 0),
                "promotion_score": meta.get("promotion_score", 0),
                "promotion_eligible": (meta.get("promotion") or {}).get("eligible", False),
                "last_update": snapshot.get("updated_at", 0),
            }
        )

    all_outcomes = _read_jsonl(OUTCOMES_PATH, limit=5000)
    recent_log = _read_jsonl(LOG_PATH, limit=50)
    diffs = [r for r in recent_log if r.get("current_decision") != r.get("experiment_decision")][-20:]

    details: dict[str, Any] = {}
    for exp in registry.list_all():
        exp_outcomes = [r for r in all_outcomes if r.get("experiment_id") == exp.id]
        meta = experiments_meta.get(exp.id, {})
        metrics = meta.get("metrics") if isinstance(meta.get("metrics"), dict) else {}
        details[exp.id] = {
            "equity_curve": _equity_curve(exp_outcomes),
            "trades": exp_outcomes[-30:],
            "confusion_matrix": _confusion_matrix(exp_outcomes),
            "bootstrap": metrics.get("bootstrap_pf", {}),
            "walk_forward": metrics.get("walk_forward", {}),
            "rolling": metrics.get("rolling", {}),
            "promotion": meta.get("promotion", {}),
        }

    return {
        "ready": True,
        "experiments": table,
        "details": details,
        "recent_decision_differences": diffs,
        "log_path": str(LOG_PATH.relative_to(_REPO)),
        "outcomes_path": str(OUTCOMES_PATH.relative_to(_REPO)),
        "updated_at": snapshot.get("updated_at", 0),
    }


def build_experiment_detail(exp_id: str) -> dict[str, Any]:
    panel = build_experiment_center_panel()
    return {
        "experiment": next((e for e in panel["experiments"] if e["id"] == exp_id), None),
        "detail": panel.get("details", {}).get(exp_id, {}),
    }
