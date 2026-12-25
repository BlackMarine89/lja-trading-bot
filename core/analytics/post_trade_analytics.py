"""
Post-Trade Analytics — scientific performance rollups (read-only facade).

Incremental ingest via persistent watermark; full rebuild only on startup, sanitizer, or new closes.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from collections import defaultdict
from typing import Any

import config

from core.analytics.analytics_watermark import (
    finalize_after_full_rebuild,
    flush_deferred_watermark,
    load_watermark,
    mark_trade_ingested,
    processed_keys_set,
    should_reprocess_trade,
)

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TRADES_JSONL = os.path.join(_REPO, "data", "trades.jsonl")
_ANALYTICS_PATH = os.path.join(_REPO, "data", "post_trade_analytics.json")
_CLOSE_UUID_CACHE_PATH = os.path.join(_REPO, "data", "analytics", "processed_close_uuid_cache.json")
_ANALYTICS_INGEST_SEEN: set[str] = set()
_STARTUP_REBUILD_DONE = False
_WM_CACHE: dict[str, Any] | None = None
_DUPLICATE_SEEN_TOTAL = 0
_DUPLICATE_UUID_COUNTS: dict[str, int] = {}
_DUPLICATE_PAIRS: set[str] = set()
_PROCESSED_CLOSE_UUID_CACHE: dict[str, float] = {}
_CLOSE_UUID_CACHE_HYDRATED = False


class _DuplicateLogThrottle:
    """Rolling suppression for [ANALYTICS_SKIP_DUPLICATE] spam."""

    def __init__(self, window_s: float = 60.0) -> None:
        self._window_s = window_s
        self._suppressed = 0
        self._last_emit = 0.0

    def note_skip(self, *, pair: str = "", close_uuid: str = "") -> None:
        self._suppressed += 1
        now = time.time()
        if now - self._last_emit < self._window_s:
            return
        log.info(
            "[ANALYTICS_SKIP_DUPLICATE] suppressed=%s pair=%s close_uuid=%s",
            self._suppressed,
            pair or "-",
            (close_uuid or "-")[:16],
        )
        self._suppressed = 0
        self._last_emit = now


_DUP_LOG = _DuplicateLogThrottle(
    float(getattr(config, "POST_ANALYTICS_DUP_LOG_WINDOW_S", 60) or 60)
)


def reset_analytics_ingest_cache() -> None:
    """Clear in-process dedup set (sanitizer / manual rebuild)."""
    global _WM_CACHE, _CLOSE_UUID_CACHE_HYDRATED
    _ANALYTICS_INGEST_SEEN.clear()
    _WM_CACHE = None
    _PROCESSED_CLOSE_UUID_CACHE.clear()
    _CLOSE_UUID_CACHE_HYDRATED = False
def _hydrate_close_uuid_cache() -> None:
    global _CLOSE_UUID_CACHE_HYDRATED, _PROCESSED_CLOSE_UUID_CACHE
    if _CLOSE_UUID_CACHE_HYDRATED:
        return
    _CLOSE_UUID_CACHE_HYDRATED = True
    ttl_s = float(getattr(config, "POST_ANALYTICS_CLOSE_UUID_TTL_S", 7 * 86400) or (7 * 86400))
    now = time.time()
    try:
        if os.path.isfile(_CLOSE_UUID_CACHE_PATH):
            with open(_CLOSE_UUID_CACHE_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k, ts in raw.items():
                    tsv = _f(ts)
                    if k and tsv > 0 and (now - tsv) <= ttl_s:
                        _PROCESSED_CLOSE_UUID_CACHE[str(k)] = tsv
    except Exception:
        log.debug("[ANALYTICS_CLOSE_UUID_CACHE] hydrate failed", exc_info=True)


def _persist_close_uuid_cache() -> None:
    cap = int(getattr(config, "POST_ANALYTICS_CLOSE_UUID_CACHE_CAP", 8000) or 8000)
    if len(_PROCESSED_CLOSE_UUID_CACHE) > cap:
        keep = sorted(_PROCESSED_CLOSE_UUID_CACHE.items(), key=lambda kv: kv[1])[-cap:]
        _PROCESSED_CLOSE_UUID_CACHE.clear()
        _PROCESSED_CLOSE_UUID_CACHE.update(dict(keep))
    try:
        os.makedirs(os.path.dirname(_CLOSE_UUID_CACHE_PATH) or ".", exist_ok=True)
        tmp = _CLOSE_UUID_CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_PROCESSED_CLOSE_UUID_CACHE, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _CLOSE_UUID_CACHE_PATH)
    except Exception:
        log.debug("[ANALYTICS_CLOSE_UUID_CACHE] persist failed", exc_info=True)


def _is_recently_processed_close_uuid(close_uuid: str) -> bool:
    cu = str(close_uuid or "").strip()
    if not cu:
        return False
    _hydrate_close_uuid_cache()
    ttl_s = float(getattr(config, "POST_ANALYTICS_CLOSE_UUID_TTL_S", 7 * 86400) or (7 * 86400))
    ts = _f(_PROCESSED_CLOSE_UUID_CACHE.get(cu))
    return ts > 0 and (time.time() - ts) <= ttl_s


def _mark_processed_close_uuid(close_uuid: str) -> None:
    cu = str(close_uuid or "").strip()
    if not cu:
        return
    _hydrate_close_uuid_cache()
    _PROCESSED_CLOSE_UUID_CACHE[cu] = time.time()



def _note_duplicate_event(*, pair: str = "", close_uuid: str = "") -> None:
    global _DUPLICATE_SEEN_TOTAL
    _DUPLICATE_SEEN_TOTAL += 1
    if pair:
        _DUPLICATE_PAIRS.add(str(pair))
    cu = str(close_uuid or "").strip()
    if cu:
        n = int(_DUPLICATE_UUID_COUNTS.get(cu, 0)) + 1
        _DUPLICATE_UUID_COUNTS[cu] = n
        if n > 3:
            log.warning("[ANALYTICS_REPLAY_LOOP] close_uuid=%s", cu)
    if _DUPLICATE_SEEN_TOTAL % 100 == 0:
        log.warning(
            "[ANALYTICS_DUPLICATE_SPIKE] duplicates=%s unique_uuid=%s pairs=%s",
            _DUPLICATE_SEEN_TOTAL,
            len(_DUPLICATE_UUID_COUNTS),
            len(_DUPLICATE_PAIRS),
        )


def _hydrate_ingest_seen_from_watermark(wm: dict[str, Any] | None = None) -> None:
    wm = wm if wm is not None else load_watermark()
    for k in processed_keys_set(wm):
        _ANALYTICS_INGEST_SEEN.add(k)


def _get_wm() -> dict[str, Any]:
    global _WM_CACHE
    if _WM_CACHE is None:
        _WM_CACHE = load_watermark()
    return _WM_CACHE


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _load_persisted_analytics_snapshot() -> dict[str, Any] | None:
    if not os.path.isfile(_ANALYTICS_PATH):
        return None
    try:
        with open(_ANALYTICS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _load_trades(max_rows: int = 1000) -> list[dict[str, Any]]:
    if not os.path.isfile(_TRADES_JSONL):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_TRADES_JSONL, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    except OSError:
        return []
    return rows[-max_rows:]


_POLICY_SETUP_MAP: dict[str, str] = {
    "BREAKOUT_HUNTER": "breakout",
    "MOMENTUM_HUNTER": "continuation",
    "MEAN_REVERSION": "mean_reversion",
    "ADAPTIVE_ML": "adaptive",
    "CONSERVATIVE": "continuation",
    "BALANCED": "continuation",
}


def _setup_key_from_shadow(t: dict[str, Any], policy_id: str) -> str:
    sk = str(t.get("setup_key") or "").lower().strip()
    if sk in ("breakout", "continuation", "pullback", "mean_reversion", "adaptive"):
        return sk
    pid = str(policy_id or t.get("policy_id") or t.get("policy") or "").upper()
    mapped = _POLICY_SETUP_MAP.get(pid)
    if mapped:
        return mapped
    if "BREAKOUT" in pid or "BREAK" in pid:
        return "breakout"
    if "MEAN" in pid or "REVERSION" in pid:
        return "mean_reversion"
    et = str(t.get("entry_type") or "").upper()
    if "BREAK" in et:
        return "breakout"
    cq = _f(t.get("continuation_quality") or t.get("continuation_score"))
    if cq >= 0.45:
        return "continuation"
    if cq > 0:
        return "pullback"
    return "continuation"


def _ingest_shadow_row(
    t: dict[str, Any],
    *,
    policy_id: str,
    quiet: bool = False,
    force: bool = False,
) -> dict[str, Any] | None:
    from core.ml.exit_finalization import analytics_dedup_key

    cu = str(t.get("close_uuid") or "").strip()
    ctid = str(t.get("canonical_trade_id") or "").strip()
    closed_at = _f(t.get("closed_at"), time.time())
    dkey = analytics_dedup_key(
        {
            "close_uuid": cu,
            "canonical_trade_id": ctid,
            "pair": t.get("pair"),
            "policy_id": policy_id,
            "closed_at": closed_at,
            "exit_reason": t.get("exit_reason"),
        }
    )

    wm = _get_wm()
    if (not force) and wm.get("historical_rebuild_completed") and _is_recently_processed_close_uuid(cu):
        if not quiet:
            _DUP_LOG.note_skip(pair=str(t.get("pair") or ""), close_uuid=cu)
        return None
    if not should_reprocess_trade(cu, closed_at, dkey, wm=wm, force=force):
        if not quiet:
            _note_duplicate_event(pair=str(t.get("pair") or ""), close_uuid=cu or dkey)
            _DUP_LOG.note_skip(pair=str(t.get("pair") or ""), close_uuid=cu or dkey)
        return None

    if dkey in _ANALYTICS_INGEST_SEEN and not force:
        if not quiet:
            _note_duplicate_event(pair=str(t.get("pair") or ""), close_uuid=cu or dkey)
            _DUP_LOG.note_skip(pair=str(t.get("pair") or ""), close_uuid=cu or dkey)
        return None

    _ANALYTICS_INGEST_SEEN.add(dkey)
    _mark_processed_close_uuid(cu)
    mark_trade_ingested(dkey, close_uuid=cu, closed_at=closed_at, wm=wm, defer_persist=True)
    global _WM_CACHE
    _WM_CACHE = load_watermark()

    if not quiet:
        log.info(
            "[ANALYTICS_NEW_CLOSE_INGEST] pair=%s close_uuid=%s",
            t.get("pair"),
            cu or dkey,
        )

    setup = _setup_key_from_shadow(t, policy_id)
    return {
        "pair": t.get("pair"),
        "regime": t.get("regime"),
        "strategy": t.get("entry_type") or "SHADOW",
        "setup_key": setup,
        "pnl_pct": _f(t.get("pnl_pct") or t.get("return_pct", 0) * 100.0),
        "mfe_pct": _f(t.get("mfe_pct")),
        "mae_pct": _f(t.get("mae_pct")),
        "closed_at": closed_at,
        "continuation_quality": _f(t.get("continuation_quality")),
        "result": "win" if _f(t.get("pnl_quote")) > 0 else "loss",
        "source": "shadow_closed",
        "policy_id": policy_id,
        "close_uuid": cu,
    }


def _iter_shadow_closed_trades(
    *,
    incremental: bool,
    tail_per_policy: int,
) -> list[tuple[str, dict[str, Any]]]:
    """Yield (policy_id, trade) — full tail or only rows newer than watermark."""
    from core.ml import shadow_portfolio_engine as spe
    from core.ml.shadow_policy_manager import POLICY_IDS

    wm = _get_wm()
    last_ts = _f(wm.get("last_processed_ts"))
    out: list[tuple[str, dict[str, Any]]] = []
    store = spe.load_store()
    for pid in POLICY_IDS:
        port = spe.get_portfolio(store, pid)
        accountable = spe._accountable_closed_trades(list(port.get("closed_trades") or []))
        chunk = accountable[-tail_per_policy:] if tail_per_policy > 0 else accountable
        for t in chunk:
            if not isinstance(t, dict):
                continue
            if incremental and wm.get("historical_rebuild_completed"):
                ts = _f(t.get("closed_at"))
                if ts <= last_ts + 0.001:
                    from core.ml.exit_finalization import analytics_dedup_key

                    dkey = analytics_dedup_key(
                        {
                            "close_uuid": t.get("close_uuid"),
                            "pair": t.get("pair"),
                            "policy_id": pid,
                            "closed_at": ts,
                            "exit_reason": t.get("exit_reason"),
                        }
                    )
                    if not should_reprocess_trade(
                        str(t.get("close_uuid") or ""),
                        ts,
                        dkey,
                        wm=wm,
                    ):
                        continue
            out.append((str(pid), t))
    return out


def _load_shadow_lifecycle_rows(
    max_rows: int = 800,
    *,
    quiet: bool = False,
    incremental: bool = False,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Closed shadow trades + open positions with MAE/MFE."""
    rows: list[dict[str, Any]] = []
    tail = 30 if incremental else max_rows
    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.shadow_policy_manager import POLICY_IDS

        for pid, t in _iter_shadow_closed_trades(incremental=incremental, tail_per_policy=tail):
            row = _ingest_shadow_row(t, policy_id=pid, quiet=quiet, force=force)
            if row:
                rows.append(row)

        store = spe.load_store()
        for pid in POLICY_IDS:
            port = spe.get_portfolio(store, pid)
            for pair, pos in (port.get("positions") or {}).items():
                if not isinstance(pos, dict):
                    continue
                mfe = _f(pos.get("mfe_pct"))
                mae = _f(pos.get("mae_pct"))
                if mfe == 0 and mae == 0:
                    continue
                rows.append(
                    {
                        "pair": pair,
                        "regime": pos.get("regime"),
                        "strategy": pos.get("entry_type") or "SHADOW_OPEN",
                        "pnl_pct": _f(pos.get("unrealized_pct")),
                        "mfe_pct": mfe,
                        "mae_pct": mae,
                        "closed_at": time.time(),
                        "result": "open",
                        "source": "shadow_open",
                        "policy_id": pid,
                    }
                )
    except Exception:
        log.debug("[POST_ANALYTICS] shadow lifecycle load failed", exc_info=True)
    return rows[-max_rows:]


