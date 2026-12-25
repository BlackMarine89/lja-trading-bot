"""
Live min-notional gate — pre-commit checks, optional upsize, pair cooldowns.

Prevents repeated Bybit ``below_min_notional`` failures and spammy commit logs.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_COOLDOWN_STATE_PATH = _REPO / "data" / "ops" / "live_reentry_cooldown.json"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _default_cooldown_state() -> dict[str, Any]:
    return {"version": 1, "pairs": {}}


def _load_cooldown_state() -> dict[str, Any]:
    if not _COOLDOWN_STATE_PATH.is_file():
        return _default_cooldown_state()
    try:
        raw = json.loads(_COOLDOWN_STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_cooldown_state()
        raw.setdefault("version", 1)
        raw.setdefault("pairs", {})
        return raw
    except Exception:
        return _default_cooldown_state()


def _save_cooldown_state(state: dict[str, Any]) -> None:
    _COOLDOWN_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _COOLDOWN_STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, _COOLDOWN_STATE_PATH)


def _prune_cooldown_state(state: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    ts_now = float(now if now is not None else time.time())
    pairs = dict(state.get("pairs") or {})
    kept: dict[str, Any] = {}
    for pair, meta in pairs.items():
        if not isinstance(meta, dict):
            continue
        until = _f(meta.get("until"))
        if until > ts_now:
            kept[str(pair)] = meta
    state["pairs"] = kept
    return state


def _cooldown_seconds_for_reason(reason: str) -> float:
    cd = float(getattr(config, "LIVE_PAIR_REENTRY_COOLDOWN_S", 3600) or 3600)
    if cd <= 0:
        return 0.0
    r = str(reason or "").upper()
    # PATCH AW2: sebelumnya hanya "STOP LOSS"/"SL"/"HARD_STOP", sehingga
    # INITIAL_STOP / STOP_LOSS / CATASTROPHE / TIME_STOP / TREND_STALL_EXIT /
    # ENTRY_QUALITY_ABORT LOLOS cooldown 2 jam. Daftar EKSPLISIT supaya
    # TRAILING_STOP & BE_STOP (exit PROFIT) TIDAK ikut kena cooldown stop.
    _STOP_EXACT = (
        "INITIAL_STOP",
        "HARD_STOP_LOSS",
        "HARD_STOP",
        "STOP_LOSS",
        "CATASTROPHE_STOP",
        "CATASTROPHE",
        "TIME_STOP",
        "TRAIL_STOP",
        "TREND_STALL_EXIT",
        "ENTRY_QUALITY_ABORT",
        "MAX_HOLD_LOSER",
    )
    _IS_STOP = any(tok in r for tok in _STOP_EXACT) or r.startswith("SL")
    if _IS_STOP:
        cd = max(
            cd,
            float(getattr(config, "LIVE_PAIR_REENTRY_COOLDOWN_AFTER_SL_S", 7200) or 7200),
        )
    if (
        "PROFIT LOCK" in r
        or "PEAK_GIVEBACK" in r
        or "PEAK GIVEBACK" in r
        or "TRAILING" in r
    ):
        cd = max(
            cd,
            float(
                getattr(config, "LIVE_PAIR_REENTRY_COOLDOWN_AFTER_PEAK_GIVEBACK_S", 5400)
                or 5400
            ),
        )
    try:
        from core.forensics.hard_stop_forensic_engine import forensic_cooldown_multiplier

        cd *= forensic_cooldown_multiplier()
    except Exception:
        pass
    return cd


def _set_pair_cooldown_until(
    engine: Any | None,
    pair: str,
    until: float,
    *,
    reason: str = "",
) -> None:
    if not pair or until <= time.time():
        return
    mem = _cooldown_map(engine, hydrate=False)
    prev = _f(mem.get(str(pair)))
    until = max(until, prev)
    mem[str(pair)] = until

    st = _prune_cooldown_state(_load_cooldown_state())
    pairs = dict(st.get("pairs") or {})
    prev_meta = pairs.get(str(pair), {})
    prev_until = _f(prev_meta.get("until") if isinstance(prev_meta, dict) else 0)
    if until > prev_until:
        pairs[str(pair)] = {
            "until": until,
            "reason": str(reason or "")[:96],
            "set_at": time.time(),
        }
        st["pairs"] = pairs
        _save_cooldown_state(st)


def _bootstrap_cooldowns_from_trade_history_DISABLED() -> dict[str, float]:
    """Rebuild active cooldowns from recent closes (survives process restart)."""
    out: dict[str, float] = {}
    try:
        from core.persistence.trade_history_json import load_trade_history_json
    except Exception:
        return out

    now = time.time()
    for row in load_trade_history_json():
        if not isinstance(row, dict):
            continue
        pair = str(row.get("pair") or "").strip()
        if not pair:
            continue
        reason = str(row.get("exit_reason_raw") or row.get("exit_reason") or "")
        cd = _cooldown_seconds_for_reason(reason)
        if cd <= 0:
            continue
        close_ts = 0.0
        raw = row.get("closed_at")
        if isinstance(raw, (int, float)):
            close_ts = float(raw)
        elif isinstance(raw, str) and raw.strip():
            try:
                close_ts = time.mktime(time.strptime(raw.strip()[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                pass
        if close_ts <= 0:
            raw_str = row.get("closed_at_str")
            if isinstance(raw_str, str) and raw_str.strip():
                try:
                    close_ts = time.mktime(
                        time.strptime(raw_str.strip()[:19], "%Y-%m-%d %H:%M:%S")
                    )
                except ValueError:
                    pass
        if close_ts <= 0:
            continue
        until = close_ts + cd
        if until > now:
            out[pair] = max(_f(out.get(pair)), until)
    return out


def hydrate_live_reentry_cooldown(engine: Any | None) -> int:
    """Load persisted + trade-history cooldowns into engine memory at startup."""
    if engine is None:
        return 0
    now = time.time()
    merged: dict[str, float] = {}

    st = _prune_cooldown_state(_load_cooldown_state(), now=now)
    for pair, meta in dict(st.get("pairs") or {}).items():
        if isinstance(meta, dict):
            until = _f(meta.get("until"))
            if until > now:
                merged[str(pair)] = until

    # H50: fix NameError — fungsi sudah di-disable, skip bootstrap
        pass  # bootstrap disabled

    if merged != dict(st.get("pairs") or {}):
        st["pairs"] = {
            p: {"until": u, "reason": "bootstrap", "set_at": now}
            for p, u in merged.items()
        }
        _save_cooldown_state(st)

    mem = _cooldown_map(engine, hydrate=False)
    for pair, until in merged.items():
        mem[pair] = max(_f(mem.get(pair)), until)

    if merged:
        log.info(
            "[LIVE_REENTRY_COOLDOWN] hydrated %s active pair(s) from disk/history",
            len(merged),
        )
    return len(merged)


def _cooldown_map(engine: Any | None, *, hydrate: bool = True) -> dict[str, float]:
    if engine is None:
        return {}
    raw = getattr(engine, "_live_pair_reentry_cooldown", None)
    if not isinstance(raw, dict):
        raw = {}
        setattr(engine, "_live_pair_reentry_cooldown", raw)
        if hydrate and not getattr(engine, "_live_reentry_cooldown_hydrated", False):
            setattr(engine, "_live_reentry_cooldown_hydrated", True)
            hydrate_live_reentry_cooldown(engine)
            raw = getattr(engine, "_live_pair_reentry_cooldown", raw)
    return raw


def live_reentry_cooldown_remaining(engine: Any | None, pair: str) -> float:
    """Seconds until pair may attempt a new live entry."""
    if not pair or engine is None:
        return 0.0
    until = _f(_cooldown_map(engine).get(str(pair)))
    return max(0.0, until - time.time())


def is_live_reentry_blocked(engine: Any | None, pair: str) -> tuple[bool, str]:
    remain = live_reentry_cooldown_remaining(engine, pair)
    if remain <= 0:
        return False, ""
    return True, f"reentry_cooldown:{remain:.0f}s"


def live_pair_quarantined(engine: Any | None, pair: str) -> tuple[bool, str]:
    """
    Unified post-loss quarantine — blocks new entries, wallet adoption, and boot recovery.

    Survives process restart via persisted cooldown + trade-history hard-stop gate.
    """
    blocked, reason = is_live_reentry_blocked(engine, pair)
    if blocked:
        return True, reason
    try:
        from core.risk.hard_stop_pair_gate import hard_stop_pair_blocks_entry

        hs_blocked, hs_reason = hard_stop_pair_blocks_entry(pair)
        if hs_blocked:
            return True, hs_reason
    except Exception:
        log.debug("[LIVE_QUARANTINE] hard_stop gate skipped", exc_info=True)
    return False, ""


def purge_quarantined_pairs_from_engine(engine: Any | None) -> list[str]:
    """Drop quarantined pairs from in-memory open list (boot safety)."""
    if engine is None:
        return []
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    removed: list[str] = []
    kept = []
    for raw in list(getattr(engine, "open_positions", []) or []):
        pos = _unwrap_position(raw) or raw
        if pos is None:
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        blocked, reason = live_pair_quarantined(engine, pair)
        if blocked and pair:
            removed.append(pair)
            log.warning(
                "[LIVE_QUARANTINE] dropped recovered position pair=%s reason=%s",
                pair,
                reason,
            )
            continue
        kept.append(raw)
    if removed:
        engine.open_positions = kept
    return removed


def purge_quarantined_live_positions_file(engine: Any | None) -> list[str]:
    """Remove quarantined pairs from live_positions.json on disk (boot safety)."""
    try:
        from core.persistence.live_positions_persistence import (
            LIVE_POSITIONS_FILE,
            atomic_write_live_positions,
            load_live_positions_json_with_fallback,
        )
    except Exception:
        return []
    rows, _src = load_live_positions_json_with_fallback(LIVE_POSITIONS_FILE)
    if not rows:
        return []
    kept: list[dict] = []
    removed: list[str] = []
    for rec in rows:
        if not isinstance(rec, dict):
            continue
        pair = str(rec.get("pair") or "").strip()
        blocked, reason = live_pair_quarantined(engine, pair)
        if blocked and pair:
            removed.append(pair)
            log.warning(
                "[LIVE_QUARANTINE] purged live_positions.json row pair=%s reason=%s",
                pair,
                reason,
            )
            continue
        kept.append(rec)
    if removed:
        atomic_write_live_positions(kept, path=LIVE_POSITIONS_FILE)
    return removed


def record_live_orphan_adoption_cooldown(
    engine: Any | None,
    pair: str,
    *,
    recovery_source: str = "",
    cooldown_s: float | None = None,
) -> None:
    """Block re-entry after wallet orphan adoption (prevents ROAM-style churn)."""
    if not pair or engine is None:
        return
    try:
        from core.execution.pair_churn_guard import record_orphan_event

        record_orphan_event(
            engine,
            pair,
            kind="adoption",
            detail=str(recovery_source or ""),
        )
    except Exception:
        pass
    cd = float(
        cooldown_s
        if cooldown_s is not None
        else getattr(config, "LIVE_PAIR_ORPHAN_ADOPTION_COOLDOWN_S", 14400) or 14400
    )
    if cd <= 0:
        return
    until = time.time() + cd
    _set_pair_cooldown_until(
        engine,
        str(pair),
        until,
        reason=f"orphan:{recovery_source or 'adoption'}",
    )
    log.warning(
        "[LIVE_ORPHAN_COOLDOWN] pair=%s until_in=%.0fs source=%s",
        pair,
        cd,
        recovery_source or "orphan_adoption",
    )


def record_live_reentry_cooldown(
    engine: Any | None,
    pair: str,
    *,
    reason: str = "",
    cooldown_s: float | None = None,
) -> None:
    if not pair or engine is None:
        return
    cd = float(
        cooldown_s
        if cooldown_s is not None
        else _cooldown_seconds_for_reason(reason)
    )
    if cd <= 0:
        return
    until = time.time() + cd
    _set_pair_cooldown_until(engine, str(pair), until, reason=str(reason or "exit"))
    log.info(
        "[LIVE_REENTRY_COOLDOWN] pair=%s until_in=%.0fs reason=%s",
        pair,
        max(0.0, until - time.time()),
        reason or "exit",
    )


def _loss_streak_map(engine: Any | None) -> dict[str, list[float]]:
    if engine is None:
        return {}
    raw = getattr(engine, "_live_pair_loss_ts", None)
    if not isinstance(raw, dict):
        raw = {}
        setattr(engine, "_live_pair_loss_ts", raw)
    return raw


def record_live_pair_loss(engine: Any | None, pair: str) -> None:
    """Track realized losses per pair for churn prevention (Jun 2026 lesson)."""
    if not pair or engine is None:
        return
    window = float(getattr(config, "LIVE_PAIR_LOSS_STREAK_WINDOW_S", 86400) or 86400)
    if window <= 0:
        return
    now = time.time()
    hist = _loss_streak_map(engine).setdefault(str(pair), [])
    hist.append(now)
    cutoff = now - window
    _loss_streak_map(engine)[str(pair)] = [t for t in hist if t >= cutoff]


def live_pair_loss_streak_blocked(engine: Any | None, pair: str) -> tuple[bool, str]:
    max_losses = int(getattr(config, "LIVE_PAIR_LOSS_STREAK_MAX", 2) or 2)
    if max_losses <= 0 or not pair or engine is None:
        return False, ""
    window = float(getattr(config, "LIVE_PAIR_LOSS_STREAK_WINDOW_S", 86400) or 86400)
    now = time.time()
    hist = [t for t in _loss_streak_map(engine).get(str(pair), []) if t >= now - window]
    if len(hist) < max_losses:
        return False, ""
    return True, f"pair_loss_streak:{len(hist)}>={max_losses}"


def _daily_entry_state(engine: Any | None) -> tuple[str, int]:
    if engine is None:
        return "", 0
    import datetime as _dt

    day = _dt.datetime.now().strftime("%Y-%m-%d")
    raw = getattr(engine, "_live_daily_entry_state", None)
    if not isinstance(raw, dict) or raw.get("day") != day:
        raw = {"day": day, "count": 0}
        setattr(engine, "_live_daily_entry_state", raw)
    return day, int(raw.get("count") or 0)


def record_live_entry_opened(engine: Any | None) -> None:
    """Increment daily live entry counter after a successful open."""
    if engine is None:
        return
    day, count = _daily_entry_state(engine)
    if not day:
        return
    state = getattr(engine, "_live_daily_entry_state", {})
    if isinstance(state, dict):
        state["count"] = count + 1


def live_daily_entry_cap_blocked(engine: Any | None) -> tuple[bool, str]:
    cap = int(getattr(config, "LIVE_MAX_ENTRIES_PER_DAY", 0) or 0)
    if cap <= 0 or engine is None:
        return False, ""
    _, count = _daily_entry_state(engine)
    if count < cap:
        return False, ""
    return True, f"daily_entry_cap:{count}>={cap}"


def record_min_notional_reject(engine: Any | None, pair: str, *, detail: str = "") -> None:
    cd = float(getattr(config, "LIVE_MIN_NOTIONAL_COOLDOWN_S", 900) or 900)
    if cd <= 0:
        return
    # Never shorten an existing longer cooldown (e.g. 2h post-SL).
    until = time.time() + cd
    prev = _f(_cooldown_map(engine).get(str(pair)))
    if until <= prev:
        return
    _set_pair_cooldown_until(engine, str(pair), until, reason=f"min_notional:{detail or '-'}")
    log.info(
        "[LIVE_MIN_NOTIONAL_COOLDOWN] pair=%s cooldown_s=%.0f detail=%s",
        pair,
        cd,
        detail or "-",
    )


def resolve_live_order_usdt(
    pair: str,
    usdt_amount: float,
    *,
    pool_usdt: float,
    price: float = 0.0,
) -> tuple[bool, float, str]:
    """
    Return (ok, adjusted_usdt, reason).
    When ok and adjusted > input, caller should use adjusted amount.
    """
    if False:
        return True, usdt_amount, "ok"

    try:
        ex_name = str(getattr(config, "EXCHANGE", "")).lower()
        if ex_name == "bybit":
            from core.exchange.bybit_market_meta import resolve_effective_min_notional
        else:
            from core.exchange.binance_market_meta import resolve_effective_min_notional

        _, _, eff_min = resolve_effective_min_notional(pair, price=price)
    except Exception:
        eff_min = _f(getattr(config, "MIN_ORDER_VALUE_QUOTE", 2))

    if eff_min <= 0 or usdt_amount >= eff_min:
        return True, usdt_amount, "ok"

    upsize = bool(getattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", False))
    max_mult = float(getattr(config, "LIVE_MIN_NOTIONAL_UPSIZE_MAX_MULT", 1.50) or 1.50)
    if upsize and pool_usdt >= eff_min and usdt_amount > 0:
        target = eff_min
        if target <= usdt_amount * max_mult:
            log.info(
                "[LIVE_UPSIZE] pair=%s from=%.2f to=%.2f pool=%.2f reason=below_exchange_min",
                pair,
                usdt_amount,
                target,
                pool_usdt,
            )
            return True, target, "upsize_to_min"
        pool_pct = float(getattr(config, "LIVE_UPSIZE_MAX_POOL_PCT", 0.15) or 0.15)
        pool_cap = pool_usdt * pool_pct
        if target <= pool_cap and pool_usdt >= target:
            log.info(
                "[LIVE_UPSIZE_POOL] pair=%s from=%.2f to=%.2f pool=%.2f cap_pct=%.2f "
                "reason=balanced_pool_headroom",
                pair,
                usdt_amount,
                target,
                pool_usdt,
                pool_pct,
            )
            return True, target, "upsize_to_min_pool"

    return False, usdt_amount, f"below_exchange_min:{usdt_amount:.2f}<{eff_min:.2f}"


def precheck_live_entry_allowed(
    engine: Any | None,
    pair: str,
    *,
    alloc_usdt: float,
    pool_usdt: float,
    price: float = 0.0,
    equity_usdt: float = 0.0,
    forensic_context: dict[str, Any] | None = None,
) -> tuple[bool, str, float]:
    """Gate before live commit — cooldown + min notional. Returns (ok, reason, effective_alloc)."""
    cap_blocked, cap_reason = live_daily_entry_cap_blocked(engine)
    if cap_blocked:
        return False, cap_reason, alloc_usdt

    streak_blocked, streak_reason = live_pair_loss_streak_blocked(engine, pair)
    if streak_blocked:
        return False, streak_reason, alloc_usdt

    q_blocked, q_reason = live_pair_quarantined(engine, pair)
    if q_blocked:
        return False, q_reason, alloc_usdt

    try:
        from core.exchange.hybrid_entry_gate import hybrid_entry_allowed

        ok_h, why_h = hybrid_entry_allowed(pair, signal_price=float(price or 0.0))
        if not ok_h:
            log.info("[HYBRID_ENTRY_GATE] pair=%s blocked reason=%s", pair, why_h)
            try:
                from core.ops.hybrid_gate_forensics import log_hybrid_block

                ctx = forensic_context if isinstance(forensic_context, dict) else {}
                log_hybrid_block(
                    pair=pair,
                    block_reason=why_h,
                    consensus_score=float(ctx.get("consensus_score") or 0),
                    signal_price=float(price or 0.0),
                )
            except Exception:
                log.debug("[HYBRID_FORENSICS] log skipped", exc_info=True)
            return False, why_h, alloc_usdt
    except Exception:
        log.debug("[HYBRID_ENTRY_GATE] skipped", exc_info=True)

    try:
        from core.execution.pair_churn_guard import is_pair_churn_banned

        churn_blocked, churn_reason = is_pair_churn_banned(engine, pair)
        if churn_blocked:
            return False, churn_reason, alloc_usdt
    except Exception:
        pass

    if str(getattr(config, "EXCHANGE", "")).lower() == "bybit":
        try:
            from core.exchange.bybit_fee import estimate_round_trip_fee_usdt
            from core.ops.bybit_fee_manager import bybit_fee_budget_blocked

            est_fee = estimate_round_trip_fee_usdt(alloc_usdt)
            eq = float(equity_usdt or 0)
            if eq <= 0 and engine is not None:
                eq = float(getattr(engine, "_dashboard_equity", 0) or 0)
            if eq <= 0:
                eq = pool_usdt
            fee_blocked, fee_reason = bybit_fee_budget_blocked(
                engine, equity_usdt=eq, est_round_trip_fee=est_fee
            )
            if fee_blocked:
                log.warning(
                    "[BYBIT_FEE_GATE] pair=%s blocked reason=%s est_round_trip=%.4f",
                    pair,
                    fee_reason,
                    est_fee,
                )
                return False, fee_reason, alloc_usdt
        except Exception:
            log.debug("[BYBIT_FEE_GATE] skipped", exc_info=True)

    ok, adj, why = resolve_live_order_usdt(
        pair,
        alloc_usdt,
        pool_usdt=pool_usdt,
        price=price,
    )
    if not ok:
        record_min_notional_reject(engine, pair, detail=why)
        return False, why, alloc_usdt
    return True, why, adj
