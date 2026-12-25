"""
Hard-stop repeat offender gate — block pair after N HARD_STOP closes in rolling window.

Forensic audit (Jun 2026): ORDI, IO, XLM, OP, ENSO showed repeated hard-stop losses.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "hard_stop_pair_gate.json"


def _enabled() -> bool:
    return bool(getattr(config, "HARD_STOP_PAIR_COOLDOWN_ENABLED", True))


def _threshold() -> int:
    return max(1, int(getattr(config, "HARD_STOP_PAIR_COOLDOWN_COUNT", 2) or 2))


def _window_hours() -> float:
    base = max(0.25, float(getattr(config, "HARD_STOP_PAIR_COOLDOWN_HOURS", 24) or 24))
    try:
        from core.forensics.hard_stop_forensic_engine import forensic_quarantine_extra_hours

        base += forensic_quarantine_extra_hours()
    except Exception:
        pass
    return base


def _normalize_pair(pair: str) -> str:
    try:
        return config.normalize_pair(pair)
    except Exception:
        return str(pair or "").strip().upper()


def is_hard_stop_reason(reason: str) -> bool:
    r = str(reason or "").strip().upper()
    if not r:
        return False
    compact = r.replace(" ", "_")
    if "HARD_STOP" in compact:
        return True
    return "HARD" in r and "STOP" in r and "LOSS" in r


def _default_state() -> dict[str, Any]:
    return {"version": 1, "stops": {}}


def load_state(path: Path | None = None) -> dict[str, Any]:
    p = path or _STATE_PATH
    if not p.is_file():
        return _default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        raw.setdefault("version", 1)
        raw.setdefault("stops", {})
        return raw
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _STATE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _close_ts_epoch(trade: dict[str, Any]) -> float:
    raw = trade.get("closed_at")
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return time.mktime(time.strptime(raw.strip()[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            pass
    raw_str = trade.get("closed_at_str")
    if isinstance(raw_str, str) and raw_str.strip():
        try:
            return time.mktime(time.strptime(raw_str.strip()[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            pass
    return 0.0


def _prune_stops(stops: list[dict[str, Any]], *, cutoff: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in stops:
        if not isinstance(item, dict):
            continue
        ts = float(item.get("ts", 0) or 0)
        if ts >= cutoff:
            out.append(item)
    return out


def _dedupe_timestamps(events: list[float], *, min_gap_s: float = 120.0) -> list[float]:
    ordered = sorted(float(t) for t in events if float(t) > 0)
    out: list[float] = []
    for ts in ordered:
        if out and ts - out[-1] < min_gap_s:
            continue
        out.append(ts)
    return out


def _hard_stop_timestamps_in_window(
    pair: str,
    *,
    cutoff: float,
    state: dict[str, Any] | None = None,
) -> list[float]:
    norm_pair = _normalize_pair(pair)
    events: list[float] = []

    st = state if state is not None else load_state()
    stops = dict(st.get("stops") or {})
    entries = stops.get(norm_pair, [])
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            ts = float(item.get("ts", 0) or 0)
            if ts >= cutoff:
                events.append(ts)

    try:
        from core.persistence.trade_history_json import load_trade_history_json
    except Exception:
        return _dedupe_timestamps(events)

    for row in load_trade_history_json():
        if not isinstance(row, dict):
            continue
        if _normalize_pair(str(row.get("pair") or "")) != norm_pair:
            continue
        ts = _close_ts_epoch(row)
        if ts < cutoff:
            continue
        reason = str(row.get("exit_reason_raw") or row.get("exit_reason") or "")
        if is_hard_stop_reason(reason):
            events.append(ts)

    return _dedupe_timestamps(events)


def hard_stop_count_in_window(pair: str, *, now: float | None = None) -> int:
    """Count HARD_STOP closes for pair in rolling window (state + trade_history)."""
    ts_now = float(now if now is not None else time.time())
    cutoff = ts_now - _window_hours() * 3600
    return len(_hard_stop_timestamps_in_window(pair, cutoff=cutoff))


def record_hard_stop_close(pair: str, reason: str) -> None:
    """Persist HARD_STOP close for repeat-offender tracking."""
    if not is_hard_stop_reason(reason):
        return
    norm_pair = _normalize_pair(pair)
    if not norm_pair:
        return
    st = load_state()
    stops = dict(st.get("stops") or {})
    entries = list(stops.get(norm_pair, []) or [])
    entries.append({"ts": time.time(), "reason": str(reason or "")[:96]})
    cutoff = time.time() - _window_hours() * 3600
    stops[norm_pair] = _prune_stops(entries, cutoff=cutoff)
    st["stops"] = stops
    save_state(st)
    log.info(
        "[HARD_STOP_PAIR_GATE] recorded %s | window_count=%s threshold=%s",
        norm_pair,
        len(stops[norm_pair]),
        _threshold(),
    )
    try:
        from core.risk.pair_loss_attention import register_hard_stop_attention

        register_hard_stop_attention(norm_pair)
    except Exception:
        log.debug("[HARD_STOP_PAIR_GATE] pair_loss_attention register skipped", exc_info=True)


def hard_stop_pair_blocks_entry(pair: str) -> tuple[bool, str]:
    """True when pair exceeded hard-stop count in rolling window."""
    if not _enabled():
        return False, ""
    norm_pair = _normalize_pair(pair)
    if not norm_pair:
        return False, ""
    count = hard_stop_count_in_window(norm_pair)
    threshold = _threshold()
    if count >= threshold:
        hours = _window_hours()
        return (
            True,
            f"hard_stop_pair_cooldown:{count}>={threshold}_in_{int(hours)}h",
        )
    return False, ""
