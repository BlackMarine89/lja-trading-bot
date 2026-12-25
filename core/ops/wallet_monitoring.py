"""
Wallet monitoring tiers — full watch while a position is open; debris-only after sell.

Active (buy → sell): WS, position plane, protected screening each cycle when notional
>= WALLET_ACTIVE_MONITOR_MIN_USDT.

Debris (post-close leftover): slow periodic balance check only — no full screening/WS/adopt.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REGISTRY_ATTR = "_wallet_debris_registry"


def wallet_monitoring_enabled() -> bool:
    return bool(getattr(config, "WALLET_DEBRIS_MONITOR_ENABLED", True))


def active_monitor_min_usdt() -> float:
    return float(getattr(config, "WALLET_ACTIVE_MONITOR_MIN_USDT", 5.0) or 5.0)


def debris_dust_min_usdt() -> float:
    return float(
        getattr(config, "WALLET_DEBRIS_DUST_MIN_USDT", None)
        or getattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0)
        or 1.0
    )


def debris_check_every_n_cycles() -> int:
    return max(0, int(getattr(config, "WALLET_DEBRIS_CHECK_EVERY_N_CYCLES", 12) or 12))


def _normalize_pair(pair: str) -> str:
    try:
        return config.normalize_pair(pair)
    except Exception:
        return str(pair or "").strip().upper()


def _held_live_pairs(engine: Any) -> list[str]:
    try:
        from core.ops.adaptive_cycle_focus import held_live_pairs

        return held_live_pairs(engine)
    except Exception:
        return []


def get_debris_registry(engine: Any) -> dict[str, dict[str, Any]]:
    reg = getattr(engine, _REGISTRY_ATTR, None)
    if not isinstance(reg, dict):
        reg = {}
        try:
            setattr(engine, _REGISTRY_ATTR, reg)
        except Exception:
            pass
    return reg


def register_debris_on_close(engine: Any, pair: str, *, closed_at: float | None = None) -> None:
    """After sell: stop active monitoring; track leftover balance on slow debris tier."""
    if not wallet_monitoring_enabled() or engine is None or not pair:
        return
    sym = _normalize_pair(pair)
    floor = active_monitor_min_usdt()
    remaining = _estimate_wallet_notional_usdt(engine, sym)
    if remaining is not None and remaining >= floor:
        log.info(
            "[WALLET_DEBRIS] skip register pair=%s wallet_notional=%.2f >= active floor %.2f",
            sym,
            remaining,
            floor,
        )
        return
    reg = get_debris_registry(engine)
    reg[sym] = {
        "closed_at": float(closed_at or time.time()),
        "last_check_cycle": 0,
        "last_notional_usdt": None,
    }
    log.info("[WALLET_DEBRIS] registered pair=%s tier=debris_only", sym)


def _estimate_wallet_notional_usdt(engine: Any, pair: str) -> float | None:
    """Best-effort wallet notional for debris vs active classification."""
    sym = _normalize_pair(pair)

    inv = getattr(engine, "_last_wallet_inventory", None) or {}
    for row in inv.get("untracked_assets") or []:
        if str(row.get("pair") or "").upper() == sym:
            n = float(row.get("notional_quote") or 0)
            if n > 0:
                return n

    base = sym.split("/")[0].upper() if "/" in sym else ""
    if not base:
        return None
    qty = 0.0
    try:
        from core.recovery.position_recovery import _flatten_exchange_balances
        from exchange_executor import get_live_exchange

        flat = _flatten_exchange_balances(get_live_exchange().fetch_balance())
        qty = float(flat.get(base) or 0)
    except Exception:
        return None
    if qty <= 0:
        return 0.0
    px = 0.0
    try:
        from core.data import market_cache

        t = (market_cache.get_bulk_tickers_stale() or market_cache.get_bulk_tickers() or {}).get(sym)
        if isinstance(t, dict):
            px = float(t.get("last") or t.get("bid") or 0)
    except Exception:
        px = 0.0
    if px <= 0:
        return None
    return float(qty) * float(px)


def on_position_opened(engine: Any, pair: str) -> None:
    """On buy: resume active monitoring and leave debris tier."""
    if engine is None or not pair:
        return
    sym = _normalize_pair(pair)
    reg = get_debris_registry(engine)
    if sym in reg:
        reg.pop(sym, None)
        log.info("[WALLET_DEBRIS] cleared pair=%s tier=active_monitor", sym)


def is_debris_pair(engine: Any, pair: str) -> bool:
    if engine is None or not pair:
        return False
    sym = _normalize_pair(pair)
    if sym in _held_live_pairs(engine):
        return False
    return sym in get_debris_registry(engine)


def debris_pairs(engine: Any) -> list[str]:
    held = set(_held_live_pairs(engine))
    return sorted(p for p in get_debris_registry(engine).keys() if p not in held)


def _pair_notional_usdt(
    engine: Any,
    pair: str,
    *,
    prices: dict[str, float] | None = None,
) -> float | None:
    sym = _normalize_pair(pair)
    base = sym.split("/")[0].upper() if "/" in sym else ""
    px = float((prices or {}).get(sym) or 0)
    if px <= 0:
        try:
            from core.data import market_cache

            t = (market_cache.get_bulk_tickers_stale() or market_cache.get_bulk_tickers() or {}).get(sym)
            if isinstance(t, dict):
                px = float(t.get("last") or t.get("bid") or 0)
        except Exception:
            px = 0.0
    qty = 0.0
    try:
        from execution import _unwrap_position

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            if _normalize_pair(str(getattr(pos, "pair", "") or "")) != sym:
                continue
            qty = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
            break
    except Exception:
        qty = 0.0
    if qty <= 0 or px <= 0:
        return None
    return float(qty) * float(px)


def active_screen_pairs(engine: Any, *, prices: dict[str, float] | None = None) -> list[str]:
    """
    Open live pairs that qualify for every-cycle consensus screening (>= min USDT).
    """
    floor = active_monitor_min_usdt()
    out: list[str] = []
    for pair in _held_live_pairs(engine):
        notional = _pair_notional_usdt(engine, pair, prices=prices)
        if notional is None or notional >= floor:
            out.append(pair)
    return sorted(set(out))


def active_ws_pairs(engine: Any) -> list[str]:
    """All open live pairs — WS + exit plane (regardless of notional)."""
    return _held_live_pairs(engine)


def debris_due_this_cycle(cycle: int) -> bool:
    every = debris_check_every_n_cycles()
    if every <= 0:
        return False
    return int(cycle) % every == 0


def merge_scanner_protected(engine: Any, protected: list[str] | None) -> list[str]:
    """Append active-screen pairs; never promote debris to protected screening."""
    base = list(protected or [])
    seen = {_normalize_pair(p) for p in base if p}
    for pair in active_screen_pairs(engine):
        if pair not in seen:
            base.append(pair)
            seen.add(pair)
    return base


def apply_wallet_screen_tiers(
    pairs: list[str],
    engine: Any,
    *,
    cycle: int,
) -> list[str]:
    """
    Active open pairs always screened; debris only on slow cycles; debris excluded otherwise.
    """
    clean = [_normalize_pair(p) for p in (pairs or []) if str(p or "").strip()]
    active = set(active_screen_pairs(engine))
    debris = set(debris_pairs(engine))
    due = debris_due_this_cycle(cycle)

    out: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        if p and p not in seen:
            seen.add(p)
            out.append(p)

    for p in sorted(active):
        _add(p)
    if due:
        for p in sorted(debris):
            _add(p)
    for p in clean:
        if p in debris and not due:
            continue
        _add(p)
    return out


def _flatten_balances(raw: dict) -> dict[str, float]:
    try:
        from core.recovery.position_recovery import _flatten_exchange_balances

        return _flatten_exchange_balances(raw)
    except Exception:
        out: dict[str, float] = {}
        for asset, qty in (raw or {}).items():
            au = str(asset).upper()
            if au in ("FREE", "USED", "TOTAL", "INFO"):
                continue
            try:
                q = float(qty if not isinstance(qty, dict) else qty.get("total") or 0)
            except (TypeError, ValueError):
                q = 0.0
            if q > 0:
                out[au] = q
        return out


def run_debris_sweep(
    engine: Any,
    cycle: int,
    exchange_balances: dict,
    prices: dict[str, float],
) -> dict[str, Any]:
    """
    Lightweight post-close balance check — no adopt, no WS, no full screening.
    """
    out: dict[str, Any] = {
        "cycle": int(cycle),
        "checked": 0,
        "cleared": 0,
        "remaining": 0,
        "pairs": [],
    }
    if not wallet_monitoring_enabled():
        out["skipped"] = True
        return out
    if not debris_due_this_cycle(cycle):
        out["skipped"] = True
        out["reason"] = "not_due"
        return out

    reg = get_debris_registry(engine)
    if not reg:
        out["skipped"] = True
        out["reason"] = "empty_registry"
        return out

    flat = _flatten_balances(exchange_balances or {})
    dust_floor = debris_dust_min_usdt()
    held = set(_held_live_pairs(engine))
    cleared: list[str] = []

    for pair in list(reg.keys()):
        if pair in held:
            reg.pop(pair, None)
            cleared.append(pair)
            continue
        base = pair.split("/")[0].upper() if "/" in pair else ""
        qty = float(flat.get(base) or 0)
        px = float((prices or {}).get(pair) or 0)
        notional = qty * px if qty > 0 and px > 0 else 0.0
        meta = reg.get(pair) or {}
        meta["last_check_cycle"] = int(cycle)
        meta["last_notional_usdt"] = round(notional, 4) if notional > 0 else 0.0
        reg[pair] = meta
        out["checked"] += 1

        if qty <= 0 or (px > 0 and notional < dust_floor):
            reg.pop(pair, None)
            cleared.append(pair)
            log.info(
                "[WALLET_DEBRIS_CHECK] pair=%s cleared qty=%.8f notional=%.4f USDT reason=%s",
                pair,
                qty,
                notional,
                "gone" if qty <= 0 else "dust",
            )
        else:
            log.info(
                "[WALLET_DEBRIS_CHECK] pair=%s qty=%.8f notional=%.2f USDT tier=debris_only",
                pair,
                qty,
                notional,
            )
            out["pairs"].append({"pair": pair, "notional_usdt": round(notional, 2)})

    out["cleared"] = len(cleared)
    out["remaining"] = len(reg)
    if out["checked"] or cleared:
        log.info(
            "[WALLET_DEBRIS_SWEEP] cycle=%s checked=%s cleared=%s remaining=%s",
            cycle,
            out["checked"],
            out["cleared"],
            out["remaining"],
        )
    return out


def reset_debris_registry_for_tests() -> None:
    pass
