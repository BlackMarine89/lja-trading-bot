#!/usr/bin/env python3
"""
Hermes Brain — Bot-side Decision Poller
========================================
Dipanggil dari main.py setiap siklus.
Baca data/hermes_decisions.json — kalau ada keputusan baru, proses.

Fungsi:
1. poll_decisions() — baca file keputusan dari Hermes
2. should_entry(pair) — cek apakah Hermes minta entry
3. should_exit(pair) — cek apakah Hermes minta exit
4. get_decision(pair) — ambil keputusan untuk pair tertentu

File: data/hermes_decisions.json
Format: lihat hermes_brain_decide.py (VPS side)
"""

import json
import os
import time
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DECISION_FILE = os.path.join(_REPO, "data", "brain", "orchestrator_state.json")
_MAX_AGE_S = 900  # 15 menit — keputusan lebih tua dari ini diabaikan

_cache: dict[str, Any] = {"ts": 0.0, "data": None}


def _load() -> dict | None:
    """Baca file keputusan, cache 5 detik."""
    now = time.time()
    if now - _cache["ts"] < 5.0 and _cache["data"] is not None:
        return _cache["data"]

    try:
        p = Path(_DECISION_FILE)
        if not p.is_file():
            _cache["ts"] = now
            _cache["data"] = None
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        _cache["ts"] = now
        _cache["data"] = data
        return data
    except Exception as e:
        log.debug("[HERMES_BRAIN_POLL] gagal baca: %s", e)
        _cache["ts"] = now
        _cache["data"] = None
        return None


def _is_fresh(data: dict) -> bool:
    """Cek apakah keputusan masih berlaku."""
    if not data:
        return False
    ts = data.get("ts", 0)
    if ts and (time.time() - ts) > _MAX_AGE_S:
        return False
    return True


def poll_decisions() -> dict | None:
    """Baca dan validasi keputusan dari Hermes. Return None kalau tidak valid."""
    data = _load()
    if not data:
        return None
    if not _is_fresh(data):
        log.debug("[HERMES_BRAIN_POLL] keputusan expired")
        return None
    return data


def get_entry_decision(pair: str) -> dict | None:
    """Cek apakah Hermes minta entry untuk pair ini."""
    data = poll_decisions()
    if not data:
        return None
    for entry in data.get("entries", []):
        if entry.get("pair") == pair:
            return entry
    return None


def get_exit_decision(pair: str) -> dict | None:
    """Cek apakah Hermes minta exit untuk pair ini."""
    data = poll_decisions()
    if not data:
        return None
    for exit_dec in data.get("exits", []):
        if exit_dec.get("pair") == pair:
            return exit_dec
    return None


def get_hold_decision(pair: str) -> dict | None:
    """Cek apakah Hermes menyuruh hold pair ini."""
    data = poll_decisions()
    if not data:
        return None
    for hold in data.get("holds", []):
        if hold.get("pair") == pair:
            return hold
    return None


def get_all_decisions() -> dict:
    """Ambil semua keputusan (untuk logging/dashboard)."""
    data = poll_decisions()
    if not data:
        return {"entries": [], "exits": [], "holds": [], "fresh": False}
    return {
        "entries": data.get("entries", []),
        "exits": data.get("exits", []),
        "holds": data.get("holds", []),
        "fresh": True,
        "generated_at": data.get("generated_at_str", ""),
        "fng": data.get("fng", {}),
    }


def log_decision_summary():
    """Log ringkasan keputusan (dipanggil sekali per siklus)."""
    data = poll_decisions()
    if not data:
        log.info("[HERMES_BRAIN] tidak ada keputusan (file tidak ada/expired)")
        return
    
    entries = data.get("entries", [])
    exits = data.get("exits", [])
    holds = data.get("holds", [])
    fng = data.get("fng", {})
    
    log.info(
        "[HERMES_BRAIN] keputusan: %d entry, %d exit, %d hold | FNG=%s (%s) | generated=%s",
        len(entries), len(exits), len(holds),
        fng.get("fng_value", "?"), fng.get("fng_label", "?"),
        data.get("generated_at_str", "?")
    )