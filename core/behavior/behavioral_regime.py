"""Behavioral regime overlays (telemetry) — orthogonal to TA regime strings."""

from __future__ import annotations

from typing import Any

from core.behavior.market_behavior_memory import derived_metrics


def classify_behavioral_regime(
    pair: str,
    *,
    predictive_pre: dict[str, Any] | None = None,
) -> str:
    d = derived_metrics(pair)
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    trap = float(pre.get("trap_probability") or 0)
    exec_q = float(pre.get("execution_quality_prediction") or 0)

    pa = float(d.get("persistent_ask_pressure") or 0)
    accel = str(d.get("trap_acceleration") or "FLAT")
    instab = float(d.get("spread_instability") or 0)
    liq_decay = float(d.get("liquidity_decay") or 0)
    mom_exhaust = float(d.get("momentum_exhaustion") or 0)
    stab = float(d.get("behavior_stability_score") or 0.5)

    if accel == "UP" and trap >= 0.52 and exec_q < 0.35:
        return "PANIC_CHASE"
    if accel == "UP" and pa > 0.65 and trap > 0.38:
        return "EUPHORIC_BREAKOUT"
    if mom_exhaust > 0.5 and accel != "DOWN" and trap > 0.35:
        return "EXHAUSTION_RALLY"
    if liq_decay > 0.55 or instab > 0.6:
        return "LIQUIDITY_VACUUM"
    if stab > 0.7 and trap < 0.35 and exec_q >= 0.55:
        return "PASSIVE_ACCUMULATION"
    if stab < 0.38 and accel == "DOWN" and pa < 0.45:
        return "ROTATIONAL_DRIFT"
    if trap >= 0.48 and accel == "UP":
        return "TRAP_EXPANSION"
    if trap < 0.33 and stab > 0.55:
        return "CORE_TREND_HEALTHY"
    return "MIXED"
