"""
Historical memory sanitizer — quarantine corrupted learning data and rebuild expectancy.

One-shot pipeline: backup → duplicate purge → corrupted purge → analytics/dashboard rebuild.
Does not touch live open positions, governance, or execution runtime.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import config
from core.ml import shadow_portfolio_engine as spe
from core.ml.safe_stats import clamp_expectancy, compute_expectancy_winloss, max_expectancy_quote
from core.ops.paths_layout import DIR_DATA, DIR_DATA_LIVE, DIR_DATA_SHADOW
from core.ops.safe_persistence import atomic_write_json_safe, load_json_safe

log = logging.getLogger(__name__)

QUARANTINED_PATH = DIR_DATA_SHADOW / "quarantined_learning.json"
REBUILT_EXPECTANCY_PATH = DIR_DATA_SHADOW / "rebuilt_expectancy.json"
PURGE_REPORT_PATH = DIR_DATA_SHADOW / "historical_purge_report.json"

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_PAIR_INTEL_PATH = os.path.join(_REPO, "data", "ml", "pair_intelligence.json")
_TRADE_HISTORY_PATH = os.path.join(_REPO, "data", "trade_history.json")
_TRADES_JSONL_PATH = os.path.join(_REPO, "data", "trades.jsonl")
_POST_ANALYTICS_PATH = os.path.join(_REPO, "data", "post_trade_analytics.json")
_RUNTIME_STATE_PATHS = (
    DIR_DATA_LIVE / "runtime_state.json",
    DIR_DATA / "runtime_state.json",
)

_SOURCE_PRIORITY: dict[str, int] = {
    "TAKE_PROFIT": 100,
    "STOP_LOSS": 90,
    "TRAILING_STOP": 80,
    "TIME_EXIT": 70,
    "ROTATION_EXIT": 65,
    "WEAK_EXPECTANCY": 50,
    "MANUAL_OVERRIDE": 20,
    "RECONCILE_CLOSE": 10,
}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _max_return_pct() -> float:
    return float(getattr(config, "SHADOW_MAX_RETURN_PCT_SANITY", 50.0) or 50.0)


def _max_mfe_mae_pct() -> float:
    return float(getattr(config, "HISTORICAL_MAX_MFE_MAE_PCT", 100.0) or 100.0)


def is_corrupted_trade(trade: dict[str, Any], *, policy_id: str = "") -> tuple[bool, str]:
    """Detect trades that must not influence learning or portfolio stats."""
    if not isinstance(trade, dict):
        return True, "invalid_row"
    try:
        from core.ml.synthetic_signal import is_synthetic_signal, synthetic_price_suspect
        from core.ml.adaptive_learning import should_quarantine_trade

        if is_synthetic_signal(trade):
            return True, "synthetic"
        q, reason = should_quarantine_trade(trade)
        if q:
            return True, reason
    except Exception:
        pass

    ep = _f(trade.get("entry_price"))
    pair = str(trade.get("pair") or "")
    if ep <= 0:
        return True, "zero_entry_price"
    legacy_cap = float(getattr(config, "HISTORICAL_LEGACY_MAX_ENTRY_PRICE", 1.0) or 1.0)
    if 0 < ep <= legacy_cap:
        return True, "legacy_diagnostic_entry"
    qty = _f(trade.get("qty") or trade.get("quantity"))
    if qty < 0:
        return True, "invalid_qty"
    for field in ("pnl_quote", "return_pct", "pnl_pct", "mfe_pct", "mae_pct", "closed_at"):
        v = trade.get(field)
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return True, "non_finite"
    try:
        from core.ml.synthetic_signal import synthetic_price_suspect

        if synthetic_price_suspect(ep, pair):
            return True, "price_anomaly"
    except Exception:
        pass

    ret_frac = abs(_f(trade.get("return_pct")))
    ret_pct = abs(_f(trade.get("pnl_pct")))
    max_ret = _max_return_pct()
    if ret_frac > max_ret / 100.0 or ret_pct > max_ret:
        return True, "impossible_return"

    pnl = abs(_f(trade.get("pnl_quote")))
    cap0 = float(getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000)
    max_pnl = cap0 * float(getattr(config, "SHADOW_SAFE_MAX_TRADE_PNL_MULT", 0.25) or 0.25)
    if pnl > max_pnl * 4:
        return True, "pnl_anomaly"

    mfe = abs(_f(trade.get("mfe_pct")))
    mae = abs(_f(trade.get("mae_pct")))
    if mfe > _max_mfe_mae_pct() or mae > _max_mfe_mae_pct():
        return True, "mfe_mae_anomaly"

    exp = abs(_f(trade.get("expectancy")))
    if exp > max_expectancy_quote() * 10:
        return True, "expectancy_anomaly"

    return False, ""


def _sanitize_portfolio_closed(
    port: dict[str, Any],
    *,
    policy_id: str,
    quarantine_bucket: list[dict[str, Any]],
) -> int:
    """Remove corrupted closes; return count removed."""
    closed = list(port.get("closed_trades") or [])
    if not closed:
        return 0
    kept: list[dict[str, Any]] = []
    removed = 0
    for t in closed:
        bad, reason = is_corrupted_trade(t, policy_id=policy_id)
        if bad:
            removed += 1
            quarantine_bucket.append(
                {
                    "policy_id": policy_id,
                    "pair": t.get("pair"),
                    "reason": reason,
                    "trade": dict(t),
                    "ts": time.time(),
                }
            )
            log.warning(
                "[CORRUPTED_TRADE_REMOVED] policy=%s pair=%s reason=%s",
                policy_id,
                t.get("pair"),
                reason,
            )
        else:
            kept.append(t)
    if removed:
        port["closed_trades"] = kept
        spe.recompute_portfolio_stats(port)
    return removed


def _rebuild_policy_expectancy(port: dict[str, Any], policy_id: str) -> dict[str, Any]:
    accountable = spe._accountable_closed_trades(list(port.get("closed_trades") or []))
    exp_m = compute_expectancy_winloss(accountable)
    st = port.setdefault("stats", {})
    normalized_exp = clamp_expectancy(
        _f(exp_m.get("expectancy")),
        context="historical_rebuild",
        policy=policy_id,
    )
    st["expectancy"] = round(normalized_exp, 4)
    st["winrate"] = round(_f(exp_m.get("winrate")), 4)
    st["trade_count"] = len(accountable)
    log.info(
        "[EXPECTANCY_REBUILD] policy=%s trades=%s expectancy=%.4f",
        policy_id,
        len(accountable),
        normalized_exp,
    )
    return {
        "policy_id": policy_id,
        "trade_count": len(accountable),
        "expectancy": round(normalized_exp, 4),
        "winrate": round(_f(exp_m.get("winrate")), 4),
        "avg_win_quote": round(_f(exp_m.get("avg_win")), 2),
        "avg_loss_quote": round(_f(exp_m.get("avg_loss")), 2),
    }


def _sanitize_pair_intelligence(
    quarantine_bucket: list[dict[str, Any]],
) -> dict[str, Any]:
    import json
    import os

    path = _PAIR_INTEL_PATH
    if not os.path.isfile(path):
        return {"pairs_sanitized": 0}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {"pairs_sanitized": 0, "error": "load_failed"}
    if not isinstance(data, dict):
        return {"pairs_sanitized": 0}

    pairs = data.get("pairs") or {}
    cap = max_expectancy_quote()
    sanitized = 0
    for pair, pk in list(pairs.items()):
        if not isinstance(pk, dict):
            continue
        exp = abs(_f(pk.get("expectancy")))
        pnl = abs(_f(pk.get("pnl_quote")))
        if exp > cap or pnl > cap * 20:
            quarantine_bucket.append(
                {
                    "source": "pair_intelligence",
                    "pair": pair,
                    "reason": "expectancy_anomaly",
                    "snapshot": dict(pk),
                    "ts": time.time(),
                }
            )
            pk["expectancy"] = clamp_expectancy(
                _f(pk.get("pnl_quote")) / max(1, int(pk.get("trades") or 1)),
                context="pair_intel_normalize",
                pair=pair,
            )
            pk["pnl_quote"] = max(-cap * 5, min(cap * 5, _f(pk.get("pnl_quote"))))
            sanitized += 1
            log.warning(
                "[EXPECTANCY_NORMALIZED] pair=%s expectancy=%.4f",
                pair,
                pk["expectancy"],
            )
    if sanitized:
        data["updated_at"] = time.time()
        data["sanitized_at"] = time.time()
        try:
            import tempfile

            d = os.path.dirname(path) or "."
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".pair_intel_", suffix=".json", dir=d)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(data, f, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            log.warning("[HISTORICAL_SANITIZER] pair_intel persist failed", exc_info=True)
    return {"pairs_sanitized": sanitized}


def run_historical_memory_sanitizer(
    store: dict[str, Any] | None = None,
    *,
    persist: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Scan stores, quarantine invalid trades, rebuild expectancy from clean closes.
    """
    if not bool(getattr(config, "HISTORICAL_MEMORY_SANITIZER_ENABLED", True)):
        log.info("[HISTORICAL_SANITIZER] disabled by config")
        return {"enabled": False, "skipped": True}

    t0 = time.time()
    store = store or spe.load_store(force=True)
    closed_at_start = _store_closed_count(store)
    quarantine: list[dict[str, Any]] = []
    rebuilt: list[dict[str, Any]] = []
    removed_total = 0

    log.info("[HISTORICAL_SANITIZER] scan_start policies=%s", len(store.get("portfolios") or {}))

    for policy_id, port in (store.get("portfolios") or {}).items():
        if not isinstance(port, dict):
            continue
        if not dry_run:
            removed_total += _sanitize_portfolio_closed(
                port,
                policy_id=str(policy_id),
                quarantine_bucket=quarantine,
            )
            rebuilt.append(_rebuild_policy_expectancy(port, str(policy_id)))
        else:
            for t in port.get("closed_trades") or []:
                bad, reason = is_corrupted_trade(t, policy_id=str(policy_id))
                if bad:
                    removed_total += 1
                    quarantine.append({"policy_id": policy_id, "reason": reason, "dry_run": True})

    intel_report = {}
    if not dry_run:
        intel_report = _sanitize_pair_intelligence(quarantine)

    report = {
        "version": 1,
        "updated_at": time.time(),
        "duration_ms": round((time.time() - t0) * 1000, 1),
        "dry_run": dry_run,
        "corrupted_trades_removed": removed_total,
        "policies_rebuilt": len(rebuilt),
        "pair_intel": intel_report,
        "rebuilt_policies": rebuilt,
    }

    if persist and not dry_run and _safe_to_persist_store(
        store,
        closed_before=closed_at_start,
        context="corrupted_purge",
    ):
        spe.persist_store(store)
    if persist and not dry_run:
        quarantine_payload = {
            "version": 1,
            "updated_at": time.time(),
            "count": len(quarantine),
            "entries": quarantine[-500:],
        }
        rebuilt_payload = {
            "version": 1,
            "updated_at": time.time(),
            "policies": rebuilt,
            "summary": {
                "removed": removed_total,
                "max_expectancy_cap_idr": max_expectancy_quote(),
            },
        }
        atomic_write_json_safe(str(QUARANTINED_PATH), quarantine_payload)
        atomic_write_json_safe(str(REBUILT_EXPECTANCY_PATH), rebuilt_payload)
        log.info(
            "[HISTORICAL_SANITIZER] complete removed=%s rebuilt=%s quarantine_path=%s",
            removed_total,
            len(rebuilt),
            QUARANTINED_PATH,
        )
    elif dry_run:
        log.info(
            "[HISTORICAL_SANITIZER] dry_run would_remove=%s policies=%s",
            removed_total,
            len(rebuilt),
        )

    report["quarantine_path"] = str(QUARANTINED_PATH)
    report["rebuilt_path"] = str(REBUILT_EXPECTANCY_PATH)
    return report


