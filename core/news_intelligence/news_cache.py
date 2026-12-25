"""
News intelligence persistence — state, classified items, brief history.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from core.ops.safe_persistence import atomic_write_json_safe, load_json_safe

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
STATE_PATH = _REPO / "data" / "ops" / "news_intelligence_state.json"
BRIEF_HISTORY_PATH = _REPO / "data" / "ops" / "news_intelligence_briefs.jsonl"
ITEMS_PATH = _REPO / "data" / "ops" / "news_intelligence_items.jsonl"

_MEMORY: dict[str, Any] = {"ts": 0.0, "state": {}}
_MEMORY_TTL_S = 15.0


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0.0,
        "last_collect_at": 0.0,
        "last_brief_at": 0.0,
        "items": [],
        "macro_risk": {},
        "sector_scores": {},
        "sector_trends": {},
        "narrative_momentum": {},
        "institutional_flow": {},
        "ticker": [],
        "brief": {},
        "flags": {},
    }


def load_state(*, force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and now - float(_MEMORY.get("ts") or 0) < _MEMORY_TTL_S:
        cached = _MEMORY.get("state")
        if isinstance(cached, dict) and cached:
            return dict(cached)
    raw = load_json_safe(STATE_PATH, default=default_state())
    if not isinstance(raw, dict):
        raw = default_state()
    raw.setdefault("version", 1)
    _MEMORY["ts"] = now
    _MEMORY["state"] = raw
    return raw


def save_state(state: dict[str, Any]) -> bool:
    payload = dict(state)
    payload["updated_at"] = time.time()
    ok = atomic_write_json_safe(STATE_PATH, payload, with_checksum=True, backup=True)
    if ok:
        _MEMORY["ts"] = time.time()
        _MEMORY["state"] = payload
    return ok


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({**row, "ts": row.get("ts") or time.time()}, default=str)
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def append_brief_history(brief: dict[str, Any]) -> None:
    append_jsonl(BRIEF_HISTORY_PATH, {"type": "brief", **brief})


_SEEN_IDS: set[str] | None = None


def _item_key(item: dict[str, Any]) -> str:
    """Kunci unik item berita. Pakai id kalau ada, kalau tidak link, lalu title+pub."""
    for k in ("id", "link", "url"):
        v = item.get(k)
        if v:
            return f"{k}:{str(v)[:300]}"
    return "t:" + str(item.get("title") or "")[:200] + "|" + str(
        item.get("published_at") or item.get("ts") or "")[:32]


def _load_seen_ids() -> set[str]:
    """Muat id item yang sudah ada di disk. Sekali per proses (lazy)."""
    global _SEEN_IDS
    if _SEEN_IDS is not None:
        return _SEEN_IDS
    seen: set[str] = set()
    try:
        if ITEMS_PATH.exists():
            with ITEMS_PATH.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(row, dict):
                        seen.add(_item_key(row))
    except Exception:
        log.warning("news_cache: gagal memuat seen-ids, dedupe mulai dari kosong",
                    exc_info=True)
    _SEEN_IDS = seen
    log.info("news_cache: dedupe aktif, %d id dimuat dari disk", len(seen))
    return seen


def append_classified_items(items: list[dict[str, Any]],
                           *, max_keep: int = 2000) -> int:
    """Append item berita BARU saja (dedupe by id/link/title).

    Sebelum patch: setiap siklus menulis ulang 40 item terakhir, sehingga
    file berisi ribuan duplikat dan join ke trade menjadi tidak mungkin.

    Mengembalikan jumlah item yang benar-benar ditulis.
    """
    ITEMS_PATH.parent.mkdir(parents=True, exist_ok=True)
    seen = _load_seen_ids()
    written = 0
    for item in items[-max_keep:]:
        if not isinstance(item, dict):
            continue
        key = _item_key(item)
        if key in seen:
            continue
        seen.add(key)
        append_jsonl(ITEMS_PATH, {"type": "classified", **item})
        written += 1
    return written


def invalidate_memory_cache() -> None:
    _MEMORY["ts"] = 0.0
