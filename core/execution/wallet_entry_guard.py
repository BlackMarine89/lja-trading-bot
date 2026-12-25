"""
Wallet entry guard — prevent buy storms when exchange already holds material base balance.

Blocks new live entries on pairs with untracked wallet orphans; manages per-pair in-flight locks.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _quote_asset() -> str:
    return str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()


def _engine_live_pairs(engine: Any) -> set[str]:
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    out: set[str] = set()
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        if getattr(p, "position_type", "live") != "live" or di_perpetual(p):   # short = perpetual linear, bukan dompet spot
            continue
        if getattr(p, "is_paper", False):
            continue
        pr = str(getattr(p, "pair", "") or "").strip()
        if pr:
            out.add(pr)
    return out


def wallet_base_free_qty(engine: Any, pair: str) -> float:
    """Free base-asset qty on exchange for ``pair`` (0 on error)."""
    ps = str(pair or "").strip()
    if not ps or "/" not in ps:
        return 0.0
    base = ps.split("/")[0].upper()
    if base in (_quote_asset(), "USDC", "BUSD", "DAI", "FDUSD"):
        return 0.0
    try:
        from data import get_live_exchange

        ex = get_live_exchange()
        bal = ex.fetch_balance()
        free = float((bal.get("free") or {}).get(base, 0) or 0)
        if free > 0:
            return free
        total = float((bal.get("total") or {}).get(base, 0) or 0)
        return max(0.0, total)
    except Exception:
        log.debug("[WALLET_ENTRY_GUARD] balance fetch failed pair=%s", pair, exc_info=True)
    try:
        from core.recovery.position_recovery import _flatten_exchange_balances

        exb = _flatten_exchange_balances(
            engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
        )
        return _f(exb.get(base))
    except Exception:
        return 0.0


def tracked_position_qty(engine: Any, pair: str) -> float:
    """Sum of live engine qty for ``pair``."""
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    ps = str(pair or "").strip()
    total = 0.0
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None or getattr(p, "position_type", "live") != "live" or di_perpetual(p):   # short = perpetual linear, bukan dompet spot
            continue
        if str(getattr(p, "pair", "") or "").strip() != ps:
            continue
        total += _f(getattr(p, "real_qty", 0) or getattr(p, "qty", 0))
    return total


def wallet_surplus_qty(engine: Any, pair: str) -> float:
    """Wallet base qty in excess of tracked engine position (partial-exit residue)."""
    ps = str(pair or "").strip()
    if not ps:
        return 0.0
    wallet_qty = wallet_base_free_qty(engine, ps)
    tracked = tracked_position_qty(engine, ps)
    return max(0.0, wallet_qty - tracked)


def wallet_surplus_notional(engine: Any, pair: str, *, price: float = 0.0) -> float:
    surplus = wallet_surplus_qty(engine, pair)
    if surplus <= 0:
        return 0.0
    px = _f(price)
    if px <= 0:
        try:
            import data as d

            t = d.fetch_ticker(pair)
            px = _f(t.get("last") or t.get("bid"))
        except Exception:
            px = 0.0
    if px <= 0:
        return 0.0
    return surplus * px


def wallet_orphan_notional(engine: Any, pair: str, *, price: float = 0.0) -> float:
    """Notional (quote) of wallet base balance not represented by a live engine position."""
    ps = str(pair or "").strip()
    if not ps or ps in _engine_live_pairs(engine):
        return 0.0
    qty = wallet_base_free_qty(engine, ps)
    if qty <= 0:
        return 0.0
    px = _f(price)
    if px <= 0:
        try:
            import data as d

            t = d.fetch_ticker(ps)
            px = _f(t.get("last") or t.get("bid"))
        except Exception:
            px = 0.0
    if px <= 0:
        return 0.0
    return qty * px


def live_wallet_entry_blocked(
    engine: Any,
    pair: str,
    *,
    price: float = 0.0,
) -> tuple[bool, str]:
    """
    True when a new live entry must be blocked due to material untracked wallet balance.
    """
    if not bool(getattr(config, "WALLET_ENTRY_BLOCK_ENABLED", True)):
        return False, ""
    if str(getattr(engine, "mode", "paper")).lower() != "live":
        return False, ""
    min_n = _f(
        getattr(
            config,
            "WALLET_ENTRY_BLOCK_MIN_NOTIONAL_QUOTE",
            getattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 5),
        ),
        5.0,
    )
    notional = wallet_orphan_notional(engine, pair, price=price)
    if notional >= min_n:
        return True, f"wallet_orphan_blocked notional={notional:.2f} min={min_n:.2f}"
    return False, ""


def live_entry_orphan_prevention_blocked(
    engine: Any,
    pair: str,
    *,
    price: float = 0.0,
) -> tuple[bool, str]:
    """
    Consolidated orphan-prevention gates for new live entries.

    Order: open-pair reentry → untracked on pair → wallet surplus → zero-orphan policy
    → aggregate untracked exposure cap.
    """
    if str(getattr(engine, "mode", "paper")).lower() != "live":
        return False, ""

    ps = str(pair or "").strip()
    if bool(getattr(config, "WALLET_BLOCK_REENTRY_ON_OPEN_PAIR", True)):
        if ps and ps in _engine_live_pairs(engine):
            return True, f"pair_already_open:{ps}"

    blocked, reason = live_wallet_entry_blocked(engine, ps, price=price)
    if blocked:
        return True, reason

    if bool(getattr(config, "WALLET_BLOCK_SURPLUS_ENABLED", True)):
        min_sur = _f(
            getattr(
                config,
                "WALLET_SURPLUS_BLOCK_MIN_NOTIONAL_QUOTE",
                getattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 2),
            ),
            2.0,
        )
        sur = wallet_surplus_notional(engine, ps, price=price)
        if sur >= min_sur:
            return True, (
                f"wallet_surplus_blocked notional={sur:.2f} min={min_sur:.2f}"
            )

    if bool(getattr(config, "WALLET_ZERO_ORPHAN_ENTRY_BLOCK", True)):
        snap = summarize_untracked_wallet_exposure(engine)
        unt_n = int(snap.get("untracked_count") or 0)
        if unt_n > 0:
            max_attempts = int(
                getattr(config, "WALLET_ZERO_ORPHAN_MAX_ADOPT_ATTEMPTS", 3) or 3
            )
            streak = int(getattr(engine, "_untracked_adopt_fail_streak", 0) or 0)
            if streak < max_attempts:
                setattr(engine, "_urgent_wallet_sync", True)
                return False, ""
            pairs = [
                str(r.get("pair") or "")
                for r in (snap.get("untracked_pairs") or [])[:4]
            ]
            return True, (
                f"zero_orphan_policy untracked_count={unt_n} "
                f"adopt_attempts={streak} pairs={pairs}"
            )

    blocked, reason = untracked_exposure_blocks_live_entry(engine)
    if blocked:
        return True, reason

    return False, ""


def _inflight_map(engine: Any | None) -> dict[str, float]:
    if engine is None:
        return {}
    raw = getattr(engine, "_live_pair_entry_inflight_until", None)
    if not isinstance(raw, dict):
        raw = {}
        setattr(engine, "_live_pair_entry_inflight_until", raw)
    return raw


def pair_entry_inflight_remaining(engine: Any | None, pair: str) -> float:
    if not pair or engine is None:
        return 0.0
    until = _f(_inflight_map(engine).get(str(pair)))
    return max(0.0, until - time.time())


def mark_pair_entry_inflight(engine: Any | None, pair: str, *, ttl_s: float | None = None) -> None:
    if not pair or engine is None:
        return
    cd = float(
        ttl_s
        if ttl_s is not None
        else getattr(config, "LIVE_PAIR_ENTRY_INFLIGHT_TTL_S", 90) or 90
    )
    if cd <= 0:
        return
    _inflight_map(engine)[str(pair)] = time.time() + cd


def clear_pair_entry_inflight(engine: Any | None, pair: str) -> None:
    if not pair or engine is None:
        return
    _inflight_map(engine).pop(str(pair), None)


def live_pair_entry_inflight_blocked(engine: Any | None, pair: str) -> tuple[bool, str]:
    remain = pair_entry_inflight_remaining(engine, pair)
    if remain <= 0:
        return False, ""
    return True, f"entry_inflight:{remain:.0f}s"


def rollback_live_buy(
    pair: str,
    qty: float,
    *,
    reason: str = "",
    engine: Any | None = None,
    max_retries: int | None = None,
) -> dict[str, Any]:
    """
    Emergency unwind after a filled buy that did not become a tracked position.

    Retries with backoff; records incident and flags urgent wallet sync on failure.
    """
    if qty <= 0:
        return {"status": "skipped", "reason": "zero_qty"}
    if not bool(getattr(config, "LIVE_POST_FILL_ROLLBACK_ENABLED", True)):
        log.warning(
            "[LIVE_BUY_ROLLBACK_SKIP] pair=%s qty=%.8f reason=%s rollback_disabled",
            pair,
            qty,
            reason or "-",
        )
        return {"status": "skipped", "reason": "rollback_disabled"}

    attempts = max(1, int(
        max_retries
        if max_retries is not None
        else getattr(config, "LIVE_ROLLBACK_MAX_RETRIES", 3) or 3
    ))
    delay_s = float(getattr(config, "LIVE_ROLLBACK_RETRY_DELAY_S", 2.0) or 2.0)
    last: dict[str, Any] = {"status": "error", "reason": "not_attempted"}

    for attempt in range(1, attempts + 1):
        if attempt > 1 and delay_s > 0:
            time.sleep(delay_s * (attempt - 1))
        try:
            from exchange_executor import limit_sell

            raw = limit_sell(pair=pair, qty=qty)
            last = dict(raw)
            ok = raw.get("status") == "filled" and _f(raw.get("filled_qty")) > 0
            log.warning(
                "[LIVE_BUY_ROLLBACK] pair=%s qty=%.8f ok=%s attempt=%s/%s trigger=%s detail=%s",
                pair,
                qty,
                ok,
                attempt,
                attempts,
                reason or "-",
                str(raw.get("reason") or raw.get("status") or "")[:120],
            )
            if ok:
                return last
        except Exception as exc:
            last = {"status": "error", "reason": str(exc)}
            log.error(
                "[LIVE_BUY_ROLLBACK_FAIL] pair=%s qty=%.8f attempt=%s/%s err=%s",
                pair,
                qty,
                attempt,
                attempts,
                exc,
            )

    log.critical(
        "[LIVE_BUY_ROLLBACK_EXHAUSTED] pair=%s qty=%.8f attempts=%s trigger=%s — orphan risk",
        pair,
        qty,
        attempts,
        reason or "-",
    )
    try:
        from core.ops.runtime_incidents import record_incident

        record_incident(
            "rollback_failed",
            detail=f"pair={pair} qty={qty:.8f} reason={reason} attempts={attempts}",
            pair=pair,
            qty=qty,
        )
    except Exception:
        pass
    if engine is not None:
        setattr(engine, "_urgent_wallet_sync", True)
        try:
            from core.execution.pair_churn_guard import record_orphan_event

            record_orphan_event(
                engine,
                pair,
                kind="rollback_failed",
                detail=str(reason or "")[:80],
            )
        except Exception:
            pass
    return last


def untracked_exposure_blocks_live_entry(engine: Any) -> tuple[bool, str]:
    """Block new entries when aggregate untracked wallet exposure is too high."""
    pct_limit = _f(getattr(config, "UNTRACKED_EXPOSURE_ENTRY_BLOCK_PCT", 0.30), 0.30)
    if pct_limit <= 0:
        return False, ""
    equity = _f(getattr(engine, "_dashboard_equity", 0))
    if equity <= 0:
        return False, ""
    snap = summarize_untracked_wallet_exposure(engine)
    unt = _f(snap.get("untracked_notional_quote"))
    if unt <= 0:
        return False, ""
    ratio = unt / equity
    if ratio >= pct_limit:
        return True, (
            f"untracked_exposure_block untracked={unt:.2f} equity={equity:.2f} "
            f"ratio={ratio:.2%} limit={pct_limit:.2%}"
        )
    return False, ""


def summarize_untracked_wallet_exposure(engine: Any) -> dict[str, Any]:
    """
    Material wallet holdings with no matching live engine position (for dashboard exposure).
    """
    floor = max(
        _f(getattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 0)),
        _f(getattr(config, "MIN_POSITION_VALUE_QUOTE", 0)),
    )
    tracked = _engine_live_pairs(engine)
    max_age = _f(getattr(config, "WALLET_INVENTORY_CACHE_MAX_AGE_S", 90), 90)
    inv = getattr(engine, "_last_wallet_inventory", None) or {}
    inv_ts = _f(getattr(engine, "_last_wallet_inventory_ts", 0))
    if inv and max_age > 0 and (time.time() - inv_ts) < max_age:
        rows: list[dict[str, Any]] = []
        total = 0.0
        for row in inv.get("untracked_assets") or []:
            if not isinstance(row, dict):
                continue
            pair = str(row.get("pair") or "").strip()
            if not pair or pair in tracked:
                continue
            notional = _f(row.get("notional_quote"))
            if notional < floor:
                continue
            rows.append(
                {
                    "pair": pair,
                    "asset": str(row.get("asset") or pair.split("/")[0]),
                    "qty": _f(row.get("exchange_qty")),
                    "notional_quote": round(notional, 2),
                }
            )
            total += notional
        return {
            "untracked_notional_quote": round(total, 2),
            "untracked_pairs": rows,
            "untracked_count": len(rows),
            "source": "wallet_inventory_cache",
        }

    rows = []
    total = 0.0
    try:
        from core.recovery.position_recovery import _flatten_exchange_balances

        exb = _flatten_exchange_balances(
            engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
        )
    except Exception:
        exb = {}
    quote = _quote_asset()
    for asset, qty_raw in (exb or {}).items():
        au = str(asset).upper()
        if au in (quote, "USDC", "BUSD", "DAI", "FDUSD", "IDR"):
            continue
        qty = _f(qty_raw)
        if qty <= 0:
            continue
        pair = f"{au}/{quote}"
        if pair in tracked:
            continue
        try:
            import data as d

            t = d.fetch_ticker(pair)
            px = _f(t.get("last") or t.get("bid"))
        except Exception:
            px = 0.0
        if px <= 0:
            continue
        notional = qty * px
        if notional < floor:
            continue
        rows.append(
            {
                "pair": pair,
                "asset": au,
                "qty": round(qty, 8),
                "notional_quote": round(notional, 2),
            }
        )
        total += notional
    return {
        "untracked_notional_quote": round(total, 2),
        "untracked_pairs": rows,
        "untracked_count": len(rows),
        "source": "live_balance_scan",
    }
