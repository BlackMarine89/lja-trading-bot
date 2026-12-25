"""
Memory bias refinement — pair/setup/regime-specific adjustments (no global pessimism).
"""

from __future__ import annotations

from typing import Any

import config
from core.behavior.trade_quality_memory import evaluate_pair_memory


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _is_major_pair(pair: str) -> bool:
    p = str(pair or "").upper()
    bases = set(getattr(config, "MAJOR_CRYPTO_BASES", ()) or ())
    for b in ("BTC", "ETH", "XRP", "SOL", "BNB", "ADA", "TRX", "DOGE"):
        bases.add(b)
    for base in bases:
        if base in p:
            return True
    return False


def evaluate_refined_memory(
    pair: str,
    *,
    regime: str = "",
    setup_type: str = "continuation",
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    raw = evaluate_pair_memory(
        pair=pair,
        regime=regime,
        setup_type=setup_type,
        btc_bias=btc_bias,
    )
    adj = _f(raw.get("final_memory_adjustment"))
    n = int(raw.get("sample_n") or 0)
    reg_bucket = str(raw.get("regime_bucket") or "")
    ru = str(regime or "").upper()
    cold = bool(raw.get("cold_start"))

    weight = 1.0
    if cold or n < int(getattr(config, "MEMORY_MIN_SAMPLES_FULL_WEIGHT", 8) or 8):
        weight *= float(getattr(config, "MEMORY_COLD_START_WEIGHT", 0.22) or 0.22)
    elif n < 15:
        weight *= float(getattr(config, "MEMORY_LOW_SAMPLE_WEIGHT", 0.45) or 0.45)

    if _is_major_pair(pair) and adj < 0:
        weight *= float(getattr(config, "MEMORY_MAJOR_PENALTY_DAMP", 0.42) or 0.42)

    # Regime mismatch: do not import unrelated regime negativity at full strength
    if reg_bucket and ru:
        rb = reg_bucket.upper()
        if ("TREND" in ru and rb == "CHOP") or ("CHOP" in ru and rb == "TRENDING"):
            weight *= float(getattr(config, "MEMORY_REGIME_MISMATCH_DAMP", 0.35) or 0.35)

    if setup_type == "continuation" and _f(raw.get("continuation_success")) > 0.58:
        adj = max(adj, 0.0)

    refined_adj = adj * weight
    cap_neg = float(getattr(config, "MEMORY_MAX_NEGATIVE_ADJ", 0.06) or 0.06)
    cap_pos = float(getattr(config, "MEMORY_MAX_POSITIVE_ADJ", 0.08) or 0.08)
    refined_adj = max(-cap_neg, min(cap_pos, refined_adj))

    win_playbook_adj = 0.0
    win_playbook_reasons: list[str] = []
    lose_playbook_pen = 0.0
    lose_playbook_reasons: list[str] = []
    try:
        from core.ml.win_lesson_engine import evaluate_win_playbook_match

        wpm = evaluate_win_playbook_match(
            pair=pair,
            regime=regime,
            setup_type=setup_type,
            btc_bias=btc_bias,
        )
        win_playbook_adj = _f(wpm.get("adjustment"))
        win_playbook_reasons = list(wpm.get("reasons") or [])
        refined_adj = max(-cap_neg, min(cap_pos, refined_adj + win_playbook_adj))
    except Exception:
        pass
    try:
        from core.ml.lose_lesson_engine import evaluate_lose_playbook_match

        lpm = evaluate_lose_playbook_match(
            pair=pair,
            regime=regime,
            setup_type=setup_type,
            btc_bias=btc_bias,
        )
        lose_playbook_pen = _f(lpm.get("penalty"))
        lose_playbook_reasons = list(lpm.get("reasons") or [])
        refined_adj = max(-cap_neg, min(cap_pos, refined_adj - lose_playbook_pen))
    except Exception:
        pass

    out = dict(raw)
    out["final_memory_adjustment"] = round(refined_adj, 4)
    out["win_playbook_adjustment"] = round(win_playbook_adj, 4)
    out["win_playbook_reasons"] = win_playbook_reasons
    out["lose_playbook_penalty"] = round(lose_playbook_pen, 4)
    out["lose_playbook_reasons"] = lose_playbook_reasons
    out["memory_weight"] = round(weight, 4)
    out["memory_raw_adjustment"] = round(adj, 4)
    return out
