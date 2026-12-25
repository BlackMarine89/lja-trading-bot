"""
Live exchange truth reconciliation — exchange wallet overrides runtime persistence.

Startup/shutdown/cycle drift only. Does not touch shadow, governance scoring, or learning.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

log.info("[HOT_PATCH_DIAG] module=live_exchange_reconciliation loaded")


def _enabled() -> bool:
    return bool(getattr(config, "LIVE_EXCHANGE_RECONCILIATION_ENABLED", True))


def _exchange_as_truth() -> bool:
    return bool(getattr(config, "LIVE_EXCHANGE_AS_SOURCE_OF_TRUTH", True))


def is_live_startup_locked(engine: Any) -> bool:
    return bool(getattr(engine, "_live_startup_lock", False))


def live_reconciliation_blocks_entry(engine: Any | None) -> tuple[bool, str]:
    """True when new live entries must be blocked (startup lock or drift recovery)."""
    if engine is None:
        return False, ""
    if not _enabled():
        return False, ""
    if bool(getattr(config, "LIVE_STARTUP_RECONCILE_BLOCK", True)):
        if is_live_startup_locked(engine):
            return True, "live_startup_lock"
        if not bool(getattr(engine, "_live_reconcile_complete", False)):
            if str(getattr(config, "TRADING_MODE", "paper")).lower() == "live":
                return True, "live_reconcile_pending"
    drift_until = float(getattr(engine, "_live_drift_block_until", 0) or 0)
    if drift_until > time.time():
        return True, "live_position_drift"
    return False, ""


_cycle_exchange_cache: dict[str, Any] = {
    "cycle": -1,
    "raw_balances": None,
    "flat_balances": None,
    "prices": None,
    "snapshot": None,
}


def _cycle_cache_enabled() -> bool:
    return bool(getattr(config, "LIVE_CYCLE_EXCHANGE_CACHE_ENABLED", True))


def reset_cycle_exchange_cache(cycle: int) -> None:
    """Invalidate exchange snapshot at the start of each main-loop cycle."""
    _cycle_exchange_cache["cycle"] = int(cycle)
    _cycle_exchange_cache["raw_balances"] = None
    _cycle_exchange_cache["flat_balances"] = None
    _cycle_exchange_cache["prices"] = None
    _cycle_exchange_cache["snapshot"] = None


def _cycle_snapshot_cached(*, force_refresh: bool) -> bool:
    if force_refresh or not _cycle_cache_enabled():
        return False
    return isinstance(_cycle_exchange_cache.get("snapshot"), dict)


def _store_cycle_exchange_cache(
    *,
    raw_balances: dict[str, Any],
    flat_balances: dict[str, Any],
    prices: dict[str, float],
    snapshot: dict[str, Any],
) -> None:
    _cycle_exchange_cache["raw_balances"] = raw_balances
    _cycle_exchange_cache["flat_balances"] = flat_balances
    _cycle_exchange_cache["prices"] = prices
    _cycle_exchange_cache["snapshot"] = snapshot


def get_cycle_exchange_balances(
    engine: Any,
    *,
    flat: bool = True,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Balances from the current cycle snapshot (warms cache on first use)."""
    if not _cycle_snapshot_cached(force_refresh=force_refresh):
        fetch_exchange_live_assets(engine, force_refresh=force_refresh)
    key = "flat_balances" if flat else "raw_balances"
    data = _cycle_exchange_cache.get(key)
    return dict(data or {})


def get_cycle_wallet_prices(
    engine: Any,
    *,
    extra_pairs: list[str] | None = None,
    force_refresh: bool = False,
) -> dict[str, float]:
    """Wallet prices from cycle cache; optional extra pairs fetch only when missing."""
    if not _cycle_snapshot_cached(force_refresh=force_refresh):
        fetch_exchange_live_assets(engine, force_refresh=force_refresh)
    prices = dict(_cycle_exchange_cache.get("prices") or {})
    for pair in extra_pairs or []:
        ps = str(pair or "").strip()
        if not ps or (prices.get(ps) or 0) > 0:
            continue
        try:
            import data as d

            t = d.fetch_ticker(ps)
            px = float(t.get("last") or t.get("bid") or 0)
            if px > 0:
                prices[ps] = px
        except Exception:
            pass
    return prices


