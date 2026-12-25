"""Promotion engine — automatic status transitions based on KPI gates."""

from __future__ import annotations

import logging
import time
from typing import Any

import config
from core.experiments.experiment_metrics import compute_experiment_metrics, promotion_score
from core.experiments.experiment_registry import Experiment, ExperimentStatus, get_registry

log = logging.getLogger(__name__)


def _cfg(name: str, default: Any) -> Any:
    return getattr(config, name, default)


def promotion_requirements() -> dict[str, Any]:
    return {
        "min_shadow_trades": int(_cfg("MIN_SHADOW_TRADES", 500)),
        "pf_gain_pct": float(_cfg("PROMOTION_PF_GAIN", 0.15)) * 100,
        "expectancy_gain": float(_cfg("PROMOTION_EXPECTANCY_GAIN", 0.0)),
        "max_dd_increase_pct": 0.0,
        "bootstrap_significant": True,
        "walk_forward_pass": True,
        "generalization_ratio_min": 0.90,
        "max_opportunity_cost_quote": float(_cfg("PROMOTION_MAX_OPPORTUNITY_COST", 500.0)),
    }


def evaluate_promotion(
    experiment: Experiment,
    metrics: dict[str, Any],
    baseline_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return promotion verdict with per-criterion pass/fail."""
    if not bool(_cfg("ENABLE_PROMOTION", False)):
        return {
            "eligible": False,
            "status_recommendation": experiment.status,
            "reason": "ENABLE_PROMOTION=false",
            "criteria": {},
            "promotion_score": promotion_score(metrics),
        }

    req = promotion_requirements()
    criteria: dict[str, dict[str, Any]] = {}
    n = int(metrics.get("n") or 0)
    criteria["min_shadow_trades"] = {
        "pass": n >= req["min_shadow_trades"],
        "value": n,
        "required": req["min_shadow_trades"],
    }

    pf_gain = _f(metrics.get("pf_gain_pct"))
    criteria["pf_gain"] = {
        "pass": pf_gain >= req["pf_gain_pct"] if baseline_metrics else metrics.get("pf", 0) >= 1.0,
        "value": pf_gain,
        "required": req["pf_gain_pct"],
    }

    exp_delta = _f(metrics.get("expectancy_delta"))
    criteria["expectancy_gain"] = {
        "pass": exp_delta >= req["expectancy_gain"],
        "value": exp_delta,
        "required": req["expectancy_gain"],
    }

    dd_delta = _f(metrics.get("dd_delta"))
    criteria["drawdown"] = {
        "pass": dd_delta <= req["max_dd_increase_pct"],
        "value": dd_delta,
        "required": f"<= {req['max_dd_increase_pct']}",
    }

    boot = metrics.get("bootstrap_pf") if isinstance(metrics.get("bootstrap_pf"), dict) else {}
    criteria["bootstrap"] = {
        "pass": bool(boot.get("significant_vs_1")) if req["bootstrap_significant"] else True,
        "value": boot,
    }

    wf = metrics.get("walk_forward") if isinstance(metrics.get("walk_forward"), dict) else {}
    criteria["walk_forward"] = {
        "pass": bool(wf.get("pass")) if req["walk_forward_pass"] else True,
        "value": wf,
    }

    gen = _f(metrics.get("generalization_ratio"))
    criteria["generalization"] = {
        "pass": gen >= req["generalization_ratio_min"],
        "value": gen,
        "required": req["generalization_ratio_min"],
    }

    opp = _f(metrics.get("opportunity_cost_quote"))
    criteria["opportunity_cost"] = {
        "pass": opp <= req["max_opportunity_cost_quote"],
        "value": opp,
        "required": req["max_opportunity_cost_quote"],
    }

    all_pass = all(c.get("pass") for c in criteria.values())
    score = promotion_score(metrics)

    if all_pass and experiment.shadow_only:
        recommendation = ExperimentStatus.CANDIDATE.value
    elif n >= req["min_shadow_trades"] // 2:
        recommendation = ExperimentStatus.SHADOW.value
    else:
        recommendation = experiment.status

    return {
        "eligible": all_pass,
        "status_recommendation": recommendation,
        "promotion_score": score,
        "criteria": criteria,
        "evaluated_at": time.time(),
    }


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def maybe_promote_experiment(exp_id: str, trades: list[dict], baseline_trades: list[dict]) -> dict[str, Any]:
    registry = get_registry()
    exp = registry.get(exp_id)
    if not exp:
        return {"error": "not_found"}
    metrics = compute_experiment_metrics(trades, baseline_trades)
    verdict = evaluate_promotion(exp, metrics, compute_experiment_metrics(baseline_trades))
    if verdict.get("eligible") and exp.status == ExperimentStatus.SHADOW.value:
        registry.set_status(exp_id, ExperimentStatus.CANDIDATE)
        log.warning("[EXPERIMENT] %s promoted to CANDIDATE (manual LIVE promotion required)", exp_id)
    return verdict
