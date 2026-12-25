"""
Exchange-native TP/SL on Bybit spot — survives bot / Mac power loss.

Bot-side exits are software-only; this module places conditional sell orders on
Bybit so positions remain protected when the process is down.

Arm paths:
  - Graceful shutdown (SIGTERM)
  - Supervisor when bot process is missing (power outage)
  - Telegram /arm_sltp (manual, before leaving)

Disarm:
  - Bot startup when process is healthy (default) — bot resumes software exit control
  - Telegram /disarm_sltp (manual)

While AC power is on, the bot keeps software exit control even when armed —
exchange orders are a passive backup if the process dies.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import json
import logging
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO_ROOT, "data", "ops", "exchange_sltp_armed.json")


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def exchange_sltp_enabled() -> bool:
    return bool(getattr(config, "EXCHANGE_SLTP_ENABLED", True))


def skip_bot_exit_when_armed() -> bool:
    return bool(getattr(config, "EXCHANGE_SLTP_SKIP_BOT_EXIT_WHEN_ARMED", False))


def _state_path() -> str:
    return str(getattr(config, "EXCHANGE_SLTP_STATE_PATH", _STATE_PATH) or _STATE_PATH)


def load_armed_state() -> dict[str, Any]:
    path = _state_path()
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        log.debug("[EXCHANGE_SLTP] state load failed", exc_info=True)
    return {"armed": False, "pairs": {}}


def save_armed_state(state: dict[str, Any]) -> None:
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    state["updated_at"] = time.time()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def is_pair_exchange_armed(pair: str) -> bool:
    if not exchange_sltp_enabled():
        return False
    st = load_armed_state()
    if not st.get("armed"):
        return False
    pairs = st.get("pairs") or {}
    from bybit_executor import canonical_execution_pair

    norm = canonical_execution_pair(pair)
    return norm in pairs or pair in pairs


def bot_exit_blocked_for_pair(pair: str) -> bool:
    """
    Whether software exits should be skipped for this pair.

    On AC mains the bot always keeps exit control even if exchange SL/TP is
    armed. Yield to exchange only when configured and on UPS/battery (outage).
    """
    if not skip_bot_exit_when_armed():
        return False
    if not is_pair_exchange_armed(pair):
        return False
    try:
        from core.ops.ups_power_guard import is_on_ac_power

        if is_on_ac_power():
            return False
    except Exception:
        pass
    return True


def effective_exchange_stop_price(pos: Any) -> float:
    """Best protective stop to arm on exchange (long)."""
    from core.execution.exit_layers import get_hard_stop_loss, get_profit_floor

    stops = [
        get_hard_stop_loss(pos),
        _f(getattr(pos, "trailing_stop", 0)),
        get_profit_floor(pos),
    ]
    if bool(getattr(pos, "trailing_active", False)):
        stops.append(_f(getattr(pos, "trailing_stop", 0)))
    active = [s for s in stops if s > 0]
    return max(active) if active else 0.0


def effective_exchange_stop_from_dict(row: dict[str, Any]) -> float:
    stops = [
        _f(row.get("hard_stop_loss")),
        _f(row.get("stop_loss")),
        _f(row.get("trailing_stop")),
        _f(row.get("profit_floor")),
    ]
    active = [s for s in stops if s > 0]
    return max(active) if active else 0.0


def _position_rows_from_engine(engine: Any | None) -> list[dict[str, Any]]:
    if engine is None:
        return []
    from execution import _unwrap_position

    rows: list[dict[str, Any]] = []
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        if di_perpetual(p):
            continue
        rows.append(
            {
                "pair": str(getattr(p, "pair", "") or ""),
                "qty": abs(_f(getattr(p, "real_qty", 0) or getattr(p, "qty", 0))),
                "entry_price": _f(getattr(p, "entry_price", 0)),
                "take_profit": _f(getattr(p, "take_profit", 0)),
                "stop_loss": effective_exchange_stop_price(p),
            }
        )
    return [r for r in rows if r.get("pair")]


def _position_rows_from_persistence() -> list[dict[str, Any]]:
    try:
        from core.persistence.live_positions_persistence import load_live_positions_json

        raw = load_live_positions_json()
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        if di_perpetual(item):
            continue
        sl = effective_exchange_stop_from_dict(item)
        rows.append(
            {
                "pair": str(item.get("pair") or ""),
                "qty": abs(_f(item.get("real_qty") or item.get("qty"))),
                "entry_price": _f(item.get("entry_price")),
                "take_profit": _f(item.get("take_profit")),
                "stop_loss": sl,
            }
        )
    return [r for r in rows if r.get("pair")]


def _resolve_rows(engine: Any | None = None) -> list[dict[str, Any]]:
    rows = _position_rows_from_engine(engine)
    if rows:
        return rows
    return _position_rows_from_persistence()


def _place_spot_sltp(
    ex: Any,
    pair: str,
    qty: float,
    sl_price: float,
    tp_price: float,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    from bybit_executor import canonical_execution_pair
    from core.exchange.bybit_market_meta import apply_order_precision, resolve_sell_qty_from_wallet

    norm = canonical_execution_pair(pair)
    mark = 0.0
    try:
        ticker = ex.fetch_ticker(norm)
        mark = _f(ticker.get("last") or ticker.get("close"))
    except Exception:
        pass

    qty_adj, tp_adj, _ = resolve_sell_qty_from_wallet(ex, norm, qty=qty, price=tp_price or mark)
    if qty_adj <= 0:
        return {"ok": False, "pair": norm, "error": "qty_zero_after_wallet_clamp"}

    sl_adj = sl_price
    if sl_adj > 0:
        _, sl_adj, _ = apply_order_precision(ex, norm, qty=qty_adj, price=sl_adj)

    if mark > 0:
        min_dist = _f(getattr(config, "EXCHANGE_SLTP_MIN_DISTANCE_PCT", 0.003), 0.003)
        if sl_adj > 0 and sl_adj >= mark * (1.0 - min_dist):
            sl_adj = mark * (1.0 - min_dist)
        if tp_adj > 0 and tp_adj <= mark * (1.0 + min_dist):
            tp_adj = mark * (1.0 + min_dist)

    if dry_run:
        return {
            "ok": True,
            "pair": norm,
            "dry_run": True,
            "qty": qty_adj,
            "sl": sl_adj,
            "tp": tp_adj,
            "mark": mark,
        }

    order_ids: list[str] = []
    errors: list[str] = []

    # Prefer OCO (TP limit + SL trigger) when both levels valid.
    if tp_adj > 0 and sl_adj > 0 and tp_adj > mark > sl_adj:
        try:
            order = ex.create_order(
                norm,
                "limit",
                "sell",
                qty_adj,
                tp_adj,
                {
                    "stopLossPrice": sl_adj,
                },
            )
            oid = str(order.get("id") or "")
            if oid:
                order_ids.append(oid)
            return {
                "ok": True,
                "pair": norm,
                "mode": "oco",
                "order_ids": order_ids,
                "qty": qty_adj,
                "sl": sl_adj,
                "tp": tp_adj,
            }
        except Exception as exc:
            errors.append(f"oco:{exc}")
            log.warning("[EXCHANGE_SLTP] OCO failed pair=%s — fallback SL-only: %s", norm, exc)

    if sl_adj > 0 and mark > sl_adj:
        try:
            order = ex.create_order(
                norm,
                "market",
                "sell",
                qty_adj,
                None,
                {"stopLossPrice": sl_adj},
            )
            oid = str(order.get("id") or "")
            if oid:
                order_ids.append(oid)
            out: dict[str, Any] = {
                "ok": True,
                "pair": norm,
                "mode": "stop_only",
                "order_ids": order_ids,
                "qty": qty_adj,
                "sl": sl_adj,
                "tp": 0.0,
            }
            if errors:
                out["warnings"] = errors
            return out
        except Exception as exc:
            errors.append(f"sl:{exc}")
            log.error("[EXCHANGE_SLTP] SL place failed pair=%s: %s", norm, exc)

    if tp_adj > 0 and tp_adj > mark:
        try:
            order = ex.create_order(norm, "limit", "sell", qty_adj, tp_adj)
            oid = str(order.get("id") or "")
            if oid:
                order_ids.append(oid)
            return {
                "ok": True,
                "pair": norm,
                "mode": "tp_only",
                "order_ids": order_ids,
                "qty": qty_adj,
                "sl": 0.0,
                "tp": tp_adj,
                "warnings": errors,
            }
        except Exception as exc:
            errors.append(f"tp:{exc}")

    return {
        "ok": False,
        "pair": norm,
        "error": "; ".join(errors) if errors else "invalid_sl_tp_levels",
        "qty": qty_adj,
        "sl": sl_adj,
        "tp": tp_adj,
        "mark": mark,
    }


def _bybit_symbol_to_pair(symbol: str) -> str:
    sym = str(symbol or "").strip().upper()
    if not sym:
        return ""
    if sym.endswith("USDT") and len(sym) > 4:
        return f"{sym[:-4]}/USDT"
    if sym.endswith("USDC") and len(sym) > 4:
        return f"{sym[:-4]}/USDC"
    return sym


def _is_protective_spot_sell_order(order: dict[str, Any]) -> bool:
    side = str(order.get("side") or "").lower()
    if side != "sell":
        return False
    info = order.get("info") or {}
    stop_type = str(info.get("stopOrderType") or order.get("stopOrderType") or "")
    if stop_type.lower() == "tpslorder":
        return True
    stop_px = _f(
        order.get("stopPrice")
        or info.get("triggerPrice")
        or info.get("stopLoss")
        or order.get("triggerPrice")
    )
    otype = str(order.get("type") or info.get("orderType") or "").lower()
    return stop_px > 0 or otype in ("stop", "stop_limit", "tpsl")


def _cancel_protective_order(
    ex: Any,
    oid: str,
    pair: str,
    *,
    order_filter: str = "tpslOrder",
) -> None:
    """Cancel spot TP/SL (tpslOrder) — requires orderFilter on Bybit v5."""
    params = {"orderFilter": order_filter}
    try:
        ex.cancel_order(oid, pair, params)
        return
    except TypeError:
        pass
    ex.cancel_order(oid, pair, params=params)


def _sweep_spot_protective_sell_orders(ex: Any) -> list[str]:
    """
    Cancel stale spot sell TP/SL orders (incl. Deactivated) not tracked in armed state.

    Leftover orders lock `used` balance; wallet reconcile then sees only dust `free`.
    Uses Bybit v5 cancel-all (orderFilter=tpslOrder) — single cancel often fails on Deactivated.
    """
    cancelled: list[str] = []
    seen: set[str] = set()
    symbols: set[str] = set()

    def _record_cancelled(ids: list[str]) -> None:
        for oid in ids:
            s = str(oid or "").strip()
            if s and s not in seen:
                seen.add(s)
                cancelled.append(s)

    def _try_cancel(oid: str, pair: str, *, source: str) -> None:
        if not oid or oid in seen:
            return
        seen.add(oid)
        try:
            _cancel_protective_order(ex, oid, pair)
            cancelled.append(oid)
            log.warning("[EXCHANGE_SLTP] sweep cancel %s %s source=%s", pair, oid, source)
        except Exception as exc:
            log.warning("[EXCHANGE_SLTP] sweep cancel failed %s %s: %s", pair, oid, exc)

    def _cancel_all_tpsl(symbol: str | None = None) -> None:
        if not hasattr(ex, "private_post_v5_order_cancel_all"):
            return
        body: dict[str, str] = {"category": "spot", "orderFilter": "tpslOrder"}
        if symbol:
            body["symbol"] = str(symbol).upper()
        try:
            resp = ex.private_post_v5_order_cancel_all(body)
            rows = list((resp.get("result") or {}).get("list") or [])
            ids = [str(r.get("orderId") or "") for r in rows if r.get("orderId")]
            _record_cancelled(ids)
            if ids:
                log.warning(
                    "[EXCHANGE_SLTP] sweep cancel-all symbol=%s cancelled=%s",
                    symbol or "*",
                    len(ids),
                )
        except Exception as exc:
            log.warning(
                "[EXCHANGE_SLTP] sweep cancel-all failed symbol=%s: %s",
                symbol or "*",
                exc,
            )

    try:
        if hasattr(ex, "private_get_v5_order_realtime"):
            resp = ex.private_get_v5_order_realtime(
                {"category": "spot", "openOnly": 1, "limit": 50}
            )
            for o in (resp.get("result") or {}).get("list") or []:
                if str(o.get("side") or "").upper() != "SELL":
                    continue
                stop_type = str(o.get("stopOrderType") or "")
                trigger = _f(o.get("triggerPrice"))
                if stop_type != "tpslOrder" and trigger <= 0:
                    continue
                sym = str(o.get("symbol") or "").upper()
                if sym:
                    symbols.add(sym)
    except Exception:
        log.debug("[EXCHANGE_SLTP] bybit v5 symbol scan failed", exc_info=True)

    _cancel_all_tpsl(None)
    for sym in sorted(symbols):
        _cancel_all_tpsl(sym)

    try:
        if hasattr(ex, "private_get_v5_order_realtime"):
            resp = ex.private_get_v5_order_realtime(
                {"category": "spot", "openOnly": 1, "limit": 50}
            )
            for o in (resp.get("result") or {}).get("list") or []:
                if str(o.get("side") or "").upper() != "SELL":
                    continue
                status = str(o.get("orderStatus") or "")
                if status in ("Filled", "Cancelled", "PartiallyFilledCanceled", "Deactivated"):
                    continue
                stop_type = str(o.get("stopOrderType") or "")
                trigger = _f(o.get("triggerPrice"))
                if stop_type != "tpslOrder" and trigger <= 0:
                    continue
                sym = str(o.get("symbol") or "")
                oid = str(o.get("orderId") or "")
                pair = _bybit_symbol_to_pair(sym)
                if pair and oid:
                    _try_cancel(oid, pair, source="bybit_v5_residual")
    except Exception:
        log.debug("[EXCHANGE_SLTP] bybit v5 residual sweep failed", exc_info=True)

    try:
        open_orders = ex.fetch_open_orders()
        for o in open_orders or []:
            if not _is_protective_spot_sell_order(o):
                continue
            oid = str(o.get("id") or "")
            sym = str(o.get("symbol") or o.get("info", {}).get("symbol") or "")
            pair = sym if "/" in sym else _bybit_symbol_to_pair(sym)
            if pair and oid:
                _try_cancel(oid, pair, source="fetch_open_orders")
    except Exception:
        log.debug("[EXCHANGE_SLTP] fetch_open_orders sweep failed", exc_info=True)

    return cancelled


def sweep_protective_orders_for_pair(ex: Any, pair: str) -> list[str]:
    """
    Cancel spot TP/SL and open sell orders for one pair to release locked ``used`` balance.

    Bybit spot protective orders lock the full position in ``used`` while ``free`` stays dust;
    bot hard-stop sells then fail min-amount checks (OPN/IO pattern).
    """
    from bybit_executor import canonical_execution_pair

    norm = canonical_execution_pair(pair)
    sym = norm.replace("/", "").upper()
    cancelled: list[str] = []

    if hasattr(ex, "private_post_v5_order_cancel_all"):
        try:
            resp = ex.private_post_v5_order_cancel_all(
                {"category": "spot", "orderFilter": "tpslOrder", "symbol": sym}
            )
            rows = list((resp.get("result") or {}).get("list") or [])
            ids = [str(r.get("orderId") or "") for r in rows if r.get("orderId")]
            cancelled.extend(ids)
            if ids:
                log.warning(
                    "[EXCHANGE_SLTP] pair sweep cancel-all tpsl %s n=%s",
                    norm,
                    len(ids),
                )
        except Exception as exc:
            log.warning("[EXCHANGE_SLTP] pair sweep cancel-all failed %s: %s", norm, exc)

    try:
        if hasattr(ex, "private_get_v5_order_realtime"):
            resp = ex.private_get_v5_order_realtime(
                {"category": "spot", "symbol": sym, "openOnly": 1, "limit": 50}
            )
            for o in (resp.get("result") or {}).get("list") or []:
                if str(o.get("side") or "").upper() != "SELL":
                    continue
                oid = str(o.get("orderId") or "")
                if not oid or oid in cancelled:
                    continue
                try:
                    _cancel_protective_order(ex, oid, norm)
                    cancelled.append(oid)
                except Exception:
                    pass
    except Exception:
        log.debug("[EXCHANGE_SLTP] pair v5 residual failed %s", norm, exc_info=True)

    try:
        for o in ex.fetch_open_orders(norm) or []:
            if str(o.get("side") or "").lower() != "sell":
                continue
            oid = str(o.get("id") or "")
            if not oid or oid in cancelled:
                continue
            try:
                ex.cancel_order(oid, norm)
                cancelled.append(oid)
                log.warning("[EXCHANGE_SLTP] pair sweep cancel open %s %s", norm, oid)
            except Exception:
                pass
    except Exception:
        log.debug("[EXCHANGE_SLTP] pair fetch_open_orders failed %s", norm, exc_info=True)

    return cancelled


def release_locked_balance_for_exit(
    pair: str,
    *,
    internal_qty: float = 0.0,
    ex: Any | None = None,
) -> dict[str, Any]:
    """
    Disarm exchange SL/TP and cancel protective sells so ``free`` matches wallet total.

    Returns {unlocked, free, used, total, cancelled_n}.
    """
    if not bool(getattr(config, "LIVE_EXIT_UNLOCK_LOCKED_BALANCE", True)):
        return {"unlocked": False, "reason": "disabled"}

    from bybit_executor import canonical_execution_pair

    norm = canonical_execution_pair(pair)
    base = norm.split("/")[0].upper()

    try:
        from data import get_live_exchange_bybit

        exchange = ex or get_live_exchange_bybit()
    except Exception as exc:
        return {"unlocked": False, "reason": f"no_exchange:{exc}"}

    def _breakdown(bal: dict[str, Any]) -> tuple[float, float, float]:
        free_m = bal.get("free") or {}
        used_m = bal.get("used") or {}
        total_m = bal.get("total") or {}
        free_v = float(free_m.get(base, 0) or 0) if isinstance(free_m, dict) else 0.0
        used_v = float(used_m.get(base, 0) or 0) if isinstance(used_m, dict) else 0.0
        total_v = float(total_m.get(base, 0) or 0) if isinstance(total_m, dict) else 0.0
        if total_v <= 0:
            total_v = free_v + used_v
        return free_v, used_v, total_v

    try:
        bal0 = exchange.fetch_balance()
        free0, used0, total0 = _breakdown(bal0)
    except Exception as exc:
        return {"unlocked": False, "reason": f"balance_fetch:{exc}"}

    min_amt = 0.0
    try:
        from core.exchange.bybit_market_meta import market_for_pair, precision_fields

        min_amt = float(precision_fields(market_for_pair(exchange, norm)).get("min_amount") or 0)
    except Exception:
        pass

    internal = max(0.0, float(internal_qty or 0))
    locked_heavy = (
        total0 > 0
        and free0 < max(min_amt, internal * 0.5, total0 * 0.5)
        and used0 > free0
        and total0 >= max(min_amt, internal * 0.1)
    )
    if not locked_heavy:
        return {
            "unlocked": False,
            "reason": "not_locked",
            "free": free0,
            "used": used0,
            "total": total0,
        }

    cancelled_n = 0
    try:
        disarm_exchange_sltp(pairs=[norm])
    except Exception:
        log.debug("[EXIT_UNLOCK] disarm failed %s", norm, exc_info=True)

    try:
        cancelled_n = len(sweep_protective_orders_for_pair(exchange, norm))
    except Exception:
        log.debug("[EXIT_UNLOCK] sweep failed %s", norm, exc_info=True)

    time.sleep(float(getattr(config, "LIVE_EXIT_UNLOCK_SETTLE_S", 0.4) or 0.4))

    try:
        bal1 = exchange.fetch_balance()
        free1, used1, total1 = _breakdown(bal1)
    except Exception:
        free1, used1, total1 = free0, used0, total0

    unlocked = free1 > free0 + max(min_amt * 0.5, 1e-8) or free1 >= max(min_amt, internal * 0.9)
    log.warning(
        "[EXIT_UNLOCK_BALANCE] pair=%s free %.8f→%.8f used %.8f→%.8f total=%.8f "
        "cancelled=%s unlocked=%s",
        norm,
        free0,
        free1,
        used0,
        used1,
        total1,
        cancelled_n,
        unlocked,
    )
    return {
        "unlocked": unlocked,
        "free": free1,
        "used": used1,
        "total": total1,
        "free_before": free0,
        "cancelled_n": cancelled_n,
    }


def _cancel_pair_orders(ex: Any, pair: str, order_ids: list[str]) -> list[str]:
    from bybit_executor import canonical_execution_pair

    norm = canonical_execution_pair(pair)
    cancelled: list[str] = []
    for oid in order_ids:
        if not oid:
            continue
        try:
            _cancel_protective_order(ex, oid, norm)
            cancelled.append(oid)
        except Exception as exc:
            log.warning("[EXCHANGE_SLTP] cancel %s %s failed: %s", norm, oid, exc)

    try:
        open_orders = ex.fetch_open_orders(norm)
        for o in open_orders or []:
            oid = str(o.get("id") or "")
            if not oid or oid in cancelled:
                continue
            info = o.get("info") or {}
            stop_px = _f(o.get("stopPrice") or info.get("triggerPrice") or info.get("stopLoss"))
            side = str(o.get("side") or "").lower()
            if side == "sell" and (stop_px > 0 or str(o.get("type") or "").lower() in ("stop", "stop_limit")):
                try:
                    _cancel_protective_order(ex, oid, norm)
                    cancelled.append(oid)
                except Exception:
                    pass
    except Exception:
        log.debug("[EXCHANGE_SLTP] fetch_open_orders cancel sweep failed", exc_info=True)
    return cancelled


def arm_exchange_sltp(
    *,
    engine: Any | None = None,
    source: str = "manual",
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """
    Place exchange TP/SL for all open long positions.
    Skips pairs already armed unless force=True.
    """
    if not exchange_sltp_enabled():
        return {"ok": False, "error": "disabled", "armed": 0, "skipped": 0, "failed": 0}

    if str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower() != "bybit":
        return {"ok": False, "error": "bybit_only", "armed": 0, "skipped": 0, "failed": 0}

    state = load_armed_state()
    if state.get("armed") and not force:
        return {
            "ok": True,
            "already_armed": True,
            "armed": len(state.get("pairs") or {}),
            "skipped": 0,
            "failed": 0,
            "source": state.get("source"),
        }

    rows = _resolve_rows(engine)
    if not rows:
        return {"ok": False, "error": "no_positions", "armed": 0, "skipped": 0, "failed": 0}

    from data import get_live_exchange_bybit

    ex = get_live_exchange_bybit()
    results: dict[str, Any] = {}
    armed_n = 0
    failed_n = 0
    skipped_n = 0

    for row in rows:
        pair = str(row.get("pair") or "")
        qty = _f(row.get("qty"))
        sl = _f(row.get("stop_loss"))
        tp = _f(row.get("take_profit"))
        if qty <= 0:
            skipped_n += 1
            results[pair] = {"ok": False, "error": "qty_zero"}
            continue
        if sl <= 0 and tp <= 0:
            skipped_n += 1
            results[pair] = {"ok": False, "error": "no_sl_tp"}
            continue

        placed = _place_spot_sltp(ex, pair, qty, sl, tp, dry_run=dry_run)
        results[pair] = placed
        if placed.get("ok"):
            armed_n += 1
        else:
            failed_n += 1

    if dry_run:
        return {
            "ok": armed_n > 0,
            "dry_run": True,
            "armed": armed_n,
            "failed": failed_n,
            "skipped": skipped_n,
            "results": results,
        }

    if armed_n <= 0:
        return {
            "ok": False,
            "error": "all_failed",
            "armed": 0,
            "failed": failed_n,
            "skipped": skipped_n,
            "results": results,
        }

    pairs_state: dict[str, Any] = {}
    for pair, placed in results.items():
        if not placed.get("ok"):
            continue
        from bybit_executor import canonical_execution_pair

        norm = canonical_execution_pair(pair)
        pairs_state[norm] = {
            "order_ids": list(placed.get("order_ids") or []),
            "mode": placed.get("mode"),
            "qty": placed.get("qty"),
            "sl": placed.get("sl"),
            "tp": placed.get("tp"),
            "armed_at": time.time(),
        }

    new_state = {
        "armed": True,
        "armed_at": time.time(),
        "source": source,
        "pairs": pairs_state,
    }
    save_armed_state(new_state)
    log.warning(
        "[EXCHANGE_SLTP] ARMED source=%s pairs=%s failed=%s skipped=%s",
        source,
        armed_n,
        failed_n,
        skipped_n,
    )
    return {
        "ok": True,
        "armed": armed_n,
        "failed": failed_n,
        "skipped": skipped_n,
        "results": results,
    }


def disarm_exchange_sltp(*, pairs: list[str] | None = None) -> dict[str, Any]:
    """Cancel exchange TP/SL orders and clear armed state."""
    state = load_armed_state()
    if not state.get("armed"):
        return {"ok": True, "disarmed": 0, "message": "not_armed"}

    from data import get_live_exchange_bybit

    ex = get_live_exchange_bybit()
    pair_map: dict[str, Any] = dict(state.get("pairs") or {})
    targets = pairs or list(pair_map.keys())
    disarmed = 0
    errors: list[str] = []

    for pair in targets:
        from bybit_executor import canonical_execution_pair

        norm = canonical_execution_pair(pair)
        entry = pair_map.get(norm) or pair_map.get(pair) or {}
        oids = list(entry.get("order_ids") or [])
        try:
            cancelled = _cancel_pair_orders(ex, norm, oids)
            if cancelled or not oids:
                disarmed += 1
            pair_map.pop(norm, None)
            pair_map.pop(pair, None)
        except Exception as exc:
            errors.append(f"{norm}:{exc}")

    swept: list[str] = []
    if pairs is None:
        try:
            swept = _sweep_spot_protective_sell_orders(ex)
        except Exception:
            log.debug("[EXCHANGE_SLTP] protective sweep failed", exc_info=True)

    if pairs is None or not pair_map:
        save_armed_state({"armed": False, "pairs": {}})
    else:
        save_armed_state({"armed": bool(pair_map), "pairs": pair_map})

    log.warning(
        "[EXCHANGE_SLTP] DISARMED pairs=%s swept=%s errors=%s",
        disarmed,
        len(swept),
        errors,
    )
    return {
        "ok": True,
        "disarmed": disarmed,
        "swept": len(swept),
        "errors": errors,
    }


def exchange_sltp_status() -> dict[str, Any]:
    st = load_armed_state()
    pairs = st.get("pairs") or {}
    return {
        "armed": bool(st.get("armed")),
        "armed_at": st.get("armed_at"),
        "source": st.get("source"),
        "pair_count": len(pairs),
        "pairs": pairs,
    }


def format_sltp_status_message() -> str:
    st = exchange_sltp_status()
    if not st.get("armed"):
        return "🛡 <b>Exchange SL/TP</b>\nStatus: <b>OFF</b> (bot mengelola exit)"
    lines = [
        "🛡 <b>Exchange SL/TP</b>",
        f"Status: <b>ARMED</b> ({st.get('pair_count', 0)} pair)",
        f"Sumber: {st.get('source') or '-'}",
        "Bot tetap jalan & kelola exit selama listrik/AC normal.",
        "Order exchange = cadangan jika bot/matikan tiba-tiba.",
    ]
    pairs = st.get("pairs") or {}
    for pair, meta in list(pairs.items())[:12]:
        sl = _f((meta or {}).get("sl"))
        tp = _f((meta or {}).get("tp"))
        mode = str((meta or {}).get("mode") or "")
        lines.append(f"• {pair} SL={sl:.6g} TP={tp:.6g} ({mode})")
    if len(pairs) > 12:
        lines.append(f"… +{len(pairs) - 12} lainnya")
    lines.append("\nKetik /disarm_sltp setelah listrik normal.")
    return "\n".join(lines)


def format_arm_result_message(result: dict[str, Any]) -> str:
    if result.get("already_armed"):
        return (
            "🛡 Exchange SL/TP sudah aktif.\n"
            f"Pairs: {result.get('armed', 0)}\n"
            "Ketik /sltp_status untuk detail."
        )
    if not result.get("ok"):
        err = result.get("error") or "unknown"
        return f"⚠️ Arm gagal: {err}"
    return (
        f"✅ Exchange SL/TP di-arm ({result.get('armed', 0)} pair)\n"
        f"Gagal: {result.get('failed', 0)} | Skip: {result.get('skipped', 0)}\n"
        "Bot tetap jalan & kelola exit selama listrik normal.\n"
        "Order exchange = cadangan proteksi. /disarm_sltp setelah stabil."
    )


def maybe_disarm_exchange_sltp_on_startup() -> dict[str, Any]:
    """
    Auto-disarm exchange SL/TP when bot comes back online.

    Shutdown/supervisor may arm as a backup while the process is down; once the
    bot is healthy again, software exits take over and exchange orders are removed.
    """
    if not exchange_sltp_enabled():
        return {"ok": True, "skipped": True, "reason": "disabled"}
    if not bool(getattr(config, "EXCHANGE_SLTP_DISARM_ON_STARTUP", True)):
        return {"ok": True, "skipped": True, "reason": "config_off"}

    st = exchange_sltp_status()
    prev_source = st.get("source")
    prev_n = int(st.get("pair_count") or 0)
    if st.get("armed"):
        result = disarm_exchange_sltp()
    else:
        # State may be clear while Deactivated TP/SL orders still lock wallet `used`.
        from data import get_live_exchange_bybit

        ex = get_live_exchange_bybit()
        swept = _sweep_spot_protective_sell_orders(ex)
        result = {"ok": True, "disarmed": 0, "swept": len(swept), "errors": []}
        if swept:
            save_armed_state({"armed": False, "pairs": {}})
            log.warning(
                "[EXCHANGE_SLTP] STARTUP-SWEEP stale protective orders=%s (state was not_armed)",
                len(swept),
            )
        else:
            return {"ok": True, "skipped": True, "reason": "not_armed"}

    disarmed = int(result.get("disarmed") or 0)
    swept_n = int(result.get("swept") or 0)
    log.warning(
        "[EXCHANGE_SLTP] AUTO-DISARM on startup prev_source=%s pairs=%s disarmed=%s swept=%s",
        prev_source,
        prev_n,
        disarmed,
        swept_n,
    )
    try:
        from core.ops.telegram_notifier import send_telegram_message

        if disarmed > 0 or swept_n > 0:
            msg = "✅ Bot online — exchange SL/TP <b>auto-disarm</b>.\n"
            if disarmed > 0:
                msg += f"Lepas cadangan {disarmed} pair (was: {prev_source or 'unknown'}).\n"
            if swept_n > 0:
                msg += f"Bersihkan {swept_n} order TP/SL stale di exchange.\n"
            msg += "Bot kelola exit software seperti biasa."
            send_telegram_message(msg)
        elif result.get("errors"):
            send_telegram_message(
                "⚠️ Bot online — auto-disarm exchange SL/TP <b>sebagian gagal</b>.\n"
                f"Cek log atau kirim /disarm_sltp manual."
            )
    except Exception:
        log.debug("[EXCHANGE_SLTP] startup disarm notify skipped", exc_info=True)
    return {"ok": True, "disarmed": disarmed, "prev_source": prev_source, **result}


def maybe_notify_armed_on_startup() -> None:
    """Deprecated — use maybe_disarm_exchange_sltp_on_startup()."""
    maybe_disarm_exchange_sltp_on_startup()


def dashboard_exchange_sltp_block() -> dict[str, Any]:
    """Read-only payload for HTML / Streamlit dashboard headers (no API calls)."""
    st = exchange_sltp_status()
    power_source = "unknown"
    try:
        from core.ops.ups_power_guard import _load_state

        ups = _load_state()
        power_source = str(ups.get("source") or "unknown")
    except Exception:
        pass
    armed = bool(st.get("armed"))
    pair_n = int(st.get("pair_count") or 0)
    return {
        "armed": armed,
        "label": "ARMED" if armed else "DISARM",
        "pair_count": pair_n,
        "source": st.get("source"),
        "armed_at": st.get("armed_at"),
        "power_source": power_source,
        "on_battery": power_source == "battery",
    }
