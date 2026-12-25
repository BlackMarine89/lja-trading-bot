"""
Synthetic diagnostic signal isolation — MUST NOT touch execution or learning.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)

REJECT_SYNTHETIC_SIGNAL = "REJECT_SYNTHETIC_SIGNAL"
SKIP_SYNTHETIC_LEARNING = "SKIP_SYNTHETIC_LEARNING"

_SYNTHETIC_STAGES = frozenset(
    {
        "synthetic_diagnostic",
        "synthetic",
        "shadow_synthetic_enqueue",
        "synthetic_diagnostic_enqueue",
    }
)


def is_synthetic_stage(stage: str) -> bool:
    s = str(stage or "").lower().strip()
    return s in _SYNTHETIC_STAGES or s.startswith("synthetic")


def mark_synthetic_payload(
    payload: dict[str, Any],
    *,
    stage: str = "synthetic_diagnostic",
    pair: str = "",
) -> dict[str, Any]:
    """Attach mandatory isolation flags to snap/decision/trace dicts."""
    if not isinstance(payload, dict):
        return payload
    payload["synthetic"] = True
    payload["execution_disabled"] = True
    payload["learning_disabled"] = True
    payload["analytics_disabled"] = True
    payload["persistence_disabled"] = True
    payload["synthetic_stage"] = stage
    payload["shadow_mode"] = "synthetic_diagnostic"
    if pair:
        payload["pair"] = pair
    dt = payload.get("decision_trace")
    if isinstance(dt, dict):
        mark_synthetic_payload(dt, stage=stage, pair=pair or str(payload.get("pair") or ""))
    return payload


def is_synthetic_signal(obj: Any) -> bool:
    """True for snaps, decisions, traces, or positions tagged synthetic."""
    if obj is None:
        return False
    if isinstance(obj, dict):
        if obj.get("synthetic") or obj.get("learning_disabled"):
            return True
        if is_synthetic_stage(str(obj.get("synthetic_stage") or obj.get("stage") or "")):
            return True
        if str(obj.get("shadow_mode") or "") == "synthetic_diagnostic":
            return True
        dt = obj.get("decision_trace")
        if isinstance(dt, dict) and is_synthetic_signal(dt):
            return True
    return bool(getattr(obj, "synthetic", False))


def log_synthetic_execution_block(pair: str, *, stage: str = "", policy: str = "") -> None:
    log.warning(
        "[SYNTHETIC_EXECUTION_BLOCK] pair=%s stage=%s policy=%s",
        pair or "-",
        stage or "-",
        policy or "-",
    )


def log_synthetic_learning_skip(pair: str, *, reason: str = "") -> None:
    log.info("[SYNTHETIC_LEARNING_SKIP] pair=%s reason=%s", pair or "-", reason or "synthetic")


def log_synthetic_analytics_skip(pair: str, *, reason: str = "") -> None:
    log.info("[SYNTHETIC_ANALYTICS_SKIP] pair=%s reason=%s", pair or "-", reason or "synthetic")


def synthetic_price_suspect(price: float, pair: str = "") -> bool:
    """Quality-based reject only — low absolute IDR price is never sufficient."""
    from core.ml.price_sanity import is_invalid_market_price, log_price_sanity_reject

    invalid, reason = is_invalid_market_price(float(price or 0), pair=str(pair or ""))
    if invalid:
        log_price_sanity_reject(pair=str(pair or ""), reason=reason, price=float(price or 0))
        return True
    return False
