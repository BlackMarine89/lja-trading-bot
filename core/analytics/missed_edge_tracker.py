"""
Missed edge tracker — learn when defensive vetoes were too aggressive.
"""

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
_PATH = os.path.join(_REPO, "data", "analytics", "missed_edge.jsonl")
_PENDING: dict[str, dict[str, Any]] = {}


def _enabled() -> bool:
    return bool(getattr(config, "MISSED_EDGE_TRACKING_ENABLED", True))


def observe_price(pair: str, mid_price: float, ts: float | None = None) -> None:
    if not _enabled() or mid_price <= 0:
        return
    now = float(ts or time.time())
    for rec in list(_PENDING.values()):
        if rec.get("pair") != pair:
            continue
        px0 = float(rec.get("px0") or 0)
        if px0 <= 0:
            continue
        rec["high_px"] = max(float(rec.get("high_px") or px0), float(mid_price))
        rec["low_px"] = min(float(rec.get("low_px") or px0), float(mid_price))


def record_defensive_veto(
    *,
    pair: str,
    veto_reason: str,
    price: float,
    final_edge: float = 0.0,
    predictive_confidence: float = 0.0,
    structure_penalty: float = 0.0,
    expansion_state: str = "",
    candidate_id: str = "",  # HERMES_EXPERIMENT_CANDIDATE_ID
) -> None:
    if not _enabled() or not pair or price <= 0:
        return
    eid = uuid.uuid4().hex[:12]
    rec = {
        "id": eid,
        "candidate_id": candidate_id,  # HERMES_EXPERIMENT_CANDIDATE_ID
        "pair": pair,
        "veto_reason": str(veto_reason),
        "timestamp": time.time(),
        "px0": float(price),
        "high_px": float(price),
        "low_px": float(price),
        "final_edge": float(final_edge),
        "predictive_confidence": float(predictive_confidence),
        "structure_penalty": float(structure_penalty),
        "expansion_state": str(expansion_state),
        "_horizons": {"900": False, "1800": False, "3600": False},
    }
    _PENDING[eid] = rec


def finalize_due(now: float | None = None) -> None:
    if not _enabled():
        return
    rally_thresh = float(getattr(config, "MISSED_EDGE_RALLY_PCT", 4.0) or 4.0) / 100.0
    tnow = float(now or time.time())
    lines: list[str] = []
    done: list[str] = []

    for eid, rec in list(_PENDING.items()):
        age = tnow - float(rec.get("timestamp") or tnow)
        px0 = float(rec.get("px0") or 0)
        high = float(rec.get("high_px") or px0)
        mfe = (high - px0) / px0 if px0 > 0 else 0.0
        ho = rec.get("_horizons") if isinstance(rec.get("_horizons"), dict) else {}
        for hk, secs in (("900", 900), ("1800", 1800), ("3600", 3600)):
            if age + 1 < secs:
                continue
            if ho.get(hk):
                continue
            proj = dict(rec)
            proj.pop("_horizons", None)
            proj["horizon_s"] = secs
            proj["mfe_frac"] = round(mfe, 5)
            proj["would_have_rallied"] = mfe >= rally_thresh
            proj["missed_score"] = (
                "HIGH" if mfe >= rally_thresh * 1.5 else ("MEDIUM" if mfe >= rally_thresh else "LOW")
            )
            proj["evaluated_at"] = tnow
            lines.append(json.dumps(proj, default=str))
            if isinstance(rec.get("_horizons"), dict):
                rec["_horizons"][hk] = True
            if mfe >= rally_thresh:
                log.info(
                    "[MISSED_EDGE] pair=%s veto_reason=%s post_move=%+.1f%% missed_score=%s horizon=%ss",
                    rec.get("pair"),
                    rec.get("veto_reason"),
                    mfe * 100,
                    proj["missed_score"],
                    secs,
                )
        if isinstance(rec.get("_horizons"), dict) and all(rec["_horizons"].values()):
            done.append(eid)

    for did in done:
        _PENDING.pop(did, None)

    if lines:
        os.makedirs(os.path.dirname(_PATH) or ".", exist_ok=True)
        try:
            with open(_PATH, "a", encoding="utf-8") as f:
                for ln in lines:
                    f.write(ln + "\n")
        except OSError:
            log.debug("[MISSED_EDGE] append failed", exc_info=True)
