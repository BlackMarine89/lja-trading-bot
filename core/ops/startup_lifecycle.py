"""
SAFE startup lifecycle — trading disabled until warmup + integrity checks pass.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import config
from core.ops.engine_metadata import ensure_metadata_exists, load_metadata
from core.ops.health_monitor import HealthMonitor
from core.ops.paths_layout import ensure_directories
from core.ops.reconciliation_engine import run_position_reconciliation
from core.ops.safe_mode import SafeModeReason, get_safe_mode, sync_manual_safe_mode_flag
from core.ops.snapshot_manager import SnapshotManager
from core.ops.structured_logging import log_event, setup_structured_logging

log = logging.getLogger(__name__)


def _default_btc_pair() -> str:
    if True:
        return "BTC/USDT"
    return "BTC/IDR"


class StartupPhase(str, Enum):
    BOOT = "BOOT"
    LOAD_CONFIG = "LOAD_CONFIG"
    VERIFY_DIRECTORIES = "VERIFY_DIRECTORIES"
    VERIFY_SNAPSHOT_INTEGRITY = "VERIFY_SNAPSHOT_INTEGRITY"
    VERIFY_EXCHANGE = "VERIFY_EXCHANGE"
    SYNC_MARKET_DATA = "SYNC_MARKET_DATA"
    REBUILD_INDICATORS = "REBUILD_INDICATORS"
    REBUILD_FEATURE_CACHE = "REBUILD_FEATURE_CACHE"
    POSITION_RECONCILIATION = "POSITION_RECONCILIATION"
    VERIFY_SHADOW_STATE = "VERIFY_SHADOW_STATE"
    WARMUP = "WARMUP"
    WARMUP_COMPLETE = "WARMUP_COMPLETE"
    ENABLE_TRADING = "ENABLE_TRADING"


@dataclass
class StartupContext:
    engine: Any
    risk: Any | None = None
    health: Any | None = None
    mode: str = "paper"
    phases_completed: list[str] = field(default_factory=list)
    trading_enabled: bool = False
    warmup_until: float = 0.0
    warmup_complete: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    reconciliation_ok: bool = True


def _phase(ctx: StartupContext, phase: StartupPhase, detail: str = "") -> None:
    ctx.phases_completed.append(phase.value)
    log_event("startup", phase.value, detail or phase.value)
    log.info("[STARTUP] phase=%s %s", phase.value, detail)


def _preload_candles(pairs: list[str], limit: int = 80) -> tuple[int, int]:
    ok_n = 0
    for pair in pairs[:6]:
        try:
            import data as d

            df = d.fetch_ohlcv(pair, getattr(config, "TIMEFRAME_PRIMARY", "15m"), limit)
            if df is not None and len(df) >= min(30, limit // 2):
                ok_n += 1
        except Exception:
            pass
    return ok_n, min(len(pairs), 6)


def run_startup_lifecycle(
    engine: Any,
    *,
    risk: Any | None = None,
    health: Any | None = None,
    recovery_fn: Any | None = None,
) -> StartupContext:
    setup_structured_logging()
    sm = get_safe_mode()
    if not sync_manual_safe_mode_flag(sm):
        sm.clear()  # fresh boot attempt unless operator flag is set

    ctx = StartupContext(
        engine=engine,
        risk=risk,
        health=health,
        mode=str(getattr(engine, "mode", getattr(config, "TRADING_MODE", "paper"))).lower(),
    )

    _phase(ctx, StartupPhase.BOOT)
    ctx.metadata = ensure_metadata_exists()
    _phase(
        ctx,
        StartupPhase.LOAD_CONFIG,
        f"dev={getattr(config, 'DEVELOPMENT_MODE', False)} epoch={ctx.metadata.get('DATASET_EPOCH')}",
    )

    created = ensure_directories()
    _phase(ctx, StartupPhase.VERIFY_DIRECTORIES, f"created={len(created)}")

    snap_mgr = SnapshotManager()
    loaded = snap_mgr.load()
    if loaded:
        ok, reason = snap_mgr.validate_snapshot(loaded)
        _phase(ctx, StartupPhase.VERIFY_SNAPSHOT_INTEGRITY, f"ok={ok} reason={reason}")
        if not ok:
            sm.enter(SafeModeReason.CORRUPTED_SNAPSHOT, detail=reason)
    else:
        _phase(ctx, StartupPhase.VERIFY_SNAPSHOT_INTEGRITY, "no_prior_snapshot")

    if ctx.mode == "live":
        try:
            import data as d

            btc = d.fetch_ticker(getattr(config, "BTC_PAIR", _default_btc_pair()))
            px = float(btc.get("last") or 0)
            if px <= 0:
                sm.enter(SafeModeReason.EXCHANGE_DESYNC, detail="zero_price")
            setattr(engine, "_last_market_tick_ts", time.time())
            _phase(ctx, StartupPhase.VERIFY_EXCHANGE, f"btc={px:,.0f}")
        except Exception as e:
            sm.enter(SafeModeReason.EXCHANGE_DESYNC, detail=str(e))
            _phase(ctx, StartupPhase.VERIFY_EXCHANGE, f"failed:{e}")
    else:
        _phase(ctx, StartupPhase.VERIFY_EXCHANGE, "paper_skip")

    try:
        import data as d

        btc = d.fetch_ticker(getattr(config, "BTC_PAIR", _default_btc_pair()))
        setattr(engine, "_last_market_tick_ts", time.time())
        _phase(ctx, StartupPhase.SYNC_MARKET_DATA, f"last={float(btc.get('last') or 0):,.0f}")
    except Exception as e:
        _phase(ctx, StartupPhase.SYNC_MARKET_DATA, f"degraded:{e}")

    pairs = list(getattr(config, "TRADE_PAIRS", []) or [_default_btc_pair()])[:6]
    ok_n, tried = _preload_candles(pairs)
    if ok_n < min(2, tried) and tried > 0:
        sm.enter(SafeModeReason.FEATURE_INIT_FAILURE, detail=f"candles={ok_n}/{tried}")
    _phase(ctx, StartupPhase.REBUILD_INDICATORS, f"preloaded={ok_n}/{tried}")

    setattr(engine, "_feature_cache_ready", ok_n >= 1)
    _phase(ctx, StartupPhase.REBUILD_FEATURE_CACHE, f"ready={getattr(engine, '_feature_cache_ready', False)}")

    if recovery_fn is not None and ctx.mode == "live":
        try:
            recovery_fn(engine, risk=risk)
        except Exception as e:
            log.warning("[STARTUP] recovery_fn failed: %s", e)

    if ctx.mode == "paper":
        try:
            from core.ops.reconciliation_engine import repair_paper_position_duplicates

            repair_paper_position_duplicates(engine)
        except Exception as e:
            log.warning("[STARTUP] paper duplicate repair skipped: %s", e)

    recon = run_position_reconciliation(engine)
    ctx.reconciliation_ok = recon.ok
    _phase(
        ctx,
        StartupPhase.POSITION_RECONCILIATION,
        f"ok={recon.ok} severity={recon.severity} issues={len(recon.issues)}",
    )
    if not recon.ok:
        sm.enter(SafeModeReason.RECONCILIATION_FAILURE, detail=recon.severity)

    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.shadow_portfolio_engine import should_rebuild_ghost_state

        store = spe.load_store(force=True)
        if should_rebuild_ghost_state(store):
            spe.safe_shadow_state_rebuild(reason="startup_ghost_reconcile")
        _phase(ctx, StartupPhase.VERIFY_SHADOW_STATE, "verified")
    except Exception as e:
        _phase(ctx, StartupPhase.VERIFY_SHADOW_STATE, f"warn:{e}")

    try:
        from core.ml.runtime_restore import run_runtime_restore

        restore_report = run_runtime_restore(engine, risk=risk)
        detail = "ok" if restore_report.get("ok") else f"warn={restore_report.get('warnings')}"
        _phase(ctx, StartupPhase.VERIFY_SHADOW_STATE, f"runtime_restore:{detail}")
    except Exception as e:
        _phase(ctx, StartupPhase.VERIFY_SHADOW_STATE, f"runtime_restore_failed:{e}")

    warmup_s = float(getattr(config, "WARMUP_MINUTES", 2) or 2) * 60.0
    if bool(getattr(config, "DEVELOPMENT_MODE", False)):
        warmup_s = float(getattr(config, "DEVELOPMENT_WARMUP_MINUTES", 3) or 3) * 60.0
    ctx.warmup_until = time.time() + warmup_s
    setattr(engine, "_warmup_until", ctx.warmup_until)
    _phase(ctx, StartupPhase.WARMUP, f"seconds={warmup_s:.0f}")

    hm = HealthMonitor()
    report = hm.run_boot_checks(engine, risk=risk)
    if not report.ok:
        sm.enter(SafeModeReason.HEALTH_CHECK_FAILED)

    sm.apply_to_engine(engine)
    eligible_after_warmup = (
        report.trading_allowed
        and not sm.active
        and ctx.reconciliation_ok
        and bool(getattr(engine, "_feature_cache_ready", False))
    )
    trading_ok = eligible_after_warmup and time.time() >= ctx.warmup_until

    # ── Trading gate forensic telemetry (monitoring only) ──────────────
    try:
        warmup_remaining_s = max(0.0, float(ctx.warmup_until or 0) - time.time())
    except Exception:
        warmup_remaining_s = 0.0

    exchange_ready = bool(getattr(engine, "_exchange_ready", False))
    if ctx.mode == "paper":
        exchange_ready = True
    risk_ready = bool(getattr(getattr(risk, "state", None), "current_capital", 0) or 0) if risk is not None else False

    ex_mode = str(getattr(config, "EXCHANGE", "") or "").lower()
    ws_ready = ex_mode != "bybit"
    if ex_mode == "bybit":                                          # FIX: cek WS di SEMUA mode (paper+live), bukan hanya live
        try:
            from core.exchange.bybit_ws_manager import get_manager

            mgr = get_manager()
            ws_ready = bool(mgr.is_connected()) if mgr is not None else False
        except Exception:
            ws_ready = False

    log.warning(
        "[TRADING_GATE_FORENSIC] warmup=%.0fs exchange_ready=%s risk_ready=%s ws_ready=%s result=%s",
        warmup_remaining_s,
        exchange_ready,
        risk_ready,
        ws_ready,
        trading_ok,
    )

    ctx.trading_enabled = trading_ok
    setattr(engine, "_trading_eligible_after_warmup", eligible_after_warmup)
    setattr(engine, "_trading_enabled", trading_ok)
    setattr(engine, "_startup_ctx", ctx)

    snap_mgr.save(engine, risk=risk, cycle=0, extra={"phase": "boot_complete"})

    if time.time() >= ctx.warmup_until:
        ctx.warmup_complete = True
        _phase(ctx, StartupPhase.WARMUP_COMPLETE, "immediate")
    else:
        _phase(ctx, StartupPhase.WARMUP_COMPLETE, f"pending_until={ctx.warmup_until:.0f}")

    _phase(
        ctx,
        StartupPhase.ENABLE_TRADING,
        f"enabled={trading_ok} safe_mode={sm.active}",
    )
    emit_boot_forensic(engine, ctx, risk=risk)
    try:
        from core.ops.boot_api_grace import mark_boot_started

        mark_boot_started(engine=engine)
    except Exception:
        log.debug("[BOOT] boot_api_grace mark skipped", exc_info=True)
    return ctx


def emit_boot_forensic(engine: Any, ctx: StartupContext, *, risk: Any | None = None) -> None:
    """P0 boot snapshot for post-restart diagnosis."""
    from core.ops.runtime_authority import get_active_lock_owner, init_runtime_identity, is_lock_owner

    init_runtime_identity()
    lock = get_active_lock_owner() or {}
    capital = 0.0
    if risk is not None:
        try:
            capital = float(getattr(getattr(risk, "state", None), "current_capital", 0) or 0)
        except Exception:
            capital = 0.0
    if capital <= 0:
        try:
            capital = float(getattr(engine, "get_balance", lambda: 0)() or 0)
        except Exception:
            pass

    existing = bool(lock.get("pid")) and not bool(lock.get("is_self"))
    log.warning(
        "[BOOT_FORENSIC] runtime_owner=%s boot_uuid=%s pid=%s lock_valid=%s "
        "existing_runtime=%s exchange=%s mode=%s capital=%.4f",
        lock.get("instance_id") or "self",
        lock.get("boot_uuid") or "—",
        lock.get("pid") or os.getpid(),
        is_lock_owner(),
        existing,
        str(getattr(config, "EXCHANGE", "?")),
        ctx.mode,
        capital,
    )
    try:
        from core.ops.runtime_incidents import record_incident

        record_incident(
            "runtime_boot",
            detail=f"mode={ctx.mode}",
            boot_uuid=lock.get("boot_uuid"),
            pid=lock.get("pid"),
            exchange=str(getattr(config, "EXCHANGE", "")),
        )
    except Exception:
        pass


def trading_active(engine: Any) -> bool:
    until = float(getattr(engine, "_warmup_until", 0) or 0)
    if until > 0 and time.time() < until:
        return False
    if bool(getattr(engine, "_safe_mode_trading_blocked", False)):
        return False
    if bool(getattr(engine, "_safe_mode_active", False)):
        return False
    if bool(getattr(engine, "_trading_enabled", False)):
        return True
    if bool(getattr(engine, "_trading_eligible_after_warmup", False)):
        setattr(engine, "_trading_enabled", True)
        return True
    return False