def _has_new_closes_since_watermark() -> bool:
    wm = _get_wm()
    if not wm.get("historical_rebuild_completed"):
        return True
    for _pid, t in _iter_shadow_closed_trades(incremental=True, tail_per_policy=40):
        return True
    return False


def _sync_watermark_after_full_scan() -> None:
    """Persist all ingested dedup keys after a full rebuild pass."""
    from core.analytics.analytics_watermark import flush_deferred_watermark
    flush_deferred_watermark()
    last_ts = 0.0
    last_cu = ""
    keys = list(_ANALYTICS_INGEST_SEEN)
    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.exit_finalization import analytics_dedup_key
        from core.ml.shadow_policy_manager import POLICY_IDS

        store = spe.load_store()
        for pid in POLICY_IDS:
            port = spe.get_portfolio(store, pid)
            for t in spe._accountable_closed_trades(list(port.get("closed_trades") or [])):
                if not isinstance(t, dict):
                    continue
                ts = _f(t.get("closed_at"))
                cu = str(t.get("close_uuid") or "").strip()
                dkey = analytics_dedup_key(
                    {
                        "close_uuid": cu,
                        "pair": t.get("pair"),
                        "policy_id": pid,
                        "closed_at": ts,
                        "exit_reason": t.get("exit_reason"),
                    }
                )
                if dkey not in keys:
                    keys.append(dkey)
                if ts >= last_ts:
                    last_ts = ts
                    last_cu = cu or last_cu
    except Exception:
        log.debug("[ANALYTICS_WATERMARK] full scan sync skipped", exc_info=True)

    global _WM_CACHE
    _WM_CACHE = finalize_after_full_rebuild(
        keys,
        last_close_uuid=last_cu,
        last_ts=last_ts,
    )
    _persist_close_uuid_cache()


