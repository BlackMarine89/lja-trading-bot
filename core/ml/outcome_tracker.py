"""
Compare previous shadow suggestion vs evolved mark-to-market (counterfactual).
"""

from __future__ import annotations

from typing import Any

from core.ml import decision_evaluator as de


def _f(x: Any) -> float:
    try:
        return float(x or 0)
    except Exception:
        return 0.0


def evaluate_shadow_outcome(
    prev: dict[str, Any] | None,
    cur_unreal_pct: float,
) -> dict[str, Any] | None:
    """
    If we have a prior snapshot for this pair, score whether shadow action aged well.

    Returns a small dict suitable for ``learning_history`` merge, or None.
    """
    if not prev or not isinstance(prev, dict):
        return None
    act = str(prev.get("shadow_action") or "")
    if not act:
        return None
    prev_u = _f(prev.get("unrealized_pnl_pct"))
    du = _f(cur_unreal_pct) - prev_u
    # Skip noise for HOLD when PnL barely moved
    if act == de.SHADOW_HOLD and abs(du) < 0.06:
        return None
    if act not in (
        de.SHADOW_EXIT_NOW,
        de.SHADOW_HOLD,
        de.SHADOW_EXTEND_TP,
        de.SHADOW_ACTIVATE_TRAIL,
        de.SHADOW_REDUCE_RISK,
        de.SHADOW_SCALE_OUT,
    ):
        return None
    ml_better = False
    result_txt = "n/a"

    if act == de.SHADOW_EXIT_NOW:
        # Locked profit proxy: exiting at prev mark vs holding to current mark
        if _f(cur_unreal_pct) < prev_u - 0.05:
            ml_better = True
            result_txt = f"ML better by {prev_u - _f(cur_unreal_pct):+.1f}%"
        elif abs(_f(cur_unreal_pct) - prev_u) < 0.08:
            result_txt = "tie (flat)"
        else:
            result_txt = f"LIVE ahead by {_f(cur_unreal_pct) - prev_u:+.1f}%"
    elif act == de.SHADOW_HOLD:
        if du > 0.12:
            result_txt = "LIVE correct (gain while holding)"
            ml_better = False
        elif du < -0.15:
            result_txt = "ML would have exited earlier?"
            ml_better = False
        else:
            result_txt = "HOLD ok"
    elif act == de.SHADOW_EXTEND_TP:
        result_txt = "extend TP (monitor)"
    elif act == de.SHADOW_ACTIVATE_TRAIL:
        result_txt = "trail suggestion (monitor)"
    else:
        result_txt = act or "—"

    return {
        "evaluated_decisions": 1,
        "ml_better_count": 1 if ml_better else 0,
        "live_better_or_tie": 0 if ml_better else 1,
        "rolling": {"last_du": du},
        "last_comparison_text": result_txt,
        "last_ml_better": ml_better,
    }
