"""
Position Quality Score (PQS) — swing-oriented ongoing position evaluation.

Replaces time-dominated score decay with a multi-factor 0..1 quality score and
discrete quality states for hold / monitor / exit decisions.

Lightweight: uses only Position fields + two Indodax tickers (coin + BTC) per
evaluation (caller batches BTC once per monitor pass).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Optional

import config

# Factor weights (sum = 1.0)
W_PNL = 0.15
W_REL_STRENGTH = 0.15
W_MOMENTUM = 0.15
W_VOLUME = 0.10
W_REGIME = 0.15
W_VOLATILITY = 0.10
W_DRAWDOWN = 0.10
W_TIME = 0.10

# PQS → discrete state
PQS_HIGH_CONVICTION = 0.70
PQS_HEALTHY_LOW = 0.53
PQS_WEAKENING_LOW = 0.36
PQS_LOW_QUALITY_LOW = 0.20


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _safe_div(a: float, b: float, default: float = 0.0) -> float:
    if b is None or abs(float(b)) < 1e-18:
        return default
    return float(a) / float(b)


def _range_position(ticker: dict[str, Any]) -> float:
    """Where last sits inside [low, high] → 0..1 (mid if flat)."""
    last = float(ticker.get("last") or 0)
    lo = float(ticker.get("low") or last)
    hi = float(ticker.get("high") or last)
    if hi <= lo:
        return 0.5
    return _clamp(_safe_div(last - lo, hi - lo))


def _score_pnl_quality(unrealized_pct: float) -> float:
    """0..1 from unrealized return (fraction, e.g. -0.03 = -3%)."""
    # Healthy small red to strong green
    if unrealized_pct >= 0.08:
        return 1.0
    if unrealized_pct >= 0.03:
        return 0.85 + 0.15 * _clamp((unrealized_pct - 0.03) / 0.05)
    if unrealized_pct >= 0.0:
        return _clamp(0.48 + 0.32 * _clamp(unrealized_pct / 0.03, 0.0, 1.0))
    if unrealized_pct >= -0.025:
        return _clamp(0.22 + 0.24 * _clamp((unrealized_pct + 0.025) / 0.025, 0.0, 1.0))
    if unrealized_pct >= -0.05:
        return 0.30 + 0.18 * _clamp((unrealized_pct + 0.05) / 0.025)
    if unrealized_pct >= -0.12:
        return 0.10 + 0.25 * _clamp((unrealized_pct + 0.12) / 0.07)
    return 0.05


def _score_relative_strength(coin_ticker: dict[str, Any], btc_ticker: dict[str, Any]) -> float:
    """Coin vs BTC position inside daily range (proxy for intraday RS)."""
    c = _range_position(coin_ticker)
    b = _range_position(btc_ticker)
    # Centered at 0.5 when equal; widen sensitivity slightly
    return _clamp(0.5 + 1.15 * (c - b))


def _score_momentum(pos_entry: float, coin_ticker: dict[str, Any]) -> float:
    """Structure-free momentum: last vs mid-range and vs entry."""
    last = float(coin_ticker.get("last") or 0)
    lo = float(coin_ticker.get("low") or last)
    hi = float(coin_ticker.get("high") or last)
    mid = 0.5 * (lo + hi)
    if pos_entry <= 0 or last <= 0:
        return 0.5
    vs_mid = 0.55 + 0.45 * math.tanh(8.0 * _safe_div(last - mid, mid, 0.0))
    vs_entry = 0.55 + 0.45 * math.tanh(12.0 * _safe_div(last - pos_entry, pos_entry, 0.0))
    return _clamp(0.5 * vs_mid + 0.5 * vs_entry)


def _score_volume_stability(pos: Any, coin_ticker: dict[str, Any]) -> float:
    """
    Blend entry-time volume health (pos.vol_ratio) with current ticker activity.
    No extra API calls — uses same ticker dict as other factors.
    """
    vr = float(getattr(pos, "vol_ratio", 1.0) or 1.0)
    last = float(coin_ticker.get("last") or 0)
    vol = float(coin_ticker.get("volume") or 0.0)
    s2 = _clamp(0.42 + 0.50 * min(vr, 1.8) / 1.8)
    if last <= 0 or vol <= 0:
        return round(_clamp(0.55 * s2 + 0.45 * 0.55), 4)
    intensity = vol / max(last * 1e6, 1.0)
    s1 = _clamp(0.40 + 0.55 * math.tanh(math.log1p(intensity) / 14.0))
    return _clamp(0.5 * s1 + 0.5 * s2)


def _score_regime_alignment(pos: Any, btc_bias: str) -> float:
    """Long: bullish/neutral supportive; bearish headwind. Entry regime modulates."""
    bb = (btc_bias or "neutral").strip().lower()
    if bb not in ("bullish", "bearish", "neutral"):
        bb = "neutral"
    base = {"bullish": 0.88, "neutral": 0.62, "bearish": 0.38}[bb]
    reg = str(getattr(pos, "regime", "") or "").upper()
    if "VOLATILE" in reg or "HIGH_VOL" in reg:
        base *= 0.92
    if reg == "SIDEWAYS":
        base *= 0.95
    if bb == "bearish" and "TREND" in reg:
        base *= 0.82
    return _clamp(base)


def _score_volatility_health(coin_ticker: dict[str, Any]) -> float:
    """Daily range vs last — moderate = healthy; extreme = chaotic."""
    last = float(coin_ticker.get("last") or 0)
    lo = float(coin_ticker.get("low") or last)
    hi = float(coin_ticker.get("high") or last)
    if last <= 0:
        return 0.5
    rng = _safe_div(hi - lo, last, 0.0)
    # Sweet spot ~1.5%–7% daily range for alts (rough)
    if 0.015 <= rng <= 0.07:
        return 0.82
    if rng < 0.008:
        return 0.58  # very quiet — OK for swing patience
    if rng <= 0.12:
        return 0.55 + 0.25 * _clamp((0.12 - rng) / 0.05)
    return 0.35


def _score_drawdown_from_peak(pos: Any, unrealized_pct: float) -> float:
    """Penalize giving back much of peak profit."""
    peak = float(getattr(pos, "peak_profit_pct", 0.0) or 0.0)
    if peak <= 0.005:
        return 0.72  # no meaningful peak yet
    giveback = peak - unrealized_pct
    ratio = _safe_div(giveback, peak, 0.0) if peak > 0 else 0.0
    if ratio <= 0.25:
        return 0.90
    if ratio <= 0.50:
        return 0.72
    if ratio <= 0.70:
        return 0.50
    return 0.28


def _adaptive_context(
    unrealized_pct: float,
    btc_bias: str,
    vol_health: float,
    momentum_s: float,
    drawdown_s: float,
) -> float:
    """
    Returns relief in [0, 0.82] applied to time-stress (higher = more patient).

    Sideways / calm / small drawdown / structure intact → slow time penalty.
    Bearish breakdown / weak RS / collapsing vol → accelerate time stress.
    """
    relief = 0.35
    bb = (btc_bias or "neutral").strip().lower()
    if bb == "neutral":
        relief += 0.12
    if abs(unrealized_pct) < 0.04:
        relief += 0.10
    if vol_health >= 0.65:
        relief += 0.08
    if momentum_s >= 0.52:
        relief += 0.10
    if drawdown_s >= 0.65:
        relief += 0.12
    # Stress accelerators
    if bb == "bearish" and unrealized_pct < -0.04:
        relief -= 0.18
    if vol_health < 0.45:
        relief -= 0.10
    if momentum_s < 0.38:
        relief -= 0.12
    if drawdown_s < 0.42:
        relief -= 0.10
    return _clamp(relief, 0.0, 0.82)


def _score_time_patience(pos: Any, adaptive_relief: float) -> float:
    """
    Minor factor: long hold alone must not crush PQS. Uses adaptive relief.

    Returns 0..1 where higher = time is still acceptable.
    """
    hold_min = float(getattr(pos, "hold_minutes", 0.0) or 0.0)
    max_h = float(getattr(config, "SWING_MAX_HOLD_HOURS", 96) or 96) * 60.0
    max_h = max(max_h, 120.0)
    exp = float(getattr(config, "PQS_TIME_PATIENCE_EXP", 1.2) or 1.2)
    # Raw stress sublinear in time, capped
    raw = _clamp(math.pow(hold_min / max_h, exp), 0.0, 0.85)
    stress = raw * (1.0 - adaptive_relief)
    return _clamp(1.0 - stress, 0.25, 1.0)


def pqs_state_from_score(pqs: float) -> str:
    if pqs >= PQS_HIGH_CONVICTION:
        return "HIGH_CONVICTION"
    if pqs >= PQS_HEALTHY_LOW:
        return "HEALTHY_HOLD"
    if pqs >= PQS_WEAKENING_LOW:
        return "WEAKENING"
    if pqs >= PQS_LOW_QUALITY_LOW:
        return "LOW_QUALITY"
    return "EXIT_REQUIRED"


@dataclass
class PQSResult:
    pqs: float
    state: str
    factors: dict[str, float]
    unrealized_pct: float
    adaptive_relief: float
    pqs_pre_intel: float = 0.0
    intel: dict[str, Any] = field(default_factory=dict)


def compute_position_quality(
    pos: Any,
    current_price: float,
    *,
    btc_ticker: dict[str, Any],
    coin_ticker: dict[str, Any],
    btc_bias: str,
) -> PQSResult:
    """
    Compute Position Quality Score and state.

    ``btc_ticker`` / ``coin_ticker`` are shallow dicts compatible with
    ``data.fetch_ticker`` output: last, bid, ask, volume, high, low.
    """
    entry = float(getattr(pos, "entry_price", 0) or 0)
    cur = float(current_price or 0)
    if entry <= 0 or cur <= 0:
        dp = 0.56
        return PQSResult(
            pqs=dp,
            state=pqs_state_from_score(dp),
            factors={k: 0.5 for k in (
                "pnl", "relative_strength", "momentum", "volume",
                "regime", "volatility", "drawdown", "decay",
            )},
            unrealized_pct=0.0,
            adaptive_relief=0.35,
            pqs_pre_intel=dp,
            intel={},
        )

    unrealized_pct = (cur - entry) / entry

    f_pnl = _score_pnl_quality(unrealized_pct)
    f_rs = _score_relative_strength(coin_ticker, btc_ticker)
    f_mom = _score_momentum(entry, coin_ticker)
    f_vol = _score_volume_stability(pos, coin_ticker)
    f_reg = _score_regime_alignment(pos, btc_bias)
    f_vh = _score_volatility_health(coin_ticker)
    f_dd = _score_drawdown_from_peak(pos, unrealized_pct)

    relief = _adaptive_context(
        unrealized_pct, btc_bias, f_vh, f_mom, f_dd,
    )
    f_time = _score_time_patience(pos, relief)

    pqs_raw = (
        W_PNL * f_pnl
        + W_REL_STRENGTH * f_rs
        + W_MOMENTUM * f_mom
        + W_VOLUME * f_vol
        + W_REGIME * f_reg
        + W_VOLATILITY * f_vh
        + W_DRAWDOWN * f_dd
        + W_TIME * f_time
    )
    pqs_raw = round(_clamp(pqs_raw, 0.0, 1.0), 4)

    from core.risk.hold_quality_intel import analyze as hq_analyze

    intel = hq_analyze(pos, unrealized_pct, coin_ticker, btc_ticker, btc_bias)
    extra_pen = float(intel.get("pqs_intel_penalty_total") or 0.0)
    pqs = round(_clamp(pqs_raw - extra_pen, 0.0, 1.0), 4)

    factors = {
        "pnl": round(f_pnl, 4),
        "relative_strength": round(f_rs, 4),
        "momentum": round(f_mom, 4),
        "volume": round(f_vol, 4),
        "regime": round(f_reg, 4),
        "volatility": round(f_vh, 4),
        "drawdown": round(f_dd, 4),
        "decay": round(f_time, 4),
        "hold_decay": round(float(intel.get("hold_decay_penalty") or 0.0), 4),
        "stale": round(float(intel.get("stale_score") or 0.0), 4),
        "chop_penalty": round(
            float(intel.get("market_mode_confidence") or 0.0)
            * (0.07 if intel.get("market_mode") == "CHOP" else 0.02),
            4,
        ),
    }

    return PQSResult(
        pqs=pqs,
        state=pqs_state_from_score(pqs),
        factors=factors,
        unrealized_pct=round(unrealized_pct, 6),
        adaptive_relief=round(relief, 4),
        pqs_pre_intel=pqs_raw,
        intel=intel,
    )


def format_pqs_log_line(pair: str, result: PQSResult) -> str:
    fac = json.dumps(result.factors, separators=(",", ":"))
    iq = result.intel or {}
    hq = (
        f" pre_intel={result.pqs_pre_intel:.2f} decay={float(iq.get('hold_decay_penalty') or 0):.3f}"
        f" stale={float(iq.get('stale_score') or 0):.2f} mode={iq.get('market_mode','?')}"
        f" reg_x={iq.get('regime_exit_mode','?')}"
    )
    return (
        f"[PQS] {pair} | score={result.pqs:.2f} | state={result.state} | "
        f"u_pnl={result.unrealized_pct*100:.2f}% | relief={result.adaptive_relief:.2f} | "
        f"factors={fac}{hq}"
    )
