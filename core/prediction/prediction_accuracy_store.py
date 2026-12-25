"""
Append-only prediction vs decision log for offline analysis and dashboard rollups.

Does not drive live execution autonomously — observability + learning substrate.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict
from typing import Any

log = logging.getLogger(__name__)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_PATH = os.path.join(_ROOT, "data", "prediction_accuracy_log.jsonl")
_MAX_BYTES = 2_000_000


def _trim_file(path: str) -> None:
    try:
        if os.path.getsize(path) <= _MAX_BYTES:
            return
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()[-4000:]
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(lines)
    except OSError:
        pass


def append_prediction_event(row: dict[str, Any]) -> None:
    """Best-effort JSONL append."""
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        rec = dict(row)
        rec.setdefault("ts", time.time())
        with open(_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        _trim_file(_PATH)
    except Exception as e:
        log.debug("[PRED_ACC] append failed: %s", e)


def prediction_decision_stress(n: int = 120) -> float:
    """
    0..1 stress score from recent predictive-layer rejections.

    High → raise ML / min-score floors (adaptive_min_score / ml probability floor).
    """
    if not os.path.isfile(_PATH):
        return 0.0
    try:
        with open(_PATH, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except OSError:
        return 0.0
    if not lines:
        return 0.0
    bad = 0
    for ln in lines:
        try:
            o = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if not isinstance(o, dict):
            continue
        d = str(o.get("decision") or "")
        if d in ("pre_veto", "reject_post_signal"):
            bad += 1
    ratio = bad / max(len(lines), 1)
    return min(1.0, max(0.0, ratio))


def rollup_last_n(n: int = 200) -> dict[str, Any]:
    """Lightweight stats for tests / dashboard (read tail of JSONL)."""
    by_pair: dict[str, list[float]] = defaultdict(list)
    by_regime: dict[str, list[float]] = defaultdict(list)
    by_strategy: dict[str, list[float]] = defaultdict(list)
    if not os.path.isfile(_PATH):
        return {
            "by_pair": {},
            "by_regime": {},
            "by_strategy": {},
            "n": 0,
        }
    try:
        with open(_PATH, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except OSError:
        return {
            "by_pair": {},
            "by_regime": {},
            "by_strategy": {},
            "n": 0,
        }
    for ln in lines:
        try:
            o = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if not isinstance(o, dict):
            continue
        conf = float(o.get("combined_confidence") or o.get("predictive_confidence") or 0)
        pr = str(o.get("pair") or "")
        rg = str(o.get("regime") or "")
        stg = str(o.get("strategy") or "")
        if pr:
            by_pair[pr].append(conf)
        if rg:
            by_regime[rg].append(conf)
        if stg:
            by_strategy[stg].append(conf)
    def _avg(xs: list[float]) -> float:
        return sum(xs) / max(len(xs), 1)

    return {
        "n": len(lines),
        "by_pair": {k: round(_avg(v), 4) for k, v in list(by_pair.items())[:24]},
        "by_regime": {k: round(_avg(v), 4) for k, v in by_regime.items()},
        "by_strategy": {k: round(_avg(v), 4) for k, v in by_strategy.items()},
    }