def fetch_exchange_live_assets(
    engine: Any,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch balances + material tradable assets (exchange-quote aware)."""
    if _cycle_snapshot_cached(force_refresh=force_refresh):
        snap = _cycle_exchange_cache["snapshot"]
        assert isinstance(snap, dict)
        wallet_pairs = sorted(
            {
                str(m.get("pair") or "")
                for m in snap.get("material_assets") or []
                if m.get("pair")
            }
        )
        log.info(
            "[LIVE_RECONCILE_FETCH] cache_hit cycle=%s assets=%s open_orders=%s wallet_pairs=%s",
            _cycle_exchange_cache.get("cycle", -1),
            snap.get("material_count", 0),
            snap.get("open_order_count", 0),
            wallet_pairs,
        )
        return snap

    from core.recovery.position_recovery import (
        _flatten_exchange_balances,
        _is_ignored_wallet_asset,
        _log_wallet_balance_rows,
        _pair_for_asset,
        _quote_asset,
        _tradeable_pair_set,
        build_wallet_price_map,
    )

    out: dict[str, Any] = {
        "balances": {},
        "material_assets": [],
        "material_count": 0,
        "open_orders": [],
        "open_order_count": 0,
        "idr_free": 0.0,
    }
    if not getattr(engine, "_exchange_ready", False):
        out["error"] = "exchange_not_ready"
        log.info("[LIVE_RECONCILE_FETCH] skipped=exchange_not_ready")
        return out

    try:
        from core.data import api_budget

        if api_budget.is_ip_banned() or api_budget.should_prefer_cache_only():
            try:
                from binance_executor import peek_binance_balance_cache

                snap = peek_binance_balance_cache(max_age_s=3600.0)
            except Exception:
                snap = None
            if snap:
                flat = dict(snap)
                out["balances"] = flat
                out["material_count"] = 0
                out["idr_free"] = float(flat.get(_quote_asset(), 0) or 0)
                _store_cycle_exchange_cache(
                    raw_balances={"info": "cache_only", "total": flat},
                    flat_balances=flat,
                    prices=build_wallet_price_map(flat, engine=engine),
                    snapshot={**out, "cache_only": True},
                )
                log.warning(
                    "[LIVE_RECONCILE_FETCH] IP ban — using balance cache keys=%s",
                    len(flat),
                )
                return out
            out["error"] = "ip_banned_no_cache"
            log.warning("[LIVE_RECONCILE_FETCH] skipped=ip_banned_no_cache")
            return out
    except Exception:
        pass

    log.info("[LIVE_RECONCILE_BEGIN] exchange_fetch_start")
    try:
        raw = engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
    except Exception as e:
        out["error"] = str(e)
        log.warning("[LIVE_RECONCILE] balance fetch failed: %s", e)
        return out

    exb = _flatten_exchange_balances(raw or {})
    try:
        from core.recovery.position_recovery import filter_dust_wallet_balances

        exb, dust_dropped = filter_dust_wallet_balances(exb, engine=engine)
        out["dust_filtered"] = int(dust_dropped)
    except Exception:
        log.debug("[LIVE_RECONCILE] dust filter skipped", exc_info=True)
    out["balances"] = exb
    out["idr_free"] = float(exb.get("IDR") or exb.get("idr") or 0)

    is_usdt_spot = str(getattr(config, "EXCHANGE", "")).lower() in ("bybit", "binance")
    from core.recovery.position_recovery import _wallet_material_floor

    floor_quote = (
        _wallet_material_floor()
        if is_usdt_spot
        else max(
            float(getattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 0) or 0),
            float(getattr(config, "MIN_POSITION_VALUE_QUOTE", 25000) or 25000),
        )
    )
    material_min_usdt = float(getattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0) or 1.0)
    prices = build_wallet_price_map(exb, engine=engine)
    engine_pairs = _runtime_position_pairs(engine)
    mat, _trk, _dust = _log_wallet_balance_rows(
        exb,
        prices,
        engine_pairs,
        floor_quote=floor_quote,
        source="live_reconcile_fetch",
    )
    out["material_count"] = mat

    material: list[dict[str, Any]] = []
    for asset, qty in exb.items():
        a = str(asset).upper()
        if a in ("IDR", "USDT", "USDC", "BUSD", "FDUSD"):
            continue
        if _is_ignored_wallet_asset(a):
            continue
        q = float(qty or 0)
        if q <= 0:
            continue
        pair = _pair_for_asset(a, _tradeable_pair_set())
        if pair is None and bool(getattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", False)):
            pair = f"{a}/{_quote_asset()}"
        if not pair:
            continue
        px = float(prices.get(pair) or 0)
        notional = q * px if px > 0 else 0.0
        base_quote = str(pair).split("/")[-1].upper() if "/" in pair else ""
        notional_usdt = notional if base_quote == "USDT" else 0.0
        if is_usdt_spot:
            if px > 0 and notional_usdt < material_min_usdt:
                continue
        elif notional < floor_quote and not (px <= 0 and q > 0):
            continue
        material.append(
            {
                "asset": a,
                "pair": pair,
                "qty": q,
                "price": px,
                "notional_quote": notional,
                "notional_usdt": notional_usdt,
            }
        )
    out["material_assets"] = material

    ex = getattr(engine, "_exchange", None)
    if ex is not None and hasattr(ex, "fetch_open_orders"):
        try:
            oo = ex.fetch_open_orders()
            out["open_orders"] = oo if isinstance(oo, list) else []
            out["open_order_count"] = len(out["open_orders"])
        except Exception:
            log.debug("[LIVE_RECONCILE] open orders fetch skipped", exc_info=True)

    wallet_pairs = sorted(
        {str(m.get("pair") or "") for m in out.get("material_assets") or [] if m.get("pair")}
    )
    log.info(
        "[LIVE_RECONCILE_FETCH] assets=%s open_orders=%s wallet_pairs=%s",
        out.get("material_count", 0),
        out.get("open_order_count", 0),
        wallet_pairs,
    )
    _store_cycle_exchange_cache(
        raw_balances=dict(raw or {}),
        flat_balances=dict(exb),
        prices=dict(prices),
        snapshot=out,
    )
    return out


def _runtime_position_pairs(engine: Any) -> set[str]:
    from core.recovery.position_recovery import _engine_live_pairs

    return _engine_live_pairs(engine)


def _persisted_position_count() -> int:
    try:
        from core.persistence.live_positions_persistence import (
            load_live_positions_json_with_fallback,
        )

        rows, _src = load_live_positions_json_with_fallback()
        return len(rows or [])
    except Exception:
        return 0


def sync_tracked_position_qty_from_exchange(
    engine: Any,
    material_assets: list[dict[str, Any]] | None = None,
    *,
    persist: bool = True,
) -> int:
    """
    Align engine/persisted qty with exchange wallet for pairs already tracked.

    Fixes small drift (e.g. 82.5 vs 82.4175) without full rebuild.
    """
    from execution import _unwrap_position

    max_rel = float(getattr(config, "LIVE_QTY_SYNC_MAX_REL_DIFF", 0.05) or 0.05)
    by_pair: dict[str, float] = {}
    for m in material_assets or []:
        pr = str(m.get("pair") or "").strip()
        if pr:
            by_pair[pr] = float(m.get("qty") or 0)

    synced = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw) or raw
        if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        ex_qty = float(by_pair.get(pair) or 0)
        if ex_qty <= 0:
            continue
        internal = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        if internal <= 0:
            continue
        diff = abs(ex_qty - internal)
        if diff < 1e-8:
            continue
        if diff / max(internal, ex_qty, 1e-12) > max_rel:
            log.warning(
                "[QTY_SYNC_SKIP] pair=%s internal=%.8f exchange=%.8f rel_diff=%.4f > max=%.4f",
                pair,
                internal,
                ex_qty,
                diff / max(internal, ex_qty, 1e-12),
                max_rel,
            )
            continue
        setattr(pos, "qty", ex_qty)
        setattr(pos, "real_qty", ex_qty)
        synced += 1
        log.info(
            "[QTY_SYNC] pair=%s from=%.8f to=%.8f source=exchange_wallet",
            pair,
            internal,
            ex_qty,
        )

    if synced and persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag="[QTY_SYNC]",
            )
        except Exception:
            log.debug("[QTY_SYNC] persist failed", exc_info=True)
    return synced


def sync_tracked_qty_from_flat_balances(
    engine: Any,
    exchange_balances: dict[str, Any] | None,
    *,
    persist: bool = True,
) -> int:
    """
    Align tracked qty from raw wallet balances (bypasses material_assets filters).

    Covers pairs outside TRADE_PAIRS (e.g. LTC/USDT) that still have open positions.
    """
    from core.recovery.position_recovery import _flatten_exchange_balances
    from execution import _unwrap_position

    exb = _flatten_exchange_balances(exchange_balances or {})
    if not exb:
        return 0

    max_rel = float(getattr(config, "LIVE_QTY_SYNC_MAX_REL_DIFF", 0.05) or 0.05)
    synced = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw) or raw
        if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        if not pair or "/" not in pair:
            continue
        base = pair.split("/")[0].upper()
        ex_qty = float(exb.get(base) or 0)
        if ex_qty <= 0:
            continue
        internal = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        if internal <= 0:
            continue
        diff = abs(ex_qty - internal)
        if diff < 1e-8:
            continue
        if diff / max(internal, ex_qty, 1e-12) > max_rel:
            log.warning(
                "[QTY_SYNC_SKIP] pair=%s internal=%.8f exchange=%.8f rel_diff=%.4f > max=%.4f",
                pair,
                internal,
                ex_qty,
                diff / max(internal, ex_qty, 1e-12),
                max_rel,
            )
            continue
        setattr(pos, "qty", ex_qty)
        setattr(pos, "real_qty", ex_qty)
        synced += 1
        log.info(
            "[QTY_SYNC] pair=%s from=%.8f to=%.8f source=flat_wallet",
            pair,
            internal,
            ex_qty,
        )

    if synced and persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag="[QTY_SYNC]",
            )
        except Exception:
            log.debug("[QTY_SYNC] persist failed", exc_info=True)
    return synced


def prepare_live_sell_qty(
    engine: Any,
    pos: Any,
    *,
    persist: bool = True,
    aggressive_exit: bool = False,
) -> float:
    """
    Resolve sell qty from position, capped to exchange free balance.

    Syncs small wallet drift into the position before exit attempts.
    On aggressive exits, unlocks Bybit protective orders when ``used`` locks balance.
    """
    from execution import _unwrap_position

    p = _unwrap_position(pos) or pos
    internal = float(getattr(p, "real_qty", 0) or getattr(p, "qty", 0) or 0)
    if internal <= 0:
        return 0.0
    pair = str(getattr(p, "pair", "") or "").strip()
    if not pair:
        return internal

    try:
        from data import get_live_exchange

        ex = get_live_exchange()
        base = pair.split("/")[0].upper()
        bal = ex.fetch_balance()
        free = float((bal.get("free") or {}).get(base, 0) or 0)
        used = float((bal.get("used") or {}).get(base, 0) or 0)
        total = float((bal.get("total") or {}).get(base, 0) or 0)
        if total <= 0:
            total = free + used

        if aggressive_exit and bool(getattr(config, "LIVE_EXIT_UNLOCK_LOCKED_BALANCE", True)):
            try:
                from core.exchange.bybit_exchange_sltp import release_locked_balance_for_exit

                unlock = release_locked_balance_for_exit(
                    pair, internal_qty=internal, ex=ex
                )
                if unlock.get("unlocked") or float(unlock.get("free") or 0) > free:
                    free = float(unlock.get("free") or free)
                    used = float(unlock.get("used") or used)
                    total = float(unlock.get("total") or total)
                    bal = ex.fetch_balance()
            except Exception:
                log.debug("[EXIT_UNLOCK] prepare_live_sell_qty skipped", exc_info=True)

        if free <= 0:
            return internal

        sell_qty = min(internal, free)
        if abs(free - internal) > 1e-12:
            max_rel = float(getattr(config, "LIVE_QTY_SYNC_MAX_REL_DIFF", 0.05) or 0.05)
            orphan_rel = float(
                getattr(config, "LIVE_EXIT_WALLET_ORPHAN_REL_THRESHOLD", 0.10) or 0.10
            )
            rel = abs(free - internal) / max(internal, free, 1e-12)
            liquidate_wallet = bool(
                getattr(config, "LIVE_EXIT_LIQUIDATE_WALLET_ON_CLOSE", True)
            )
            if liquidate_wallet and internal > 0 and free > internal * (1.0 + orphan_rel):
                sell_qty = free
                setattr(p, "qty", free)
                setattr(p, "real_qty", free)
                log.warning(
                    "[EXIT_WALLET_LIQUIDATE] pair=%s internal=%.8f wallet_free=%.8f "
                    "selling_full_wallet rel=%.3f",
                    pair,
                    internal,
                    free,
                    rel,
                )
                if persist:
                    try:
                        from core.persistence.live_positions_persistence import (
                            persist_open_positions_from_engine,
                        )

                        persist_open_positions_from_engine(
                            getattr(engine, "open_positions", []),
                            log_tag="[EXIT_WALLET_LIQUIDATE]",
                        )
                    except Exception:
                        log.debug("[EXIT_WALLET_LIQUIDATE] persist failed", exc_info=True)
            elif rel <= max_rel:
                setattr(p, "qty", free)
                setattr(p, "real_qty", free)
                sell_qty = free
                log.info(
                    "[SELL_QTY_SYNC] pair=%s from=%.8f to=%.8f source=free_wallet",
                    pair,
                    internal,
                    free,
                )
                if persist:
                    try:
                        from core.persistence.live_positions_persistence import (
                            persist_open_positions_from_engine,
                        )

                        persist_open_positions_from_engine(
                            getattr(engine, "open_positions", []),
                            log_tag="[SELL_QTY_SYNC]",
                        )
                    except Exception:
                        log.debug("[SELL_QTY_SYNC] persist failed", exc_info=True)
            elif sell_qty < internal - 1e-12:
                log.warning(
                    "[SELL_QTY_CLAMP] pair=%s internal=%.8f free=%.8f using=%.8f rel=%.4f",
                    pair,
                    internal,
                    free,
                    sell_qty,
                    rel,
                )
        return sell_qty
    except Exception:
        log.debug("[SELL_QTY_SYNC] skipped pair=%s", pair, exc_info=True)
        return internal


def reconcile_runtime_vs_exchange(
    engine: Any,
    exchange_assets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare engine + file vs exchange material holdings."""
    ex = exchange_assets or fetch_exchange_live_assets(engine)
    material = list(ex.get("material_assets") or [])
    exchange_pairs = {str(m.get("pair") or "") for m in material if m.get("pair")}
    runtime_pairs = _runtime_position_pairs(engine)
    file_n = _persisted_position_count()
    runtime_n = len(runtime_pairs)

    missing_runtime = sorted(exchange_pairs - runtime_pairs)
    extra_runtime = sorted(runtime_pairs - exchange_pairs)
    if missing_runtime or extra_runtime:
        try:
            from core.persistence.live_positions_persistence import (
                load_live_positions_json_with_fallback,
            )

            rows, _src = load_live_positions_json_with_fallback()
            by_pair_persist: dict[str, float] = {}
            for r in rows or []:
                if not isinstance(r, dict):
                    continue
                p = str(r.get("pair") or "").strip()
                if not p:
                    continue
                by_pair_persist[p] = by_pair_persist.get(p, 0.0) + float(r.get("qty") or 0)
            by_pair_engine: dict[str, float] = {}
            for raw in getattr(engine, "open_positions", []) or []:
                p = getattr(raw, "pair", "") if not isinstance(raw, tuple) else getattr(raw[0], "pair", "")
                q = getattr(raw, "qty", 0) if not isinstance(raw, tuple) else getattr(raw[0], "qty", 0)
                ps = str(p or "").strip()
                if ps:
                    by_pair_engine[ps] = by_pair_engine.get(ps, 0.0) + float(q or 0)
            by_pair_wallet: dict[str, float] = {}
            for m in material:
                pr = str(m.get("pair") or "")
                by_pair_wallet[pr] = by_pair_wallet.get(pr, 0.0) + float(m.get("qty") or 0)
            keys = sorted(set(by_pair_wallet) | set(by_pair_engine) | set(by_pair_persist))
            for sym in keys:
                wq = float(by_pair_wallet.get(sym, 0.0) or 0.0)
                eq = float(by_pair_engine.get(sym, 0.0) or 0.0)
                pq = float(by_pair_persist.get(sym, 0.0) or 0.0)
                if abs(wq - eq) > 1e-9 or abs(wq - pq) > 1e-9:
                    log.warning(
                        "[PERSISTENCE_FORENSIC] symbol=%s qty=%.8f wallet_qty=%.8f engine_qty=%.8f persist_qty=%.8f",
                        sym,
                        wq,
                        wq,
                        eq,
                        pq,
                    )
        except Exception:
            log.debug("[PERSISTENCE_FORENSIC] skipped", exc_info=True)

    if not missing_runtime and not extra_runtime and material:
        try:
            n_sync = sync_tracked_position_qty_from_exchange(
                engine, material, persist=True
            )
            if n_sync:
                log.info("[QTY_SYNC] synced_positions=%s", n_sync)
        except Exception:
            log.debug("[QTY_SYNC] skipped", exc_info=True)

    return {
        "exchange_assets": len(material),
        "exchange_pairs": sorted(exchange_pairs),
        "runtime_positions": runtime_n,
        "persisted_positions": file_n,
        "missing_runtime": missing_runtime,
        "extra_runtime": extra_runtime,
        "mismatch": bool(missing_runtime or (runtime_n == 0 and len(material) > 0)),
    }


def _tag_reconciled_positions(engine: Any, *, source: str = "exchange_truth") -> None:
    ts = time.time()
    from execution import _unwrap_position

    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw) or raw
        if getattr(pos, "position_type", "live") != "live":
            continue
        setattr(pos, "restored_from_exchange", True)
        setattr(pos, "reconciliation_ts", ts)
        setattr(pos, "reconciliation_source", source)


