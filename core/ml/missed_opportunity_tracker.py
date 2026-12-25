"""Missed-trade counterfactual telemetry — no extra APIs if prices fed from evaluator."""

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
_PATH = os.path.join(_REPO, "data", "ml", "missed_opportunities.jsonl")

_PENDING: dict[str, dict[str, Any]] = {}


def _enabled() -> bool:
    return bool(getattr(config, "MISSED_OPPORTUNITY_TRACKING_ENABLED", True))


def observe_price(pair: str, mid_price: float, ts: float | None = None) -> None:
    if not _enabled() or mid_price <= 0:
        return
    now = float(ts or time.time())
    for _, rec in list(_PENDING.items()):
        if rec.get("pair") != pair:
            continue
        px0 = float(rec.get("px0") or 0)
        if px0 <= 0:
            continue
        rec["high_px"] = max(float(rec.get("high_px") or px0), float(mid_price))
        rec["low_px"] = min(float(rec.get("low_px") or px0), float(mid_price))
        rec["_last_px_ts"] = now


def record_skip(payload: dict[str, Any]) -> None:
    if not _enabled() or not isinstance(payload, dict):
        return
    pair = str(payload.get("pair") or "")
    if not pair:
        return
    eid = uuid.uuid4().hex[:14]
    px0 = float(payload.get("price_at_skip") or 0)
    rec = dict(payload)
    rec["id"] = eid
    rec["timestamp"] = float(rec.get("timestamp") or time.time())
    rec["px0"] = px0
    rec["high_px"] = px0
    rec["low_px"] = px0
    rec["_horizons"] = {"900": False, "3600": False, "14400": False}
    _PENDING[eid] = rec


def finalize_due(now: float | None = None) -> None:
    if not _enabled():
        return
    tp_pct = float(getattr(config, "MISSED_OPP_TP_PCT", 1.25) or 1.25) / 100.0
    sl_pct = float(getattr(config, "MISSED_OPP_SL_PCT", 0.9) or 0.9) / 100.0
    tnow = float(now or time.time())
    horizons = {"900": 900.0, "3600": 3600.0, "14400": 14400.0}
    done_ids: list[str] = []

    lines: list[str] = []
    for eid, rec in list(_PENDING.items()):
        age = tnow - float(rec.get("timestamp") or tnow)
        tag_done = rec.get("_horizons") if isinstance(rec.get("_horizons"), dict) else {}
        px0 = float(rec.get("px0") or 0)
        high = float(rec.get("high_px") or px0)
        low = float(rec.get("low_px") or px0)

        updated = False
        for hk, secs in horizons.items():
            if float(age + 1) < secs:
                continue
            if isinstance(tag_done, dict) and tag_done.get(hk):
                continue
            mfe = (high - px0) / px0 if px0 > 0 else 0.0
            mae = (px0 - low) / px0 if px0 > 0 else 0.0
            proj = dict(rec)
            proj.pop("_horizons", None)
            proj.pop("_last_px_ts", None)
            proj["horizon_s"] = int(secs)
            proj["mfe_frac"] = round(mfe, 5)
            proj["mae_frac"] = round(mae, 5)
            proj["would_hit_tp"] = mfe >= tp_pct
            proj["would_hit_sl"] = mae >= sl_pct
            proj["evaluated_at"] = tnow
            lines.append(json.dumps(proj, default=str))
            if isinstance(rec.get("_horizons"), dict):
                rec["_horizons"][hk] = True  # type: ignore[index]
                updated = True

        ho = rec.get("_horizons")
        if isinstance(ho, dict) and all(bool(ho.get(k)) for k in horizons):
            done_ids.append(eid)
        elif not updated:
            continue

    for did in done_ids:
        _PENDING.pop(did, None)

    if not lines:
        return

    os.makedirs(os.path.dirname(_PATH), exist_ok=True)
    try:
        with open(_PATH, "a", encoding="utf-8") as f:
            for ln in lines:
                f.write(ln + "\n")
        log.debug("[MISSED_OPP] wrote %s evaluated rows", len(lines))
    except Exception:
        log.debug("[MISSED_OPP] append failed", exc_info=True)


def pending_count() -> int:
    return len(_PENDING)


def stats_recent(max_lines: int = 200) -> dict[str, Any]:
    """Lightweight rollup for dashboards (reads tail of JSONL)."""
    if not os.path.isfile(_PATH):
        return {"samples": 0}
    rows: list[dict[str, Any]] = []
    try:
        from collections import deque

        dq: deque[str] = deque(maxlen=max_lines)
        with open(_PATH, encoding="utf-8") as f:
            for line in f:
                dq.append(line)
        for line in dq:
            rows.append(json.loads(line))
    except Exception:
        return {"samples": 0}
    if not rows:
        return {"samples": 0}
    tp_hit = sum(1 for r in rows if r.get("would_hit_tp"))
    sl_hit = sum(1 for r in rows if r.get("would_hit_sl"))
    return {
        "samples": len(rows),
        "would_hit_tp_rate": round(tp_hit / len(rows), 3),
        "would_hit_sl_rate": round(sl_hit / len(rows), 3),
    }
