"""Adaptive pair personality labels from rolling behavior memory (telemetry)."""

from __future__ import annotations

import logging
import math
from typing import Any

import config
from core.analysis.asset_classifier import MEME_COIN, classify_pair
from core.behavior.market_behavior_memory import derived_metrics, get_last_cycle_row

log = logging.getLogger(__name__)

_PRED_VETO_HIST: dict[str, list[float]] = {}


def record_predictive_veto(pair: str, vetoed: bool) -> None:
    """Rolling proxy for veto frequency — bounded list per pair."""
    dq = _PRED_VETO_HIST.setdefault(pair, [])
    dq.append(1.0 if vetoed else 0.0)
    maxlen = max(10, min(60, int(getattr(config, "PERSONALITY_VETO_HISTORY_MAX", 30) or 30)))
    if len(dq) > maxlen:
        del dq[: len(dq) - maxlen]


def _major_base(pair: str) -> str:
    try:
        return str(pair.split("/")[0]).strip().upper()
    except Exception:
        return ""


def classify_pair_personality(pair: str, *, predictive_hard_veto: bool = False) -> tuple[str, float]:
    d = derived_metrics(pair)
    last = get_last_cycle_row(pair)

    imb = float(last.get("imbalance") or 1.0)
    spr_inst = float(d.get("spread_instability") or 0)
    trap_accel = str(d.get("trap_acceleration") or "FLAT")
    stab = float(d.get("behavior_stability_score") or 0.5)
    spread = float(last.get("spread_pct") or 0)
    trap = float(last.get("trap_probability") or 0)
    regime_u = str(last.get("regime") or "").upper()

    hist = _PRED_VETO_HIST.get(pair) or []
    veto_rate = sum(hist[-12:]) / max(1, min(12, len(hist)))

    personality = "ROTATIONAL"
    score = 0.55

    try:
        aci = classify_pair(pair)
        meme = aci.asset_class == MEME_COIN
    except Exception:
        meme = False

    base_symbol = _major_base(pair)
    safe_majors = frozenset(config.MAJOR_CRYPTO_BASES) if hasattr(config, "MAJOR_CRYPTO_BASES") else frozenset()
    if meme or (trap_accel == "UP" and trap >= 0.42):
        personality = "MEME_TRAP"
        score = min(0.95, 0.55 + trap * 0.6 + veto_rate * 0.25 + (0.1 if predictive_hard_veto else 0.0))
    elif base_symbol and base_symbol in safe_majors and spread < 0.28 and trap < 0.45:
        personality = "SAFE_MAJOR"
        score = 0.82
    elif "TREND" in regime_u and spread < 0.22 and trap < 0.38 and imb >= 1.05:
        personality = "CLEAN_TREND"
        score = 0.78
    elif spread > 0.45 or spr_inst > 0.55:
        personality = "SPREAD_CHAOTIC"
        score = min(0.9, 0.52 + spr_inst * 0.5 + spread / 200.0)
    elif imb >= 1.04 and imb < 1.2 and "SIDEWAYS" in regime_u:
        personality = "SLOW_CONTINUATION"
        score = 0.64
    elif spread > 0.9 or (imb < 0.95 and veto_rate > 0.45):
        personality = "THIN_LIQUIDITY"
        score = min(0.88, spread / 140.0 + 0.42)
    elif stab < 0.3 and veto_rate > 0.5:
        personality = "HIGH_FAKEOUT"
        score = 0.72
    elif stab > 0.72 and imb < 1.08:
        personality = "PASSIVE_ACCUMULATION"
        score = 0.7
    elif stab < 0.28:
        personality = "ROTATIONAL_DRIFT"
        score = 0.58

    confidence = round(max(0.0, min(0.96, math.sqrt(max(score * score, 0.01)))), 4)
    log.info(
        "[PAIR_PERSONALITY] pair=%s personality=%s confidence=%.2f",
        pair,
        personality,
        confidence,
    )
    return personality, confidence
