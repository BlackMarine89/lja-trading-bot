"""
Post-restart stabilization for recovered live positions.

State machine:
  RECOVERED → GRACE_PERIOD → MARKET_VALIDATION → REVALIDATED → NORMAL_OPERATION

Fail-safe: forces release after MAX_RECOVERY_LOCK_SECONDS so exits cannot deadlock.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

STATE_RECOVERED = "RECOVERED"
STATE_GRACE_PERIOD = "GRACE_PERIOD"
STATE_MARKET_VALIDATION = "MARKET_VALIDATION"
STATE_REVALIDATED = "REVALIDATED"
STATE_NORMAL = "NORMAL_OPERATION"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def grace_seconds() -> float:
    return max(0.0, float(getattr(config, "RECOVERY_GRACE_SECONDS", 120) or 120))


def max_recovery_lock_seconds() -> float:
    return max(
        grace_seconds(),
        float(getattr(config, "MAX_RECOVERY_LOCK_SECONDS", 180) or 180),
    )


def min_market_updates() -> int:
    return max(1, int(getattr(config, "RECOVERY_MIN_MARKET_UPDATES", 2) or 2))


def ticker_max_age_s() -> float:
    return max(5.0, float(getattr(config, "RECOVERY_TICKER_MAX_AGE_S", 45) or 45))


def recovery_elapsed_s(pos: Any) -> float:
    """Elapsed since last recovery stamp (restart), not original position open time."""
    t0 = _f(getattr(pos, "recovery_stabilization_at", 0))
    if t0 <= 0:
        t0 = _f(getattr(pos, "recovered_at", 0))
    if t0 <= 0:
        return 0.0
    return max(0.0, time.time() - t0)


def _snap_ts(snap: dict[str, Any]) -> float:
    for key in ("timestamp", "ts", "fetched_at", "updated_at", "datetime"):
        v = snap.get(key)
        if v is not None:
            try:
                t = float(v)
                if t > 1e12:
                    t /= 1000.0
                if t > 0:
                    return t
            except (TypeError, ValueError):
                pass
    return 0.0


def _spread_pct(snap: dict[str, Any]) -> float:
    try:
        bid = _f(snap.get("bid"))
        ask = _f(snap.get("ask"))
        last = _f(snap.get("last")) or _f(snap.get("close"))
        if bid > 0 and ask > 0:
            mid = (bid + ask) / 2.0
            return ((ask - bid) / mid) * 100.0 if mid > 0 else 99.0
        return _f(snap.get("spread_pct"))
    except Exception:
        return 99.0


def _set_state(pos: Any, state: str) -> None:
    setattr(pos, "recovery_state", state)


def _get_state(pos: Any) -> str:
    return str(getattr(pos, "recovery_state", "") or STATE_RECOVERED)


def stamp_recovered_position(
    pos: Any,
    *,
    recovery_source: str = "persistence",
    recovery_cycle: int = 0,
) -> None:
    """Mark restored position; defer stale trailing until validation or fail-safe."""
    now = time.time()
    grace = grace_seconds()
    had_trail = bool(getattr(pos, "trailing_active", False))
    trail_stop = _f(getattr(pos, "trailing_stop", 0))

    setattr(pos, "recovered", True)
    setattr(pos, "recovered_at", now)
    setattr(pos, "recovery_stabilization_at", now)
    setattr(pos, "recovery_cycle", int(recovery_cycle))
    setattr(pos, "recovery_grace_until", now + grace)
    setattr(pos, "recovery_source", str(recovery_source or "persistence"))
    setattr(pos, "market_revalidated", False)
    setattr(pos, "recovery_market_updates", 0)
    setattr(pos, "recovery_trail_deferred", had_trail)
    setattr(pos, "_persisted_trailing_stop", trail_stop if had_trail else 0.0)
    setattr(pos, "recovery_failsafe_active", False)
    setattr(pos, "validation_fail_reasons", [])
    setattr(pos, "recovery_suppressed_exit_count", 0)
    _set_state(pos, STATE_GRACE_PERIOD)
    setattr(pos, "recovery_protected", True)

    if had_trail and grace > 0:
        pos.trailing_active = False
        log.warning(
            "[RECOVERY_TRAIL_REBUILD] pair=%s deferred persisted trail=%.0f grace=%.0fs",
            getattr(pos, "pair", "?"),
            trail_stop,
            grace,
        )

    log.warning(
        "[RECOVERY_GRACE] pair=%s remaining=%.0fs source=%s cycle=%s trail_deferred=%s",
        getattr(pos, "pair", "?"),
        grace,
        recovery_source,
        recovery_cycle,
        had_trail,
    )
    log.info(
        "[RECOVERY_PROTECTION] pair=%s state=%s grace_until=%.0f",
        getattr(pos, "pair", "?"),
        STATE_GRACE_PERIOD,
        getattr(pos, "recovery_grace_until", 0),
    )


def in_recovery_grace(pos: Any) -> bool:
    if not bool(getattr(pos, "recovered", False)):
        return False
    until = _f(getattr(pos, "recovery_grace_until", 0))
    return until > 0 and time.time() < until


def grace_remaining_s(pos: Any) -> float:
    if not bool(getattr(pos, "recovered", False)):
        return 0.0
    return max(0.0, _f(getattr(pos, "recovery_grace_until", 0)) - time.time())


def is_failsafe_released(pos: Any) -> bool:
    return bool(getattr(pos, "recovery_failsafe_active", False))


def is_fully_operational(pos: Any) -> bool:
    if not bool(getattr(pos, "recovered", False)):
        return True
    if is_failsafe_released(pos):
        return True
    if not bool(getattr(pos, "market_revalidated", False)):
        return False
    if in_recovery_grace(pos):
        return False
    if bool(getattr(pos, "recovery_trail_deferred", False)):
        return False
    return True


def protection_active(pos: Any) -> bool:
    """True while any recovery stabilization still applies (dashboard)."""
    if not bool(getattr(pos, "recovered", False)):
        return False
    if is_fully_operational(pos) and not in_recovery_grace(pos):
        return False
    if in_recovery_grace(pos):
        return True
    if not bool(getattr(pos, "market_revalidated", False)) and not is_failsafe_released(pos):
        return True
    return bool(getattr(pos, "recovery_trail_deferred", False))


def apply_failsafe_release(pos: Any) -> bool:
    """Force normal operation after max lock time — prevents permanent suppression."""
    if not bool(getattr(pos, "recovered", False)):
        return False
    if is_failsafe_released(pos):
        return False
    if in_recovery_grace(pos):
        return False
    elapsed = recovery_elapsed_s(pos)
    if elapsed < max_recovery_lock_seconds():
        return False

    setattr(pos, "recovery_failsafe_active", True)
    setattr(pos, "market_revalidated", True)
    setattr(pos, "recovery_trail_deferred", False)
    setattr(pos, "recovery_protected", False)
    _set_state(pos, STATE_NORMAL)
    _maybe_clear_recovered_safe_mode(pos, context="failsafe_release")
    reasons = list(getattr(pos, "validation_fail_reasons", []) or [])
    reasons.append("failsafe_max_lock_elapsed")
    setattr(pos, "validation_fail_reasons", reasons[-8:])

    log.warning(
        "[RECOVERY_FAILSAFE_RELEASE] pair=%s elapsed=%.0fs max_lock=%.0fs "
        "updates=%s grace_remaining=%.0fs",
        getattr(pos, "pair", "?"),
        elapsed,
        max_recovery_lock_seconds(),
        int(getattr(pos, "recovery_market_updates", 0) or 0),
        grace_remaining_s(pos),
    )
    return True


def validate_market_snapshot(
    snap: dict[str, Any],
    *,
    pos: Any | None = None,
) -> dict[str, Any]:
    """
    Explicit market checks. Tickers without timestamps still pass if price is live
  (fetched this cycle) — fixes permanent revalidated=False deadlock.
    """
    snap = snap if isinstance(snap, dict) else {}
    now = time.time()
    last_px = _f(snap.get("last")) or _f(snap.get("bid")) or _f(snap.get("close"))
    bid = _f(snap.get("bid"))
    ask = _f(snap.get("ask"))
    ts = _snap_ts(snap)
    has_ts = ts > 0
    age_s = (now - ts) if has_ts else 0.0
    market_age_ms = age_s * 1000.0 if has_ts else 0.0

  # Price present = live quote this cycle (fetch_ticker often has no timestamp)
    ticker_ok = last_px > 0
    if has_ts:
        ticker_ok = ticker_ok and age_s <= ticker_max_age_s()

    orderbook_ok = (bid > 0 and ask > 0) or (last_px > 0)
    spread = _spread_pct(snap)
    max_spread = float(getattr(config, "RECOVERY_MAX_SPREAD_PCT", 2.5) or 2.5)
    if bid > 0 and ask > 0:
        spread_ok = spread <= max_spread
    else:
        spread_ok = True  # degrade gracefully when book incomplete

    reasons: list[str] = []
    if last_px <= 0:
        reasons.append("no_price")
    if has_ts and age_s > ticker_max_age_s():
        reasons.append("stale_timestamp")
    if bid > 0 and ask > 0 and not spread_ok:
        reasons.append("spread_wide")

    update_count = int(getattr(pos, "recovery_market_updates", 0) or 0) if pos else 0
    fresh_updates_ok = ticker_ok and update_count >= min_market_updates()
    final = ticker_ok and orderbook_ok and spread_ok and fresh_updates_ok

    return {
        "ticker_ok": ticker_ok,
        "orderbook_ok": orderbook_ok,
        "spread_ok": spread_ok,
        "fresh_updates_ok": fresh_updates_ok,
        "market_age_ms": market_age_ms,
        "update_count": update_count,
        "spread_pct": spread,
        "final": final,
        "fail_reasons": reasons,
    }


def _log_revalidation_check(pos: Any, chk: dict[str, Any], *, final_pass: bool) -> None:
    bucket = int(time.time() // 45)
    if int(getattr(pos, "_reval_log_bucket", -1)) == bucket and not final_pass:
        return
    setattr(pos, "_reval_log_bucket", bucket)
    log.info(
        "[RECOVERY_REVALIDATION_CHECK] pair=%s ticker_ok=%s orderbook_ok=%s spread_ok=%s "
        "market_age_ms=%.0f update_count=%s final=%s reasons=%s",
        getattr(pos, "pair", "?"),
        chk.get("ticker_ok"),
        chk.get("orderbook_ok"),
        chk.get("spread_ok"),
        _f(chk.get("market_age_ms")),
        chk.get("update_count"),
        final_pass,
        ",".join(chk.get("fail_reasons") or []) or "-",
    )


def _maybe_clear_recovered_safe_mode(pos: Any, *, context: str) -> None:
    """Enable profit lock / full exit stack once recovery market checks pass."""
    if not bool(getattr(pos, "recovered", False)):
        return
    if not bool(getattr(pos, "safe_mode", False)):
        return
    if not bool(getattr(config, "RECOVERY_CLEAR_SAFE_MODE_ON_REVALIDATE", True)):
        return
    setattr(pos, "safe_mode", False)
    setattr(pos, "_monitor_state_dirty", True)
    log.info(
        "[RECOVERY_SAFE_MODE_CLEAR] pair=%s context=%s state=%s",
        getattr(pos, "pair", "?"),
        context,
        _get_state(pos),
    )


def _complete_revalidation(pos: Any, chk: dict[str, Any]) -> None:
    setattr(pos, "market_revalidated", True)
    setattr(pos, "validation_fail_reasons", [])
    still_grace = in_recovery_grace(pos)
    if still_grace:
        _set_state(pos, STATE_GRACE_PERIOD)
    else:
        _set_state(pos, STATE_REVALIDATED)
    if bool(getattr(pos, "recovery_trail_deferred", False)) and not still_grace:
        setattr(pos, "recovery_trail_deferred", False)
        log.info(
            "[RECOVERY_TRAIL_REBUILD] pair=%s trail will rebuild from live prices "
            "(persisted_stop=%.0f)",
            getattr(pos, "pair", "?"),
            _f(getattr(pos, "_persisted_trailing_stop", 0)),
        )
    if not still_grace and not bool(getattr(pos, "recovery_trail_deferred", False)):
        _set_state(pos, STATE_NORMAL)
    _maybe_clear_recovered_safe_mode(pos, context="revalidation_complete")
    setattr(pos, "recovery_protected", protection_active(pos))
    log.info(
        "[RECOVERY_REVALIDATION] pair=%s ticker_ok=%s orderbook_ok=%s spread=%.2f%% "
        "updates=%s state=%s grace_remaining=%.0fs",
        getattr(pos, "pair", "?"),
        chk.get("ticker_ok"),
        chk.get("orderbook_ok"),
        _f(chk.get("spread_pct")),
        int(getattr(pos, "recovery_market_updates", 0) or 0),
        _get_state(pos),
        grace_remaining_s(pos),
    )


def tick_market_revalidation(pos: Any, coin_snap: dict[str, Any] | None) -> None:
    """Advance recovery state machine each live position check."""
    if not bool(getattr(pos, "recovered", False)):
        return

    apply_failsafe_release(pos)
    if is_failsafe_released(pos):
        return

    if bool(getattr(pos, "market_revalidated", False)):
        if not in_recovery_grace(pos) and _get_state(pos) not in (STATE_NORMAL, STATE_REVALIDATED):
            _set_state(pos, STATE_NORMAL if not getattr(pos, "recovery_trail_deferred", False) else STATE_REVALIDATED)
        if not in_recovery_grace(pos):
            _maybe_clear_recovered_safe_mode(pos, context="revalidated_tick")
        setattr(pos, "recovery_protected", protection_active(pos))
        return

    snap = coin_snap if isinstance(coin_snap, dict) else {}
    chk_pre = validate_market_snapshot(snap, pos=pos)

    if chk_pre["ticker_ok"]:
        n = int(getattr(pos, "recovery_market_updates", 0) or 0) + 1
        setattr(pos, "recovery_market_updates", n)
        chk_pre["update_count"] = n
        chk_pre["fresh_updates_ok"] = n >= min_market_updates()
        chk_pre["final"] = (
            chk_pre["ticker_ok"]
            and chk_pre["orderbook_ok"]
            and chk_pre["spread_ok"]
            and chk_pre["fresh_updates_ok"]
        )

    setattr(pos, "validation_fail_reasons", list(chk_pre.get("fail_reasons") or []))

    if not in_recovery_grace(pos):
        _set_state(pos, STATE_MARKET_VALIDATION)

    _log_revalidation_check(pos, chk_pre, final_pass=bool(chk_pre.get("final")))

    if chk_pre.get("final"):
        _complete_revalidation(pos, chk_pre)
        return

    # Grace ended + enough live price ticks without strict book — auto-pass validation
    if (
        not in_recovery_grace(pos)
        and chk_pre["ticker_ok"]
        and int(getattr(pos, "recovery_market_updates", 0) or 0) >= min_market_updates()
    ):
        relaxed = dict(chk_pre)
        relaxed["spread_ok"] = True
        relaxed["final"] = True
        relaxed["fail_reasons"] = ["relaxed_post_grace"]
        log.info(
            "[RECOVERY_REVALIDATION] pair=%s relaxed_pass updates=%s (spread/book degraded)",
            getattr(pos, "pair", "?"),
            relaxed["update_count"],
        )
        _complete_revalidation(pos, relaxed)


def should_defer_trailing_evaluation(pos: Any) -> tuple[bool, str]:
    if getattr(pos, "safe_mode", False):
        return False, ""
    if not bool(getattr(pos, "recovered", False)):
        return False, ""
    apply_failsafe_release(pos)
    if is_failsafe_released(pos) or is_fully_operational(pos):
        return False, ""
    if in_recovery_grace(pos):
        return True, "recovery_grace"
    if not bool(getattr(pos, "market_revalidated", False)):
        return True, "awaiting_revalidation"
    return bool(getattr(pos, "recovery_trail_deferred", False)), "trail_rebuild"


def exit_class(reason: str) -> str:
    u = (reason or "").upper()
    if "STOP" in u and "LOSS" in u:
        return "hard_sl"
    if "HARD STOP" in u:
        return "hard_sl"
    if "PROFIT FLOOR" in u:
        return "profit_floor"
    if any(k in u for k in ("EMERGENCY", "CATASTROPH", "LIQUIDAT", "DESYNC", "WALLET")):
        return "hard_emergency"
    if "PROFIT LOCK" in u:
        return "profit_lock"
    if "TRAILING" in u:
        return "trailing"
    if "TAKE PROFIT" in u:
        return "take_profit"
    if "QUALITY" in u or "PQS" in u:
        return "pqs"
    if any(k in u for k in ("MAX SWING", "FUSE", "TIME EXIT", "DEADLOCK")):
        return "time"
    return "soft"


def exit_priority(
    reason: str,
    pos: Any,
    *,
    current: float = 0.0,
    pqs_result: Any = None,
) -> str:
    """
    HIGH — always allowed during recovery.
    MEDIUM — allowed after grace / fail-safe.
    LOW — suppressed until fully operational.
    """
    cls = exit_class(reason)
    if cls in ("hard_sl", "hard_emergency"):
        return "HIGH"
    if cls == "profit_lock":
        return "HIGH"
    pqs = -1.0
    if pqs_result is not None:
        pqs = _f(getattr(pqs_result, "pqs", -1), -1.0)
    if cls == "pqs" and pqs >= 0 and pqs < 0.10:
        return "HIGH"
    if cls == "trailing":
        peak = _f(getattr(pos, "peak_profit_pct", 0))
        trigger = float(getattr(config, "PROFIT_LOCK_TRIGGER", 0.012) or 0.012)
        if peak >= trigger or peak >= 0.03:
            return "HIGH"
        return "MEDIUM"
    if cls == "take_profit":
        return "MEDIUM"
    if cls == "pqs":
        return "MEDIUM"
    if cls == "time":
        return "LOW"
    return "LOW"


def is_hard_exit_allowed(reason: str) -> bool:
    return exit_class(reason) in ("hard_sl", "hard_emergency")


def evaluate_exit_suppression(
    pos: Any,
    reason: str,
    *,
    current: float = 0.0,
    pqs_result: Any = None,
) -> tuple[bool, str]:
    if not reason or not bool(getattr(pos, "recovered", False)):
        return False, ""

    apply_failsafe_release(pos)
    priority = exit_priority(reason, pos, current=current, pqs_result=pqs_result)

    if is_failsafe_released(pos) or is_fully_operational(pos):
        if in_recovery_grace(pos) and priority != "HIGH":
            detail = f"recovery_grace:{exit_class(reason)}"
        else:
            return False, ""

    elif in_recovery_grace(pos):
        if priority == "HIGH":
            return False, ""
        detail = f"recovery_grace:{exit_class(reason)}"
    elif priority == "HIGH":
        return False, ""
    elif priority == "MEDIUM":
        return False, ""
    else:
        if bool(getattr(pos, "market_revalidated", False)):
            return False, ""
        detail = f"market_not_revalidated:{exit_class(reason)}"

    cnt = int(getattr(pos, "recovery_suppressed_exit_count", 0) or 0) + 1
    setattr(pos, "recovery_suppressed_exit_count", cnt)
    log.warning(
        "[RECOVERY_EXIT_SUPPRESSED] pair=%s priority=%s type=%s reason=%s detail=%s "
        "grace_remaining=%.0fs revalidated=%s state=%s elapsed=%.0fs",
        getattr(pos, "pair", "?"),
        priority,
        exit_class(reason).upper(),
        (reason or "")[:72],
        detail,
        grace_remaining_s(pos),
        bool(getattr(pos, "market_revalidated", False)),
        _get_state(pos),
        recovery_elapsed_s(pos),
    )
    return True, detail


def recovery_health(pos: Any) -> dict[str, Any]:
    apply_failsafe_release(pos)
    return {
        "recovery_state": _get_state(pos),
        "recovery_elapsed_seconds": round(recovery_elapsed_s(pos), 1),
        "recovery_grace_remaining": round(grace_remaining_s(pos), 0),
        "market_revalidated": bool(getattr(pos, "market_revalidated", False)),
        "validation_fail_reasons": list(getattr(pos, "validation_fail_reasons", []) or [])[:6],
        "recovery_failsafe_active": bool(getattr(pos, "recovery_failsafe_active", False)),
        "recovery_protected": protection_active(pos),
        "recovery_market_updates": int(getattr(pos, "recovery_market_updates", 0) or 0),
        "suppressed_exit_count": int(getattr(pos, "recovery_suppressed_exit_count", 0) or 0),
    }


def dashboard_fields(pos: Any) -> dict[str, Any]:
    h = recovery_health(pos)
    return {
        "recovered": bool(getattr(pos, "recovered", False)),
        "recovery_source": str(getattr(pos, "recovery_source", "") or ""),
        **h,
    }


def aggregate_recovery_health(positions: list[Any]) -> dict[str, Any]:
    """Bot-level recovery summary for runtime_state.json."""
    recovered = [p for p in positions if bool(getattr(p, "recovered", False))]
    if not recovered:
        return {
            "recovery_active": False,
            "recovery_protected_count": 0,
            "market_revalidated_all": True,
            "failsafe_count": 0,
            "total_suppressed_exits": 0,
        }
    protected = sum(1 for p in recovered if protection_active(p))
    reval_all = all(bool(getattr(p, "market_revalidated", False)) for p in recovered)
    failsafe_n = sum(1 for p in recovered if is_failsafe_released(p))
    suppressed = sum(int(getattr(p, "recovery_suppressed_exit_count", 0) or 0) for p in recovered)
    max_elapsed = max(recovery_elapsed_s(p) for p in recovered)
    return {
        "recovery_active": protected > 0,
        "recovery_protected_count": protected,
        "recovery_grace_pairs": [
            str(getattr(p, "pair", ""))
            for p in recovered
            if protection_active(p) and grace_remaining_s(p) > 0
        ][:8],
        "market_revalidated_all": reval_all,
        "failsafe_count": failsafe_n,
        "recovery_failsafe_active": failsafe_n > 0,
        "recovery_elapsed_seconds": round(max_elapsed, 1),
        "total_suppressed_exits": suppressed,
        "state_counts": {
            s: sum(1 for p in recovered if _get_state(p) == s)
            for s in {
                STATE_RECOVERED,
                STATE_GRACE_PERIOD,
                STATE_MARKET_VALIDATION,
                STATE_REVALIDATED,
                STATE_NORMAL,
            }
        },
    }


def log_grace_heartbeat(pos: Any) -> None:
    if not bool(getattr(pos, "recovered", False)):
        return
    log.info(
        "[RECOVERY_GRACE] pair=%s remaining=%.0fs state=%s revalidated=%s updates=%s "
        "failsafe=%s elapsed=%.0fs",
        getattr(pos, "pair", "?"),
        grace_remaining_s(pos),
        _get_state(pos),
        bool(getattr(pos, "market_revalidated", False)),
        int(getattr(pos, "recovery_market_updates", 0) or 0),
        bool(getattr(pos, "recovery_failsafe_active", False)),
        recovery_elapsed_s(pos),
    )
