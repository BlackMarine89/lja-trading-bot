"""Confidence floor — predictive signal must retain influence after calibration."""

from __future__ import annotations

from typing import Any

import config


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def apply_confidence_floor(
    raw_predictive: float,
    calibrated: float,
    *,
    trap_probability: float = 0.0,
    exec_q: float = 0.5,
    spread_risk: float = 0.0,
    liquidity_unstable: bool = False,
) -> tuple[float, dict[str, Any]]:
    """
    Returns (floored_calibrated, meta).

    If predictive > 0.70, minimum floor = 0.35 unless catastrophic conditions.
    """
    raw = _f(raw_predictive)
    cal = _f(calibrated)
    trap = _f(trap_probability)
    eq = _f(exec_q)

    catastrophic = (
        trap >= float(getattr(config, "CONFIDENCE_CATASTROPHIC_TRAP", 0.85) or 0.85)
        or (liquidity_unstable and eq < 0.35)
        or spread_risk >= float(getattr(config, "CONFIDENCE_CATASTROPHIC_SPREAD", 1.2) or 1.2)
    )

    floor = 0.0
    if raw >= float(getattr(config, "CONFIDENCE_FLOOR_PRED_MIN", 0.70) or 0.70):
        floor = float(getattr(config, "CONFIDENCE_FLOOR_VALUE_HIGH", 0.35) or 0.35)
    elif raw >= float(getattr(config, "CONFIDENCE_FLOOR_PRED_MID", 0.55) or 0.55):
        floor = float(getattr(config, "CONFIDENCE_FLOOR_VALUE_MID", 0.28) or 0.28)
    elif raw >= 0.45:
        floor = raw * float(getattr(config, "CONFIDENCE_FLOOR_RAW_MULT", 0.55) or 0.55)

    if not catastrophic and floor > 0:
        cal = max(cal, min(raw * 0.92, floor))

    blend = max(cal, raw * float(getattr(config, "CALIBRATION_CONFIDENCE_FLOOR_MULT", 0.62) or 0.62))
    out = max(0.0, min(1.0, blend))

    meta = {
        "raw_predictive": round(raw, 4),
        "calibrated_in": round(cal, 4),
        "calibrated_out": round(out, 4),
        "floor_applied": bool(floor > 0 and out > _f(calibrated) - 1e-6),
        "catastrophic": catastrophic,
    }
    return out, meta