def rebuild_live_positions_from_exchange(
    engine: Any,
    risk: Any | None,
    *,
    exchange_balances: dict | None = None,
    recovery_source: str = "exchange_truth",
    persist: bool = True,
) -> dict[str, Any]:
    """Adopt exchange wallet into engine.open_positions (delegates to wallet sync)."""
    from core.recovery.position_recovery import sync_wallet_exposure_to_engine

    summary = sync_wallet_exposure_to_engine(
        engine,
        risk,
        exchange_balances=exchange_balances,
        persist=False,
        recovery_source=recovery_source,
        reconcile_risk=True,
    )
    _tag_reconciled_positions(engine, source=recovery_source)
    if persist:
        from core.persistence.live_positions_persistence import (
            persist_open_positions_from_engine,
        )

        persist_open_positions_from_engine(
            getattr(engine, "open_positions", []),
            log_tag="[LIVE_RECONCILE]",
        )
    summary["persisted"] = persist
    rebuilt_count = int(summary.get("synthetic_restored") or 0) + int(
        summary.get("registry_hydrated") or 0
    )
    log.info(
        "[REBUILD_LIVE_POSITIONS] rebuilt=%s synthetic=%s registry=%s engine_open=%s",
        rebuilt_count,
        summary.get("synthetic_restored", 0),
        summary.get("registry_hydrated", 0),
        summary.get("engine_open_after", 0),
    )
    return summary


