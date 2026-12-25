"""
Decision trace — canonical per-pair decision record for logs and dashboard.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from typing import Any, Optional

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TRACE_DIR = os.path.join(_REPO, "data", "decision_traces")


def grade_from_edge(edge: float) -> str:
    if edge >= float(getattr(config, "EDGE_GRADE_ELITE", 0.82) or 0.82):
        return "ELITE"
    if edge >= float(getattr(config, "EDGE_GRADE_STRONG", 0.70) or 0.70):
        return "STRONG"
    if edge >= float(getattr(config, "EDGE_GRADE_MODERATE", 0.58) or 0.58):
        return "MODERATE"
    if edge >= float(getattr(config, "EDGE_GRADE_SPECULATIVE", 0.45) or 0.45):
        return "SPECULATIVE"
    return "WEAK"


def size_multiplier_for_grade(grade: str) -> float:
    return {
        "ELITE": float(getattr(config, "EDGE_SIZE_MULT_ELITE", 1.50) or 1.50),
        "STRONG": float(getattr(config, "EDGE_SIZE_MULT_STRONG", 1.00) or 1.00),
        "MODERATE": float(getattr(config, "EDGE_SIZE_MULT_MODERATE", 0.70) or 0.70),
        "SPECULATIVE": float(getattr(config, "EDGE_SIZE_MULT_SPECULATIVE", 0.35) or 0.35),
        "ACCEPTABLE": float(getattr(config, "EDGE_SIZE_MULT_MODERATE", 0.70) or 0.70),
    }.get(grade, 0.0)


def new_trace(pair: str) -> dict[str, Any]:
    return {
        "pair": pair,
        "ts": time.time(),
        "market_ok": True,
        "market_permission": True,
        "market_risk_multiplier": 1.0,
        "structure_score": 0.0,
        "structure_penalty": 0.0,
        "structure_penalties": {},
        "structure_state": "",
        "expansion_state": "",
        "predictive_confidence": 0.0,
        "size_mult": 0.0,
        "veto_severity": "none",
        "trap_probability": 0.0,
        "memory_adjustment": 0.0,
        "historical_confidence": 0.5,
        "calibrated_confidence": 0.0,
        "calibration_reliability": 0.0,
        "final_edge_score": 0.0,
        "edge_confidence": 0.0,
        "trade_grade": "REJECT",
        "required_edge": 0.58,
        "execution_allowed": False,
        "proceed_to_signal": False,
        "reject_reason": "",
        "reject_layer": "",
        "components": {},
        "structure_snapshot": {},
    }


# Per-pair throttle: minimum interval between disk writes (seconds)
# Prevents fd exhaustion at 1s cycle with 50+ pairs
_PERSIST_LAST: dict[str, float] = {}
_PERSIST_MIN_INTERVAL_S = 30.0  # write each pair trace at most once per 30s


def persist_trace(trace: dict[str, Any]) -> None:
    if not bool(getattr(config, "DECISION_TRACE_PERSIST", True)):
        return
    pair = str(trace.get("pair") or "unknown").replace("/", "_")

    # Rate limit: skip if last write was recent (prevents fd exhaustion at 1s cycles)
    now = time.time()
    last = _PERSIST_LAST.get(pair, 0.0)
    min_interval = float(getattr(config, "DECISION_TRACE_MIN_INTERVAL_S", _PERSIST_MIN_INTERVAL_S))
    if now - last < min_interval:
        return
    _PERSIST_LAST[pair] = now

    os.makedirs(_TRACE_DIR, exist_ok=True)
    path = os.path.join(_TRACE_DIR, f"{pair}.json")
    fd, tmp = tempfile.mkstemp(prefix=".dt_", suffix=".json", dir=_TRACE_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred
            json.dump(trace, f, indent=2, allow_nan=False, default=str)
        os.replace(tmp, path)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.debug("[DECISION_TRACE] persist failed pair=%s", pair, exc_info=True)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def log_decision_trace(trace: dict[str, Any]) -> None:
    log.info(
        "[DECISION_TRACE] pair=%s market_ok=%s structure=%.2f pen=%.2f state=%s expansion=%s "
        "predictive=%.2f trap=%.2f memory_adj=%+.3f calibrated=%.2f reliability=%.2f "
        "final_edge=%.2f grade=%s size_mult=%.2f veto_sev=%s required_edge=%.2f "
        "execution_allowed=%s reason=%s",
        trace.get("pair"),
        trace.get("market_ok"),
        float(trace.get("structure_score") or 0),
        float(trace.get("structure_penalty") or 0),
        trace.get("structure_state"),
        trace.get("expansion_state") or "—",
        float(trace.get("predictive_confidence") or 0),
        float(trace.get("trap_probability") or 0),
        float(trace.get("memory_adjustment") or 0),
        float(trace.get("calibrated_confidence") or 0),
        float(trace.get("calibration_reliability") or 0),
        float(trace.get("final_edge_score") or 0),
        trace.get("trade_grade"),
        float(trace.get("size_mult") or trace.get("edge_size_multiplier") or 0),
        trace.get("veto_severity") or "none",
        float(trace.get("required_edge") or 0),
        trace.get("execution_allowed"),
        trace.get("reject_reason") or "none",
    )