def _seed_watermark_from_existing_stores() -> bool:
    """
    Hot-patch path: analytics snapshot already on disk but no watermark yet.
    Builds watermark from shadow closes without replay logging or expectancy recompute.
    """
    cached = _load_persisted_analytics_snapshot()
    if not cached or int(cached.get("trade_count") or 0) <= 0:
        return False
    reset_analytics_ingest_cache()
    _load_shadow_lifecycle_rows(quiet=True, incremental=False, force=True)
    _sync_watermark_after_full_scan()
    log.info(
        "[ANALYTICS_WATERMARK_SEEDED] trades=%s from_existing_snapshot=True",
        cached.get("trade_count"),
    )
    return True


def ensure_analytics_startup_rebuild() -> None:
    """One rebuild per process when watermark not finalized or schema outdated."""
    global _STARTUP_REBUILD_DONE, _WM_CACHE
    if _STARTUP_REBUILD_DONE:
        return
    _STARTUP_REBUILD_DONE = True

    try:
        from core.ops.runtime_authority import (
            acquire_analytics_rebuild_lease,
            forensic_fields,
            is_observer_mode,
        )

        if is_observer_mode():
            log.info("[ANALYTICS_REBUILD_BLOCKED] reason=observer_mode %s", forensic_fields())
            return
        if not acquire_analytics_rebuild_lease():
            log.warning(
                "[ANALYTICS_REBUILD_BLOCKED] startup_rebuild_skipped %s",
                forensic_fields(),
            )
            return
    except Exception:
        log.debug("[ANALYTICS] lease check skipped", exc_info=True)

    wm = load_watermark()
    _WM_CACHE = wm
    _hydrate_ingest_seen_from_watermark(wm)

    if wm.get("historical_rebuild_completed") and int(wm.get("ingested_count") or 0) > 0:
        # Check if persisted snapshot has current schema
        cached = _load_persisted_analytics_snapshot()
        if cached and int(cached.get("analytics_schema_version") or 0) >= 3:
            log.info("[ANALYTICS_INCREMENTAL_MODE] enabled=True")
            return
        # Stale schema — force rebuild
        log.info("[ANALYTICS_SCHEMA_UPGRADE] stale_version=%s forcing full rebuild", cached.get("analytics_schema_version") if cached else "missing")
        snap = rebuild_analytics_from_clean_history(persist=True, quiet=True, force=True)
        log.info("[ANALYTICS_SCHEMA_UPGRADE_COMPLETE] trades=%s schema_version=%s", snap.get("trade_count", 0), snap.get("analytics_schema_version"))
        return

    if _seed_watermark_from_existing_stores():
        _WM_CACHE = load_watermark()
        log.info("[ANALYTICS_INCREMENTAL_MODE] enabled=True")
        return

    snap = rebuild_analytics_from_clean_history(persist=True, quiet=True, force=True)
    log.info(
        "[ANALYTICS_STARTUP_REBUILD] trades=%s",
        snap.get("trade_count", 0),
    )


