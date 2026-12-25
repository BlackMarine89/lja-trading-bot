"""
Live monitoring — structured trade/execution logs, gate counters, heartbeat file.

Phase 5: real-time observability without affecting trading decisions.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config
from core.ops.paths_layout import DIR_DATA_LIVE, ensure_directories
from core.ops.runtime_atomic import atomic_write_json
from core.ops.structured_logging import log_event, setup_structured_logging

log = logging.getLogger(__name__)

LIVE_HEARTBEAT_PATH = DIR_DATA_LIVE / "heartbeat.json"

_COUNTERS: tuple[str, ...] = (
    "pairs_evaluated",
    "warmup_skip",
    "trading_inactive_skip",
    "scanner_ranked",
    "scanner_forwarded",
    "qualified",
    "pipeline_reject",
    "execution_reject",
    "governance_reject",
    "predictive_veto",
    "execution_blocked",
    "execution_qualified",
    "live_compression_skip",
    "commit_attempt",
    "commit_success",
    "live_commit_attempted",
    "live_commit_success",
    "live_commit_blocked",
    "orders_pending",
    "open_position_failed",
)


def _enabled() -> bool:
    return bool(getattr(config, "LIVE_MONITORING_ENABLED", True))


def _stats(engine: Any) -> dict[str, int]:
    raw = getattr(engine, "_live_monitor_stats", None)
    if not isinstance(raw, dict):
        raw = {k: 0 for k in _COUNTERS}
        setattr(engine, "_live_monitor_stats", raw)
    for k in _COUNTERS:
        raw.setdefault(k, 0)
    return raw


def bump(engine: Any, counter: str, *, n: int = 1) -> None:
    if not _enabled():
        return
    st = _stats(engine)
    st[counter] = int(st.get(counter, 0) or 0) + int(n)


def record_live_event(
    engine: Any,
    *,
    event: str,
    pair: str = "",
    outcome: str = "",
    reason: str = "",
    counter: str | None = None,
    log_component: str = "trade",
    **fields: Any,
) -> None:
    """Increment optional counter and write structured log line."""
    if not _enabled():
        return
    if counter:
        bump(engine, counter)
    now = time.time()
    if pair:
        setattr(engine, "_live_monitor_last_pair", str(pair))
    setattr(engine, "_live_monitor_last_event", str(event))
    setattr(engine, "_live_monitor_last_event_ts", now)
    if outcome:
        setattr(engine, "_live_monitor_last_outcome", str(outcome))
    if reason:
        setattr(engine, "_live_monitor_last_reason", str(reason))

    extra = {k: v for k, v in fields.items() if v is not None}
    msg = (
        f"event={event} pair={pair or '-'} outcome={outcome or '-'} "
        f"reason={reason or '-'} "
        + " ".join(f"{k}={v}" for k, v in extra.items())
    ).strip()
    log.info("[LIVE_MONITOR] %s", msg)
    try:
        setup_structured_logging()
        log_event(
            log_component,
            event,
            msg,
            pair=pair or None,
            outcome=outcome,
            reason=reason,
            **{k: v for k, v in extra.items() if isinstance(v, (str, int, float, bool))},
        )
    except Exception:
        pass


def log_signal_qualified(
    engine: Any,
    *,
    pair: str,
    grade: str,
    final_edge: float,
    tier: str,
    live_allow: bool,
    live_score: float,
) -> None:
    bump(engine, "qualified")
    record_live_event(
        engine,
        event="signal_qualified",
        pair=pair,
        outcome="qualified",
        counter="execution_qualified",
        log_component="trade",
        grade=grade,
        final_edge=round(final_edge, 4),
        tier=tier,
        live_allow=live_allow,
        live_score=round(live_score, 2),
    )


def log_paper_qualified(
    engine: Any,
    *,
    pair: str,
    confidence: float,
    edge: float,
    policy: str = "",
) -> None:
    """V3.1 — paper mode qualification telemetry (same counter as live)."""
    bump(engine, "execution_qualified")
    log.info(
        "[PAPER_QUALIFIED] pair=%s confidence=%.3f edge=%.3f policy=%s",
        pair,
        confidence,
        edge,
        policy or "-",
    )
    try:
        setup_structured_logging()
        log_event(
            "trade",
            "paper_qualified",
            f"pair={pair} edge={edge:.3f}",
            pair=pair,
            confidence=round(confidence, 4),
            edge=round(edge, 4),
            policy=policy or None,
        )
    except Exception:
        pass


def log_execution_blocked(
    engine: Any,
    *,
    pair: str,
    reason: str,
    live_allow: bool,
    live_score: float,
) -> None:
    bump(engine, "execution_reject")
    record_live_event(
        engine,
        event="execution_blocked",
        pair=pair,
        outcome="blocked",
        reason=reason,
        counter="execution_blocked",
        log_component="trade",
        live_allow=live_allow,
        live_score=round(live_score, 2),
    )


def log_live_commit(
    engine: Any,
    *,
    pair: str,
    attempted: bool,
    success: bool,
    reason: str = "",
    reject_reason: str = "",
    score: float = 0.0,
    threshold: float = 0.0,
) -> None:
    counter = "live_commit_blocked"
    outcome = "blocked"
    if attempted and success:
        counter = "live_commit_success"
        outcome = "success"
        bump(engine, "commit_success")
    elif attempted:
        counter = "live_commit_attempted"
        outcome = "failed"
        bump(engine, "commit_attempt")
    record_live_event(
        engine,
        event="live_commit",
        pair=pair,
        outcome=outcome,
        reason=reason or reject_reason,
        counter=counter,
        log_component="execution",
        commit_attempted=attempted,
        commit_success=success,
        score=round(score, 2),
        threshold=round(threshold, 2),
        reject=reject_reason or "-",
    )
    setattr(engine, "_live_monitor_last_commit_ts", time.time())
    setattr(engine, "_live_monitor_last_commit_outcome", outcome)


def log_order_sent(
    engine: Any,
    *,
    pair: str,
    side: str,
    qty: float,
    price: float,
    notional_quote: float,
    order_id: str = "",
) -> None:
    record_live_event(
        engine,
        event="order_sent",
        pair=pair,
        outcome="sent",
        log_component="execution",
        side=side,
        qty=round(qty, 8),
        price=round(price, 2),
        notional_quote=round(notional_quote, 0),
        order_id=order_id or "-",
    )


def log_order_fill(
    engine: Any,
    *,
    pair: str,
    filled_qty: float,
    fill_price: float,
    partial: bool,
    order_id: str = "",
) -> None:
    record_live_event(
        engine,
        event="order_fill",
        pair=pair,
        outcome="partial" if partial else "filled",
        log_component="execution",
        filled_qty=round(filled_qty, 8),
        fill_price=round(fill_price, 2),
        order_id=order_id or "-",
    )


def log_position_pnl(
    engine: Any,
    *,
    pair: str,
    pnl_quote: float,
    pnl_pct: float,
    event: str = "position_update",
) -> None:
    record_live_event(
        engine,
        event=event,
        pair=pair,
        outcome="pnl",
        log_component="trade",
        pnl_quote=round(pnl_quote, 2),
        pnl_pct=round(pnl_pct, 4),
    )


def monitor_snapshot(engine: Any) -> dict[str, Any]:
    st = dict(_stats(engine)) if _enabled() else {}
    return {
        "counters": st,
        "last_pair": str(getattr(engine, "_live_monitor_last_pair", "") or ""),
        "last_event": str(getattr(engine, "_live_monitor_last_event", "") or ""),
        "last_event_ts": float(getattr(engine, "_live_monitor_last_event_ts", 0) or 0),
        "last_outcome": str(getattr(engine, "_live_monitor_last_outcome", "") or ""),
        "last_reason": str(getattr(engine, "_live_monitor_last_reason", "") or ""),
        "last_commit_ts": float(getattr(engine, "_live_monitor_last_commit_ts", 0) or 0),
        "last_commit_outcome": str(
            getattr(engine, "_live_monitor_last_commit_outcome", "") or ""
        ),
    }


def emit_heartbeat(
    engine: Any,
    *,
    cycle: int,
    risk: Any | None = None,
    cycle_duration_s: float = 0.0,
    health_payload: dict[str, Any] | None = None,
) -> bool:
    """Write ``data/live/heartbeat.json`` for external dashboards / tail -f checks."""
    if not _enabled():
        return False
    try:
        ensure_directories([DIR_DATA_LIVE])
        from core.ops.startup_lifecycle import trading_active

        until = float(getattr(engine, "_warmup_until", 0) or 0)
        warmup_remaining = max(0.0, until - time.time()) if until > 0 else 0.0
        mode = str(getattr(engine, "mode", getattr(config, "TRADING_MODE", "paper"))).lower()
        equity = 0.0
        cash = 0.0
        try:
            equity = float(getattr(engine, "_dashboard_equity", 0) or 0)
        except Exception:
            pass
        if equity <= 0 and risk is not None:
            try:
                equity = float(
                    getattr(getattr(risk, "state", None), "current_capital", 0) or 0
                )
            except Exception:
                pass
        if equity <= 0:
            try:
                equity = float(engine.get_balance() or 0)
            except Exception:
                pass
        try:
            cash = float(getattr(engine, "_last_quote_cash", 0) or 0)
        except Exception:
            pass
        open_n = len(getattr(engine, "open_positions", []) or [])
        if risk is not None:
            try:
                open_n = int(getattr(getattr(risk, "state", None), "open_positions", open_n) or open_n)
            except Exception:
                pass

        last_trace = getattr(engine, "_last_decision_trace", None)
        trace_hint: dict[str, Any] = {}
        if isinstance(last_trace, dict):
            trace_hint = {
                "pair": str(last_trace.get("pair") or ""),
                "live_allow": bool(last_trace.get("live_allow")),
                "execution_allowed": bool(last_trace.get("execution_allowed")),
                "reject_reason": str(last_trace.get("reject_reason") or ""),
                "final_live_score": float(last_trace.get("final_live_score") or 0),
            }

        payload = {
            "updated_at": time.time(),
            "cycle": int(cycle),
            "mode": mode,
            "trading_active": bool(trading_active(engine)),
            "trading_enabled": bool(getattr(engine, "_trading_enabled", False)),
            "eligible_after_warmup": bool(
                getattr(engine, "_trading_eligible_after_warmup", False)
            ),
            "warmup_remaining_s": round(warmup_remaining, 1),
            "safe_mode": bool(getattr(engine, "_safe_mode_active", False)),
            "equity_quote": round(equity, 2),
            "current_equity": round(equity, 2),
            "cash_quote": round(cash, 2),
            "quote_asset": str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT"),
            "open_positions": open_n,
            "cycle_duration_s": round(float(cycle_duration_s or 0), 2),
            "health_ok": bool((health_payload or {}).get("ok", True)),
            "health_checks": (health_payload or {}).get("checks", []),
            "last_decision": trace_hint,
            "monitoring": monitor_snapshot(engine),
            "bot_uptime_s": round(
                max(0.0, time.time() - float(getattr(engine, "_bot_started_at", 0) or 0)),
                1,
            ),
        }
        ok = atomic_write_json(str(LIVE_HEARTBEAT_PATH), payload)
        if int(cycle) % int(getattr(config, "HEARTBEAT_LOG_EVERY_N_CYCLES", 10) or 10) == 1:
            log.info(
                "[HEARTBEAT] cycle=%s mode=%s trading_active=%s open=%s equity=%.0f path=%s",
                cycle,
                mode,
                payload["trading_active"],
                open_n,
                equity,
                LIVE_HEARTBEAT_PATH,
            )
        return ok
    except Exception as exc:
        log.debug("[HEARTBEAT] emit failed: %s", exc)
        return False


def emit_status_summary(
    engine: Any,
    *,
    cycle: int,
    risk: Any | None = None,
) -> None:
    """Periodic human-readable status block in main log."""
    if not _enabled():
        return
    every = int(getattr(config, "STATUS_SUMMARY_EVERY_N_CYCLES", 5) or 5)
    if every <= 0 or int(cycle) % every != 0:
        return
    snap = monitor_snapshot(engine)
    st = snap.get("counters") or {}
    mode = str(getattr(engine, "mode", "?"))
    try:
        from core.ops.startup_lifecycle import trading_active

        active = trading_active(engine)
    except Exception:
        active = False
    open_n = 0
    if risk is not None:
        try:
            open_n = int(getattr(getattr(risk, "state", None), "open_positions", 0) or 0)
        except Exception:
            pass
    log.warning(
        "[LIVE_STATUS] cycle=%s mode=%s trading_active=%s open_positions=%s "
        "evaluated=%s qualified=%s blocked=%s commits_ok=%s commits_blk=%s "
        "pipeline_reject=%s last_pair=%s last_reason=%s",
        cycle,
        mode,
        active,
        open_n,
        st.get("pairs_evaluated", 0),
        st.get("execution_qualified", 0),
        st.get("execution_blocked", 0),
        st.get("live_commit_success", 0),
        st.get("live_commit_blocked", 0),
        st.get("pipeline_reject", 0),
        snap.get("last_pair") or "-",
        snap.get("last_reason") or "-",
    )
    if int(cycle) % 100 == 0:
        emit_qualified_funnel(engine, cycle=cycle)
    if int(cycle) % 60 == 0:
        warmup_until = float(getattr(engine, "_warmup_until", 0) or 0)
        warmup_remaining = max(0.0, warmup_until - time.time()) if warmup_until > 0 else 0.0
        safe_mode = bool(getattr(engine, "_safe_mode_active", False))
        foundation = dict(getattr(engine, "_last_health_tick", {}) or {})
        foundation_ok = bool(foundation.get("ok", True))
        exchange_ready = bool(getattr(engine, "_exchange_ready", False))
        ws_ready = False
        if True:
            try:
                from core.exchange.bybit_ws_manager import get_ws_dashboard_snapshot

                ws_ready = bool(get_ws_dashboard_snapshot().get("ws_connected"))
            except Exception:
                ws_ready = False
        risk_ready = True
        if risk is not None:
            try:
                risk_ready = bool(float(getattr(getattr(risk, "state", None), "current_capital", 0) or 0) > 0)
            except Exception:
                risk_ready = False
        result = bool(
            active
            and not safe_mode
            and foundation_ok
            and exchange_ready
            and (ws_ready or str(getattr(config, "EXCHANGE", "")).lower() != "bybit")
            and risk_ready
        )
        log.warning(
            "[TRADING_GATE_ROOT_CAUSE] warmup=%.0fs safe_mode=%s foundation_health=%s exchange_ready=%s ws_ready=%s risk_ready=%s result=%s",
            warmup_remaining,
            safe_mode,
            foundation_ok,
            exchange_ready,
            ws_ready,
            risk_ready,
            result,
        )
    try:
        log_event(
            "system",
            "live_status_summary",
            "periodic_status",
            cycle=cycle,
            mode=mode,
            trading_active=active,
            open_positions=open_n,
            **{k: int(st.get(k, 0) or 0) for k in _COUNTERS},
        )
    except Exception:
        pass


def emit_qualified_funnel(engine: Any, *, cycle: int = 0) -> None:
    """Rolling funnel visibility — observability only."""
    if not _enabled():
        return
    st = _stats(engine)
    log.warning(
        "[QUALIFIED_FUNNEL] cycle=%s scanner_ranked=%s scanner_forwarded=%s "
        "qualified=%s pipeline_reject=%s execution_reject=%s governance_reject=%s "
        "commit_attempt=%s commit_success=%s",
        cycle,
        st.get("scanner_ranked", 0),
        st.get("scanner_forwarded", 0),
        st.get("qualified", st.get("execution_qualified", 0)),
        st.get("pipeline_reject", 0),
        st.get("execution_reject", st.get("execution_blocked", 0)),
        st.get("governance_reject", 0),
        int(st.get("commit_attempt", 0) or 0) + int(st.get("live_commit_attempted", 0) or 0),
        int(st.get("commit_success", 0) or 0) + int(st.get("live_commit_success", 0) or 0),
    )


def bump_funnel(engine: Any, counter: str, *, n: int = 1) -> None:
    """Public helper for scanner / governance paths."""
    bump(engine, counter, n=n)


def reset_cycle_counters(engine: Any) -> None:
    """Optional per-cycle reset — disabled by default (cumulative session stats)."""
    if not bool(getattr(config, "LIVE_MONITOR_RESET_EACH_CYCLE", False)):
        return
    setattr(engine, "_live_monitor_stats", {k: 0 for k in _COUNTERS})
