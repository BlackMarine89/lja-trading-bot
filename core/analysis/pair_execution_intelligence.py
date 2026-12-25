"""
Pair execution intelligence — learned microstructure for scanner scoring (USDT spot).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from core.prediction.pair_personality import load_profiles, personality_multipliers, save_profiles

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_INTEL_PATH = os.path.join(_ROOT, "data", "pair_execution_intelligence.json")


def _clamp(x: float, lo: float = -0.15, hi: float = 0.15) -> float:
    return max(lo, min(hi, float(x)))


def load_intelligence() -> dict[str, Any]:
    if not os.path.isfile(_INTEL_PATH):
        return {}
    try:
        with open(_INTEL_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_intelligence(data: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_INTEL_PATH), exist_ok=True)
        tmp = _INTEL_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
        os.replace(tmp, _INTEL_PATH)
    except Exception:
        pass


def record_trade_outcome(
    pair: str,
    *,
    won: bool,
    slippage_pct: float = 0.0,
    tp_reached: bool = False,
    stopped: bool = False,
    exec_quality: float = 0.5,
) -> None:
    key = str(pair or "").strip()
    if not key:
        return
    all_i = load_intelligence()
    prev = all_i.get(key) if isinstance(all_i.get(key), dict) else {}
    n = int(prev.get("n_trades", 0) or 0) + 1
    wins = int(prev.get("wins", 0) or 0) + (1 if won else 0)
    a = 0.15
    ew_slip = (1 - a) * float(prev.get("ewma_slippage_pct", 0) or 0) + a * slippage_pct
    ew_exec = (1 - a) * float(prev.get("ewma_exec_quality", 0.5) or 0.5) + a * exec_quality
    tp_rate = (int(prev.get("tp_hits", 0) or 0) + (1 if tp_reached else 0)) / max(n, 1)
    sl_rate = (int(prev.get("sl_hits", 0) or 0) + (1 if stopped else 0)) / max(n, 1)
    all_i[key] = {
        "pair": key,
        "n_trades": n,
        "wins": wins,
        "win_rate": wins / n,
        "ewma_slippage_pct": ew_slip,
        "ewma_exec_quality": ew_exec,
        "tp_reach_rate": tp_rate,
        "sl_frequency": sl_rate,
        "updated_at": time.time(),
    }
    save_intelligence(all_i)


def pair_score_adjustments(pair: str) -> dict[str, Any]:
    key = str(pair or "").strip()
    intel = load_intelligence().get(key, {})
    prof = load_profiles().get(key, {})
    mult = personality_multipliers(key)
    tag = "neutral"
    if isinstance(intel, dict) and intel.get("n_trades", 0) >= 5:
        wr = float(intel.get("win_rate", 0.5) or 0.5)
        sl_freq = float(intel.get("sl_frequency", 0) or 0)
        if sl_freq > 0.45:
            tag = "trap_prone"
        elif wr > 0.55 and float(intel.get("ewma_exec_quality", 0) or 0) > 0.55:
            tag = "stable_trend"
    trap_bias = float(mult.get("trap_bias", 1.0) or 1.0)
    score_adj = _clamp((1.0 - trap_bias) * 0.12)
    score_bonus = 0.0
    if tag == "stable_trend":
        score_adj += 0.04
        score_bonus = 0.03
    elif tag == "trap_prone":
        score_adj -= 0.08
    ew_sp = float(prof.get("ewma_spread_pct", 0) or 0) if isinstance(prof, dict) else 0.0
    if ew_sp > 0.015:
        score_adj -= 0.03
    return {
        "tag": tag,
        "score_adj": round(score_adj, 5),
        "score_bonus": round(score_bonus, 5),
        "trap_bias": trap_bias,
    }
