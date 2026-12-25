"""
Persistent analytics ingest watermark — prevents full historical replay every cycle.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
WATERMARK_PATH = os.path.join(_REPO, "data", "analytics", "analytics_watermark.json")

_DEFAULT_WM: dict[str, Any] = {
    "version": 1,
    "last_processed_close_uuid": "",
    "last_processed_ts": 0.0,
    "historical_rebuild_completed": False,
    "processed_keys": [],
    "ingested_count": 0,
    "updated_at": 0.0,
}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def load_watermark() -> dict[str, Any]:
    if not os.path.isfile(WATERMARK_PATH):
        return dict(_DEFAULT_WM)
    try:
        with open(WATERMARK_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return dict(_DEFAULT_WM)
        out = dict(_DEFAULT_WM)
        out.update(raw)
        keys = out.get("processed_keys")
        if not isinstance(keys, list):
            out["processed_keys"] = []
        return out
    except (OSError, json.JSONDecodeError):
        log.debug("[ANALYTICS_WATERMARK] load failed", exc_info=True)
        return dict(_DEFAULT_WM)


def save_watermark(wm: dict[str, Any]) -> None:
    wm = dict(wm)
    wm["updated_at"] = time.time()
    try:
        os.makedirs(os.path.dirname(WATERMARK_PATH) or ".", exist_ok=True)
        tmp = WATERMARK_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(wm, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, WATERMARK_PATH)
        log.info(
            "[ANALYTICS_WATERMARK_SAVED] ingested=%s last_ts=%.0f uuid=%s",
            wm.get("ingested_count"),
            _f(wm.get("last_processed_ts")),
            str(wm.get("last_processed_close_uuid") or "")[:16],
        )
    except OSError:
        log.warning("[ANALYTICS_WATERMARK] save failed", exc_info=True)


def processed_keys_set(wm: dict[str, Any] | None = None) -> set[str]:
    wm = wm if wm is not None else load_watermark()
    keys = wm.get("processed_keys") or []
    return {str(k) for k in keys if k}


def should_reprocess_trade(
    close_uuid: str,
    closed_at: float,
    dedup_key: str,
    *,
    wm: dict[str, Any] | None = None,
    force: bool = False,
) -> bool:
    """
    Return True only when this close should be ingested.

    Skips rows already covered by watermark after historical rebuild completed.
    """
    if force:
        return True
    wm = wm if wm is not None else load_watermark()
    if not wm.get("historical_rebuild_completed"):
        return True

    dkey = str(dedup_key or "").strip()
    cu = str(close_uuid or "").strip()
    ts = _f(closed_at)
    seen = processed_keys_set(wm)

    if dkey and dkey in seen:
        return False
    if cu and cu == str(wm.get("last_processed_close_uuid") or "").strip():
        if ts <= _f(wm.get("last_processed_ts")) + 1.0:
            return False

    if ts > _f(wm.get("last_processed_ts")) + 0.001:
        return True
    if dkey and dkey not in seen:
        return True
    return False


_DEFERRED_WM: dict[str, Any] | None = None


def mark_trade_ingested(
    dedup_key: str,
    *,
    close_uuid: str = "",
    closed_at: float = 0.0,
    wm: dict[str, Any] | None = None,
    defer_persist: bool = False,
) -> dict[str, Any]:
    """Record successful ingest; persists watermark unless defer_persist=True."""
    global _DEFERRED_WM
    wm = dict(wm if wm is not None else (_DEFERRED_WM or load_watermark()))
    keys = list(wm.get("processed_keys") or [])
    dkey = str(dedup_key or "").strip()
    if dkey and dkey not in keys:
        keys.append(dkey)
    cap = int(getattr(config, "POST_ANALYTICS_WATERMARK_KEY_CAP", 5000) or 5000)
    if len(keys) > cap:
        keys = keys[-cap:]
    wm["processed_keys"] = keys
    wm["ingested_count"] = len(keys)
    cu = str(close_uuid or "").strip()
    ts = _f(closed_at)
    if cu:
        wm["last_processed_close_uuid"] = cu
    if ts > _f(wm.get("last_processed_ts")):
        wm["last_processed_ts"] = ts
    if defer_persist:
        _DEFERRED_WM = wm
    else:
        _DEFERRED_WM = None
        save_watermark(wm)
    return wm


def flush_deferred_watermark() -> None:
    """Persist any deferred watermark updates."""
    global _DEFERRED_WM
    if _DEFERRED_WM is not None:
        save_watermark(_DEFERRED_WM)
        _DEFERRED_WM = None


def finalize_after_full_rebuild(
    processed_keys: list[str],
    *,
    last_close_uuid: str = "",
    last_ts: float = 0.0,
) -> dict[str, Any]:
    """Mark historical rebuild complete and persist all processed dedup keys."""
    cap = int(getattr(config, "POST_ANALYTICS_WATERMARK_KEY_CAP", 5000) or 5000)
    keys = list(processed_keys)[-cap:]
    wm = {
        "version": 1,
        "last_processed_close_uuid": str(last_close_uuid or ""),
        "last_processed_ts": float(last_ts or 0.0),
        "historical_rebuild_completed": True,
        "processed_keys": keys,
        "ingested_count": len(keys),
        "updated_at": time.time(),
    }
    save_watermark(wm)
    return wm


def reset_watermark_for_tests() -> None:
    try:
        if os.path.isfile(WATERMARK_PATH):
            os.remove(WATERMARK_PATH)
    except OSError:
        pass
