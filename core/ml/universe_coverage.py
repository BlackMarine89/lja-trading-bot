"""
Shadow Universe Coverage V7 — 24h pair funnel telemetry, concentration & entropy.

Shadow learning only; does not alter live trading, scoring, or governance.
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_24H_S = 86400.0
_COVERAGE_PATH = Path(__file__).resolve().parents[2] / "data" / "ml" / "universe_coverage.json"
_last_coverage_emit: float = 0.0
_last_health_emit: float = 0.0
_COVERAGE_CACHE: dict[str, Any] | None = None
_COVERAGE_CACHE_MTIME: float = -1.0


def _coverage_file_mtime() -> float:
    try:
        return float(_COVERAGE_PATH.stat().st_mtime) if _COVERAGE_PATH.is_file() else 0.0
    except OSError:
        return 0.0


def invalidate_coverage_cache() -> None:
    global _COVERAGE_CACHE, _COVERAGE_CACHE_MTIME
    _COVERAGE_CACHE = None
    _COVERAGE_CACHE_MTIME = -1.0


def _enabled() -> bool:
    return bool(getattr(config, "SHADOW_UNIVERSE_COVERAGE_V7_ENABLED", True))


def _pair_key(pair: str) -> str:
    try:
        return config.normalize_pair(str(pair or ""))
    except Exception:
        return str(pair or "").strip().upper()


def _prune_deque(dq: deque[float]) -> None:
    cutoff = time.time() - _24H_S
    while dq and dq[0] < cutoff:
        dq.popleft()


def _prune_deque_window(dq: deque[float], window_s: float) -> None:
    cutoff = time.time() - window_s
    while dq and dq[0] < cutoff:
        dq.popleft()


def load_coverage(*, force: bool = False) -> dict[str, Any]:
    global _COVERAGE_CACHE, _COVERAGE_CACHE_MTIME
    mtime = _coverage_file_mtime()
    if (
        not force
        and _COVERAGE_CACHE is not None
        and mtime == _COVERAGE_CACHE_MTIME
    ):
        return _COVERAGE_CACHE
    if not _COVERAGE_PATH.is_file():
        data = _empty_store()
    else:
        try:
            import json

            raw = json.loads(_COVERAGE_PATH.read_text(encoding="utf-8"))
            data = raw if isinstance(raw, dict) else _empty_store()
        except Exception:
            log.debug("[UNIVERSE_COVERAGE] load failed", exc_info=True)
            data = _empty_store()
    _COVERAGE_CACHE = data
    _COVERAGE_CACHE_MTIME = mtime
    return data


def _empty_store() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0.0,
        "pair_seen_24h": {},
        "pair_evaluated_24h": {},
        "pair_shadowed_24h": {},
        "pair_opened_24h": {},
        "shadow_enqueue_24h": {},
        "rotation_hist_6h": {},
        "last_entropy": 0.0,
        "last_entropy_status": "RED",
    }


def save_coverage(data: dict[str, Any]) -> None:
    global _COVERAGE_CACHE, _COVERAGE_CACHE_MTIME
    if not _enabled():
        return
    try:
        from core.ops.runtime_atomic import atomic_write_json

        data["updated_at"] = time.time()
        atomic_write_json(_COVERAGE_PATH, data)
        _COVERAGE_CACHE = dict(data)
        _COVERAGE_CACHE_MTIME = _coverage_file_mtime()
    except Exception:
        log.debug("[UNIVERSE_COVERAGE] save failed", exc_info=True)


def _bucket(data: dict[str, Any], key: str) -> dict[str, list[float]]:
    raw = data.get(key)
    if not isinstance(raw, dict):
        raw = {}
        data[key] = raw
    out: dict[str, list[float]] = {}
    for pair, ts_list in raw.items():
        if isinstance(ts_list, list):
            out[str(pair)] = [float(t) for t in ts_list]
    return out


def _record_event(data: dict[str, Any], bucket_key: str, pair: str) -> None:
    pk = _pair_key(pair)
    if not pk:
        return
    bucket = _bucket(data, bucket_key)
    dq = deque(bucket.get(pk, []))
    dq.append(time.time())
    _prune_deque(dq)
    bucket[pk] = list(dq)
    data[bucket_key] = bucket


def record_pair_seen(pair: str) -> None:
    if not _enabled() or not pair:
        return
    data = load_coverage()
    _record_event(data, "pair_seen_24h", pair)
    save_coverage(data)


def record_pairs_seen_batch(pairs: list[str]) -> None:
    if not _enabled() or not pairs:
        return
    data = load_coverage()
    for p in pairs:
        _record_event(data, "pair_seen_24h", p)
    save_coverage(data)


def record_pair_evaluated(pair: str) -> None:
    if not _enabled() or not pair:
        return
    data = load_coverage()
    _record_event(data, "pair_evaluated_24h", pair)
    save_coverage(data)


def record_pair_shadowed(pair: str) -> None:
    if not _enabled() or not pair:
        return
    data = load_coverage()
    _record_event(data, "pair_shadowed_24h", pair)
    _record_event(data, "shadow_enqueue_24h", pair)
    save_coverage(data)
    _record_rotation_appearance(pair)


def record_pair_opened(pair: str) -> None:
    if not _enabled() or not pair:
        return
    data = load_coverage()
    _record_event(data, "pair_opened_24h", pair)
    save_coverage(data)


def _record_rotation_appearance(pair: str) -> None:
    """PATCH E — rotation window tracking on shadow enqueue."""
    pk = _pair_key(pair)
    data = load_coverage()
    raw = data.get("rotation_hist_6h")
    if not isinstance(raw, dict):
        raw = {}
    dq = deque(raw.get(pk, []))
    dq.append(time.time())
    hours = float(getattr(config, "SHADOW_ROTATION_WINDOW_HOURS", 6) or 6)
    _prune_deque_window(dq, hours * 3600.0)
    raw[pk] = list(dq)
    data["rotation_hist_6h"] = raw
    save_coverage(data)


def rotation_appearances(pair: str) -> int:
    pk = _pair_key(pair)
    data = load_coverage()
    raw = data.get("rotation_hist_6h") or {}
    ts_list = raw.get(pk) if isinstance(raw, dict) else None
    if not isinstance(ts_list, list):
        return 0
    dq = deque(float(t) for t in ts_list)
    hours = float(getattr(config, "SHADOW_ROTATION_WINDOW_HOURS", 6) or 6)
    _prune_deque_window(dq, hours * 3600.0)
    return len(dq)


def rotation_penalty_multiplier(pair: str) -> float:
    if not _enabled():
        return 1.0
    thr = int(getattr(config, "SHADOW_ROTATION_APPEARANCE_THRESHOLD", 30) or 30)
    cnt = rotation_appearances(pair)
    if cnt <= thr:
        return 1.0
    base = float(getattr(config, "SHADOW_EXPLORATION_PENALTY", 0.15) or 0.15)
    excess = min(3.0, (cnt - thr) / max(thr, 1))
    return max(0.55, 1.0 - base * excess)


def shadow_enqueue_share_24h(pair: str) -> float:
    data = load_coverage()
    bucket = _bucket(data, "shadow_enqueue_24h")
    total = sum(len(v) for v in bucket.values())
    if total <= 0:
        return 0.0
    pk = _pair_key(pair)
    return len(bucket.get(pk, [])) / total


def concentration_penalty_multiplier(pair: str) -> float:
    """PATCH C — soft penalty when pair > SHADOW_MAX_PAIR_SHARE_24H of shadow enqueues."""
    if not _enabled():
        return 1.0
    max_share = float(getattr(config, "SHADOW_MAX_PAIR_SHARE_24H", 0.10) or 0.10)
    share = shadow_enqueue_share_24h(pair)
    if share <= max_share:
        return 1.0
    if share >= max_share * 2:
        log.warning(
            "[UNIVERSE_CONCENTRATION_ALERT] pair=%s share=%.1f%% threshold=%.1f%%",
            pair,
            share * 100.0,
            max_share * 100.0,
        )
    excess = min(2.5, (share - max_share) / max(max_share, 1e-6))
    pen = float(getattr(config, "SHADOW_EXPLORATION_PENALTY", 0.15) or 0.15)
    return max(0.50, 1.0 - pen * excess * 2.0)


def combined_rank_penalty(pair: str, engine: Any = None) -> float:
    """Product of rotation, concentration, and exploration penalties."""
    m = rotation_penalty_multiplier(pair) * concentration_penalty_multiplier(pair)
    if engine is not None:
        try:
            from core.ml.shadow_universe_exploration import exploration_penalty_multiplier

            m *= exploration_penalty_multiplier(engine, pair)
        except Exception:
            pass
    return max(0.40, min(1.0, m))


def _count_unique_24h_from_data(data: dict[str, Any], bucket_key: str) -> int:
    bucket = _bucket(data, bucket_key)
    n = 0
    for ts_list in bucket.values():
        dq = deque(ts_list)
        _prune_deque(dq)
        if dq:
            n += 1
    return n


def count_unique_24h(bucket_key: str) -> int:
    return _count_unique_24h_from_data(load_coverage(), bucket_key)


def coverage_snapshot(*, scanned: int = 0) -> dict[str, Any]:
    data = load_coverage()
    seen = _count_unique_24h_from_data(data, "pair_seen_24h")
    evaluated = _count_unique_24h_from_data(data, "pair_evaluated_24h")
    shadowed = _count_unique_24h_from_data(data, "pair_shadowed_24h")
    opened = _count_unique_24h_from_data(data, "pair_opened_24h")
    base = max(int(scanned), seen, 1)
    coverage_pct = round(100.0 * seen / base, 1)
    return {
        "scanned": int(scanned),
        "seen": seen,
        "evaluated": evaluated,
        "shadowed": shadowed,
        "opened": opened,
        "coverage_pct": coverage_pct,
    }


def emit_coverage_telemetry(*, scanned: int = 0, min_interval_s: float = 60.0) -> dict[str, Any]:
    global _last_coverage_emit
    snap = coverage_snapshot(scanned=scanned)
    now = time.time()
    if now - _last_coverage_emit < min_interval_s:
        return snap
    _last_coverage_emit = now
    log.info(
        "[UNIVERSE_COVERAGE] scanned=%s evaluated=%s shadowed=%s opened=%s coverage_pct=%s",
        snap["seen"],
        snap["evaluated"],
        snap["shadowed"],
        snap["opened"],
        snap["coverage_pct"],
    )
    return snap


def shannon_entropy_from_enqueue() -> float:
    """PATCH F — normalized Shannon entropy over 24h shadow enqueue distribution."""
    data = load_coverage()
    bucket = _bucket(data, "shadow_enqueue_24h")
    counts: list[int] = []
    for ts_list in bucket.values():
        dq = deque(ts_list)
        _prune_deque(dq)
        if dq:
            counts.append(len(dq))
    total = sum(counts)
    if total <= 0 or len(counts) <= 1:
        return 0.0
    ent = 0.0
    for c in counts:
        p = c / total
        if p > 0:
            ent -= p * math.log(p)
    max_ent = math.log(len(counts))
    if max_ent <= 0:
        return 0.0
    return round(ent / max_ent, 4)


def entropy_status(entropy: float) -> str:
    red = float(getattr(config, "SHADOW_UNIVERSE_ENTROPY_RED", 0.30) or 0.30)
    yellow = float(getattr(config, "SHADOW_UNIVERSE_ENTROPY_YELLOW", 0.60) or 0.60)
    if entropy <= red:
        return "RED"
    if entropy <= yellow:
        return "YELLOW"
    return "GREEN"


def top_enqueue_concentration(n: int = 5) -> list[dict[str, Any]]:
    data = load_coverage()
    bucket = _bucket(data, "shadow_enqueue_24h")
    rows: list[tuple[str, int]] = []
    for pair, ts_list in bucket.items():
        dq = deque(ts_list)
        _prune_deque(dq)
        if dq:
            rows.append((pair, len(dq)))
    rows.sort(key=lambda x: -x[1])
    total = sum(c for _, c in rows) or 1
    out: list[dict[str, Any]] = []
    for pair, cnt in rows[:n]:
        out.append(
            {
                "pair": pair,
                "appearances": cnt,
                "share_pct": round(100.0 * cnt / total, 1),
            }
        )
    return out


def check_learning_collapse() -> bool:
    """PATCH H — warn when top-5 share > 50% or entropy < RED threshold."""
    if not _enabled():
        return False
    top5 = top_enqueue_concentration(5)
    total = sum(int(r.get("appearances") or 0) for r in top_enqueue_concentration(50))
    top5_n = sum(int(r.get("appearances") or 0) for r in top5)
    top5_share = (top5_n / total) if total > 0 else 0.0
    ent = shannon_entropy_from_enqueue()
    thr_share = float(getattr(config, "SHADOW_LEARNING_COLLAPSE_TOP5_SHARE", 0.50) or 0.50)
    red = float(getattr(config, "SHADOW_UNIVERSE_ENTROPY_RED", 0.30) or 0.30)
    if top5_share > thr_share or ent < red:
        pairs_s = ",".join(f"{r.get('pair')}({r.get('share_pct')}%)" for r in top5[:5])
        log.warning(
            "[LEARNING_COLLAPSE] top5_share=%.1f%% entropy=%.3f pairs=[%s]",
            top5_share * 100.0,
            ent,
            pairs_s,
        )
        return True
    return False


def emit_universe_health(*, min_interval_s: float = 120.0) -> dict[str, Any]:
    global _last_health_emit
    ent = shannon_entropy_from_enqueue()
    status = entropy_status(ent)
    now = time.time()
    if now - _last_health_emit >= min_interval_s:
        _last_health_emit = now
        log.info("[UNIVERSE_HEALTH] entropy=%.3f status=%s", ent, status)
        check_learning_collapse()
    data = load_coverage()
    data["last_entropy"] = ent
    data["last_entropy_status"] = status
    save_coverage(data)
    return {"entropy": ent, "status": status}


def apply_sector_cap_watchlist(pairs: list[str], rows_by_pair: dict[str, dict[str, Any]]) -> list[str]:
    """PATCH D — max N pairs per sector in shadow watchlist."""
    if not pairs:
        return []
    max_same = int(getattr(config, "MAX_SAME_SECTOR_IN_WATCHLIST", 2) or 2)
    try:
        from core.ml.shadow_universe_diversity import classify_sector
    except Exception:
        return list(pairs)

    picked: list[str] = []
    sector_counts: dict[str, int] = {}
    deferred: list[str] = []
    for p in pairs:
        pk = _pair_key(p)
        row = rows_by_pair.get(pk) or rows_by_pair.get(p) or {}
        sec = str(row.get("sector") or classify_sector(p))
        if sector_counts.get(sec, 0) < max_same:
            picked.append(p)
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
        else:
            deferred.append(p)
    return picked + deferred


def dashboard_snapshot(engine: Any | None = None, *, scanned: int = 0) -> dict[str, Any]:
    cov = coverage_snapshot(scanned=scanned)
    ent = shannon_entropy_from_enqueue()
    status = entropy_status(ent)
    top = top_enqueue_concentration(10)
    least: list[dict[str, Any]] = []
    try:
        if engine is not None:
            from core.ml.shadow_universe_exploration import least_learned_pairs

            for pair, samples in least_learned_pairs(engine, 20):
                least.append({"pair": pair, "samples": samples})
    except Exception:
        pass

    sectors: dict[str, int] = {}
    if engine is not None:
        try:
            layers = getattr(engine, "_shadow_universe_v6", {}) or {}
            l2 = (layers.get("layers") or {}).get("layer2") or []
            for row in l2:
                if isinstance(row, dict):
                    sec = str(row.get("sector") or "Other")
                    sectors[sec] = sectors.get(sec, 0) + 1
        except Exception:
            pass

    top_share = float(top[0].get("share_pct") or 0) if top else 0.0
    return {
        "enabled": _enabled(),
        "coverage": cov,
        "entropy": ent,
        "entropy_status": status,
        "top_concentration": top,
        "top_pair_share_pct": top_share,
        "sector_distribution": sectors,
        "least_learned": least,
        "most_repeated": [
            {"pair": r["pair"], "appearances": r["appearances"], "share_pct": r["share_pct"]}
            for r in top
        ],
    }


def attach_to_shadow_payload(payload: dict[str, Any], engine: Any = None) -> None:
    if not _enabled():
        return
    try:
        scanned = 0
        if engine is not None:
            scan = getattr(engine, "_scanner_dashboard", None) or {}
            meta = scan.get("scan_meta") if isinstance(scan.get("scan_meta"), dict) else {}
            scanned = int(meta.get("scanned_pairs") or 0)
        payload["universe_coverage"] = dashboard_snapshot(engine, scanned=scanned)
    except Exception:
        log.debug("[UNIVERSE_COVERAGE] payload attach skipped", exc_info=True)
