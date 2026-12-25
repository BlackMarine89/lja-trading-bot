"""
Restart recovery pipeline — ML memory + orchestration continuity.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def run_runtime_restore(engine: Any, *, risk: Any | None = None) -> dict[str, Any]:
    """
    On startup:
      RESTORE_POLICY_MEMORY
      RESTORE_SHADOW_POSITIONS
      RESTORE_QUEUE_STATE
      RESTORE_GOVERNANCE_STATE
      RESTORE_EXPLORATION_STATE
      RESTORE_PAIR_LOCKS
    """
    report: dict[str, Any] = {
        "ok": True,
        "warnings": [],
        "failures": [],
        "steps": {},
    }

    if not bool(getattr(config, "SHADOW_RUNTIME_RESTORE_ENABLED", True)):
        log.info("[RUNTIME_RESTORE_OK] restore disabled by config")
        return report

    store = None
    try:
        from core.ml import shadow_portfolio_engine as spe

        store = spe.load_store(force=True)
        if spe.should_rebuild_ghost_state(store):
            spe.safe_shadow_state_rebuild(reason="runtime_restore_ghost")
            store = spe.load_store(force=True)
        defer_sanitizer = bool(
            getattr(config, "HISTORICAL_MEMORY_SANITIZER_DEFER_ON_STARTUP", True)
        )
        if defer_sanitizer:
            setattr(engine, "_historical_sanitizer_deferred", True)
            report["steps"]["historical_sanitizer"] = {"deferred": True}
            log.info(
                "[HISTORICAL_SANITIZER] startup deferred — runs after cycle %s",
                int(getattr(config, "HISTORICAL_MEMORY_SANITIZER_DEFER_CYCLE", 5) or 5),
            )
        else:
            try:
                from core.ml.historical_memory_sanitizer import run_historical_memory_sanitizer

                san_report = run_historical_memory_sanitizer(store, persist=True)
                report["steps"]["historical_sanitizer"] = {
                    "removed": san_report.get("corrupted_trades_removed"),
                    "rebuilt": san_report.get("policies_rebuilt"),
                }
                store = spe.load_store(force=True)
            except Exception as e:
                report["warnings"].append(f"historical_sanitizer:{e}")
        for _pid, port in (store.get("portfolios") or {}).items():
            spe.recompute_portfolio_stats(port)
        spe.persist_store(store)
        report["steps"]["shadow_positions"] = {
            "policies": len(store.get("portfolios") or {}),
        }
        log.info("[ORCH_RESTORE] RESTORE_SHADOW_POSITIONS ok")
    except Exception as e:
        report["failures"].append(f"shadow_positions:{e}")
        log.warning("[RUNTIME_RESTORE_FAIL] RESTORE_SHADOW_POSITIONS %s", e)

    if store is not None:
        try:
            from core.ml.policy_peak_equity import restore_policy_peak_memory

            report["steps"]["policy_memory"] = restore_policy_peak_memory(store)
        except Exception as e:
            report["warnings"].append(f"policy_memory:{e}")

    # RESTORE_QUEUE_STATE + locks + exploration + governance pressure
    try:
        from core.ops.shadow_orchestration_persistence import get_orchestration_manager

        orch = get_orchestration_manager()
        meta = orch.restore(engine)
        report["steps"]["queue_state"] = meta
        log.info("[ORCH_RESTORE] RESTORE_QUEUE_STATE ok")
    except Exception as e:
        report["warnings"].append(f"queue_state:{e}")

    # RESTORE_GOVERNANCE_STATE (throttle cache optional reset is config-driven)
    try:
        from core.ml import shadow_throttle as sth

        throttle_persist = bool(getattr(config, "SHADOW_THROTTLE_PERSIST_ENABLED", True))
        throttle_reset = bool(getattr(config, "SHADOW_RESET_THROTTLE_CACHE_ON_STARTUP", False))
        if throttle_persist and not throttle_reset:
            restored = sth.restore_throttle_from_disk()
            report["steps"]["governance_state"] = {
                "throttle": "restored" if restored else "restore_empty",
            }
        elif throttle_reset:
            sth.reset_throttle_runtime_cache()
            report["steps"]["governance_state"] = {"throttle": "reset_on_startup"}
        else:
            report["steps"]["governance_state"] = {"throttle": "preserved_in_memory"}
    except Exception as e:
        report["warnings"].append(f"governance:{e}")

    # RESTORE_EXPLORATION_STATE marker on engine
    try:
        exp = getattr(engine, "_shadow_exploration_state", None)
        if not isinstance(exp, dict):
            setattr(engine, "_shadow_exploration_state", {})
        report["steps"]["exploration_state"] = {"keys": len(exp or {})}
    except Exception as e:
        report["warnings"].append(f"exploration:{e}")

    # RESTORE_PAIR_LOCKS — applied via orchestration restore
    report["steps"]["pair_locks"] = {
        "count": len(getattr(engine, "_shadow_pair_locks", {}) or {}),
    }

    report["ok"] = len(report["failures"]) == 0
    if report["failures"]:
        log.error("[RUNTIME_RESTORE_FAIL] failures=%s", report["failures"])
    elif report["warnings"]:
        log.warning("[RUNTIME_RESTORE_WARN] warnings=%s", report["warnings"])
        log.info("[RUNTIME_RESTORE_OK] steps=%s", list(report["steps"].keys()))
    else:
        log.info("[RUNTIME_RESTORE_OK] steps=%s", list(report["steps"].keys()))

    try:
        from core.ml.startup_reconcile import reconcile_runtime_state_from_shadow_store

        rec = reconcile_runtime_state_from_shadow_store(
            engine, risk=risk, store=store
        )
        report["steps"]["startup_reconcile"] = rec.get("snapshot") or {}
    except Exception as e:
        report["warnings"].append(f"startup_reconcile:{e}")

    setattr(engine, "_runtime_restore_report", report)
    return report