def _merge_analytics_rows(
    live: list[dict[str, Any]],
    shadow: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = list(shadow)
    seen: set[str] = set()
    for r in shadow:
        key = f"{r.get('policy_id', '')}|{r.get('pair', '')}|{_f(r.get('closed_at')):.3f}|{r.get('close_uuid', '')}"
        seen.add(key)
    for r in live:
        key = f"{r.get('policy_id', '')}|{r.get('pair', '')}|{_f(r.get('closed_at')):.3f}|{r.get('close_uuid', '')}"
        if key not in seen:
            merged.append(r)
            seen.add(key)
    return merged


def _expectancy(rows: list[dict[str, Any]]) -> float:
    if not rows:
        return 0.0
    return sum(_f(r.get("pnl_pct")) for r in rows) / len(rows)


def _sharpe_like(rows: list[dict[str, Any]]) -> float:
    if len(rows) < 4:
        return 0.0
    rets = [_f(r.get("pnl_pct")) for r in rows]
    mu = sum(rets) / len(rets)
    var = sum((x - mu) ** 2 for x in rets) / max(len(rets) - 1, 1)
    sd = math.sqrt(var) if var > 0 else 1e-9
    return round(mu / sd, 4)


def _aggregate_mfe_mae(rows: list[dict[str, Any]]) -> tuple[float, float, int]:
    samples = [
        r
        for r in rows
        if _f(r.get("mfe_pct")) != 0 or _f(r.get("mae_pct")) != 0
    ]
    if not samples:
        return 0.0, 0.0, 0
    mfe = sum(_f(r.get("mfe_pct")) for r in samples) / len(samples)
    mae = sum(_f(r.get("mae_pct")) for r in samples) / len(samples)
    return round(mfe, 4), round(mae, 4), len(samples)


def _build_snapshot_from_trades(trades: list[dict[str, Any]], *, live_count: int, shadow_count: int) -> dict[str, Any]:
    now = time.time()
    by_setup: dict[str, list] = defaultdict(list)
    by_regime: dict[str, list] = defaultdict(list)
    by_pair: dict[str, list] = defaultdict(list)
    by_btc: dict[str, list] = defaultdict(list)

    _KNOWN_SETUPS = {"breakout", "continuation", "pullback", "mean_reversion", "adaptive"}
    for rec in trades:
        preset = str(rec.get("setup_key") or "").lower()
        if preset in _KNOWN_SETUPS:
            by_setup[preset].append(rec)
        else:
            strat = str(rec.get("strategy") or "TREND")
            pid = str(rec.get("policy_id") or "").upper()
            if "BREAKOUT" in pid or "BREAK" in strat.upper():
                by_setup["breakout"].append(rec)
            elif "MEAN" in strat.upper():
                by_setup["mean_reversion"].append(rec)
            else:
                cq = _f(rec.get("continuation_quality"))
                key = "continuation" if cq >= 0.45 else "pullback"
                by_setup[key].append(rec)
        by_regime[str(rec.get("regime") or "UNKNOWN")].append(rec)
        by_pair[str(rec.get("pair") or "")].append(rec)
        by_btc[str(rec.get("btc_bias") or "neutral").lower()].append(rec)

    cont_rows = by_setup.get("continuation", [])
    breakout_rows = by_setup.get("breakout", [])
    mr_rows = by_setup.get("mean_reversion", [])
    adaptive_rows = by_setup.get("adaptive", [])
    pullback_rows = by_setup.get("pullback", [])
    cont_exp_raw = _expectancy(cont_rows)
    breakout_exp_raw = _expectancy(breakout_rows)

    try:
        from core.ml.safe_stats import expectancy_survival_floor

        cont_exp, _cs, _cf = expectancy_survival_floor(
            cont_exp_raw, len(cont_rows), context="continuation"
        )
        breakout_exp, _bs, _bf = expectancy_survival_floor(
            breakout_exp_raw, len(breakout_rows), context="breakout"
        )
    except Exception:
        cont_exp = cont_exp_raw
        breakout_exp = breakout_exp_raw

    volatile_wr = 0.0
    vol_rows = []
    for k, rs in by_regime.items():
        if "VOLAT" in k.upper():
            vol_rows.extend(rs)
    if vol_rows:
        volatile_wr = sum(1 for r in vol_rows if r.get("result") == "win") / len(vol_rows)

    bear_rows = by_btc.get("bearish", [])
    bear_wr = (
        sum(1 for r in bear_rows if r.get("result") == "win") / len(bear_rows)
        if bear_rows
        else 0.0
    )

    recent_24h = [r for r in trades if now - _f(r.get("closed_at"), now) < 86400]
    overtrade_risk = "HIGH" if len(recent_24h) > int(
        getattr(config, "POST_ANALYTICS_OVERTRADE_DAILY", 12) or 12
    ) else ("MEDIUM" if len(recent_24h) > 6 else "LOW")

    avg_mfe, avg_mae, mfe_samples = _aggregate_mfe_mae(trades)

    setup_distribution = {
        k: len(rs) for k, rs in by_setup.items() if rs
    }

    return {
        "version": 2,
        "analytics_schema_version": 3,
        "updated_at": now,
        "trade_count": len(trades),
        "live_trade_count": live_count,
        "shadow_lifecycle_count": shadow_count,
        "mfe_mae_sample_count": mfe_samples,
        "continuation_expectancy": round(cont_exp, 4),
        "breakout_expectancy": round(breakout_exp, 4),
        "mean_reversion_expectancy": round(_expectancy(mr_rows), 4),
        "adaptive_expectancy": round(_expectancy(adaptive_rows), 4),
        "volatile_regime_wr": round(volatile_wr, 4),
        "bearish_btc_wr": round(bear_wr, 4),
        "avg_mfe_pct": avg_mfe,
        "avg_mae_pct": avg_mae,
        "sharpe_like": _sharpe_like(trades[-60:]),
        "overtrade_risk": overtrade_risk,
        "trades_24h": len(recent_24h),
        "setup_distribution": setup_distribution,
        "pair_expectancy_top": sorted(
            [
                {"pair": p, "expectancy": round(_expectancy(rs), 4), "n": len(rs)}
                for p, rs in by_pair.items()
                if p and len(rs) >= 3
            ],
            key=lambda x: x["expectancy"],
            reverse=True,
        )[:8],
        "regime_expectancy": {
            k: round(_expectancy(rs), 4) for k, rs in by_regime.items() if rs
        },
    }


def rebuild_analytics_from_clean_history(
    *,
    persist: bool = True,
    quiet: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """
    Full rebuild — sanitizer, startup, or new closes only.

    Always resets the dedup cache so ALL shadow closed trades are re-ingested.
    The watermark is rewritten after the scan to prevent replay on next cycle.
    """
    try:
        from core.ops.runtime_authority import (
            acquire_analytics_rebuild_lease,
            forensic_fields,
            is_observer_mode,
        )

        if is_observer_mode():
            log.info("[ANALYTICS_REBUILD_BLOCKED] reason=observer_mode %s", forensic_fields())
            return _load_persisted_analytics_snapshot() or {}
        if not acquire_analytics_rebuild_lease():
            log.warning(
                "[ANALYTICS_REBUILD_BLOCKED] full_rebuild %s",
                forensic_fields(),
            )
            cached = _load_persisted_analytics_snapshot()
            return cached if cached else {}
    except Exception:
        log.debug("[ANALYTICS] rebuild lease skipped", exc_info=True)

    try:
        from core.ops.runtime_authority import forensic_fields as _ff

        log.info("[ANALYTICS_FULL_REBUILD_BEGIN] force=%s quiet=%s %s", force, quiet, _ff())
    except Exception:
        log.info("[ANALYTICS_FULL_REBUILD_BEGIN] force=%s quiet=%s", force, quiet)
    reset_analytics_ingest_cache()
    live_trades = _load_trades()
    shadow_rows = _load_shadow_lifecycle_rows(
        quiet=quiet,
        incremental=False,
        force=True,
    )
    log.info(
        "[ANALYTICS_REBUILD_ROWS] live=%s shadow=%s",
        len(live_trades),
        len(shadow_rows),
    )
    trades = _merge_analytics_rows(live_trades, shadow_rows)
    snap = _build_snapshot_from_trades(
        trades,
        live_count=len(live_trades),
        shadow_count=len(shadow_rows),
    )
    snap["rebuilt_from_clean_history"] = True

    if persist:
        try:
            import tempfile as _tf
            os.makedirs(os.path.dirname(_ANALYTICS_PATH) or ".", exist_ok=True)
            fd, tmp = _tf.mkstemp(
                dir=os.path.dirname(_ANALYTICS_PATH) or ".", suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(snap, f, indent=2, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, _ANALYTICS_PATH)
        except OSError:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            log.debug("[ANALYTICS_REBUILD] persist skipped", exc_info=True)

    _sync_watermark_after_full_scan()

    log.info(
        "[ANALYTICS_FULL_REBUILD_COMPLETE] continuation_expectancy=%.4f breakout_expectancy=%.4f samples=%s",
        snap["continuation_expectancy"],
        snap["breakout_expectancy"],
        snap["trade_count"],
    )
    log.info(
        "[ANALYTICS_REBUILD_EXPECTANCY] continuation=%.4f breakout=%.4f samples=%s",
        snap["continuation_expectancy"],
        snap["breakout_expectancy"],
        snap["trade_count"],
    )
    return snap


def force_rebuild_analytics(*, persist: bool = True) -> dict[str, Any]:
    """Manual / sanitizer full rebuild entry point."""
    global _STARTUP_REBUILD_DONE, _WM_CACHE
    _STARTUP_REBUILD_DONE = True
    return rebuild_analytics_from_clean_history(persist=persist, quiet=True, force=True)


def get_analytics_for_dashboard() -> dict[str, Any]:
    """Dashboard read path — incremental, no full historical replay."""
    ensure_analytics_startup_rebuild()
    return compute_analytics_snapshot(persist=False, incremental=True)


def compute_analytics_snapshot(
    *,
    persist: bool = False,
    incremental: bool | None = None,
    force_full: bool = False,
) -> dict[str, Any]:
    """
    Analytics rollup.

    Default: incremental — returns cached snapshot unless new closes since watermark.
    """
    if incremental is None:
        incremental = bool(getattr(config, "POST_ANALYTICS_INCREMENTAL", True))

    ensure_analytics_startup_rebuild()

    if force_full:
        return rebuild_analytics_from_clean_history(persist=persist, quiet=not force_full, force=True)

    wm = _get_wm()
    if incremental and wm.get("historical_rebuild_completed"):
        if not _has_new_closes_since_watermark():
            cached = _load_persisted_analytics_snapshot()
            if cached:
                return cached
        snap = rebuild_analytics_from_clean_history(persist=persist, quiet=True, force=True)
        return snap

    live_trades = _load_trades()
    shadow_rows = _load_shadow_lifecycle_rows(quiet=False, incremental=False)
    trades = _merge_analytics_rows(live_trades, shadow_rows)
    snap = _build_snapshot_from_trades(
        trades,
        live_count=len(live_trades),
        shadow_count=len(shadow_rows),
    )

    log.info(
        "[POST_ANALYTICS] continuation_expectancy=%.3f breakout_expectancy=%.3f "
        "samples=%s shadow_rows=%s",
        snap["continuation_expectancy"],
        snap["breakout_expectancy"],
        snap["trade_count"],
        len(shadow_rows),
    )

    if persist:
        try:
            import tempfile as _tf
            os.makedirs(os.path.dirname(_ANALYTICS_PATH) or ".", exist_ok=True)
            fd, tmp = _tf.mkstemp(
                dir=os.path.dirname(_ANALYTICS_PATH) or ".", suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(snap, f, indent=2, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, _ANALYTICS_PATH)
        except OSError:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            log.debug("[POST_ANALYTICS] persist skipped", exc_info=True)

    return snap


def validate_analytics_rebuild(snap: dict[str, Any] | None = None) -> dict[str, Any]:
    """Emit [ANALYTICS_VALIDATION] with full rebuild diagnostics."""
    if snap is None:
        snap = _load_persisted_analytics_snapshot() or {}

    from core.ml import shadow_portfolio_engine as spe
    from core.ml.shadow_policy_manager import POLICY_IDS

    store = spe.load_store()
    total_shadow_closed = 0
    for pid in POLICY_IDS:
        port = spe.get_portfolio(store, pid)
        total_shadow_closed += len(
            spe._accountable_closed_trades(list(port.get("closed_trades") or []))
        )

    wm = load_watermark()
    setup_dist = snap.get("setup_distribution", {})

    report = {
        "closed_shadow_trades": total_shadow_closed,
        "ingested_shadow_rows": snap.get("shadow_lifecycle_count", 0),
        "total_trade_count": snap.get("trade_count", 0),
        "live_trade_count": snap.get("live_trade_count", 0),
        "continuation_samples": setup_dist.get("continuation", 0),
        "breakout_samples": setup_dist.get("breakout", 0),
        "mean_reversion_samples": setup_dist.get("mean_reversion", 0),
        "adaptive_samples": setup_dist.get("adaptive", 0),
        "pullback_samples": setup_dist.get("pullback", 0),
        "unknown_samples": setup_dist.get("unknown", 0),
        "watermark_entries": len(wm.get("processed_keys", [])),
        "watermark_rebuild_completed": wm.get("historical_rebuild_completed", False),
        "continuation_expectancy": snap.get("continuation_expectancy", 0),
        "breakout_expectancy": snap.get("breakout_expectancy", 0),
        "setup_distribution": setup_dist,
    }

    log.info(
        "[ANALYTICS_VALIDATION] closed_shadow_trades=%s ingested_shadow_rows=%s "
        "continuation_samples=%s breakout_samples=%s mean_reversion_samples=%s "
        "adaptive_samples=%s watermark_entries=%s setup_distribution=%s",
        report["closed_shadow_trades"],
        report["ingested_shadow_rows"],
        report["continuation_samples"],
        report["breakout_samples"],
        report["mean_reversion_samples"],
        report["adaptive_samples"],
        report["watermark_entries"],
        report["setup_distribution"],
    )
    return report