def validate_live_position_integrity(
    engine: Any,
    risk: Any | None = None,
    *,
    recover: bool = False,
    block_entries_on_drift: bool = True,
) -> dict[str, Any]:
    """Exchange vs runtime check; optional recovery + temporary entry block."""
    if not _enabled():
        return {"ok": True, "skipped": True}

    ex = fetch_exchange_live_assets(engine)
    recon = reconcile_runtime_vs_exchange(engine, ex)
    report = {
        "ok": not recon.get("mismatch"),
        "drift": recon.get("mismatch"),
        **recon,
    }

    if recon.get("mismatch"):
        log.warning(
            "[LIVE_POSITION_DRIFT] exchange_assets=%s runtime_positions=%s "
            "persisted=%s missing_runtime=%s",
            recon.get("exchange_assets"),
            recon.get("runtime_positions"),
            recon.get("persisted_positions"),
            recon.get("missing_runtime"),
        )
        if recover and _exchange_as_truth():
            before = int(recon.get("runtime_positions") or 0)
            summary = rebuild_live_positions_from_exchange(
                engine,
                risk,
                exchange_balances=ex.get("balances"),
                recovery_source="exchange_truth",
                persist=True,
            )
            after_recon = reconcile_runtime_vs_exchange(engine, ex)
            recovered_n = max(0, int(after_recon.get("runtime_positions") or 0) - before)
            recovered_n = max(recovered_n, int(summary.get("synthetic_restored") or 0))
            report["recovered"] = recovered_n
            report["recovered_pairs"] = after_recon.get("missing_runtime") or []
            log.warning(
                "[LIVE_POSITION_DRIFT] detected=%s recovered=%s pairs=%s",
                1,
                recovered_n,
                report.get("recovered_pairs"),
            )
            if block_entries_on_drift and recovered_n > 0:
                setattr(
                    engine,
                    "_live_drift_block_until",
                    time.time()
                    + float(getattr(config, "LIVE_DRIFT_BLOCK_SEC", 30) or 30),
                )

    return report


