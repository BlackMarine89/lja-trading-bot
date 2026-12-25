"""
Momentum Continuation Engine (MCE) — healthy trend continuation vs euphoric blowoff.

Observational / governance layer only. Does not place orders or alter stop-loss execution.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def relative_volume_score(
    df: pd.DataFrame,
    period: int = 20,
    *,
    pair: str = "",
    timeframe: str = "",
    log_diagnostics: bool = True,
) -> tuple[float, dict[str, Any]]:
    """
    Same-timeframe RV: current bar volume vs average of prior N completed bars.

    Uses the last *closed* bar when the forming candle volume is likely partial
    (live feed), so RV is not depressed mid-candle.
    """
    diag: dict[str, Any] = {
        "pair": pair,
        "timeframe": timeframe,
        "period": period,
        "current_vol": 0.0,
        "avg_vol": 0.0,
        "closed_vol": 0.0,
        "live_vol": 0.0,
        "partial_guard": False,
        "rv": 1.0,
    }
    if df is None or len(df) < period + 2 or "volume" not in df.columns:
        diag["rv"] = 1.0
        return 1.0, diag

    vol = df["volume"].astype(float)
    live_vol = _f(vol.iloc[-1], 0)
    closed_vol = _f(vol.iloc[-2], 0) if len(vol) >= 2 else live_vol
    # Baseline: N completed bars immediately before the forming candle
    hist = vol.iloc[-(period + 1) : -1]
    avg = _f(hist.mean(), 0)
    diag["live_vol"] = live_vol
    diag["closed_vol"] = closed_vol
    diag["avg_vol"] = avg

    partial_frac = float(getattr(config, "MCE_RV_PARTIAL_BAR_FRAC", 0.42) or 0.42)
    cur = live_vol
    if avg > 0 and live_vol < avg * partial_frac and closed_vol > live_vol * 1.05:
        cur = max(live_vol, closed_vol)
        diag["partial_guard"] = True
    elif avg <= 0 and closed_vol > live_vol:
        cur = max(live_vol, closed_vol)

    diag["current_vol"] = cur

    if avg <= 1e-9:
        rv = 1.0 if cur <= 0 else min(4.0, 1.0 + cur / max(closed_vol, 1.0))
        diag["rv"] = rv
        if log_diagnostics and pair:
            log.info(
                "[MCE_RV] pair=%s tf=%s current_vol=%.2f avg_vol=%.2f rv=%.3f partial=%s",
                pair,
                timeframe or "?",
                cur,
                avg,
                rv,
                diag["partial_guard"],
            )
        return rv, diag

    rv = cur / avg
    diag["rv"] = rv

    if log_diagnostics and pair and bool(getattr(config, "MCE_LOG_RV_DIAGNOSTICS", True)):
        log.info(
            "[MCE_RV] pair=%s tf=%s current_vol=%.2f avg_vol=%.2f rv=%.3f partial=%s",
            pair,
            timeframe or "?",
            cur,
            avg,
            rv,
            diag["partial_guard"],
        )
    return rv, diag


def _ema_series(close: pd.Series, span: int) -> pd.Series:
    return close.astype(float).ewm(span=span, adjust=False).mean()


def _atr_last(df: pd.DataFrame, period: int = 14) -> float:
    if df is None or len(df) < period + 2:
        return 0.0
    seg = df.iloc[-(period + 5) :].copy()
    prev = seg["close"].shift(1)
    tr = pd.concat(
        [
            seg["high"] - seg["low"],
            (seg["high"] - prev).abs(),
            (seg["low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return _f(tr.ewm(span=period, adjust=False).mean().iloc[-1], 0.0)


def _trend_alignment_score(
    df_15m: Optional[pd.DataFrame],
    df_1h: Optional[pd.DataFrame],
    df_4h: Optional[pd.DataFrame],
) -> tuple[float, list[str]]:
    """EMA alignment + higher-low structure across 15m / 1h / 4h."""
    tags: list[str] = []
    scores: list[float] = []

    for label, df, fast, slow in (
        ("15m", df_15m, 9, 21),
        ("1h", df_1h, 20, 50),
        ("4h", df_4h, 20, 50),
    ):
        if df is None or len(df) < slow + 5:
            continue
        close = df["close"].astype(float)
        ef = _ema_series(close, fast)
        es = _ema_series(close, slow)
        px = _f(close.iloc[-1])
        ef_l = _f(ef.iloc[-1])
        es_l = _f(es.iloc[-1])
        above = px > ef_l > es_l
        widening = _f(ef.iloc[-1] - es.iloc[-1]) > _f(ef.iloc[-4] - es.iloc[-4])
        if above:
            scores.append(0.85 + (0.1 if widening else 0))
            tags.append(f"{label}_ema_up")
        elif px > es_l:
            scores.append(0.55)
            tags.append(f"{label}_above_slow")
        else:
            scores.append(0.25)
            tags.append(f"{label}_weak")

        recent = close.iloc[-5:]
        if len(recent) >= 3 and (recent > ef.iloc[-5:]).mean() >= 0.6:
            scores[-1] = min(1.0, scores[-1] + 0.08)
            tags.append(f"{label}_shallow_pb")

    if not scores:
        return 0.45, ["mtf_insufficient"]
    return _clamp(sum(scores) / len(scores)), tags


def expansion_quality_score(
    df: pd.DataFrame,
    *,
    spread_frac: float = 0.0,
    ob_met: Any = None,
    trap_probability: float = 0.0,
) -> tuple[float, float, float]:
    """
    Healthy expansion vs euphoric blowoff risk.

    Returns (expansion_quality 0..1, euphoria_risk 0..1, expansion_strength 0..1).
    """
    if df is None or len(df) < 3:
        return 0.5, 0.35, 0.0

    lo = df.iloc[-1]
    o, h, l, c = _f(lo["open"]), _f(lo["high"]), _f(lo["low"]), _f(lo["close"])
    rng = max(h - l, 1e-12)
    upper_wick = (h - max(o, c)) / rng
    lower_wick = (min(o, c) - l) / rng
    close_pos = (c - l) / rng

    hi_s = df["high"].astype(float)
    lo_s = df["low"].astype(float)
    rng_s = hi_s - lo_s
    exp_ratio = 1.0
    if len(rng_s) >= 14:
        exp_ratio = _f(rng_s.iloc[-3:].mean()) / max(_f(rng_s.iloc[-13:-3].mean()), 1e-12)

    expansion_strength = _clamp((exp_ratio - 1.0) / 2.5)

    quality = 0.45
    quality += 0.28 * _clamp(close_pos, 0, 1)
    quality -= 0.22 * _clamp(upper_wick, 0, 1)
    quality += 0.08 * _clamp(lower_wick, 0, 0.25)
    if c > o:
        quality += 0.06
    if exp_ratio < 2.2:
        quality += 0.06
    elif exp_ratio > 2.8:
        quality -= 0.12

    spread_pen = _clamp(
        spread_frac / max(float(getattr(config, "DYNAMIC_MAX_SPREAD_PCT", 0.01) or 0.01), 1e-6),
        0,
        2,
    )
    if spread_pen <= 0.85:
        quality += 0.06

    wall = False
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            wall = bool(getattr(ob_met, "sell_wall_present", False))
            dist = _f(getattr(ob_met, "sell_wall_distance", 99.0), 99.0)
            if imb >= 1.05:
                quality += 0.05
            if wall and dist <= 0.35:
                quality -= 0.15
        except Exception:
            pass

    euphoria = 0.2
    euphoria += 0.35 * _clamp(upper_wick - 0.25, 0, 0.75)
    euphoria += 0.2 * _clamp(exp_ratio - 2.0, 0, 1.5) / 1.5
    euphoria += 0.15 * _clamp(trap_probability, 0, 1)
    if close_pos < 0.55 and c > o:
        euphoria += 0.12
    if wall:
        euphoria += 0.1

    return _clamp(quality), _clamp(euphoria), expansion_strength


def pullback_compression_score(df: pd.DataFrame) -> float:
    """Trend → shallow retrace → continuation (0..1)."""
    if df is None or len(df) < 30:
        return 0.45
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    vol = df["volume"].astype(float) if "volume" in df.columns else None

    swing_hi = _f(high.iloc[-20:].max())
    swing_lo = _f(low.iloc[-20:].min())
    px = _f(close.iloc[-1])
    span = max(swing_hi - swing_lo, 1e-12)
    retrace = (swing_hi - px) / span

    score = 0.5
    if retrace <= 0.25:
        score += 0.25
    elif retrace <= 0.38:
        score += 0.15
    else:
        score -= 0.2

    ret = close.pct_change().iloc[-10:]
    if len(ret) >= 5:
        recent_vol = _f(ret.iloc[-3:].std(), 0)
        prior_vol = _f(ret.iloc[-10:-3].std(), 0)
        if prior_vol > 0 and recent_vol < prior_vol * 0.85:
            score += 0.12

    if vol is not None and len(vol) >= 12:
        v_recent = _f(vol.iloc[-3:].mean(), 0)
        v_prior = _f(vol.iloc[-12:-3].mean(), 0)
        if v_prior > 0 and v_recent < v_prior * 0.9:
            score += 0.08

    if px < _f(low.iloc[-6:-1].min()):
        score -= 0.25

    return _clamp(score)


def liquidity_acceleration_score(ob_met: Any, predictive_pre: Optional[dict]) -> float:
    """Orderbook + predictive liquidity proxies."""
    score = 0.45
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)
    liq = _f(pre.get("liquidity_score"), 0.5)
    score += 0.25 * _clamp(exec_q)
    score += 0.15 * _clamp(liq)
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            bid_v = _f(getattr(ob_met, "total_bid_volume", 0))
            ask_v = _f(getattr(ob_met, "total_ask_volume", 0))
            if imb >= 1.08:
                score += 0.12
            if bid_v > ask_v * 1.1:
                score += 0.08
            if bool(getattr(ob_met, "buy_support_present", False)):
                score += 0.05
            if bool(getattr(ob_met, "sell_wall_present", False)):
                score -= 0.12
        except Exception:
            pass
    return _clamp(score)


def _classify_momentum_state(
    *,
    continuation_score: float,
    euphoria_risk: float,
    expansion_quality: float,
    rv_score: float,
    trend_score: float,
    liquidity_score: float,
) -> str:
    if euphoria_risk >= 0.72 or (expansion_quality < 0.32 and euphoria_risk > 0.55):
        return "EUPHORIC"

    trend_weak = trend_score < 0.38
    liq_weak = liquidity_score < 0.42
    exp_poor = expansion_quality < 0.38
    rv_weak = rv_score < 1.0

    if continuation_score >= 0.56 and euphoria_risk < 0.55 and trend_score >= 0.46:
        return "HEALTHY_RUNNER"
    if continuation_score >= 0.48 and trend_score >= 0.44 and euphoria_risk < 0.50:
        return "EARLY_CONTINUATION"
    if continuation_score >= 0.40 and trend_score >= 0.42 and euphoria_risk < 0.46:
        return "EARLY_CONTINUATION"
    if continuation_score >= 0.40 and euphoria_risk < 0.42:
        return "OVEREXTENDED"

    # COLLAPSING only when multiple deterioration signals align
    if trend_weak and (liq_weak or exp_poor) and (rv_weak or exp_poor):
        return "COLLAPSING"
    if continuation_score < 0.32 and trend_weak and liq_weak:
        return "COLLAPSING"
    return "OVEREXTENDED"


def evaluate_momentum_continuation(
    df_primary: Optional[pd.DataFrame],
    *,
    df_15m: Optional[pd.DataFrame] = None,
    df_1h: Optional[pd.DataFrame] = None,
    df_4h: Optional[pd.DataFrame] = None,
    ob_met: Any = None,
    predictive_pre: Optional[dict[str, Any]] = None,
    spread_frac: float = 0.0,
    pair: str = "",
    timeframe: str = "",
    calibration_profile: str = "live",
) -> dict[str, Any]:
    """
    Full MCE snapshot for dashboard + governance.

    RV uses the primary timeframe series (1h default) vs same-TF historical average.
    """
    if not bool(getattr(config, "MCE_ENABLED", True)):
        return {
            "continuation_score": 0.0,
            "continuation_quality": "disabled",
            "momentum_state": "COLLAPSING",
            "continuation_allow": False,
            "euphoria_risk": 0.0,
            "pullback_quality": 0.0,
            "rv_score": 1.0,
            "expansion_quality": 0.0,
            "liquidity_acceleration": 0.0,
            "trend_alignment": 0.0,
            "pair": pair,
            "enabled": False,
        }

    tf_label = timeframe or str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h")
    df_1h = df_1h if df_1h is not None else df_primary
    df_rv = df_1h if df_1h is not None else df_primary
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    trap = _f(pre.get("trap_probability"))
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)

    rv, rv_diag = relative_volume_score(
        df_rv,
        pair=pair,
        timeframe=tf_label,
        log_diagnostics=bool(pair),
    )
    trend_score, trend_tags = _trend_alignment_score(df_15m, df_1h, df_4h)
    try:
        from core.momentum.trend_score_recalibration import recalibrate_trend_score

        trend_score, _trend_meta = recalibrate_trend_score(
            trend_score, df_1h=df_1h, df_4h=df_4h
        )
    except Exception:
        pass
    exp_q, euphoria, exp_strength = expansion_quality_score(
        df_1h if df_1h is not None else df_primary,
        spread_frac=spread_frac,
        ob_met=ob_met,
        trap_probability=trap,
    )
    pb = pullback_compression_score(df_1h if df_1h is not None else df_primary)
    liq_acc = liquidity_acceleration_score(ob_met, pre)

    profile = str(calibration_profile or "live").lower()
    shadow_profile = profile == "shadow"
    exp_mult = float(getattr(config, "MCE_EXPANSION_PENALTY_MULT", 0.12) or 0.12)
    euph_mult = 0.22
    if shadow_profile:
        exp_mult *= float(getattr(config, "SHADOW_EXPANSION_PENALTY_RELAX", 0.75) or 0.75)
        euph_mult *= float(getattr(config, "SHADOW_EUPHORIA_PENALTY_RELAX", 0.65) or 0.65)

    expansion_penalty = min(0.20, exp_strength * exp_mult)
    euphoria_penalty = min(0.15, euphoria * euph_mult)

    rv_min = float(getattr(config, "MCE_MIN_RV_SCORE", 1.35) or 1.35)
    if shadow_profile:
        rv_min *= float(getattr(config, "SHADOW_MCE_RV_RELAX", 0.88) or 0.88)
    rv_ok = rv >= rv_min or (trend_score >= 0.68 and liq_acc >= 0.58 and exec_q >= 0.65)
    if shadow_profile and not rv_ok:
        rv_ok = rv >= rv_min * 0.92 or (trend_score >= 0.62 and liq_acc >= 0.52 and exec_q >= 0.58)
    elif not shadow_profile and not rv_ok:
        rv_relax = float(getattr(config, "MCE_LIVE_RV_RELAX_MULT", 0.72) or 0.72)
        trend_bp = float(getattr(config, "MCE_LIVE_RV_TREND_BYPASS", 0.55) or 0.55)
        liq_bp = float(getattr(config, "MCE_LIVE_RV_LIQ_BYPASS", 0.50) or 0.50)
        exec_bp = float(getattr(config, "MCE_LIVE_RV_EXEC_BYPASS", 0.55) or 0.55)
        rv_ok = (
            rv >= rv_min * rv_relax
            or (trend_score >= trend_bp and liq_acc >= liq_bp and exec_q >= exec_bp)
        )

    rv_norm = _clamp((rv - 0.85) / 2.5)
    if shadow_profile:
        raw = (
            0.18 * rv_norm
            + 0.28 * trend_score
            + 0.20 * exp_q
            + 0.12 * pb
            + 0.22 * liq_acc
            + 0.10 * _clamp(exec_q)
            - expansion_penalty
            - euphoria_penalty
        )
    else:
        raw = (
            0.22 * rv_norm
            + 0.24 * trend_score
            + 0.22 * exp_q
            + 0.16 * pb
            + 0.16 * liq_acc
            - expansion_penalty
            - euphoria_penalty
        )
    cont_score = _clamp(raw)

    state = _classify_momentum_state(
        continuation_score=cont_score,
        euphoria_risk=euphoria,
        expansion_quality=exp_q,
        rv_score=rv,
        trend_score=trend_score,
        liquidity_score=liq_acc,
    )
    extension_meta: dict[str, Any] = {}
    try:
        from core.momentum.overextension_refinement import refine_momentum_state

        extension_meta = refine_momentum_state(
            state,
            continuation_score=cont_score,
            euphoria_risk=euphoria,
            expansion_quality=exp_q,
            trend_score=trend_score,
            rv_score=rv,
            liquidity_score=liq_acc,
        )
        state = str(extension_meta.get("momentum_state") or state)
    except Exception:
        extension_meta = {}

    spread_max = float(getattr(config, "MCE_MAX_SPREAD_FRAC", 0.012) or 0.012)
    trap_max = float(getattr(config, "MCE_MAX_TRAP_FOR_ALLOW", 0.55) or 0.55)
    if shadow_profile:
        min_cont = float(getattr(config, "SHADOW_CONTINUATION_THRESHOLD", 0.42) or 0.42)
    else:
        min_cont = float(
            getattr(config, "LIVE_CONTINUATION_THRESHOLD", 0.42)
            or getattr(config, "MCE_MIN_CONTINUATION_SCORE", 0.42)
            or 0.42
        )
    max_euph = float(getattr(config, "MCE_MAX_EUPHORIA_FOR_ALLOW", 0.58) or 0.58)
    min_exp_q = float(getattr(config, "MCE_MIN_EXPANSION_QUALITY", 0.40) or 0.40)
    if shadow_profile:
        max_euph = float(getattr(config, "SHADOW_MCE_MAX_EUPHORIA", 0.62) or 0.62)
        trap_max = float(getattr(config, "SHADOW_MCE_MAX_TRAP", 0.58) or 0.58)
        min_exp_q = float(getattr(config, "SHADOW_MCE_MIN_EXPANSION_QUALITY", 0.34) or 0.34)

    allow = (
        cont_score >= min_cont
        and euphoria < max_euph
        and exp_q >= min_exp_q
        and trap < trap_max
        and float(spread_frac or 0) <= spread_max
        and state not in ("EUPHORIC",)
        and state != "COLLAPSING"
        and rv_ok
        and bool(pre.get("allow_entry", True))
    )

    soft_min = float(getattr(config, "MCE_OVEREXTENDED_SOFT_MIN_CONT", 0.38) or 0.38)
    if (
        not allow
        and not shadow_profile
        and bool(getattr(config, "MCE_OVEREXTENDED_SOFT_ALLOW_ENABLED", True))
        and str(extension_meta.get("extension_class") or "") in (
            "HEALTHY_TREND_EXTENSION",
            "EARLY_OVEREXTENSION",
        )
        and cont_score >= soft_min
        and trap < trap_max
        and euphoria < max_euph
        and exp_q >= min_exp_q * 0.90
        and bool(pre.get("allow_entry", True))
    ):
        allow = True
        state = str(extension_meta.get("momentum_state") or state)

    if exp_q < 0.28 and trap >= 0.58 and not shadow_profile:
        allow = False
        state = "EUPHORIC"
    elif shadow_profile and exp_q < 0.22 and trap >= 0.62:
        allow = False
        state = "EUPHORIC"

    quality_label = (
        "strong" if cont_score >= 0.75 else ("moderate" if cont_score >= 0.55 else "weak")
    )

    out = {
        "continuation_score": round(cont_score, 4),
        "continuation_quality": quality_label,
        "momentum_state": state,
        "continuation_allow": bool(allow),
        "euphoria_risk": round(euphoria, 4),
        "pullback_quality": round(pb, 4),
        "rv_score": round(rv, 4),
        "expansion_quality": round(exp_q, 4),
        "liquidity_acceleration": round(liq_acc, 4),
        "trend_alignment": round(trend_score, 4),
        "expansion_penalty": round(-expansion_penalty, 4),
        "euphoria_penalty": round(-euphoria_penalty, 4),
        "rv_norm": round(rv_norm, 4),
        "rv_diagnostics": rv_diag,
        "trend_tags": trend_tags[:8],
        "extension_class": str(extension_meta.get("extension_class") or ""),
        "extension_penalty_mult": _f(extension_meta.get("extension_penalty_mult"), 1.0),
        "pair": pair,
        "enabled": True,
        "calibration_profile": profile,
        "threshold_used": round(min_cont, 4),
    }

    if shadow_profile and pair:
        log.info(
            "[SHADOW_THRESHOLD] pair=%s cont=%.3f thr=%.3f euph_pen=%.3f exp_pen=%.3f "
            "euph=%.3f allow=%s state=%s",
            pair,
            cont_score,
            min_cont,
            -euphoria_penalty,
            -expansion_penalty,
            euphoria,
            allow,
            state,
        )

    if pair and bool(getattr(config, "MCE_LOG_BREAKDOWN", True)) and not shadow_profile:
        log.info(
            "[MCE_BREAKDOWN] pair=%s rv_score=%.2f trend_score=%.2f pullback_score=%.2f "
            "expansion_quality=%.2f expansion_penalty=%.2f euphoria_penalty=%.2f "
            "liquidity_score=%.2f final_continuation=%.2f state=%s allow=%s",
            pair,
            rv,
            trend_score,
            pb,
            exp_q,
            -expansion_penalty,
            -euphoria_penalty,
            liq_acc,
            cont_score,
            state,
            allow,
        )
    elif pair and bool(getattr(config, "MCE_LOG_EVALUATIONS", True)):
        log.info(
            "[MCE] %s state=%s cont=%.3f rv=%.2f exp=%.2f euph=%.2f allow=%s",
            pair,
            state,
            cont_score,
            rv,
            exp_q,
            euphoria,
            allow,
        )
    return out
