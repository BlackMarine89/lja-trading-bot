"""
Sector Rotation proof window — independent epoch counter (Phase 2.5).

Separate from trade_audit_epoch (forensic 200-trade cycle).
Reset via dashboard: sector_rotation_proof_reset
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[1]
_PROOF_PATH = _REPO / "data" / "ops" / "sector_rotation_proof_epoch.json"


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "epoch": 1,
        "trade_skip_count": 0,
        "started_at": time.time(),
        "last_reset_at": None,
        "reset_note": "",
        "history": [],
    }


def load_sector_proof_state(path: Path | None = None) -> dict[str, Any]:
    p = path or _PROOF_PATH
    if not p.is_file():
        return _default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        raw.setdefault("version", 1)
        raw.setdefault("epoch", 1)
        raw.setdefault("trade_skip_count", 0)
        raw.setdefault("history", [])
        return raw
    except Exception:
        return _default_state()


def save_sector_proof_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _PROOF_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def slice_sector_proof_trades(
    trades: list[dict[str, Any]],
    state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    st = state if state is not None else load_sector_proof_state()
    skip = max(0, int(st.get("trade_skip_count") or 0))
    if skip <= 0:
        return list(trades)
    if skip >= len(trades):
        return []
    return trades[skip:]


def reset_sector_rotation_proof(*, note: str = "") -> dict[str, Any]:
    """
    Start a fresh sector-rotation proof window (0 / N trades).
    Does not affect forensic trade_audit_epoch.
    """
    from core.persistence.trade_history_json import load_trade_history_json

    all_trades = load_trade_history_json()
    st = load_sector_proof_state()
    prev_n = len(slice_sector_proof_trades(all_trades, st))
    hist = list(st.get("history") or [])
    hist.append(
        {
            "epoch": int(st.get("epoch") or 1),
            "completed_at": time.time(),
            "trade_count": prev_n,
            "note": str(note or "")[:240],
        }
    )
    st["history"] = hist[-24:]
    st["trade_skip_count"] = max(0, len(all_trades))
    st["epoch"] = int(st.get("epoch") or 1) + 1
    st["started_at"] = time.time()
    st["last_reset_at"] = st["started_at"]
    st["reset_note"] = str(note or "")[:240]
    save_sector_proof_state(st)
    return st


def sector_proof_progress(*, trades: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    try:
        import config

        need = int(getattr(config, "SECTOR_ROTATION_MIN_TRADES_FOR_PROOF", 50) or 50)
    except Exception:
        need = 50
    st = load_sector_proof_state()
    if trades is None:
        try:
            from core.persistence.trade_history_json import load_trade_history_json

            trades = load_trade_history_json()
        except Exception:
            trades = []
    batch = slice_sector_proof_trades(trades or [], st)
    n = len(batch)
    return {
        "epoch": int(st.get("epoch") or 1),
        "trade_count_epoch": n,
        "min_trades_for_proof": need,
        "proof_ready": n >= need,
        "started_at": st.get("started_at"),
        "last_reset_at": st.get("last_reset_at"),
        "reset_note": st.get("reset_note") or "",
    }