def startup_live_reconciliation(engine: Any, risk: Any | None = None) -> dict[str, Any]:
    """
    Exchange-first startup reconcile — run after boot recovery, before trading enable.
    """
    report: dict[str, Any] = {"ok": True, "skipped": False}
    try:
        log.info(
            "[LIVE_RECONCILE_BEGIN] path=startup_live_reconciliation enabled=%s mode=%s",
            _enabled(),
            getattr(engine, "mode", "?"),
        )
        if not _enabled():
            report["skipped"] = True
            log.info("[LIVE_RECONCILE_COMPLETE] startup_reconciliation_done skipped=disabled")
            return report
        if str(getattr(engine, "mode", getattr(config, "TRADING_MODE", "paper"))).lower() != "live":
            report["skipped"] = True
            log.info("[LIVE_RECONCILE_COMPLETE] startup_reconciliation_done skipped=not_live")
            return report
        if not getattr(engine, "_exchange_ready", False):
            report["skipped"] = True
            report["reason"] = "exchange_not_ready"
            setattr(engine, "_live_reconcile_complete", True)
            log.info(
                "[LIVE_RECONCILE_COMPLETE] startup_reconciliation_done skipped=exchange_not_ready"
            )
            return report

        setattr(engine, "_live_startup_lock", True)
        if bool(getattr(config, "LIVE_STARTUP_RECONCILE_BLOCK", True)):
            log.info("[LIVE_STARTUP_LOCK] active=True")

        log.info("[LIVE_RECONCILE_BEGIN] exchange_truth=True startup_phase=active")
        ex = fetch_exchange_live_assets(engine, force_refresh=True)
        report["exchange_assets"] = ex.get("material_count", 0)
        log.warning(
            "[LIVE_RECONCILE_BEGIN] exchange_assets=%s open_orders=%s",
            report["exchange_assets"],
            ex.get("open_order_count", 0),
        )

        before = reconcile_runtime_vs_exchange(engine, ex)
        report["before"] = before

        recovered = 0
        if before.get("mismatch") and _exchange_as_truth():
            if before.get("runtime_positions", 0) != before.get("exchange_assets", 0) or before.get(
                "missing_runtime"
            ):
                log.warning(
                    "[LIVE_RECONCILE_MISMATCH] exchange_positions=%s runtime_positions=%s "
                    "persisted=%s recovered_pending=%s",
                    before.get("exchange_assets"),
                    before.get("runtime_positions"),
                    before.get("persisted_positions"),
                    len(before.get("missing_runtime") or []),
                )
            summary = rebuild_live_positions_from_exchange(
                engine,
                risk,
                exchange_balances=ex.get("balances"),
                recovery_source="exchange_truth",
                persist=True,
            )
            recovered = int(summary.get("synthetic_restored") or 0) + int(
                summary.get("registry_hydrated") or 0
            )
            report["recovery_summary"] = summary

        after = reconcile_runtime_vs_exchange(engine, ex)
        report["after"] = after
        report["recovered"] = recovered

        setattr(engine, "_live_reconcile_complete", True)
        setattr(engine, "_live_reconcile_ts", time.time())
        setattr(engine, "_live_exchange_position_count", after.get("exchange_assets", 0))

        trading_enabled = bool(getattr(engine, "_trading_enabled", False))
        log.info(
            "[LIVE_RECONCILE_COMPLETE] runtime_positions=%s exchange_assets=%s "
            "recovered=%s trading_enabled=%s startup_reconciliation_done=True",
            after.get("runtime_positions"),
            after.get("exchange_assets"),
            recovered,
            trading_enabled,
        )
        log.info("[LIVE_RECONCILE_COMPLETE] startup_reconciliation_done")
        report["ok"] = not after.get("mismatch") or recovered > 0
    except Exception as exc:
        report["ok"] = False
        report["error"] = str(exc)
        log.warning(
            "[LIVE_RECONCILE_COMPLETE] startup_reconciliation_done=False error=%s",
            exc,
            exc_info=True,
        )
        setattr(engine, "_live_reconcile_complete", True)
    finally:
        setattr(engine, "_live_startup_lock", False)
        if bool(getattr(config, "LIVE_STARTUP_RECONCILE_BLOCK", True)):
            log.info("[LIVE_STARTUP_LOCK] released")

    return report


