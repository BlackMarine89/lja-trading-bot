"""
Phase 1 — Baseline Validation (PHASE_1_BASELINE_VALIDATION).

Entry system frozen; exit evolution allowed. Tracks 100 closed live trades,
entry baseline snapshot, funnel analytics, and success criteria.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO, "data", "phase1_validation_state.json")
_BASELINE_PATH = os.path.join(_REPO, "data", "entry_baseline_v1.json")
_FUNNEL_PATH = os.path.join(_REPO, "data", "analytics", "entry_funnel.json")

PHASE_1_NAME = "PHASE_1_BASELINE_VALIDATION"

_cycle_funnel: dict[str, int] = {}

_BASELINE_KEYS: tuple[str, ...] = (
    "CONSENSUS_MODE_ENABLED",
    "CONSENSUS_RANKING_ENABLED",
    "CONSENSUS_W_REGIME",
    "CONSENSUS_W_MCE",
    "CONSENSUS_W_PREDICTIVE",
    "CONSENSUS_W_MEMORY",
    "CONSENSUS_W_LIQUIDITY",
    "CONSENSUS_W_BTC",
    "CONSENSUS_MIN_SCORE",
    "CONSENSUS_TOP_N_PER_CYCLE",
    "CONSENSUS_TOP_N_MAX",
    "CONSENSUS_LIVE_SCORE_BLEND",
    "CONSENSUS_LIVE_SCORE_OVERRIDE",
    "LIVE_CONSENSUS_SCREEN_MAX_PAIRS",
    "LIVE_CONSENSUS_SCREEN_ROTATE",
    "SCREEN_EARLY_ABORT_QUALIFIED",
    "PAIR_SCREEN_PARALLEL_WORKERS",
    "HYBRID_ENTRY_GATE_ENABLED",
    "HYBRID_MAX_SIGNAL_VS_EXEC_PRICE_PCT",
    "HYBRID_MAX_EXEC_SPREAD_PCT",
    "ADAPTIVE_EXECUTION_ENABLED",
    "LIVE_MIN_ENTRY_SCORE",
    "MAX_POSITION_PCT",
    "RISK_PER_TRADE_PCT",
    "TIMEFRAME_PRIMARY",
    "TIMEFRAME_TREND",
)


def is_phase1_active() -> bool:
    phase = str(getattr(config, "TRADING_VALIDATION_PHASE", "") or "").strip().upper()
    return phase == PHASE_1_NAME


def phase1_target_closed_trades() -> int:
    try:
        return max(1, int(getattr(config, "PHASE_1_TARGET_CLOSED_TRADES", 100) or 100))
    except (TypeError, ValueError):
        return 100


def ml_mode() -> str:
    return str(getattr(config, "ML_MODE", "ADVISORY_ONLY") or "ADVISORY_ONLY").strip().upper()


def ml_advisory_only() -> bool:
    return ml_mode() == "ADVISORY_ONLY"


def effective_ml_blend_weight() -> float:
    if ml_advisory_only():
        return 0.0
    try:
        return max(0.0, min(1.0, float(getattr(config, "ADAPTIVE_ML_BLEND_WEIGHT", 0.65) or 0.65)))
    except (TypeError, ValueError):
        return 0.0


def effective_shadow_live_influence_mult() -> float:
    try:
        return max(0.0, min(3.0, float(getattr(config, "SHADOW_LIVE_INFLUENCE_MULT", 0) or 0)))
    except (TypeError, ValueError):
        return 0.0


def shadow_influences_live() -> bool:
    return effective_shadow_live_influence_mult() > 0.0


def _read_json(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: str, payload: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)
    os.replace(tmp, path)


def load_state() -> dict[str, Any]:
    st = _read_json(_STATE_PATH)
    if not st:
        st = {
            "phase": PHASE_1_NAME,
            "started_at": time.time(),
            "closed_live_trades": 0,
            "entry_baseline_id": "ENTRY_BASELINE_V1",
            "complete": False,
        }
    return st


def save_state(st: dict[str, Any]) -> None:
    _write_json(_STATE_PATH, st)


def _collect_baseline_config() -> dict[str, Any]:
    snap: dict[str, Any] = {}
    for key in _BASELINE_KEYS:
        if hasattr(config, key):
            snap[key] = getattr(config, key)
    snap["ranking_formula"] = {
        "weights": {
            "regime": snap.get("CONSENSUS_W_REGIME"),
            "mce": snap.get("CONSENSUS_W_MCE"),
            "predictive": snap.get("CONSENSUS_W_PREDICTIVE"),
            "memory": snap.get("CONSENSUS_W_MEMORY"),
            "liquidity": snap.get("CONSENSUS_W_LIQUIDITY"),
            "btc": snap.get("CONSENSUS_W_BTC"),
        },
        "min_score": snap.get("CONSENSUS_MIN_SCORE"),
        "live_score_blend": snap.get("CONSENSUS_LIVE_SCORE_BLEND"),
        "live_score_override": snap.get("CONSENSUS_LIVE_SCORE_OVERRIDE"),
    }
    return snap


def ensure_entry_baseline_snapshot(*, force: bool = False) -> dict[str, Any]:
    """Create ENTRY_BASELINE_V1 once at phase start."""
    existing = _read_json(_BASELINE_PATH)
    if existing and not force:
        return existing
    payload = {
        "id": "ENTRY_BASELINE_V1",
        "phase": PHASE_1_NAME,
        "created_at": time.time(),
        "frozen_until_closed_trades": phase1_target_closed_trades(),
        "config": _collect_baseline_config(),
        "directives": {
            "entry_system": "FROZEN",
            "exit_system": "EVOLUTION_ALLOWED",
            "single_variable_attribution": True,
        },
    }
    _write_json(_BASELINE_PATH, payload)
    st = load_state()
    st["baseline_snapshot_at"] = payload["created_at"]
    st["entry_baseline_id"] = payload["id"]
    save_state(st)
    log.info(
        "[PHASE1] ENTRY_BASELINE_V1 snapshot saved keys=%s target_trades=%s",
        len(payload["config"]),
        phase1_target_closed_trades(),
    )
    return payload


def bootstrap_phase1() -> dict[str, Any]:
    """Call once at bot startup when phase 1 is active."""
    if not is_phase1_active():
        return {"active": False}
    baseline = ensure_entry_baseline_snapshot()
    st = load_state()
    if not st.get("started_at"):
        st["started_at"] = time.time()
    st["phase"] = PHASE_1_NAME
    st["shadow_live_influence_mult"] = effective_shadow_live_influence_mult()
    st["ml_mode"] = ml_mode()
    st["ml_blend_weight_effective"] = effective_ml_blend_weight()
    save_state(st)
    log.info(
        "[PHASE1] active closed=%s/%s shadow_mult=%.2f ml_blend=%.2f",
        st.get("closed_live_trades", 0),
        phase1_target_closed_trades(),
        effective_shadow_live_influence_mult(),
        effective_ml_blend_weight(),
    )
    return {"active": True, "state": st, "baseline": baseline}


def record_closed_live_trade(
    *,
    pair: str = "",
    pnl: float = 0.0,
    won: bool = False,
    exit_reason: str = "",
    pnl_pct: float = 0.0,
) -> dict[str, Any]:
    if not is_phase1_active():
        return {}
    st = load_state()
    n = int(st.get("closed_live_trades", 0) or 0) + 1
    st["closed_live_trades"] = n
    st["last_closed_at"] = time.time()
    st["last_closed_pair"] = pair
    target = phase1_target_closed_trades()
    if n >= target and not st.get("complete"):
        st["complete"] = True
        st["completed_at"] = time.time()
        log.warning(
            "[PHASE1] target reached — %s closed live trades. Re-audit required.",
            n,
        )
    save_state(st)
    funnel = _read_json(_FUNNEL_PATH)
    outcomes = funnel.setdefault("outcomes", {"winning": 0, "losing": 0})
    if won:
        outcomes["winning"] = int(outcomes.get("winning", 0) or 0) + 1
    else:
        outcomes["losing"] = int(outcomes.get("losing", 0) or 0) + 1
    _write_json(_FUNNEL_PATH, funnel)
    try:
        from core.ops.phase1b_exit_hierarchy import record_phase1b_closed_trade

        record_phase1b_closed_trade(
            pair=pair,
            pnl_quote=pnl,
            pnl_pct=pnl_pct,
            won=won,
            exit_reason=exit_reason,
        )
    except Exception:
        log.debug("[PHASE1B] closed trade counter skipped", exc_info=True)
    return st


def reset_cycle_funnel() -> None:
    _cycle_funnel.clear()


def note_cycle_funnel(*, blocked: int = 0, committed: int = 0) -> None:
    if blocked:
        _cycle_funnel["blocked"] = int(_cycle_funnel.get("blocked", 0) or 0) + int(blocked)
    if committed:
        _cycle_funnel["committed"] = int(_cycle_funnel.get("committed", 0) or 0) + int(committed)


def flush_cycle_funnel(
    *,
    candidates: int,
    qualified: int,
    top_n: int,
    cycle: int = 0,
) -> None:
    record_cycle_funnel(
        candidates=candidates,
        qualified=qualified,
        top_n=top_n,
        blocked=int(_cycle_funnel.get("blocked", 0) or 0),
        committed=int(_cycle_funnel.get("committed", 0) or 0),
        cycle=cycle,
    )
    reset_cycle_funnel()


def record_cycle_funnel(
    *,
    candidates: int,
    qualified: int,
    top_n: int,
    blocked: int,
    committed: int,
    cycle: int = 0,
) -> None:
    if not is_phase1_active():
        return
    funnel = _read_json(_FUNNEL_PATH)
    totals = funnel.setdefault(
        "totals",
        {
            "candidates": 0,
            "qualified": 0,
            "top_n": 0,
            "blocked": 0,
            "committed": 0,
            "cycles": 0,
        },
    )
    totals["candidates"] = int(totals.get("candidates", 0) or 0) + int(candidates)
    totals["qualified"] = int(totals.get("qualified", 0) or 0) + int(qualified)
    totals["top_n"] = int(totals.get("top_n", 0) or 0) + int(top_n)
    totals["blocked"] = int(totals.get("blocked", 0) or 0) + int(blocked)
    totals["committed"] = int(totals.get("committed", 0) or 0) + int(committed)
    totals["cycles"] = int(totals.get("cycles", 0) or 0) + 1

    rolling = funnel.setdefault("rolling", [])
    rolling.append(
        {
            "ts": time.time(),
            "cycle": cycle,
            "candidates": candidates,
            "qualified": qualified,
            "top_n": top_n,
            "blocked": blocked,
            "committed": committed,
        }
    )
    funnel["rolling"] = rolling[-200:]
    funnel["conversions"] = _funnel_conversions(totals, funnel.get("outcomes") or {})
    funnel["updated_at"] = time.time()
    _write_json(_FUNNEL_PATH, funnel)


def _funnel_conversions(totals: dict[str, Any], outcomes: dict[str, Any]) -> dict[str, Any]:
    qual = int(totals.get("qualified", 0) or 0)
    top = int(totals.get("top_n", 0) or 0)
    blocked = int(totals.get("blocked", 0) or 0)
    committed = int(totals.get("committed", 0) or 0)
    winning = int(outcomes.get("winning", 0) or 0)
    losing = int(outcomes.get("losing", 0) or 0)
    closed = winning + losing
    qual_to_commit = (committed / qual) if qual > 0 else 0.0
    commit_to_win = (winning / committed) if committed > 0 else 0.0
    blocked_opp = (blocked / top) if top > 0 else 0.0
    return {
        "qualified_to_commit_pct": round(qual_to_commit * 100.0, 2),
        "commit_to_win_pct": round(commit_to_win * 100.0, 2),
        "blocked_opportunity_rate_pct": round(blocked_opp * 100.0, 2),
        "closed_trades": closed,
    }


def load_funnel_stats() -> dict[str, Any]:
    return _read_json(_FUNNEL_PATH)


def build_dashboard_payload() -> dict[str, Any]:
    """Audit dashboard — Entry/Exit/Hybrid/Shadow health for phase 1."""
    st = load_state()
    funnel = load_funnel_stats()
    target = phase1_target_closed_trades()
    closed = int(st.get("closed_live_trades", 0) or 0)

    entry_health = _live_entry_metrics_since(st.get("started_at"))
    exit_health = _exit_health_metrics()
    hybrid = _hybrid_gate_metrics()
    shadow = _shadow_lab_metrics()

    success = {
        "entry_wr_ok": entry_health.get("win_rate", 0) > 60.0,
        "entry_pf_ok": entry_health.get("profit_factor", 0) > 2.0,
        "exit_capture_ok": exit_health.get("capture_ratio_pct", 0) > 55.0,
        "exit_leakage_ok": exit_health.get("leakage_ratio_pct", 100) < 45.0,
        "phase_complete": bool(st.get("complete")),
        "trades_remaining": max(0, target - closed),
    }

    payload = {
        "ts": time.time(),
        "active": is_phase1_active(),
        "phase": PHASE_1_NAME,
        "progress": {
            "closed_live_trades": closed,
            "target": target,
            "pct": round(min(100.0, closed / target * 100.0), 1) if target else 0,
            "complete": bool(st.get("complete")),
            "started_at": st.get("started_at"),
        },
        "directives": {
            "entry_frozen": True,
            "exit_evolution_allowed": True,
            "shadow_influence_mult": effective_shadow_live_influence_mult(),
            "ml_mode": ml_mode(),
            "ml_blend_weight": effective_ml_blend_weight(),
        },
        "entry_health": entry_health,
        "exit_health": exit_health,
        "hybrid_gate": hybrid,
        "shadow_lab": shadow,
        "entry_funnel": funnel,
        "success_criteria": success,
        "baseline_id": st.get("entry_baseline_id", "ENTRY_BASELINE_V1"),
    }
    try:
        from core.ops.phase1b_exit_hierarchy import build_dashboard_payload as build_1b

        payload["phase1b_exit_hierarchy"] = build_1b()
    except Exception:
        payload["phase1b_exit_hierarchy"] = {"active": False}
    return payload


def _parse_epoch_ts(raw: Any) -> float:
    """Normalize trade/state timestamps to unix seconds."""
    if raw is None or raw == "":
        return 0.0
    if isinstance(raw, (int, float)):
        v = float(raw)
        return v if v > 0 else 0.0
    s = str(raw).strip()
    if not s:
        return 0.0
    try:
        v = float(s)
        if v > 1e9:
            return v
        if v > 0:
            return v
    except ValueError:
        pass
    from datetime import datetime, timezone

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(s.replace("Z", ""), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _live_entry_metrics_since(start_ts: Any) -> dict[str, Any]:
    try:
        from core.analytics.edge_longevity_monitor import load_trades, trade_metrics

        trades = load_trades(scope="full_trade", learning_only=True)
        start = _parse_epoch_ts(start_ts)
        if start > 0:
            filtered = []
            for t in trades:
                ts = _parse_epoch_ts(t.get("closed_at") or t.get("exit_time") or 0)
                if ts <= 0:
                    continue
                if ts >= start and str(t.get("mode") or t.get("position_type") or "").lower() in (
                    "live",
                    "",
                ):
                    filtered.append(t)
            trades = filtered or trades
        m = trade_metrics(trades)
        pf = m.get("profit_factor")
        if pf is None:
            pf = m.get("pf", 0)
        return {
            "trade_count": int(m.get("n", 0) or 0),
            "win_rate": round(float(m.get("win_rate", m.get("wr", 0)) or 0), 2),
            "profit_factor": round(float(pf or 0), 2),
            "net_pnl": round(float(m.get("net_pnl", m.get("total_pnl", 0)) or 0), 4),
            "expectancy_pct": round(float(m.get("expectancy_pct", 0) or 0), 3),
        }
    except Exception as exc:
        return {"trade_count": 0, "error": str(exc)[:120]}


def _exit_health_metrics() -> dict[str, Any]:
    path = os.path.join(_REPO, "data", "exit_analytics.json")
    try:
        raw = _read_json(path)
        if not raw or not isinstance(raw.get("summary"), dict):
            return {"ready": False, "message": "Run: python scripts/mfe_mae_audit.py"}
        summ = raw["summary"]
        cap = float(summ.get("avg_capture_ratio", 0) or 0) * 100.0
        leak = float(summ.get("profit_leakage_pct", 0) or 0)
        runner = float(summ.get("runner_loss_rate_2pct", 0) or 0)
        return {
            "capture_ratio_pct": round(cap, 1),
            "leakage_ratio_pct": round(leak, 1),
            "runner_loss_pct": round(runner, 1),
            "paths": int(summ.get("paths_ok", summ.get("n", 0)) or 0),
            "ready": True,
        }
    except Exception as exc:
        return {"ready": False, "error": str(exc)[:120]}


def _hybrid_gate_metrics() -> dict[str, Any]:
    try:
        from core.ops.hybrid_gate_forensics import load_forensics_summary

        return load_forensics_summary()
    except Exception as exc:
        return {"blocked_count": 0, "error": str(exc)[:120]}


def _shadow_lab_metrics() -> dict[str, Any]:
    rt_path = os.path.join(_REPO, "data", "shadow", "runtime_state.json")
    try:
        rt = _read_json(rt_path)
        return {
            "observational_only": not shadow_influences_live(),
            "trade_count": int(rt.get("closed_trades") or rt.get("trades") or 0),
            "win_rate": rt.get("win_rate"),
            "profit_factor": rt.get("profit_factor"),
            "net_pnl": rt.get("total_realized_pnl_quote", rt.get("pnl_quote")),
            "note": "Shadow metrics observational — no live influence during phase 1",
        }
    except Exception as exc:
        return {"observational_only": True, "error": str(exc)[:120]}
