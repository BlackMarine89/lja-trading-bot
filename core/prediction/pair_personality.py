"""
Pair behavior profiles — EWMA stats from runtime observations (spread, vol, traps).

Deterministic persistence for cross-session calibration. Not a black-box model.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

log = logging.getLogger(__name__)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_PATH = os.path.join(_ROOT, "data", "pair_prediction_profile.json")


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(x)))


def load_profiles() -> dict[str, Any]:
    if not os.path.isfile(_PATH):
        return {}
    try:
        with open(_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception as e:
        log.debug("[PAIR_PROFILE] load failed: %s", e)
        return {}


def save_profiles(data: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        tmp = _PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
        os.replace(tmp, _PATH)
    except Exception as e:
        log.debug("[PAIR_PROFILE] save failed: %s", e)


def observe_pair_session(
    pair: str,
    *,
    spread_pct: float,
    atr_pct: float,
    trap_score: float,
    alpha: float = 0.12,
) -> dict[str, Any]:
    """Update EWMAs for ``pair``; returns merged row for this pair."""
    all_p = load_profiles()
    key = str(pair or "").strip()
    if not key:
        return {}
    prev = all_p.get(key) if isinstance(all_p.get(key), dict) else {}
    a = _clamp(alpha, 0.02, 0.5)

    def _ew(old: float, x: float, default: float) -> float:
        o = float(old or default)
        return (1.0 - a) * o + a * float(x)

    row = {
        "pair": key,
        "ewma_spread_pct": _ew(prev.get("ewma_spread_pct", 0), spread_pct, spread_pct),
        "ewma_atr_pct": _ew(prev.get("ewma_atr_pct", 0), atr_pct, atr_pct),
        "ewma_trap_score": _ew(prev.get("ewma_trap_score", 0), trap_score, trap_score),
        "n_updates": int(prev.get("n_updates", 0) or 0) + 1,
        "updated_at": time.time(),
    }
    all_p[key] = row
    save_profiles(all_p)
    return row


def personality_multipliers(pair: str) -> dict[str, float]:
    """
    Return multipliers in [0.85, 1.15] applied to trap / continuation heuristics.

    If pair historically shows wide spreads or high trap EWMA, raise trap sensitivity.
    """
    from core.analysis.pair_personality_baselines import personality_continuation_multiplier

    row = load_profiles().get(str(pair).strip(), {})
    if not isinstance(row, dict):
        row = {}
    ew_sp = float(row.get("ewma_spread_pct", 0) or 0)
    ew_tr = float(row.get("ewma_trap_score", 0) or 0)
    trap_bias = _clamp(1.0 + 0.35 * ew_tr + 0.02 * min(ew_sp, 2.0), 0.85, 1.15)
    continuation_bias = _clamp(1.05 - 0.2 * ew_tr, 0.85, 1.15)
    continuation_bias *= personality_continuation_multiplier(pair)
    return {"trap_bias": trap_bias, "continuation_bias": continuation_bias}
