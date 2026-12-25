"""
ML shadow persistence — JSON stores under ``data/ml`` (bounded lists, corruption repair).

Separated from behavioral memory; never executes trades.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

ML_DATA_DIR = os.path.join(_REPO, "data", "ml")
PATH_LEARNING_HISTORY = os.path.join(ML_DATA_DIR, "learning_history.json")
PATH_SHADOW_DECISIONS = os.path.join(ML_DATA_DIR, "shadow_decisions.json")
PATH_FEATURE_SNAPSHOTS = os.path.join(ML_DATA_DIR, "feature_snapshots.json")
PATH_REGIME_STATS = os.path.join(ML_DATA_DIR, "regime_stats.json")

_VERSION = 1
_MAX_FEATURES = int(os.getenv("ML_STORE_MAX_FEATURES", "400") or 400)
_MAX_SHADOW_EVENTS = int(os.getenv("ML_STORE_MAX_SHADOW_EVENTS", "800") or 800)


def _read_json(path: str, default: dict[str, Any]) -> dict[str, Any]:
    if not os.path.isfile(path):
        return dict(default)
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else dict(default)
    except Exception:
        return dict(default)


def _atomic_write_json(path: str, data: dict[str, Any]) -> bool:
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    try:
        import tempfile

        fd, tmp = tempfile.mkstemp(prefix=".ml_store_", suffix=".json", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            return True
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    except Exception:
        log.debug("[ML_STORE] atomic write failed path=%s", path, exc_info=True)
        return False
    return False


def repair_ml_json_store_if_corrupt() -> list[str]:
    """Reset unreadable ML JSON blobs to schema version 1. Returns repaired paths."""
    repaired: list[str] = []
    defaults: dict[str, dict[str, Any]] = {
        PATH_LEARNING_HISTORY: {
            "version": _VERSION,
            "updated_at": time.time(),
            "evaluated_decisions": 0,
            "ml_better_count": 0,
            "live_better_or_tie": 0,
            "rolling": {},
        },
        PATH_SHADOW_DECISIONS: {"version": _VERSION, "updated_at": time.time(), "events": []},
        PATH_FEATURE_SNAPSHOTS: {"version": _VERSION, "updated_at": time.time(), "snapshots": []},
        PATH_REGIME_STATS: {"version": _VERSION, "updated_at": time.time(), "regimes": {}},
    }
    for path, default in defaults.items():
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                json.load(f)
        except Exception:
            repaired.append(os.path.abspath(path))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            payload = dict(default)
            payload["updated_at"] = time.time()
            _atomic_write_json(path, payload)
    return repaired


def load_learning_aggregates() -> dict[str, Any]:
    base = _read_json(PATH_LEARNING_HISTORY, {})
    hist = dict(base.get("history") if isinstance(base.get("history"), dict) else {})
    for k in ("evaluated_decisions", "ml_better_count", "live_better_or_tie"):
        if hist.get(k) in (None, 0, 0.0) and k in base:
            try:
                hist[k] = int(float(base[k] or 0))
            except Exception:
                hist[k] = 0
    if not isinstance(hist.get("rolling"), dict) and isinstance(base.get("rolling"), dict):
        hist["rolling"] = dict(base["rolling"])
    base["history"] = hist
    return base


def merge_learning_history(patch: dict[str, Any]) -> None:
    if not isinstance(patch, dict) or not patch:
        return
    base = load_learning_aggregates()
    base.setdefault("version", _VERSION)
    base["updated_at"] = time.time()
    hist = dict(base.get("history") or {})

    for key in ("evaluated_decisions", "ml_better_count", "live_better_or_tie"):
        delta = int(patch.get(key) or 0)
        if delta:
            base[key] = float(base.get(key) or 0) + float(delta)
            hist[key] = int(hist.get(key) or 0) + delta

    rl = patch.get("rolling")
    if isinstance(rl, dict):
        br = dict(base.get("rolling") or {})
        br.update(rl)
        base["rolling"] = br
        hr = dict(hist.get("rolling") or {})
        hr.update(rl)
        hist["rolling"] = hr

    base["history"] = hist
    _atomic_write_json(PATH_LEARNING_HISTORY, base)


def merge_regime_stats(regime: str, payload: dict[str, Any]) -> None:
    if not regime:
        return
    rs = _read_json(PATH_REGIME_STATS, {"version": _VERSION, "updated_at": time.time(), "regimes": {}})
    rs.setdefault("version", _VERSION)
    rs["updated_at"] = time.time()
    regimes = rs.get("regimes") if isinstance(rs.get("regimes"), dict) else {}
    regimes = dict(regimes)
    cur = dict(regimes.get(regime) or {})
    cur["last_ts"] = time.time()
    for k, v in (payload or {}).items():
        if k.endswith("_"):
            continue
        if isinstance(v, (int, float)):
            cur[k] = float(cur.get(k, 0) or 0) + float(v or 0)
        else:
            cur[k] = v
    regimes[str(regime)[:48]] = cur
    rs["regimes"] = regimes
    _atomic_write_json(PATH_REGIME_STATS, rs)


def append_shadow_event(ev: dict[str, Any]) -> None:
    if not isinstance(ev, dict):
        return
    store = _read_json(PATH_SHADOW_DECISIONS, {"version": _VERSION, "events": [], "updated_at": time.time()})
    store.setdefault("version", _VERSION)
    store["updated_at"] = time.time()
    events = list(store.get("events") or []) if isinstance(store.get("events"), list) else []
    row = dict(ev)
    row.setdefault("ts", time.time())
    events.append(row)
    store["events"] = events[-_MAX_SHADOW_EVENTS:]
    _atomic_write_json(PATH_SHADOW_DECISIONS, store)


def append_feature_snapshot(snapshot: dict[str, Any]) -> None:
    if not isinstance(snapshot, dict):
        return
    store = _read_json(
        PATH_FEATURE_SNAPSHOTS, {"version": _VERSION, "snapshots": [], "updated_at": time.time()}
    )
    store.setdefault("version", _VERSION)
    store["updated_at"] = time.time()
    snaps = list(store.get("snapshots") or []) if isinstance(store.get("snapshots"), list) else []
    row = dict(snapshot)
    row.setdefault("ts", time.time())
    snaps.append(row)
    store["snapshots"] = snaps[-_MAX_FEATURES:]
    _atomic_write_json(PATH_FEATURE_SNAPSHOTS, store)