def shutdown_live_reconciliation_guard(
    engine: Any,
    risk: Any | None = None,
    *,
    open_positions: list | None = None,
) -> bool:
    """
  If exchange still holds material assets, do not persist empty snapshot.

  Returns True if a reconciled persist was performed.
    """
    if not _enabled() or not bool(getattr(config, "LIVE_SHUTDOWN_RECONCILE_GUARD", True)):
        return False
    if str(getattr(engine, "mode", getattr(config, "TRADING_MODE", "paper"))).lower() != "live":
        return False
    if not getattr(engine, "_exchange_ready", False):
        return False

    from core.recovery.position_recovery import count_live_open_positions

    runtime_n = count_live_open_positions(engine)
    if open_positions is not None:
        runtime_n = len(
            [
                p
                for p in open_positions
                if getattr(p, "position_type", "live") == "live"
            ]
        )

    ex = fetch_exchange_live_assets(engine, force_refresh=True)
    exchange_n = int(ex.get("material_count") or 0)
    if exchange_n <= 0:
        return False
    if runtime_n > 0:
        return False

    log.warning(
        "[SHUTDOWN_RECONCILE_OVERRIDE] runtime_positions=%s exchange_positions=%s",
        runtime_n,
        exchange_n,
    )
    rebuild_live_positions_from_exchange(
        engine,
        risk,
        exchange_balances=ex.get("balances"),
        recovery_source="exchange_truth",
        persist=True,
    )
    after_n = count_live_open_positions(engine)
    log.warning(
        "[SHUTDOWN_RECONCILE_OVERRIDE] persisted_recovered=%s exchange_positions=%s",
        after_n,
        exchange_n,
    )
    return True


def maybe_periodic_live_exchange_reconcile(
    engine: Any,
    risk: Any | None,
    cycle: int,
) -> dict[str, Any] | None:
    """Every N cycles — drift detect + recover (does not replace light/full recon)."""
    if not _enabled():
        return None
    n = int(getattr(config, "LIVE_RECONCILE_EVERY_N_CYCLES", 25) or 25)
    if n <= 0 or cycle % n != 0:
        return None
    return validate_live_position_integrity(
        engine,
        risk,
        recover=True,
        block_entries_on_drift=True,
    )
