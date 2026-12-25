"""Experiment manager — orchestrates shadow evaluation, logging, and close outcomes."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

import config
from core.experiments.experiment_metrics import compute_experiment_metrics, promotion_score
from core.experiments.experiment_promotion import evaluate_promotion, maybe_promote_experiment
from core.experiments.experiment_registry import get_registry
from core.experiments.experiment_runner import (
    build_context,
    explain_difference,
    gate_difference,
    run_experiment,
    score_difference,
)

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
EXP_DIR = _REPO / "data" / "experiments"
LOG_PATH = EXP_DIR / "experiment_log.jsonl"
OUTCOMES_PATH = EXP_DIR / "experiment_outcomes.jsonl"
METRICS_PATH = EXP_DIR / "experiment_metrics.json"
SHADOW_TRADES_PATH = EXP_DIR / "shadow_trades.jsonl"
OPEN_SHADOW_PATH = EXP_DIR / "open_shadow_positions.json"


def _enabled() -> bool:
    return bool(getattr(config, "ENABLE_EXPERIMENT_ENGINE", False))


def _shadow_enabled() -> bool:
    return bool(getattr(config, "ENABLE_SHADOW", True))


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _load_open_shadow() -> dict[str, dict]:
    if not OPEN_SHADOW_PATH.is_file():
        return {}
    try:
        raw = json.loads(OPEN_SHADOW_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_open_shadow(data: dict[str, dict]) -> None:
    OPEN_SHADOW_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OPEN_SHADOW_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, OPEN_SHADOW_PATH)


def _pnl_pct_from_pos(pos: Any) -> float:
    try:
        ep = float(getattr(pos, "entry_price", 0) or 0)
        qty = float(getattr(pos, "qty", 0) or 0)
        pnl = float(getattr(pos, "pnl", 0) or 0)
        notional = ep * qty
        return (pnl / notional * 100) if notional > 0 else 0.0
    except Exception:
        return 0.0


def _outcome_row(pos: Any, outcome: dict | None, outcome_type: str, exp_id: str) -> dict[str, Any]:
    reason = str(getattr(pos, "exit_reason", "") or "").lower()
    pnl_pct = _pnl_pct_from_pos(pos)
    oc = outcome or {}
    return {
        "experiment_id": exp_id,
        "outcome_type": outcome_type,
        "pair": str(getattr(pos, "pair", "") or ""),
        "position_id": str(getattr(pos, "id", "") or ""),
        "strategy": str(getattr(pos, "strategy_name", "") or ""),
        "pnl_quote": float(getattr(pos, "pnl", 0) or 0),
        "pnl_pct": round(pnl_pct, 4),
        "mfe_pct": float(getattr(pos, "peak_profit_pct", 0) or 0),
        "mae_pct": float(getattr(pos, "mae_pct", 0) or 0),
        "hold_minutes": float(getattr(pos, "hold_minutes", 0) or 0),
        "exit_reason": str(getattr(pos, "exit_reason", "") or ""),
        "is_hard_stop": "hard" in reason or "stop" in reason,
        "is_doa": bool(oc.get("is_doa")),
        "is_winner": pnl_pct > 0,
        "closed_ts": float(getattr(pos, "closed_at", 0) or time.time()),
        "timestamp": time.time(),
    }


def on_candidate_evaluated(
    *,
    pair: str,
    price: float,
    regime: str,
    btc_bias: str,
    decision_trace: dict[str, Any],
    predictive_pre: dict[str, Any] | None = None,
) -> None:
    """Hook: evaluate all enabled experiments for a candidate signal."""
    if not _enabled() or not _shadow_enabled():
        return
    try:
        registry = get_registry()
        experiments = registry.list_enabled()
        if not experiments:
            return

        ctx = build_context(
            pair=pair,
            price=price,
            regime=regime,
            btc_bias=btc_bias,
            decision_trace=decision_trace,
            predictive_pre=predictive_pre,
            timestamp=time.time(),
        )
        current_action = ctx.current_action
        ts = time.time()
        candidate_id = f"{pair}:{int(ts * 1000)}:{uuid.uuid4().hex[:8]}"

        for exp in experiments:
            decision = run_experiment(exp.evaluator_key or exp.id, ctx)
            diff_explanation = explain_difference(current_action, decision, ctx)
            row = {
                "candidate_id": candidate_id,
                "timestamp": ts,
                "pair": pair,
                "price": price,
                "strategy": ctx.strategy or decision_trace.get("strategy"),
                "regime": regime,
                "session": ctx.session,
                "btc_bias": btc_bias,
                "experiment_id": exp.id,
                "experiment_name": exp.name,
                "current_decision": current_action,
                "experiment_decision": decision.action,
                "current_score": ctx.current_score,
                "experiment_score": decision.score,
                "score_difference": score_difference(ctx, decision),
                "gate_difference": gate_difference(current_action, decision),
                "reason_difference": diff_explanation,
                "experiment_reason": decision.reason,
                "gates_failed": decision.gates_failed,
                "confidence": decision.confidence,
                "expected_rr": decision.expected_rr,
                "expected_pf": decision.expected_pf,
                "sizing_multiplier": decision.sizing_multiplier,
                "current_reject_reason": ctx.current_reason,
            }
            _append_jsonl(LOG_PATH, row)

            if decision.is_buy and current_action == "REJECT":
                _open_shadow_position(exp.id, candidate_id, pair, price, decision, ctx)

        _refresh_metrics_cache()
    except Exception:
        log.debug("[EXPERIMENT] candidate evaluation skipped", exc_info=True)


def _open_shadow_position(
    exp_id: str,
    candidate_id: str,
    pair: str,
    price: float,
    decision: Any,
    ctx: Any,
) -> None:
    open_pos = _load_open_shadow()
    key = f"{exp_id}:{pair}"
    open_pos[key] = {
        "experiment_id": exp_id,
        "candidate_id": candidate_id,
        "pair": pair,
        "entry_price": price,
        "opened_ts": time.time(),
        "reason": decision.reason,
        "regime": ctx.regime,
        "session": ctx.session,
        "sizing_multiplier": decision.sizing_multiplier,
    }
    _save_open_shadow(open_pos)


def on_position_closed(pos: Any, outcome: dict | None = None) -> None:
    """Hook: update experiment outcomes when a live position closes."""
    if not _enabled():
        return
    try:
        registry = get_registry()
        pair = str(getattr(pos, "pair", "") or "")
        candidate_rows = _recent_candidates_for_pair(pair, limit=5)
        current_bought = True

        for exp in registry.list_enabled():
            exp_decision = _match_experiment_decision(exp.id, candidate_rows)
            exp_action = exp_decision.get("experiment_decision", "REJECT") if exp_decision else "UNKNOWN"

            if current_bought and exp_action == "BUY":
                outcome_type = "agreement"
            elif current_bought and exp_action == "REJECT":
                outcome_type = "false_reject"
            elif not current_bought and exp_action == "BUY":
                outcome_type = "false_accept"
            else:
                outcome_type = "agreement_skip"

            row = _outcome_row(pos, outcome, outcome_type, exp.id)
            if exp_decision:
                row["reason_difference"] = exp_decision.get("reason_difference")
                row["candidate_id"] = exp_decision.get("candidate_id")
            sizing = float(exp_decision.get("sizing_multiplier", 1.0) if exp_decision else 1.0)
            row["sizing_multiplier"] = sizing
            row["pnl_quote_adjusted"] = round(row["pnl_quote"] * sizing, 4)
            _append_jsonl(OUTCOMES_PATH, row)
            _close_shadow_for_pair(exp.id, pair, pos, outcome_type)

        if bool(getattr(config, "ENABLE_PROMOTION", False)):
            _run_promotion_checks()

        _refresh_metrics_cache()
    except Exception:
        log.debug("[EXPERIMENT] position close skipped", exc_info=True)


def _recent_candidates_for_pair(pair: str, limit: int = 5) -> list[dict]:
    if not LOG_PATH.is_file():
        return []
    rows = []
    try:
        with LOG_PATH.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    if row.get("pair") == pair:
                        rows.append(row)
                except json.JSONDecodeError:
                    continue
    except Exception:
        return []
    return rows[-limit:]


def _match_experiment_decision(exp_id: str, rows: list[dict]) -> dict | None:
    for row in reversed(rows):
        if row.get("experiment_id") == exp_id:
            return row
    return None


def _close_shadow_for_pair(exp_id: str, pair: str, pos: Any, outcome_type: str) -> None:
    key = f"{exp_id}:{pair}"
    open_pos = _load_open_shadow()
    shadow = open_pos.pop(key, None)
    if shadow and outcome_type == "false_reject":
        pnl_pct = _pnl_pct_from_pos(pos)
        sizing = float(shadow.get("sizing_multiplier", 1.0))
        _append_jsonl(
            SHADOW_TRADES_PATH,
            {
                **shadow,
                "outcome_type": "shadow_virtual",
                "pnl_pct": round(pnl_pct * sizing, 4),
                "pnl_quote": round(float(getattr(pos, "pnl", 0) or 0) * sizing, 4),
                "closed_ts": float(getattr(pos, "closed_at", 0) or time.time()),
                "linked_position_id": str(getattr(pos, "id", "") or ""),
            },
        )
    _save_open_shadow(open_pos)


def _load_outcomes() -> list[dict]:
    if not OUTCOMES_PATH.is_file():
        return []
    rows = []
    try:
        with OUTCOMES_PATH.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except Exception:
        pass
    return rows


def _run_promotion_checks() -> None:
    outcomes = _load_outcomes()
    baseline = [r for r in outcomes if r.get("experiment_id") == "BASELINE"]
    by_exp: dict[str, list] = {}
    for row in outcomes:
        eid = str(row.get("experiment_id") or "")
        if eid and eid != "BASELINE":
            by_exp.setdefault(eid, []).append(row)
    for exp_id, trades in by_exp.items():
        maybe_promote_experiment(exp_id, trades, baseline or trades)


# ── PERBAIKAN-AE (19 Sep 2026): cache metrik eksperimen ──────────────
# TEMUAN TERUKUR: on_candidate_evaluated = 1.131 ms/panggilan.
# Dipanggil untuk SETIAP pair -> 41 x 1.131 ms = 46,4 s per siklus
# (produksi terukur 36,8-55,8 s). Itu 99,9% dari signal_generation,
# yang menyebabkan batch_wall_ms 25-28 s dan deep=0 (analisa terpotong).
#
# Penyebab: _refresh_metrics_cache() membaca ULANG experiment_log.jsonl
# (18,58 MB / 25.260 baris) + experiment_outcomes.jsonl (4,88 MB / 7.868
# baris) lalu menghitung ulang metrik + promosi SETIAP pair — padahal
# datanya tidak berubah dalam satu siklus.
#
# FIX: cache TTL. Penulisan log TIDAK diubah (append tetap jalan).
_EXP_METRICS_TTL_S = float(
    os.getenv("EXPERIMENT_METRICS_TTL_S", "60") or 60
)
_EXP_METRICS_LAST: dict[str, float] = {"ts": 0.0}


def _refresh_metrics_cache() -> None:
    _now = time.time()
    if (_now - _EXP_METRICS_LAST.get("ts", 0.0)) < _EXP_METRICS_TTL_S:
        return  # PERBAIKAN-AE: metrik masih segar, jangan hitung ulang
    _EXP_METRICS_LAST["ts"] = _now
    outcomes = _load_outcomes()
    baseline_rows = [r for r in outcomes if r.get("outcome_type") in ("agreement", "false_reject", "false_accept")]
    by_exp: dict[str, list] = {}
    for row in outcomes:
        eid = str(row.get("experiment_id") or "")
        if eid:
            by_exp.setdefault(eid, []).append(row)

    registry = get_registry()
    payload: dict[str, Any] = {"updated_at": time.time(), "experiments": {}}
    baseline_metrics = compute_experiment_metrics(
        [r for r in baseline_rows if r.get("experiment_id") == "EXP-001"] or outcomes[:50]
    )

    for exp in registry.list_all():
        trades = by_exp.get(exp.id, [])
        metrics = compute_experiment_metrics(trades, baseline_metrics if trades else None)
        verdict = evaluate_promotion(exp, metrics, baseline_metrics if trades else None)
        payload["experiments"][exp.id] = {
            "name": exp.name,
            "status": exp.status,
            "enabled": exp.enabled,
            "metrics": metrics,
            "promotion_score": promotion_score(metrics),
            "promotion": verdict,
        }

    EXP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = METRICS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, METRICS_PATH)


def get_metrics_snapshot() -> dict[str, Any]:
    if METRICS_PATH.is_file():
        try:
            return json.loads(METRICS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    _refresh_metrics_cache()
    if METRICS_PATH.is_file():
        try:
            return json.loads(METRICS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"experiments": {}, "updated_at": 0}
