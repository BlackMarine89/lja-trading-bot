"""Run experiment evaluators against candidate signals in shadow mode."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

EvaluatorFn = Callable[["ExperimentContext"], "ExperimentDecision"]


@dataclass
class ExperimentContext:
    pair: str
    price: float
    regime: str
    btc_bias: str
    decision_trace: dict[str, Any]
    predictive_pre: dict[str, Any] = field(default_factory=dict)
    strategy: str = ""
    session: str = ""
    timestamp: float = 0.0

    @property
    def current_action(self) -> str:
        if self.decision_trace.get("proceed_to_signal") and self.decision_trace.get("live_allow", True):
            return "BUY"
        return "REJECT"

    @property
    def current_score(self) -> float:
        return float(
            self.decision_trace.get("final_edge_score")
            or self.decision_trace.get("execution_confidence")
            or self.decision_trace.get("final_score")
            or 0
        )

    @property
    def current_reason(self) -> str:
        return str(self.decision_trace.get("reject_reason") or "")


@dataclass
class ExperimentDecision:
    action: str  # BUY | REJECT
    score: float = 0.0
    gates_failed: list[str] = field(default_factory=list)
    reason: str = ""
    confidence: float = 0.0
    expected_rr: float = 0.0
    expected_pf: float = 0.0
    sizing_multiplier: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_buy(self) -> bool:
        return self.action.upper() == "BUY"


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _reject(reason: str, gates: list[str] | None = None, **meta) -> ExperimentDecision:
    return ExperimentDecision(
        action="REJECT",
        gates_failed=list(gates or [reason.split(":")[0] if ":" in reason else reason]),
        reason=reason,
        metadata=dict(meta),
    )


def _buy(
    reason: str,
    *,
    score: float = 0.0,
    confidence: float = 0.0,
    expected_rr: float = 0.0,
    sizing_multiplier: float = 1.0,
    **meta,
) -> ExperimentDecision:
    return ExperimentDecision(
        action="BUY",
        score=score,
        confidence=confidence,
        expected_rr=expected_rr,
        reason=reason,
        sizing_multiplier=sizing_multiplier,
        metadata=dict(meta),
    )


def _trace_val(ctx: ExperimentContext, *keys: str, default: float = 0.0) -> float:
    for key in keys:
        if key in ctx.decision_trace and ctx.decision_trace[key] is not None:
            return _f(ctx.decision_trace[key], default)
        if key in ctx.predictive_pre and ctx.predictive_pre[key] is not None:
            return _f(ctx.predictive_pre[key], default)
    return default


def _strategy_name(ctx: ExperimentContext) -> str:
    if ctx.strategy:
        return ctx.strategy.upper()
    return str(
        ctx.decision_trace.get("strategy")
        or ctx.decision_trace.get("strategy_name")
        or ctx.decision_trace.get("selected_strategy")
        or "UNKNOWN"
    ).upper()


def evaluate_exp001(ctx: ExperimentContext) -> ExperimentDecision:
    """Hard Gate RR >= 1.5."""
    rr = _trace_val(ctx, "rr_planned", "planned_rr", "risk_reward")
    if rr < 1.5:
        return _reject(f"rr_gate: RR {rr:.2f} < 1.5 required", ["rr_gate"], rr=rr)
    if not ctx.decision_trace.get("proceed_to_signal"):
        return _reject(
            f"pipeline_reject: {ctx.current_reason or 'proceed_to_signal=false'}",
            ["pipeline"],
        )
    score = ctx.current_score
    return _buy("rr_gate_pass", score=score, confidence=score, expected_rr=rr)


def evaluate_exp002(ctx: ExperimentContext) -> ExperimentDecision:
    """Adaptive exec_quality gate per strategy."""
    if not ctx.decision_trace.get("proceed_to_signal"):
        return _reject(f"pipeline_reject: {ctx.current_reason or 'pipeline'}", ["pipeline"])
    strat = _strategy_name(ctx)
    exec_q = _trace_val(ctx, "exec_quality_at_entry", "execution_confidence", "exec_quality")
    threshold = 0.70
    if "EARLY" in strat or "MOMENTUM" in strat:
        threshold = 0.75
    elif "CONSENSUS" in strat:
        threshold = 0.68
    elif "BREAKOUT" in strat or "TREND" in strat:
        threshold = 0.70
    if exec_q > 0 and exec_q < threshold:
        return _reject(
            f"exec_gate: exec {exec_q:.3f} < {threshold:.2f} for {strat}",
            ["exec_gate"],
            exec_q=exec_q,
            threshold=threshold,
        )
    rr = _trace_val(ctx, "rr_planned", "planned_rr", default=1.0)
    return _buy(
        f"adaptive_exec_pass ({strat} thr={threshold:.2f})",
        score=exec_q or ctx.current_score,
        confidence=exec_q,
        expected_rr=rr,
    )


def evaluate_exp003(ctx: ExperimentContext) -> ExperimentDecision:
    """Breakout router — ema_sep, continuation, adx."""
    if not ctx.decision_trace.get("proceed_to_signal"):
        return _reject(f"pipeline_reject: {ctx.current_reason or 'pipeline'}", ["pipeline"])
    ema = _trace_val(ctx, "ema_sep_pct", "ema_separation_pct")
    cont = _trace_val(ctx, "continuation_score", "continuation_quality")
    adx = _trace_val(ctx, "adx", "adx_at_entry")
    regime = str(ctx.regime or ctx.decision_trace.get("regime") or "").upper()
    if regime == "SIDEWAYS":
        return _reject("regime_gate: SIDEWAYS blocked for breakout router", ["regime_gate"])
    if ema < 0.14 or cont < 0.5 or adx < 22:
        return _reject(
            f"breakout_gate: ema={ema:.3f} cont={cont:.2f} adx={adx:.1f} (need 0.14/0.5/22)",
            ["breakout_gate"],
            ema=ema,
            cont=cont,
            adx=adx,
        )
    rr = _trace_val(ctx, "rr_planned", "planned_rr", default=1.5)
    score = (ema * 0.4 + cont * 0.4 + adx / 100 * 0.2)
    return _buy("breakout_router_pass", score=score, confidence=score, expected_rr=rr)


def evaluate_exp004(ctx: ExperimentContext) -> ExperimentDecision:
    """Remove CONSENSUS — block consensus lane."""
    if not ctx.decision_trace.get("proceed_to_signal"):
        return _reject(f"pipeline_reject: {ctx.current_reason or 'pipeline'}", ["pipeline"])
    strat = _strategy_name(ctx)
    if "CONSENSUS" in strat:
        return _reject(f"consensus_block: strategy {strat} disabled", ["consensus_block"])
    rr = _trace_val(ctx, "rr_planned", "planned_rr", default=1.0)
    return _buy(f"no_consensus_pass ({strat})", score=ctx.current_score, confidence=ctx.current_score, expected_rr=rr)


def evaluate_exp005(ctx: ExperimentContext) -> ExperimentDecision:
    """Conservative position sizing — same gates, 0.75x sizing."""
    if not ctx.decision_trace.get("proceed_to_signal"):
        return _reject(f"pipeline_reject: {ctx.current_reason or 'pipeline'}", ["pipeline"])
    rr = _trace_val(ctx, "rr_planned", "planned_rr", default=1.0)
    return _buy(
        "conservative_sizing_pass",
        score=ctx.current_score,
        confidence=ctx.current_score,
        expected_rr=rr,
        sizing_multiplier=0.75,
    )


_EVALUATORS: dict[str, EvaluatorFn] = {
    "EXP-001": evaluate_exp001,
    "EXP-002": evaluate_exp002,
    "EXP-003": evaluate_exp003,
    "EXP-004": evaluate_exp004,
    "EXP-005": evaluate_exp005,
}


def register_evaluator(key: str, fn: EvaluatorFn) -> None:
    _EVALUATORS[key] = fn


def session_utc(ts: float) -> str:
    if ts <= 0:
        return "UNKNOWN"
    h = datetime.fromtimestamp(ts, tz=timezone.utc).hour
    if 0 <= h < 7:
        return "Asia"
    if 7 <= h < 12:
        return "London"
    if 12 <= h < 16:
        return "Overlap"
    return "US"


def build_context(
    *,
    pair: str,
    price: float,
    regime: str,
    btc_bias: str,
    decision_trace: dict[str, Any],
    predictive_pre: dict[str, Any] | None = None,
    timestamp: float | None = None,
) -> ExperimentContext:
    ts = float(timestamp or decision_trace.get("timestamp") or 0)
    strat = str(
        decision_trace.get("strategy")
        or decision_trace.get("strategy_name")
        or decision_trace.get("selected_strategy")
        or ""
    )
    return ExperimentContext(
        pair=pair,
        price=float(price or 0),
        regime=str(regime or ""),
        btc_bias=str(btc_bias or "neutral"),
        decision_trace=dict(decision_trace),
        predictive_pre=dict(predictive_pre or {}),
        strategy=strat,
        session=session_utc(ts) if ts else "",
        timestamp=ts,
    )


def run_experiment(exp_id: str, ctx: ExperimentContext) -> ExperimentDecision:
    fn = _EVALUATORS.get(exp_id)
    if fn is None:
        return _reject(f"evaluator_missing: no handler for {exp_id}", ["evaluator_missing"])
    try:
        return fn(ctx)
    except Exception as exc:
        log.debug("[EXPERIMENT] %s evaluate failed: %s", exp_id, exc, exc_info=True)
        return _reject(f"evaluator_error: {exc}", ["evaluator_error"])


def explain_difference(current: str, experiment: ExperimentDecision, ctx: ExperimentContext) -> str:
    cur = current.upper()
    exp = experiment.action.upper()
    if cur == exp:
        return f"Agreement: both {cur}. {experiment.reason}"
    if cur == "BUY" and exp == "REJECT":
        gates = ", ".join(experiment.gates_failed) or experiment.reason
        return (
            f"Experiment REJECT vs Current BUY: {experiment.reason}. "
            f"Failed gates: {gates}. Current score={ctx.current_score:.3f}."
        )
    return (
        f"Experiment BUY vs Current REJECT: {experiment.reason}. "
        f"Current rejected because: {ctx.current_reason or 'unknown'}. "
        f"Experiment score={experiment.score:.3f} conf={experiment.confidence:.3f}."
    )


def gate_difference(current: str, experiment: ExperimentDecision) -> list[str]:
    if current.upper() == experiment.action.upper():
        return []
    return list(experiment.gates_failed)


def score_difference(ctx: ExperimentContext, experiment: ExperimentDecision) -> float:
    return round(experiment.score - ctx.current_score, 4)
