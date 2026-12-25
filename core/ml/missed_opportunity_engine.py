"""
Missed opportunity intelligence — per-policy counterfactual tracking.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

import config
from core.ml.shadow_policy_manager import POLICY_IDS, evaluate_entry

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_PATH = os.path.join(_REPO, "data", "ml", "shadow_missed_opportunities.jsonl")
_PENDING: dict[str, dict[str, Any]] = {}


def _enabled() -> bool:
    return bool(getattr(config, "SHADOW_MISSED_OPP_ENABLED", True))


def record_policy_veto(
    *,
    pair: str,
    policy_id: str,
    veto_reason: str,
    price: float,
    snap: dict[str, Any],
    live_reject_reason: str = "",
) -> None:
    if not _enabled() or not pair or price <= 0:
        return
    decision = evaluate_entry(policy_id, snap)
    if not decision.get("enter"):
        return
    eid = f"{policy_id}:{uuid.uuid4().hex[:10]}"
    _PENDING[eid] = {
        "id": eid,
        "pair": pair,
        "policy": policy_id,
        "veto_reason": veto_reason or live_reject_reason,
        "live_reject_reason": live_reject_reason,
        "timestamp": time.time(),
        "px0": float(price),
        "high_px": float(price),
        "low_px": float(price),
        "edge": decision.get("edge"),
        "trap": decision.get("trap"),
        "_horizons": {"900": False, "1800": False, "3600": False},
    }


def observe_price(pair: str, mid_price: float) -> None:
    if not _enabled() or mid_price <= 0:
        return
    for rec in list(_PENDING.values()):
        if rec.get("pair") != pair:
            continue
        px0 = float(rec.get("px0") or 0)
        if px0 <= 0:
            continue
        rec["high_px"] = max(float(rec.get("high_px") or px0), float(mid_price))


def finalize_due(now: float | None = None) -> list[dict[str, Any]]:
    if not _enabled():
        return []
    rally = float(getattr(config, "MISSED_EDGE_RALLY_PCT", 4.0) or 4.0) / 100.0
    tnow = float(now or time.time())
    lines: list[str] = []
    emitted: list[dict[str, Any]] = []
    done: list[str] = []

    for eid, rec in list(_PENDING.items()):
        age = tnow - float(rec.get("timestamp") or tnow)
        px0 = float(rec.get("px0") or 0)
        high = float(rec.get("high_px") or px0)
        mfe = (high - px0) / px0 if px0 > 0 else 0.0
        ho = rec.get("_horizons") if isinstance(rec.get("_horizons"), dict) else {}
        for hk, secs in (("900", 900), ("1800", 1800), ("3600", 3600)):
            if age + 1 < secs or ho.get(hk):
                continue
            proj = {k: v for k, v in rec.items() if k != "_horizons"}
            proj["horizon_s"] = secs
            proj["mfe_frac"] = round(mfe, 5)
            proj["post_move_pct"] = round(mfe * 100, 2)
            proj["missed_score"] = (
                "HIGH" if mfe >= rally * 1.5 else ("MEDIUM" if mfe >= rally else "LOW")
            )
            proj["evaluated_at"] = tnow
            lines.append(json.dumps(proj, default=str))
            emitted.append(proj)
            if mfe >= rally:
                log.info(
                    "[MISSED_EDGE] pair=%s policy=%s veto_reason=%s post_move=%+.1f%% missed_score=%s",
                    rec.get("pair"),
                    rec.get("policy"),
                    rec.get("veto_reason"),
                    mfe * 100,
                    proj["missed_score"],
                )
            if isinstance(rec.get("_horizons"), dict):
                rec["_horizons"][hk] = True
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
            log.debug("[MISSED_OPP_ENGINE] append failed", exc_info=True)
    return emitted


def record_live_veto_for_all_policies(
    *,
    pair: str,
    price: float,
    snap: dict[str, Any],
    live_reject_reason: str,
) -> None:
    """When live bot vetoes but shadow policies would enter."""
    for pid in POLICY_IDS:
        record_policy_veto(
            pair=pair,
            policy_id=pid,
            veto_reason=live_reject_reason,
            price=price,
            snap=snap,
            live_reject_reason=live_reject_reason,
        )


def stats_recent(limit: int = 40) -> dict[str, Any]:
    if not os.path.isfile(_PATH):
        return {"count": 0, "high": 0, "by_policy": {}, "recent": []}
    rows: list[dict[str, Any]] = []
    try:
        with open(_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return {"count": 0, "high": 0, "by_policy": {}, "recent": []}
    tail = rows[-limit:]
    high = sum(1 for r in tail if r.get("missed_score") == "HIGH")
    by_pol: dict[str, int] = {}
    for r in tail:
        p = str(r.get("policy") or "?")
        by_pol[p] = by_pol.get(p, 0) + 1
    return {
        "count": len(tail),
        "high": high,
        "by_policy": by_pol,
        "recent": list(reversed(tail[-12:])),
    }
