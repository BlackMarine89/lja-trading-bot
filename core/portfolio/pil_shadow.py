"""PIL Phase 2 — shadow entry recommendations (log only, never blocks)."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

from core.portfolio.pil_clusters import _pair_corr, build_clusters
from core.portfolio.pil_correlation import pair_btc_correlations, beta_level
from core.portfolio.pil_sectors import classify_sector, sector_exposure_rows

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DECISION_LOG = os.path.join(_REPO, "data", "ops", "portfolio_decision.jsonl")

RECOMMENDATIONS = ("ALLOW", "CAUTION", "HIGH_RISK", "EXTREME_RISK")


def pil_shadow_enabled() -> bool:
    return bool(getattr(config, "PIL_SHADOW_RECOMMENDATIONS_ENABLED", True))


def _append_jsonl(path: str, row: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except OSError:
        log.debug("[PIL_SHADOW] jsonl append failed", exc_info=True)


def _score_to_recommendation(score: float) -> str:
    if score >= 0.85:
        return "EXTREME_RISK"
    if score >= 0.70:
        return "HIGH_RISK"
    if score >= 0.45:
        return "CAUTION"
    return "ALLOW"


def evaluate_entry_shadow(
    pair: str,
    engine: Any,
    *,
    decision_trace: dict[str, Any] | None = None,
    signal_grade: str = "",
    cycle: int = 0,
) -> dict[str, Any]:
    """
    Compute portfolio_risk_score and recommendation for a candidate entry.
    Does NOT block — logs to portfolio_decision.jsonl when enabled.
    """
    if not pil_shadow_enabled():
        return {"skipped": True, "recommendation": "ALLOW", "portfolio_risk_score": 0.0}

    positions = list(getattr(engine, "open_positions", []) or [])
    reasons: list[str] = []
    score = 0.0

    sec = classify_sector(pair)
    sectors = sector_exposure_rows(positions)
    sec_row = sectors.get(sec) or {}
    sec_pct = float(sec_row.get("notional_pct") or 0)
    sec_count = int(sec_row.get("count") or 0)
    if sec_pct >= 45:
        score += 0.35
        reasons.append(f"SECTOR_OVERLOAD_{sec}")
    elif sec_pct >= 30:
        score += 0.20
        reasons.append(f"SECTOR_ELEVATED_{sec}")

    corr = pair_btc_correlations(pair)
    c30 = abs(float(corr.get("corr_30d") or 0))
    if c30 >= 0.8:
        score += 0.25
        reasons.append("BTC_CORR_EXTREME")
    elif c30 >= 0.65:
        score += 0.15
        reasons.append("BTC_CORR_HIGH")

    clusters = build_clusters(positions)
    max_cl = int(clusters.get("max_cluster_size") or 0)
    cluster_id = ""
    for cl in clusters.get("clusters") or []:
        if pair in (cl.get("pairs") or []):
            cluster_id = str(cl.get("cluster_id") or "")
            break
    # Simulate adding pair to most similar cluster
    best_sim = 0.0
    best_cluster = None
    for cl in clusters.get("clusters") or []:
        for p in cl.get("pairs") or []:
            sim = _pair_corr(pair, p)
            if sim > best_sim:
                best_sim = sim
                best_cluster = cl
    projected_size = max_cl
    if best_cluster and best_sim >= 0.72:
        projected_size = int(best_cluster.get("size") or 0) + 1
        cluster_id = str(best_cluster.get("cluster_id") or cluster_id)
    if projected_size >= 4:
        score += 0.35
        reasons.append("CLUSTER_OVERLOAD")
    elif projected_size >= 3:
        score += 0.22
        reasons.append("CLUSTER_ELEVATED")

    snap = getattr(engine, "_portfolio_intelligence", None) or {}
    cascade = snap.get("loss_cascade") or {}
    if int(cascade.get("hard_stop_last_15m") or 0) >= 2:
        score += 0.20
        reasons.append("RECENT_SL_WAVE")
    if int(cascade.get("sl_cluster_event_count") or 0) > 0:
        recent = (cascade.get("sl_cluster_events") or [])[:1]
        if recent:
            score += 0.15
            reasons.append("SL_CLUSTER_HISTORY")

    beta_lvl = str(snap.get("portfolio_btc_beta_level") or beta_level(c30))
    if beta_lvl in ("HIGH", "EXTREME"):
        score += 0.12
        reasons.append("PORTFOLIO_BTC_BETA_" + beta_lvl)

    score = min(1.0, score)
    rec = _score_to_recommendation(score)
    primary_reason = reasons[0] if reasons else "PORTFOLIO_OK"

    row = {
        "ts": time.time(),
        "cycle": int(cycle),
        "pair": pair,
        "sector": sec,
        "signal_grade": str(signal_grade or (decision_trace or {}).get("trade_grade") or ""),
        "portfolio_risk_score": round(score, 4),
        "recommendation": rec,
        "reason": primary_reason,
        "reasons": reasons,
        "sector_exposure_pct": sec_pct,
        "sector_count": sec_count,
        "projected_cluster_size": projected_size,
        "cluster_id": cluster_id,
        "btc_corr_30d": c30,
        "enforcement": False,
        "action": "SHADOW_ONLY",
    }
    path = str(getattr(config, "PIL_DECISION_LOG_PATH", _DECISION_LOG) or _DECISION_LOG)
    _append_jsonl(path, row)
    log.info(
        "[PIL_SHADOW] pair=%s score=%.2f rec=%s reason=%s",
        pair,
        score,
        rec,
        primary_reason,
    )
    return row
