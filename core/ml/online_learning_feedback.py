"""Bounded telemetry + optional microscopic parameter nudges (off by default)."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
STATE_PATH = os.path.join(_REPO, "data", "online_learning_state.json")


def _read_state() -> dict[str, Any]:
    if not os.path.isfile(STATE_PATH):
        return {
            "version": 1,
            "updated_at": 0,
            "trap_soft_adj": 0.0,
            "continuation_penalty_mult": 1.0,
            "history": [],
        }
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_state(data: dict[str, Any]) -> None:
    try:
        d = os.path.dirname(STATE_PATH) or "."
        os.makedirs(d, exist_ok=True)
        path = STATE_PATH + ".tmp"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, allow_nan=False)
            f.flush()
            os.replace(path, STATE_PATH)
    except Exception:
        log.debug("[ONLINE_LEARNING] state write skipped", exc_info=True)


def trap_soft_threshold_adjustment() -> float:
    """Small additive delta to predictive trap-soft threshold (+ = stricter)."""
    try:
        st = _read_state()
        delta = float(st.get("trap_soft_adj") or 0)
    except Exception:
        delta = 0.0
    cap = float(getattr(config, "ONLINE_LEARNING_TRAP_SOFT_CAP", 0.012) or 0.012)
    return round(max(-cap, min(cap, delta)), 5)


def continuation_penalty_multiplier() -> float:
    """Multiplier near 1.0 applied inside continuation exhaustion soft penalty."""
    try:
        st = _read_state()
        m = float(st.get("continuation_penalty_mult") or 1.0)
    except Exception:
        m = 1.0
    lo = float(getattr(config, "ONLINE_LEARNING_CONT_PEN_MULT_MIN", 0.93) or 0.93)
    hi = float(getattr(config, "ONLINE_LEARNING_CONT_PEN_MULT_MAX", 1.06) or 1.06)
    return round(max(lo, min(hi, m)), 5)


def maybe_update_from_shadow_metrics(
    *,
    evaluated_decisions: int,
    ml_better_count: int,
) -> None:
    """Called when shadow aggregates tick — adjusts only when APPLY enabled."""
    if not bool(getattr(config, "ONLINE_LEARNING_APPLY_ADJUSTMENTS", False)):
        return
    ev = max(5, min(5000, int(getattr(config, "ONLINE_LEARNING_MIN_SAMPLES", 40) or 40)))
    if evaluated_decisions < ev:
        return
    accuracy = ml_better_count / max(1, evaluated_decisions)

    step_trap = float(getattr(config, "ONLINE_LEARNING_TRAP_SOFT_STEP", 0.004) or 0.004)
    cap_trap = float(getattr(config, "ONLINE_LEARNING_TRAP_SOFT_CAP", 0.012) or 0.012)

    step_cont = float(getattr(config, "ONLINE_LEARNING_CONT_MULT_STEP", 0.015) or 0.015)
    cap_cont_lo = float(getattr(config, "ONLINE_LEARNING_CONT_PEN_MULT_MIN", 0.93) or 0.93)
    cap_cont_hi = float(getattr(config, "ONLINE_LEARNING_CONT_PEN_MULT_MAX", 1.06) or 1.06)

    st = _read_state()
    st.setdefault("version", 1)
    st.setdefault("trap_soft_adj", 0.0)
    st.setdefault("continuation_penalty_mult", 1.0)
    hist = list(st.get("history") if isinstance(st.get("history"), list) else [])[-48:]

    delta_trap = float(st["trap_soft_adj"])
    delta_cont = float(st["continuation_penalty_mult"])

    if accuracy > 0.78:
        delta_trap = min(cap_trap, delta_trap + step_trap)
        hist.append({"ts": time.time(), "trap_soft_adj": delta_trap, "reason": "shadow_high_accuracy"})
    elif accuracy < 0.52:
        delta_trap = max(-cap_trap, delta_trap - step_trap)
        hist.append({"ts": time.time(), "trap_soft_adj": delta_trap, "reason": "shadow_low_accuracy"})

    if accuracy > 0.74:
        delta_cont = max(cap_cont_lo, delta_cont - step_cont)
        hist.append(
            {"ts": time.time(), "continuation_penalty_mult": delta_cont, "reason": "cont_relief_when_shadow_good"}
        )

    st["trap_soft_adj"] = round(delta_trap, 5)
    st["continuation_penalty_mult"] = round(
        max(cap_cont_lo, min(cap_cont_hi, delta_cont)), 5
    )
    st["history"] = hist[-40:]
    st["updated_at"] = time.time()
    _write_state(st)
    log.info(
        "[ONLINE_LEARNING] metric=predictive_veto_proxy rolling=%.3f adjustment_trap=%+.4f "
        "continuation_mult=%.4f samples=%s",
        accuracy,
        st["trap_soft_adj"],
        st["continuation_penalty_mult"],
        evaluated_decisions,
    )


def record_shadow_outcome(
    trade: dict[str, Any],
    *,
    analytics: dict[str, Any] | None = None,
) -> None:
    """Ingest one closed shadow trade into learning telemetry (bounded)."""
    if not isinstance(trade, dict):
        return
    st = _read_state()
    hist = list(st.get("shadow_closes") if isinstance(st.get("shadow_closes"), list) else [])[-199:]
    hist.append(
        {
            "ts": time.time(),
            "pair": trade.get("pair"),
            "policy": trade.get("policy_id") or trade.get("policy"),
            "pnl_quote": trade.get("pnl_quote"),
            "exit_reason": trade.get("exit_reason"),
            "exit_quality": (analytics or {}).get("exit_quality"),
        }
    )
    st["shadow_closes"] = hist[-200:]
    st["shadow_close_count"] = int(st.get("shadow_close_count") or 0) + 1
    st["updated_at"] = time.time()
    _write_state(st)
    log.info(
        "[ONLINE_LEARNING] shadow_close pair=%s policy=%s pnl=%s reason=%s total=%s",
        trade.get("pair"),
        trade.get("policy_id"),
        trade.get("pnl_quote"),
        trade.get("exit_reason"),
        st["shadow_close_count"],
    )


def process_missed_outcomes_rollups(filepath: str | None = None) -> None:
    """Read tail of missed-opportunity stream; log when systematic false negatives appear."""
    path = filepath or os.path.join(_REPO, "data", "ml", "missed_opportunities.jsonl")
    if not os.path.isfile(path):
        return
    rows: list[dict[str, Any]] = []
    try:
        from collections import deque

        dq: deque[str] = deque(maxlen=160)
        with open(path, encoding="utf-8") as f:
            for line in f:
                dq.append(line)
        for line in dq:
            rows.append(json.loads(line))
    except Exception:
        return
    veto_tp = sum(
        1
        for r in rows
        if isinstance(r.get("reason"), str)
        and "predictive" in str(r["reason"]).lower()
        and r.get("would_hit_tp")
    )
    n = len(rows)
    rate = veto_tp / max(1, n)
    log.info("[ONLINE_LEARNING] missed_eval tail=%s veto_tp_share=%.3f", n, round(rate, 3))
    if not bool(getattr(config, "ONLINE_LEARNING_APPLY_ADJUSTMENTS", False)):
        return
    if veto_tp < 18 or rate < 0.18:
        return
    st = _read_state()
    step = float(getattr(config, "ONLINE_LEARNING_TRAP_SOFT_STEP", 0.004) or 0.004)
    cap = float(getattr(config, "ONLINE_LEARNING_TRAP_SOFT_CAP", 0.012) or 0.012)
    adj = round(max(-cap, min(cap, float(st.get("trap_soft_adj") or 0) - step * 0.5)), 5)
    step_c = float(getattr(config, "ONLINE_LEARNING_CONT_MULT_STEP", 0.015) or 0.015)
    cl = float(getattr(config, "ONLINE_LEARNING_CONT_PEN_MULT_MIN", 0.93) or 0.93)
    hi = float(getattr(config, "ONLINE_LEARNING_CONT_PEN_MULT_MAX", 1.06) or 1.06)
    mul = round(
        max(cl, min(hi, float(st.get("continuation_penalty_mult") or 1.0) - step_c * 0.5)),
        5,
    )
    hist = list(st.get("history") if isinstance(st.get("history"), list) else [])[-48:]
    hist.append(
        {"ts": time.time(), "trap_soft_adj": adj, "continuation_penalty_mult": mul, "reason": "missed_tp_after_veto"}
    )
    st.update(
        {
            "version": 1,
            "trap_soft_adj": adj,
            "continuation_penalty_mult": mul,
            "history": hist[-40:],
            "updated_at": time.time(),
        }
    )
    _write_state(st)
    log.info(
        "[ONLINE_LEARNING] adjustment from missed_TP_after_veto trap_soft=%+.4f cont_mult=%.4f",
        adj,
        mul,
    )

