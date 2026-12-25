"""
Adaptive Feedback Engine — statistical feature effectiveness tracking.

Lightweight rolling adaptation; complements ml_engine weight file.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO, "data", "adaptive_feedback_state.json")
_WINDOW = int(getattr(config, "ADAPTIVE_FEEDBACK_WINDOW", 80) or 80)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _read_state() -> dict[str, Any]:
    _default = {
        "version": 1,
        "updated_at": 0,
        "features": {},
        "signals": {},
        "regime_performance": {},
    }
    if not os.path.isfile(_STATE_PATH):
        return dict(_default)
    try:
        with open(_STATE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            log.warning("[ADAPTIVE_FEEDBACK] corrupted state, resetting")
            return dict(_default)
        return raw
    except (json.JSONDecodeError, OSError):
        log.warning("[ADAPTIVE_FEEDBACK] state file corrupted, resetting", exc_info=True)
        return dict(_default)


def _write_state(data: dict[str, Any]) -> None:
    import tempfile
    d = os.path.dirname(_STATE_PATH) or "."
    os.makedirs(d, exist_ok=True)
    try:
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(data, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _STATE_PATH)
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.debug("[ADAPTIVE_FEEDBACK] write failed", exc_info=True)


def _update_bucket(bucket: dict[str, Any], *, win: bool, pnl_pct: float) -> None:
    bucket["n"] = int(bucket.get("n") or 0) + 1
    if win:
        bucket["wins"] = int(bucket.get("wins") or 0) + 1
    bucket["pnl_sum"] = _f(bucket.get("pnl_sum")) + pnl_pct
    hist = bucket.get("recent") if isinstance(bucket.get("recent"), list) else []
    hist.append({"w": win, "p": round(pnl_pct, 5), "t": time.time()})
    bucket["recent"] = hist[-_WINDOW:]
    n = bucket["n"]
    bucket["winrate"] = round(int(bucket.get("wins") or 0) / max(n, 1), 4)
    bucket["expectancy"] = round(_f(bucket.get("pnl_sum")) / max(n, 1), 5)


def record_trade_feedback(
    *,
    pair: str,
    regime: str,
    setup_type: str,
    features: dict[str, float],
    outcome_win: bool,
    pnl_pct: float,
    veto_was_applied: bool = False,
) -> None:
    if not bool(getattr(config, "ADAPTIVE_FEEDBACK_ENABLED", True)):
        return
    st = _read_state()
    feats = st.setdefault("features", {})
    for name, val in features.items():
        key = f"{name}:{round(_f(val), 2)}"
        b = feats.setdefault(key, {"n": 0, "wins": 0, "pnl_sum": 0.0})
        _update_bucket(b, win=outcome_win, pnl_pct=pnl_pct)

    sig = st.setdefault("signals", {})
    sk = f"{setup_type}|{regime}"
    _update_bucket(sig.setdefault(sk, {"n": 0, "wins": 0, "pnl_sum": 0.0}), win=outcome_win, pnl_pct=pnl_pct)

    reg = st.setdefault("regime_performance", {})
    _update_bucket(reg.setdefault(str(regime), {"n": 0, "wins": 0, "pnl_sum": 0.0}), win=outcome_win, pnl_pct=pnl_pct)

    if veto_was_applied:
        vz = st.setdefault("veto_stats", {"blocked": 0, "allowed": 0})
        vz["blocked"] = int(vz.get("blocked") or 0) + 1

    st["updated_at"] = time.time()
    _write_state(st)


def feature_weight_adjustments() -> dict[str, float]:
    """Small multipliers for known feature buckets (near 1.0)."""
    st = _read_state()
    feats = st.get("features") if isinstance(st.get("features"), dict) else {}
    out: dict[str, float] = {}
    for key, b in feats.items():
        if not isinstance(b, dict) or int(b.get("n") or 0) < 8:
            continue
        exp = _f(b.get("expectancy"))
        mult = 1.0 + max(-0.08, min(0.08, exp * 4.0))
        out[key.split(":")[0]] = round(mult, 4)
    return out


def confidence_drift() -> float:
    """Positive = model recently overconfident vs outcomes."""
    st = _read_state()
    sig = st.get("signals") if isinstance(st.get("signals"), dict) else {}
    if not sig:
        return 0.0
    wrs = [_f(v.get("winrate"), 0.5) for v in sig.values() if int(v.get("n") or 0) >= 5]
    if not wrs:
        return 0.0
    avg_wr = sum(wrs) / len(wrs)
    return round(max(0.0, 0.65 - avg_wr), 4)


def dashboard_snapshot() -> dict[str, Any]:
    st = _read_state()
    return {
        "updated_at": st.get("updated_at"),
        "feature_count": len(st.get("features") or {}),
        "signal_buckets": len(st.get("signals") or {}),
        "confidence_drift": confidence_drift(),
        "weight_adjustments": feature_weight_adjustments(),
        "regime_performance": st.get("regime_performance"),
        "veto_stats": st.get("veto_stats"),
    }


def feedback_loop_status() -> dict[str, Any]:
    """Report which feedback loops are ACTIVE vs OBSERVATIONAL."""
    from core.ml.adaptive_learning import (
        allows_ranking_evolution,
        allows_full_adaptive_routing,
    )
    st = _read_state()
    n_features = len(st.get("features") or {})
    n_signals = len(st.get("signals") or {})
    n_regime = len(st.get("regime_performance") or {})

    status = {
        "confidence_calibrator": {
            "status": "ACTIVE",
            "reason": "Feeds 30% weight into decision_pipeline edge formula",
            "data_points": "See confidence_calibration.json",
        },
        "trade_quality_memory": {
            "status": "ACTIVE",
            "reason": "Feeds +/-0.06 adjustment into decision_pipeline edge formula",
            "data_points": "See trade_quality_memory.json",
        },
        "adaptive_feedback_engine": {
            "status": "OBSERVATIONAL",
            "reason": "feature_weight_adjustments() and confidence_drift() are NOT consumed by any decision code",
            "data_points": f"features={n_features} signals={n_signals} regimes={n_regime}",
        },
        "regime_strategy_mapper": {
            "status": "OBSERVATIONAL",
            "reason": "Output written to shadow runtime only, live never reads it",
        },
        "shadow_feedback_bridge": {
            "status": "ACTIVE"
            if bool(getattr(config, "SHADOW_LIVE_HINTS_ENABLED", True))
            else "OBSERVATIONAL",
            "reason": "Hints wired into decision_pipeline required_edge + pair edge_boost"
            if bool(getattr(config, "SHADOW_LIVE_HINTS_ENABLED", True))
            else "Hints labeled advisory_only_no_auto_execution",
        },
        "ranking_evolution": {
            "status": "FROZEN" if not allows_ranking_evolution() else "ACTIVE",
            "reason": f"ADAPTIVE_LEARNING_PHASE={'A' if not allows_ranking_evolution() else 'B+'}",
        },
        "adaptive_routing": {
            "status": "FROZEN" if not allows_full_adaptive_routing() else "ACTIVE",
            "reason": "Requires Phase C",
        },
    }

    active_count = sum(1 for v in status.values() if v["status"] == "ACTIVE")
    total = len(status)

    log.info(
        "[ADAPTIVE_FEEDBACK_STATUS] active=%s observational=%s frozen=%s total=%s",
        active_count,
        sum(1 for v in status.values() if v["status"] == "OBSERVATIONAL"),
        sum(1 for v in status.values() if v["status"] == "FROZEN"),
        total,
    )
    return status


def ingest_shadow_trades_batch() -> int:
    """
    One-time batch ingest of shadow closed trades into adaptive feedback.
    Safe to call multiple times — uses setup|regime bucket keys for accumulation.
    """
    if not bool(getattr(config, "ADAPTIVE_FEEDBACK_ENABLED", True)):
        return 0
    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.shadow_policy_manager import POLICY_IDS

        store = spe.load_store()
        count = 0
        for pid in POLICY_IDS:
            port = spe.get_portfolio(store, pid)
            for t in spe._accountable_closed_trades(list(port.get("closed_trades") or [])):
                if not isinstance(t, dict):
                    continue
                setup = str(t.get("entry_type") or pid).upper()
                regime = str(t.get("regime") or "UNKNOWN").upper()
                pnl_pct = _f(t.get("pnl_pct") or _f(t.get("return_pct")) * 100)
                win = _f(t.get("pnl_quote")) > 0
                edge = _f(t.get("edge") or t.get("confidence"))
                record_trade_feedback(
                    pair=str(t.get("pair") or ""),
                    regime=regime,
                    setup_type=setup,
                    features={"edge": edge} if edge else {},
                    outcome_win=win,
                    pnl_pct=pnl_pct,
                )
                count += 1
        log.info("[ADAPTIVE_FEEDBACK_SHADOW_INGEST] trades=%s", count)
        return count
    except Exception:
        log.warning("[ADAPTIVE_FEEDBACK_SHADOW_INGEST] failed", exc_info=True)
        return 0
