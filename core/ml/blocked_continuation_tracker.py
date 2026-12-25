"""Counterfactual outcomes for blocked continuation setups (15m / 30m / 60m)."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_PATH = os.path.join(_REPO, "data", "ml", "blocked_continuation_outcomes.jsonl")

_PENDING: dict[str, dict[str, Any]] = {}

_HORIZONS = {
    "900": 900.0,
    "1800": 1800.0,
    "3600": 3600.0,
}


def _enabled() -> bool:
    return bool(getattr(config, "BLOCKED_CONTINUATION_TRACKING_ENABLED", True))


def observe_price(pair: str, mid_price: float, ts: float | None = None) -> None:
    if not _enabled() or mid_price <= 0:
        return
    now = float(ts or time.time())
    for rec in _PENDING.values():
        if rec.get("pair") != pair:
            continue
        px0 = float(rec.get("px0") or 0)
        if px0 <= 0:
            continue
        rec["high_px"] = max(float(rec.get("high_px") or px0), float(mid_price))
        rec["low_px"] = min(float(rec.get("low_px") or px0), float(mid_price))
        rec["_last_px_ts"] = now


def record_blocked_setup(payload: dict[str, Any]) -> None:
    """Register a vetoed continuation candidate for forward outcome labeling."""
    if not _enabled() or not isinstance(payload, dict):
        return
    pair = str(payload.get("pair") or "")
    if not pair:
        return
    eid = uuid.uuid4().hex[:14]
    px0 = float(payload.get("price_at_block") or payload.get("price_at_skip") or 0)
    rec = dict(payload)
    rec["id"] = eid
    rec["timestamp"] = float(rec.get("timestamp") or time.time())
    rec["px0"] = px0
    rec["high_px"] = px0
    rec["low_px"] = px0
    rec["_horizons"] = {k: False for k in _HORIZONS}
    _PENDING[eid] = rec
    log.debug("[BLOCKED_CONT] registered %s reason=%s", pair, rec.get("block_reason"))


def finalize_due(now: float | None = None) -> None:
    if not _enabled():
        return
    tp_pct = float(getattr(config, "BLOCKED_CONT_TP_PCT", 1.1) or 1.1) / 100.0
    fail_pct = float(getattr(config, "BLOCKED_CONT_FAIL_PCT", 0.85) or 0.85) / 100.0
    rev_pct = float(getattr(config, "BLOCKED_CONT_REVERSE_PCT", 1.0) or 1.0) / 100.0
    tnow = float(now or time.time())
    done_ids: list[str] = []
    lines: list[str] = []

    for eid, rec in list(_PENDING.items()):
        age = tnow - float(rec.get("timestamp") or tnow)
        tag_done = rec.get("_horizons") if isinstance(rec.get("_horizons"), dict) else {}
        px0 = float(rec.get("px0") or 0)
        high = float(rec.get("high_px") or px0)
        low = float(rec.get("low_px") or px0)

        for hk, secs in _HORIZONS.items():
            if age + 1 < secs:
                continue
            if isinstance(tag_done, dict) and tag_done.get(hk):
                continue
            mfe = (high - px0) / px0 if px0 > 0 else 0.0
            mae = (px0 - low) / px0 if px0 > 0 else 0.0
            proj = dict(rec)
            proj.pop("_horizons", None)
            proj.pop("_last_px_ts", None)
            proj["horizon_s"] = int(secs)
            proj["horizon_label"] = hk
            proj["mfe_frac"] = round(mfe, 5)
            proj["mae_frac"] = round(mae, 5)
            proj["would_have_tp"] = mfe >= tp_pct
            proj["would_have_failed"] = mae >= fail_pct and mfe < tp_pct * 0.5
            proj["would_have_reversed"] = mae >= rev_pct and mfe < fail_pct
            proj["evaluated_at"] = tnow
            lines.append(json.dumps(proj, default=str))
            if isinstance(rec.get("_horizons"), dict):
                rec["_horizons"][hk] = True  # type: ignore[index]

        ho = rec.get("_horizons")
        if isinstance(ho, dict) and all(bool(ho.get(k)) for k in _HORIZONS):
            done_ids.append(eid)

    for did in done_ids:
        _PENDING.pop(did, None)

    if not lines:
        return
    os.makedirs(os.path.dirname(_PATH), exist_ok=True)
    try:
        with open(_PATH, "a", encoding="utf-8") as f:
            for ln in lines:
                f.write(ln + "\n")
        log.debug("[BLOCKED_CONT] wrote %s horizon rows", len(lines))
    except Exception:
        log.debug("[BLOCKED_CONT] append failed", exc_info=True)


def pending_count() -> int:
    return len(_PENDING)
