
from utils.fee_calculator import estimate_roundtrip_fee_pct

def validate_atr(
    pair: str,
    atr_pct: float,
    regime: str = "TRENDING",
    multiplier: float = 1.0
):
    '''
    Dynamic ATR validator.

    Purpose:
    Avoid rejecting good trends because of
    absurd static ATR thresholds.
    '''

    friction = min(estimate_roundtrip_fee_pct(), 0.35)

    # softer adaptive threshold
    base_threshold = max(
        friction * 0.28 * multiplier,
        0.18
    )

    passed = atr_pct >= base_threshold

    return {
        "pair": pair,
        "atr_pct": atr_pct,
        "threshold": round(base_threshold, 3),
        "friction": friction,
        "passed": passed,
        "regime": regime
    }


# ============================================================
# JARVIS V5 ATR NORMALIZATION
# ============================================================

def normalize_min_atr_threshold(threshold_pct: float) -> float:
    try:
        return max(threshold_pct, 0.10)
    except Exception:
        return 0.18


# ============================================================
# JARVIS SWING ATR ENGINE
# ============================================================

SWING_ATR_MODE = True

def atr_suitable_for_swing(atr_pct: float):
    try:
        return atr_pct >= 0.15
    except Exception:
        return False
