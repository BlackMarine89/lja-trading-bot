"""
Shadow pipeline forensic counters — emits [PIPELINE_FORENSIC] every N cycles.

Tracks the full entry funnel:
  scanner → enqueue → dequeue → would_enter → commit_attempt → commit_success/fail

Shadow-only telemetry. No execution, risk, sizing, or governance side-effects.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)

_counters: dict[str, int] = {
    "scanner_candidates": 0,
    "enqueue_success": 0,
    "dequeue_processed": 0,
    "would_enter": 0,
    "commit_attempt": 0,
    "commit_success": 0,
    "commit_fail": 0,
    "governance_veto": 0,
    "capacity_block": 0,
    # PATCH E (2026-06-02): Dequeue funnel detail counters
    "pair_open_skip": 0,
    "cooldown_skip": 0,
    "policy_full_skip": 0,
    "commit_attempt_saved": 0,
}

_cycle_of_last_emit: int = -1
_last_force_cycle: int = -1
_force_suppressed: int = 0
_last_force_signature: str = ""

_EMIT_LABELS = (
    ("scanner_candidates", "scanner"),
    ("enqueue_success", "enqueue"),
    ("dequeue_processed", "dequeue"),
    ("would_enter", "would_enter"),
    ("commit_attempt", "commit_attempt"),
    ("commit_success", "commit_success"),
    ("commit_fail", "commit_fail"),
    ("governance_veto", "governance_veto"),
    ("capacity_block", "capacity_block"),
)


def reset_pipeline_counters() -> None:
    for k in _counters:
        _counters[k] = 0


def reset_cycle() -> None:
    reset_pipeline_counters()


def inc(counter: str, n: int = 1) -> None:
    if counter in _counters:
        _counters[counter] = _counters.get(counter, 0) + n


def record_scanner_candidate(n: int = 1) -> None:
    inc("scanner_candidates", n)


def record_enqueue_success() -> None:
    inc("enqueue_success")


def record_dequeue_processed() -> None:
    inc("dequeue_processed")


def record_would_enter() -> None:
    inc("would_enter")


def record_commit_attempt() -> None:
    inc("commit_attempt")


def record_commit_success() -> None:
    inc("commit_success")


def record_commit_fail(_reason: str = "") -> None:
    inc("commit_fail")


def record_governance_veto() -> None:
    inc("governance_veto")


def record_capacity_block() -> None:
    inc("capacity_block")


# PATCH E (2026-06-02): Dequeue funnel detail counters
def record_pair_open_skip() -> None:
    inc("pair_open_skip")


def record_cooldown_skip() -> None:
    inc("cooldown_skip")


def record_policy_full_skip() -> None:
    inc("policy_full_skip")


def record_commit_attempt_saved() -> None:
    """Precheck skipped a commit that would have failed on portfolio cap."""
    inc("commit_attempt_saved")


def emit_policy_cap_forensic(cycle: int) -> None:
    """Emit cap-precheck savings — call every N cycles from shadow_lab."""
    snap = get_snapshot()
    log.info(
        "[POLICY_CAP_FORENSIC] cycle=%s policy_full_skips=%s "
        "commit_attempt_saved=%s commit_attempt_actual=%s",
        cycle,
        snap.get("policy_full_skip", 0),
        snap.get("commit_attempt_saved", 0),
        snap.get("commit_attempt", 0),
    )


def get_snapshot() -> dict[str, int]:
    return dict(_counters)


def get_cycle_counters() -> dict[str, int]:
    """Alias for get_snapshot — returns current per-cycle counter state."""
    return dict(_counters)


def emit_if_due(cycle: int, *, every_n: int = 100) -> None:
    if cycle <= 0 or (cycle % max(1, every_n) != 0):
        return
    emit_pipeline_forensic(cycle, force=False)


def emit_pipeline_forensic(cycle: int, *, force: bool = False, every_n: int = 100) -> None:
    global _cycle_of_last_emit
    if not force:
        if cycle <= 0 or (cycle % max(1, every_n) != 0):
            return
        if cycle == _cycle_of_last_emit:
            return
    _cycle_of_last_emit = cycle

    parts = [f"cycle={cycle}"]
    for key, label in _EMIT_LABELS:
        parts.append(f"{label}={_counters.get(key, 0)}")
    log.info("[PIPELINE_FORENSIC] %s", " ".join(parts))


def emit_force(cycle: int, *, signature: str = "flow_alert") -> None:
    """Force emit on alert — rate-limited (default min 500 cycles between force emits)."""
    global _cycle_of_last_emit, _last_force_cycle, _force_suppressed, _last_force_signature

    sig = str(signature or "flow_alert")
    min_gap = max(
        1,
        int(getattr(config, "PIPELINE_FORENSIC_FORCE_MIN_CYCLES", 500) or 500),
    )

    if _last_force_signature == sig and _last_force_cycle >= 0:
        if (int(cycle) - _last_force_cycle) < min_gap:
            _force_suppressed += 1
            if _force_suppressed == 1 or (_force_suppressed % 50 == 0):
                log.info(
                    "[FORENSIC_SUPPRESS] tag=PIPELINE_FORENSIC suppressed_count=%s "
                    "cycle=%s last_force_cycle=%s",
                    _force_suppressed,
                    cycle,
                    _last_force_cycle,
                )
            return

    _last_force_cycle = int(cycle)
    _last_force_signature = sig
    _force_suppressed = 0
    _cycle_of_last_emit = -1
    emit_pipeline_forensic(cycle, force=True)
    _cycle_of_last_emit = int(cycle)


def classify_commit_reject(reason: str) -> None:
    r = str(reason or "").strip().lower()
    if r.startswith("governance:"):
        record_governance_veto()
        if "policy_position_cap" in r:
            record_policy_full_skip()
        return
    capacity_keys = (
        "policy_position_cap",
        "shadow_total_cap",
        "shadow_deployed_cap",
        "no_eligible_victim_min_hold",
    )
    if any(k in r for k in capacity_keys):
        record_capacity_block()


def classify_throttle_hard_block(reason: str) -> None:
    r = str(reason or "").strip().lower()
    if r.startswith("governance:"):
        record_governance_veto()
        return
    capacity_keys = (
        "policy_position_cap",
        "shadow_total_cap",
        "shadow_deployed_cap",
        "no_eligible_victim_min_hold",
    )
    if any(k in r for k in capacity_keys):
        record_capacity_block()
    else:
        record_governance_veto()
