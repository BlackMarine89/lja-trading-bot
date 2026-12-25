"""
Scanner rotation + watchlist persistence across cycles.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import config

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _state_path() -> str:
    return os.path.join(_ROOT, "data", "scanner_watchlist_state.json")


def load_state() -> dict[str, Any]:
    path = _state_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(data: dict[str, Any]) -> None:
    path = _state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data["saved_at"] = time.time()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
        os.replace(tmp, path)
    except Exception:
        pass
_batch_offset = 0


def get_batch_offset() -> int:
    st = load_state()
    return int(st.get("batch_offset", 0) or 0)


def set_batch_offset(offset: int) -> None:
    global _batch_offset
    _batch_offset = int(offset)
    st = load_state()
    st["batch_offset"] = _batch_offset
    save_state(st)


def persisted_watchlist() -> list[str]:
    st = load_state()
    wl = st.get("watchlist")
    if isinstance(wl, list) and wl:
        return [str(p) for p in wl]
    return list(getattr(config, "FALLBACK_PAIRS", []) or ["BTC/IDR", "ETH/IDR"])


def persisted_ranked() -> list[dict[str, Any]]:
    st = load_state()
    r = st.get("ranked_candidates")
    return list(r) if isinstance(r, list) else []


def update_scanner_persistence(
    *,
    watchlist: list[str],
    ranked_candidates: list[dict[str, Any]],
    batch_offset: int,
) -> None:
    st = load_state()
    st["watchlist"] = watchlist
    st["ranked_candidates"] = ranked_candidates[:30]
    st["batch_offset"] = batch_offset
    save_state(st)


def rotating_slice(pool: list[str], batch_size: int, offset: int) -> tuple[list[str], int]:
    """Return next batch from pool and new offset."""
    if not pool:
        return [], offset
    n = len(pool)
    start = offset % n
    end = start + batch_size
    if end <= n:
        batch = pool[start:end]
    else:
        batch = pool[start:] + pool[: end - n]
    return batch, offset + batch_size