def _normalize_exit(reason: str) -> str:
    try:
        from core.ml.exit_finalization import normalize_close_source

        return normalize_close_source(reason)
    except Exception:
        from core.persistence.trade_history_json import normalize_exit_reason

        return normalize_exit_reason(reason)


def _exit_priority(reason: str) -> int:
    norm = _normalize_exit(reason)
    if "WEAK" in norm:
        return _SOURCE_PRIORITY.get("WEAK_EXPECTANCY", 50)
    return _SOURCE_PRIORITY.get(norm, 40)


def _shadow_group_key(trade: dict[str, Any]) -> str:
    cu = str(trade.get("close_uuid") or "").strip()
    if cu:
        return f"cu:{cu}"
    pair = str(trade.get("pair") or "")
    entry = round(_f(trade.get("entry_price")), 4)
    hold = round(_f(trade.get("hold_s")), 1)
    ts = int(_f(trade.get("closed_at")) // 120) if _f(trade.get("closed_at")) > 0 else int(hold)
    return f"pair:{pair}|entry:{entry}|hold:{hold}|tb:{ts}"


def _pnl_close(a: dict[str, Any], b: dict[str, Any]) -> bool:
    pa = _f(a.get("pnl_quote"))
    pb = _f(b.get("pnl_quote"))
    if pa == 0 and pb == 0:
        return True
    denom = max(abs(pa), abs(pb), 1.0)
    return abs(pa - pb) / denom < 0.35


def dedupe_closed_trades_list(
    closed: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Keep highest-priority exit per duplicate close cluster."""
    if not closed:
        return [], 0
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for idx, t in enumerate(closed):
        if not isinstance(t, dict):
            continue
        groups.setdefault(_shadow_group_key(t), []).append((idx, t))

    keep_idx: set[int] = set()
    removed = 0
    for key, members in groups.items():
        if len(members) == 1:
            keep_idx.add(members[0][0])
            continue
        if str(key).startswith("cu:"):
            winner = max(
                members,
                key=lambda item: (_exit_priority(str(item[1].get("exit_reason") or "")), -item[0]),
            )
            keep_idx.add(winner[0])
            removed += len(members) - 1
            continue
        clusters: list[list[tuple[int, dict[str, Any]]]] = []
        for idx, row in members:
            placed = False
            for cluster in clusters:
                if _pnl_close(cluster[0][1], row):
                    cluster.append((idx, row))
                    placed = True
                    break
            if not placed:
                clusters.append([(idx, row)])
        for cluster in clusters:
            if len(cluster) == 1:
                keep_idx.add(cluster[0][0])
                continue
            winner = max(
                cluster,
                key=lambda item: (_exit_priority(str(item[1].get("exit_reason") or "")), -item[0]),
            )
            keep_idx.add(winner[0])
            removed += len(cluster) - 1

    out = [t for i, t in enumerate(closed) if i in keep_idx and isinstance(t, dict)]
    return out, removed


def backup_historical_artifacts() -> str:
    """Timestamped backup under data/backups/historical_sanitize_*."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = DIR_DATA / "backups" / f"historical_sanitize_{stamp}"
    dest.mkdir(parents=True, exist_ok=True)

    def _copy_tree(src: Path, name: str) -> None:
        if not src.exists():
            return
        target = dest / name
        if src.is_dir():
            shutil.copytree(src, target, dirs_exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)

    _copy_tree(DIR_DATA_LIVE, "live")
    _copy_tree(DIR_DATA_SHADOW, "shadow")
    analytics = DIR_DATA / "analytics"
    if analytics.is_dir():
        _copy_tree(analytics, "analytics")
    for rel in (
        "ml/pair_intelligence.json",
        "trade_history.json",
        "trades.jsonl",
        "post_trade_analytics.json",
        "ml/shadow_portfolios.json",
    ):
        p = DIR_DATA / rel
        if p.is_file():
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, out)

    log.info("[HISTORICAL_BACKUP_OK] path=%s", dest)
    return str(dest)


def _store_closed_count(store: dict[str, Any]) -> int:
    n = 0
    for port in (store.get("portfolios") or {}).values():
        if isinstance(port, dict):
            n += len(port.get("closed_trades") or [])
    return n


def _safe_to_persist_store(
    store: dict[str, Any],
    *,
    closed_before: int,
    context: str,
) -> bool:
    """Abort persist if store looks truncated (test pollution / corrupt load)."""
    ports = store.get("portfolios") or {}
    closed_after = _store_closed_count(store)
    min_policies = int(getattr(config, "HISTORICAL_MIN_POLICIES", 2) or 2)
    if len(ports) < min_policies and closed_before > 20:
        log.error(
            "[HISTORICAL_SANITIZER] persist_blocked context=%s reason=policy_count_drop "
            "policies=%s closed_before=%s",
            context,
            len(ports),
            closed_before,
        )
        return False
    if closed_before > 50 and closed_after < max(10, int(closed_before * 0.4)):
        log.error(
            "[HISTORICAL_SANITIZER] persist_blocked context=%s reason=mass_closed_drop "
            "before=%s after=%s",
            context,
            closed_before,
            closed_after,
        )
        return False
    return True


def run_historical_duplicate_purge(
    store: dict[str, Any] | None = None,
    *,
    persist: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Purge duplicate shadow closes and live trade_history rows."""
    store = store or spe.load_store(force=True)
    closed_before = _store_closed_count(store)
    shadow_before = 0
    shadow_after = 0
    shadow_removed = 0

    for policy_id, port in (store.get("portfolios") or {}).items():
        if not isinstance(port, dict):
            continue
        closed = list(port.get("closed_trades") or [])
        shadow_before += len(closed)
        deduped, n_removed = dedupe_closed_trades_list(closed)
        shadow_removed += n_removed
        if not dry_run and n_removed:
            port["closed_trades"] = deduped
            port.pop("_analytics_close_keys", None)
            spe.recompute_portfolio_stats(port)
        shadow_after += len(deduped if not dry_run else deduped)

    live_before = 0
    live_after = 0
    live_removed = 0
    try:
        from core.persistence.trade_history_json import (
            _atomic_write_trades,
            dedupe_dashboard_trades,
            load_trade_history_json,
        )

        trades = load_trade_history_json(_TRADE_HISTORY_PATH)
        live_before = len(trades)
        deduped_live, live_removed = dedupe_dashboard_trades(trades)
        live_after = len(deduped_live)
        if not dry_run and live_removed:
            _atomic_write_trades(deduped_live, _TRADE_HISTORY_PATH)
    except Exception:
        log.warning("[HISTORICAL_DUPLICATE_PURGE] trade_history failed", exc_info=True)

    jsonl_before = 0
    jsonl_after = 0
    jsonl_removed = 0
    if os.path.isfile(_TRADES_JSONL_PATH):
        try:
            rows: list[dict[str, Any]] = []
            with open(_TRADES_JSONL_PATH, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            jsonl_before = len(rows)
            deduped_j, jsonl_removed = dedupe_dashboard_trades(rows)
            jsonl_after = len(deduped_j)
            if not dry_run and jsonl_removed:
                tmp = _TRADES_JSONL_PATH + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    for r in deduped_j:
                        f.write(json.dumps(r, default=str) + "\n")
                os.replace(tmp, _TRADES_JSONL_PATH)
        except OSError:
            log.warning("[HISTORICAL_DUPLICATE_PURGE] trades.jsonl failed", exc_info=True)

    persist_skipped = False
    if persist and not dry_run:
        if _safe_to_persist_store(store, closed_before=closed_before, context="duplicate_purge"):
            spe.persist_store(store)
        else:
            persist_skipped = True

    report = {
        "shadow_before": shadow_before,
        "shadow_after": shadow_after,
        "shadow_removed": shadow_removed,
        "live_before": live_before,
        "live_after": live_after,
        "live_removed": live_removed,
        "jsonl_before": jsonl_before,
        "jsonl_after": jsonl_after,
        "jsonl_removed": jsonl_removed,
        "removed_total": shadow_removed + live_removed + jsonl_removed,
        "dry_run": dry_run,
        "persist_skipped": persist_skipped,
        "closed_before": closed_before,
    }
    log.info(
        "[HISTORICAL_DUPLICATE_PURGE] before=%s after=%s removed=%s "
        "shadow_removed=%s live_removed=%s jsonl_removed=%s",
        shadow_before + live_before + jsonl_before,
        shadow_after + live_after + jsonl_after,
        report["removed_total"],
        shadow_removed,
        live_removed,
        jsonl_removed,
    )
    if persist and not dry_run:
        atomic_write_json_safe(str(PURGE_REPORT_PATH), {**report, "updated_at": time.time()})
    return report


def _dashboard_rows_from_clean_history() -> list[dict[str, Any]]:
    from core.persistence.dashboard_trade_events import (
        load_trade_exit_events,
        recent_exit_events_for_dashboard,
        sync_events_from_trade_history,
    )
    from core.persistence.trade_history_json import load_trade_history_json

    events = load_trade_exit_events()
    if not events:
        trades = load_trade_history_json(_TRADE_HISTORY_PATH)
        if trades:
            sync_events_from_trade_history(trades)
            events = load_trade_exit_events()
    return recent_exit_events_for_dashboard(events, limit=10)


def reset_dashboard_history_caches(*, persist: bool = True) -> dict[str, Any]:
    """Rebuild recent_trades in runtime snapshots from deduped trade history."""
    from core.persistence.trade_history_json import (
        dedupe_dashboard_trades,
        load_trade_history_json,
        recent_trades_for_dashboard,
    )

    from core.persistence.trade_history_json import dedupe_dashboard_trades, load_trade_history_json

    trades = load_trade_history_json(_TRADE_HISTORY_PATH)
    before = len(trades)
    clean, _removed = dedupe_dashboard_trades(trades)
    recent = _dashboard_rows_from_clean_history()
    after = len(recent)
    updated_files: list[str] = []

    for path in _RUNTIME_STATE_PATHS:
        p = Path(path)
        if not p.is_file():
            continue
        try:
            data = load_json_safe(str(p), default={})
            if not isinstance(data, dict):
                continue
            old_n = len(data.get("recent_trades") or [])
            data["recent_trades"] = recent
            data["recent_exits_sanitized_at"] = time.time()
            if persist:
                atomic_write_json_safe(str(p), data)
            updated_files.append(str(p))
            log.info(
                "[HISTORICAL_UI_RESET] path=%s recent_exits_before=%s recent_exits_after=%s",
                p,
                old_n,
                after,
            )
        except Exception:
            log.debug("[HISTORICAL_UI_RESET] skip path=%s", p, exc_info=True)

    return {
        "trade_history_rows": before,
        "trade_history_clean": len(clean),
        "recent_exits_before": before,
        "recent_exits_after": after,
        "runtime_files": updated_files,
    }


def rebuild_analytics_from_clean_history(*, persist: bool = True) -> dict[str, Any]:
    """Clear ingest dedup caches and recompute post-trade analytics from clean stores."""
    try:
        from core.analytics import post_trade_analytics as pta

        snap = pta.force_rebuild_analytics(persist=persist)
    except Exception:
        log.warning("[ANALYTICS_REBUILD_COMPLETE] failed", exc_info=True)
        return {"ok": False}
    try:
        from core.ml.shadow_learning_feedback import reset_ingest_cache

        reset_ingest_cache()
    except Exception:
        pass
    log.info(
        "[ANALYTICS_REBUILD_COMPLETE] continuation_expectancy=%.4f breakout_expectancy=%.4f samples=%s",
        _f(snap.get("continuation_expectancy")),
        _f(snap.get("breakout_expectancy")),
        snap.get("trade_count"),
    )
    return snap


def run_full_historical_sanitize(
    *,
    backup: bool = True,
    persist: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    One-shot pipeline: backup → duplicate purge → corrupted purge → analytics/UI rebuild.
    Safe to run while live bot is up (closed-trade artifacts only).
    """
    t0 = time.time()
    report: dict[str, Any] = {"dry_run": dry_run, "steps": {}}

    if backup and not dry_run:
        report["backup_path"] = backup_historical_artifacts()
    elif backup:
        report["backup_path"] = "skipped_dry_run"

    spe._CACHE = None  # type: ignore[attr-defined]
    store = spe.load_store(force=True)
    report["steps"]["duplicate_purge"] = run_historical_duplicate_purge(
        store,
        persist=persist,
        dry_run=dry_run,
    )
    report["steps"]["corrupted_purge"] = run_historical_memory_sanitizer(
        store,
        persist=persist,
        dry_run=dry_run,
    )
    if not dry_run:
        for _pid, port in (store.get("portfolios") or {}).items():
            if isinstance(port, dict):
                port.pop("_analytics_close_keys", None)

    if not dry_run:
        report["steps"]["dashboard_reset"] = reset_dashboard_history_caches(persist=True)
        report["steps"]["analytics_rebuild"] = rebuild_analytics_from_clean_history(
            persist=persist,
        )
    else:
        report["steps"]["dashboard_reset"] = {"skipped": "dry_run"}
        report["steps"]["analytics_rebuild"] = {"skipped": "dry_run"}

    report["duration_ms"] = round((time.time() - t0) * 1000, 1)
    log.info("[HISTORICAL_SANITIZER] full_pipeline complete dry_run=%s", dry_run)
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="One-shot historical sanitize pipeline")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()
    out = run_full_historical_sanitize(
        backup=not args.no_backup,
        dry_run=args.dry_run,
    )
    print(json.dumps(out, indent=2, default=str))
