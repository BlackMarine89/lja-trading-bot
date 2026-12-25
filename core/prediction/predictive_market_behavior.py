"""
Predictive market-behavior assessment — runs BEFORE final entry approval.

All outputs are deterministic functions of:
  OHLCV tails, orderbook metrics, regime detail, optional Signal (TP/SL distances).

This is NOT autonomous ML trading; it gates / re-weights entries using observable structure.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

import numpy as np
import pandas as pd

import config
from core.analysis.orderbook_analyzer import MAX_SPREAD_PCT, OrderbookMetrics
from core.analysis.regime_detector import RegimeDetail

log = logging.getLogger(__name__)


def _pair_base_symbol(pair: str) -> str:
    p = str(pair or "").upper().replace("/", "")
    for suf in ("IDR", "USDT", "BUSD", "USDC"):
        if p.endswith(suf) and len(p) > len(suf):
            return p[: -len(suf)]
    return p


def _is_meme_volatile_pair(pair: str) -> bool:
    bases = getattr(
        config,
        "VOLATILE_MEME_BASE_SYMBOLS",
        ("DOGE", "XRP", "TRX"),
    )
    if isinstance(bases, str):
        bases = tuple(x.strip() for x in bases.split(",") if x.strip())
    return _pair_base_symbol(pair) in tuple(bases)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _atr_pct_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev).abs(),
            (df["low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(span=period, adjust=False).mean()
    return atr / df["close"].replace(0, np.nan)


def _candle_trap_score(df: pd.DataFrame) -> float:
    """High wick / small body on last bar → fake breakout / exhaustion risk."""
    if df is None or len(df) < 3:
        return 0.35
    last = df.iloc[-1]
    o, h, l, c = _f(last["open"]), _f(last["high"]), _f(last["low"]), _f(last["close"])
    rng = max(h - l, 1e-12)
    body = abs(c - o) / rng
    upper_wick = (h - max(o, c)) / rng
    lower_wick = (min(o, c) - l) / rng
    wick_score = max(upper_wick, lower_wick)
    # Large wicks, small body → trap-like
    return _clamp01(0.55 * wick_score + 0.45 * (1.0 - body))


def _momentum_persistence(df: pd.DataFrame) -> float:
    """ROC short vs long — impulse decay proxy."""
    if df is None or len(df) < 20:
        return 0.5
    cl = df["close"].astype(float)
    r5 = (cl.iloc[-1] - cl.iloc[-6]) / max(abs(cl.iloc[-6]), 1e-9)
    r15 = (cl.iloc[-1] - cl.iloc[-16]) / max(abs(cl.iloc[-16]), 1e-9)
    if r5 > 0 and r5 > r15 * 0.85:
        return _clamp01(0.55 + 15.0 * min(r5, 0.04))
    if r5 < 0 and r15 > 0:
        return _clamp01(0.25)
    return _clamp01(0.45 + 8.0 * r5)


def _exhaustion_probability(df: pd.DataFrame, rsi_val: float) -> float:
    if df is None or len(df) < 22:
        return _clamp01((rsi_val - 45) / 40.0)
    hi20 = float(df["high"].iloc[-21:-1].max())
    cl = _f(df["close"].iloc[-1])
    dist = (hi20 - cl) / max(hi20, 1e-9) if hi20 > 0 else 0.0
    near_high = 1.0 - _clamp01(dist * 80.0)  # near 0 when far below high
    rsi_ex = _clamp01((rsi_val - 58) / 22.0)
    return _clamp01(0.55 * rsi_ex + 0.45 * near_high)


def _reversal_probability(df: pd.DataFrame, rsi_now: float, rsi_prev: float) -> float:
    if df is None or len(df) < 4:
        return 0.25
    b0 = df.iloc[-1]
    b1 = df.iloc[-2]
    bear_flip = _f(b0["close"]) < _f(b0["open"]) and _f(b1["close"]) > _f(b1["open"])
    rsi_drop = max(0.0, rsi_prev - rsi_now) / 30.0
    return _clamp01(0.35 * float(bear_flip) + 0.4 * rsi_drop + 0.25 * 0.3)


def _volatility_expansion_probability(df: pd.DataFrame) -> float:
    s = _atr_pct_series(df, 14).dropna()
    if len(s) < 30:
        return 0.4
    cur = _f(s.iloc[-1])
    med = _f(s.iloc[-60:].median())
    if med <= 0:
        return 0.4
    ratio = cur / med
    return _clamp01(0.2 + 0.5 * min(ratio, 2.5) / 2.5)


def _microstructure_scores(ob: OrderbookMetrics) -> dict[str, float]:
    max_sp = MAX_SPREAD_PCT() * 100
    sp = _f(ob.spread_pct)
    spread_ratio = sp / max(max_sp, 1e-9)
    spread_expansion_risk = _clamp01((spread_ratio - 0.35) / 0.85)

    bid_quote = _f(ob.best_bid_volume) * _f(ob.best_bid)
    min_bid = float(getattr(config, "OB_MIN_BID_VOL_QUOTE", 300_000) or 300_000)
    thin = _clamp01(1.0 - min(bid_quote / max(min_bid * 2.5, 1.0), 1.0))

    imb = _f(ob.imbalance_ratio, 1.0)
    ask_pressure = _clamp01(max(0.0, (1.3 - imb) / 1.3))

    wall = 0.35 if ob.sell_wall_present else 0.0
    liquidity_trap = _clamp01(0.45 * thin + 0.35 * ask_pressure + 0.2 * wall)

    # Execution quality: tight spread + depth + not too imbalanced against buyers
    exec_q = _clamp01(
        1.0
        - 0.45 * _clamp01(spread_ratio)
        - 0.25 * thin
        - 0.15 * ask_pressure
        - 0.15 * wall
    )
    return {
        "spread_expansion_risk": spread_expansion_risk,
        "liquidity_trap_probability": liquidity_trap,
        "execution_quality_prediction": exec_q,
        "slippage_probability": _clamp01(0.55 * thin + 0.45 * spread_expansion_risk),
    }


def _regime_persistence(rd: Optional[RegimeDetail]) -> dict[str, float]:
    if rd is None:
        return {
            "regime_continuation_probability": 0.5,
            "regime_transition_probability": 0.35,
            "chop_risk": 0.4,
            "trend_exhaustion_risk": 0.35,
        }
    strength = _clamp01(_f(rd.regime_strength) / 100.0)
    persist = 1.0 if rd.trend_persistence else 0.55
    cont = _clamp01(0.55 * strength + 0.45 * persist * _f(rd.confidence))
    td = str(getattr(rd, "trend_direction", "flat") or "flat").lower()
    if td == "down":
        cont = _clamp01(cont * 0.35)
        exh = _clamp01(0.55 + 0.25 * strength)
    elif td == "up":
        cont = _clamp01(min(1.0, cont * 1.06))
        exh = _clamp01(
            0.35 * (1.0 - strength)
            + 0.35 * max(0.0, _f(rd.atr_pct) - 0.02) * 12.0
            + 0.3 * (1.0 - _f(rd.continuation_quality))
        )
    else:
        exh = _clamp01(
            0.35 * (1.0 - strength)
            + 0.35 * max(0.0, _f(rd.atr_pct) - 0.02) * 12.0
            + 0.3 * (1.0 - _f(rd.continuation_quality))
        )
    adx_n = _clamp01(_f(rd.adx) / 45.0)
    chop = _clamp01(1.0 - 0.55 * adx_n - 0.25 * strength)
    trans = _clamp01(0.25 + 0.45 * chop + 0.3 * (1.0 - persist))
    return {
        "regime_continuation_probability": cont,
        "regime_transition_probability": trans,
        "chop_risk": chop,
        "trend_exhaustion_risk": _clamp01(exh),
    }


def _market_stress(btc_bias: str, atr_pct: float, rd: Optional[RegimeDetail]) -> float:
    bear = 1.0 if str(btc_bias).lower() == "bearish" else 0.0
    vol = _clamp01(_f(rd.atr_pct if rd else atr_pct) * 25.0)
    return _clamp01(0.45 * bear + 0.55 * vol)


def _exit_and_efficiency(signal: Any, df: pd.DataFrame, cur: float) -> dict[str, float]:
    out = {
        "tp_reach_probability": 0.55,
        "trailing_survivability": 0.5,
        "reversal_before_tp_probability": 0.35,
        "expected_reward_efficiency": 0.5,
        "expected_stagnation_probability": 0.4,
        "capital_efficiency_score": 0.5,
    }
    if signal is None or df is None or len(df) < 5:
        return out
    entry = _f(getattr(signal, "entry", 0) or cur)
    tp = _f(getattr(signal, "take_profit", 0))
    sl = _f(getattr(signal, "stop_loss", 0))
    atr_pct_series = _atr_pct_series(df)
    atr = _f(df["close"].iloc[-1]) * _f(atr_pct_series.iloc[-1])
    if entry <= 0 or atr <= 0:
        return out
    reward = max(tp - entry, 0) / max(atr, 1e-9)
    risk = max(entry - sl, 0) / max(atr, 1e-9)
    rr = reward / max(risk, 0.25)
    tp_prob = _clamp01(0.35 + 0.12 * min(rr, 4.0))
    rev_before = _clamp01(0.5 - 0.08 * min(rr, 3.0))
    atr_pct = atr / entry
    stagn = _clamp01(0.6 - 0.15 * min(rr, 3.0) + 0.25 * max(0.0, 0.015 - atr_pct) * 40.0)
    cap_eff = _clamp01(0.25 + 0.45 * min(rr / 3.0, 1.0) + 0.3 * (1.0 - stagn))
    trail_surv = _clamp01(0.4 + 0.15 * min(rr, 3.5))
    out.update(
        {
            "tp_reach_probability": tp_prob,
            "trailing_survivability": trail_surv,
            "reversal_before_tp_probability": rev_before,
            "expected_reward_efficiency": _clamp01(min(rr / 4.0, 1.0)),
            "expected_stagnation_probability": stagn,
            "capital_efficiency_score": cap_eff,
        }
    )
    return out


def _breakout_failure_probability(
    df: pd.DataFrame, vol_ratio: float, candle_trap: float
) -> float:
    vr = _clamp01(1.0 - min(vol_ratio, 2.0) / 2.0)  # low volume → failure risk
    return _clamp01(0.45 * candle_trap + 0.35 * vr + 0.2 * _candle_trap_score(df))


def _stablecoin_predictive_bypass(pair: str, phase: str) -> Optional[dict[str, Any]]:
    """Stablecoin FX — skip momentum/trap scoring; spread checked elsewhere."""
    try:
        from core.analysis.asset_classifier import STABLECOIN_FX, classify_pair

        if classify_pair(pair).asset_class != STABLECOIN_FX:
            return None
    except Exception:
        return None
    return {
        "pair": pair,
        "phase": phase,
        "asset_class": STABLECOIN_FX,
        "strategy_mode": "stablecoin_fx",
        "predictive_confidence": 0.62,
        "combined_entry_confidence": 0.62,
        "continuation_probability": 0.35,
        "trap_probability": 0.12,
        "allow_entry": True,
        "hard_veto": False,
        "hard_veto_reason": "",
        "direction_bias": "fx_neutral",
        "warnings": ["STABLECOIN_MODE"],
    }


def assess_predictive_market_behavior(
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    rd: Optional[RegimeDetail],
    ob: OrderbookMetrics,
    ticker: dict[str, Any],
    btc_bias: str,
    signal: Optional[Any] = None,
    *,
    phase: str = "full",
    equity_quote: float = 0.0,
) -> dict[str, Any]:
    """
    ``phase``:
      - ``pre_signal`` — microstructure + regime stress only (no Signal).
      - ``full`` — includes exit / capital efficiency when ``signal`` is set.
    """
    sc = _stablecoin_predictive_bypass(pair, phase)
    if sc is not None:
        log.info("[PREDICTIVE] pair=%s phase=%s STABLECOIN_FX bypass (no trend/trap scoring)", pair, phase)
        return sc

    if not bool(getattr(config, "PREDICTIVE_LAYER_ENABLED", True)):
        return {
            "predictive_confidence": 1.0,
            "combined_entry_confidence": 1.0,
            "allow_entry": True,
            "hard_veto": False,
            "hard_veto_reason": "",
            "phase": phase,
        }

    core = compute_predictive_core(
        pair, df_primary, df_trend, rd, ob, ticker, btc_bias,
    )
    return _finalize_predictive_phase(
        core,
        pair=pair,
        df_primary=df_primary,
        rd=rd,
        ob=ob,
        signal=signal,
        phase=phase,
    )


def compute_predictive_core(
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    rd: Optional[RegimeDetail],
    ob: OrderbookMetrics,
    ticker: dict[str, Any],
    btc_bias: str,
) -> dict[str, Any]:
    """Shared indicator / microstructure computation (single pass)."""
    from core.analysis.directional_validation import assess_directional_long_risk
    from core.analysis.pair_personality_baselines import (
        apply_trap_floor,
        personality_continuation_multiplier,
    )

    df = df_primary
    last = df.iloc[-1] if df is not None and len(df) else None
    close_u = _f(last["close"]) if last is not None else _f(ticker.get("last"))

    def _rsi(s: pd.Series, n: int = 14) -> pd.Series:
        d = s.diff()
        up = d.clip(lower=0.0)
        down = (-d).clip(lower=0.0)
        ma_u = up.ewm(span=n, adjust=False).mean()
        ma_d = down.ewm(span=n, adjust=False).mean()
        rs = ma_u / ma_d.replace(0, np.nan)
        return 100.0 - (100.0 / (1.0 + rs))

    rsi_s = _rsi(df["close"].astype(float), 14) if df is not None else pd.Series([50.0])
    rsi_val = _f(rsi_s.iloc[-1], 50.0)
    rsi_prev = _f(rsi_s.iloc[-2], rsi_val) if len(rsi_s) > 2 else rsi_val

    vol_ratio = 1.0
    if df is not None and "volume" in df.columns and len(df) > 21:
        vol_now = _f(df["volume"].iloc[-1])
        vol_avg = _f(df["volume"].iloc[-21:-1].mean())
        vol_ratio = vol_now / max(vol_avg, 1.0)

    micro = (
        _microstructure_scores(ob)
        if ob is not None and getattr(ob, "valid", False)
        else {
            "spread_expansion_risk": 0.55,
            "liquidity_trap_probability": 0.55,
            "execution_quality_prediction": 0.45,
            "slippage_probability": 0.55,
        }
    )

    regime_p = _regime_persistence(rd)
    mom = _momentum_persistence(df)
    candle_trap = _candle_trap_score(df)
    br_fail = _breakout_failure_probability(df, vol_ratio, candle_trap)
    exh = _exhaustion_probability(df, rsi_val)
    rev = _reversal_probability(df, rsi_val, rsi_prev)
    vol_exp = _volatility_expansion_probability(df)
    stress = _market_stress(btc_bias, _f(rd.atr_pct if rd else 0.02), rd)

    from core.prediction.pair_personality import personality_multipliers

    pm = personality_multipliers(pair)
    br_fail = _clamp01(br_fail * pm["trap_bias"])
    mom = _clamp01(mom * pm["continuation_bias"])

    continuation = _clamp01(
        0.34 * regime_p["regime_continuation_probability"]
        + 0.28 * mom
        + 0.18 * (1.0 - br_fail)
        + 0.12 * (1.0 - exh)
        + 0.08 * max(0.0, _f(rd.continuation_quality if rd else 0.5))
    )

    trap = _clamp01(
        0.28 * br_fail
        + 0.26 * micro["liquidity_trap_probability"]
        + 0.18 * candle_trap
        + 0.14 * micro["spread_expansion_risk"]
        + 0.14 * rev
    )
    trap = apply_trap_floor(pair, trap)

    directional = assess_directional_long_risk(rd, btc_bias=btc_bias)
    trap = _clamp01(trap + float(directional.get("trap_boost", 0) or 0))
    continuation = _clamp01(
        continuation - float(directional.get("continuation_suppression", 0) or 0)
    )
    continuation *= personality_continuation_multiplier(pair)

    predictive_confidence = _clamp01(
        0.26 * continuation
        + 0.24 * micro["execution_quality_prediction"]
        + 0.18 * (1.0 - trap)
        + 0.12 * (1.0 - exh)
        + 0.10 * (1.0 - rev)
        + 0.06 * (1.0 - stress)
        + 0.04 * (1.0 - vol_exp)
    )

    return {
        "pair": pair,
        "df_primary": df_primary,
        "close_u": close_u,
        "micro": micro,
        "regime_p": regime_p,
        "mom": mom,
        "br_fail": br_fail,
        "exh": exh,
        "rev": rev,
        "vol_exp": vol_exp,
        "stress": stress,
        "continuation": continuation,
        "trap": trap,
        "directional": directional,
        "predictive_confidence": predictive_confidence,
        "rd": rd,
    }


def _finalize_predictive_phase(
    core: dict[str, Any],
    *,
    pair: str,
    df_primary: pd.DataFrame,
    rd: Optional[RegimeDetail],
    ob: OrderbookMetrics,
    signal: Optional[Any] = None,
    phase: str = "full",
) -> dict[str, Any]:
    """Apply phase-specific gates and build output dict from shared core."""
    from core.analysis.directional_validation import apply_directional_to_confidence

    micro = core["micro"]
    regime_p = core["regime_p"]
    directional = core["directional"]
    continuation = core["continuation"]
    trap = core["trap"]
    br_fail = core["br_fail"]
    exh = core["exh"]
    rev = core["rev"]
    vol_exp = core["vol_exp"]
    stress = core["stress"]
    mom = core["mom"]
    predictive_confidence = core["predictive_confidence"]
    close_u = core["close_u"]
    df = df_primary

    exit_b = (
        _exit_and_efficiency(signal, df, close_u)
        if phase == "full" and signal is not None
        else {}
    )

    if exit_b:
        predictive_confidence = _clamp01(
            0.82 * predictive_confidence
            + 0.09 * exit_b["tp_reach_probability"]
            + 0.09 * exit_b["capital_efficiency_score"]
        )

    max_sp = MAX_SPREAD_PCT() * 100
    hard_veto = False
    hard_reason = ""
    if ob is not None and getattr(ob, "valid", False):
        if micro["execution_quality_prediction"] < float(
            getattr(config, "PREDICTIVE_HARD_VETO_EXEC_QUALITY", 0.14) or 0.14
        ):
            hard_veto = True
            hard_reason = "exec_quality_critical"
        elif micro["liquidity_trap_probability"] > float(
            getattr(config, "PREDICTIVE_HARD_VETO_TRAP", 0.72) or 0.72
        ):
            hard_veto = True
            hard_reason = "liquidity_trap_critical"
        elif _f(ob.spread_pct) > max_sp * float(
            getattr(config, "PREDICTIVE_PRE_SPREAD_FRAC", 0.92) or 0.92
        ):
            hard_veto = True
            hard_reason = "spread_near_hard_limit"
    elif phase == "pre_signal":
        pass

    liq_trap = _f(micro.get("liquidity_trap_probability"))
    exec_q_pre = _f(micro["execution_quality_prediction"])
    liq_unstable = liq_trap > 0.52 or exec_q_pre < 0.38

    if (
        not hard_veto
        and bool(getattr(config, "PREDICTIVE_AGGRESSIVE_VETO_ENABLED", True))
        and ob is not None
        and getattr(ob, "valid", False)
    ):
        atr_hot = _f(rd.atr_pct if rd else 0) >= float(
            getattr(config, "PREDICTIVE_VETO_HIGH_ATR_FRAC", 0.028) or 0.028
        )
        wall_close = bool(ob.sell_wall_present) and _f(
            getattr(ob, "sell_wall_distance", 99.0) or 99.0
        ) <= float(getattr(config, "PREDICTIVE_VETO_WALL_MAX_PCT", 0.5) or 0.5)
        spread_hot = micro["spread_expansion_risk"] >= float(
            getattr(config, "PREDICTIVE_VETO_SPREAD_EXP_RISK", 0.72) or 0.72
        )
        meme_trap_thresh = float(getattr(config, "MEME_TRAP_HARD_VETO_ABOVE", 0.70) or 0.70)
        meme_exec_max = float(getattr(config, "MEME_TRAP_HARD_EXEC_Q_MAX", 0.45) or 0.45)
        meme_spread_min = float(getattr(config, "MEME_TRAP_SPREAD_RISK_MIN", 0.65) or 0.65)
        spread_stress = _f(micro.get("spread_expansion_risk")) >= meme_spread_min
        if (
            _is_meme_volatile_pair(pair)
            and trap > meme_trap_thresh
            and exec_q_pre < meme_exec_max
            and spread_stress
            and liq_unstable
        ):
            hard_veto = True
            hard_reason = hard_reason or "meme_trap_volatile"
        elif atr_hot and micro["execution_quality_prediction"] < float(
            getattr(config, "PREDICTIVE_VETO_ATR_EXEC_Q_MAX", 0.35) or 0.35
        ):
            hard_veto = True
            hard_reason = hard_reason or "high_atr_poor_exec"
        elif wall_close and spread_hot:
            hard_veto = True
            hard_reason = hard_reason or "wall_and_spread_stress"

    w_sig = float(getattr(config, "PREDICTIVE_WEIGHT_SIGNAL", 0.46) or 0.46)
    w_sig = max(0.2, min(0.8, w_sig))
    w_pred = 1.0 - w_sig
    sig_score = _f(getattr(signal, "final_score", None), 0.55) if signal is not None else predictive_confidence
    combined = _clamp01(w_sig * sig_score + w_pred * predictive_confidence)
    combined = apply_directional_to_confidence(combined, directional)

    trap_soft = float(getattr(config, "PREDICTIVE_TRAP_SOFT_THRESHOLD", 0.45) or 0.45)
    try:
        from core.ml.online_learning_feedback import trap_soft_threshold_adjustment

        trap_soft += float(trap_soft_threshold_adjustment())
    except Exception:
        pass
    trap_soft = float(max(0.38, min(0.58, trap_soft)))
    trap_veto = float(getattr(config, "PREDICTIVE_TRAP_HARD_VETO", 0.52) or 0.52)
    try:
        from core.ops.overnight_safety import overnight_trap_veto_threshold

        trap_veto = overnight_trap_veto_threshold(trap_veto, pair)
    except Exception:
        pass
    trap_abs = float(getattr(config, "PREDICTIVE_TRAP_ABSOLUTE_VETO", 0.65) or 0.65)
    if _is_meme_volatile_pair(pair):
        trap_veto -= 0.04
        trap_abs -= 0.05
    from core.analysis.asset_classifier import classify_pair, MEME_COIN

    if classify_pair(pair).asset_class == MEME_COIN:
        trap_veto -= 0.03
        trap_abs -= 0.04
    trap_penalty = 0.0
    if trap > trap_soft:
        mult = float(getattr(config, "PREDICTIVE_TRAP_SOFT_CONF_MULT", 0.70) or 0.70)
        combined = _clamp01(combined * mult)
        trap_penalty = max(trap_penalty, min(0.08, (trap - trap_soft) * 0.2))
    trap_hard_min = float(getattr(config, "PREDICTIVE_TRAP_HARD_VETO_MIN", 0.70) or 0.70)
    if trap >= trap_abs:
        hard_veto = True
        hard_reason = hard_reason or "trap_absolute_veto"
    elif trap >= trap_hard_min:
        hard_veto = True
        hard_reason = hard_reason or "trap_probability_high"
    elif trap >= trap_veto:
        trap_penalty = max(
            trap_penalty,
            min(0.14, (trap - trap_veto + 0.02) * float(getattr(config, "PREDICTIVE_TRAP_EDGE_PENALTY_MULT", 0.35) or 0.35)),
        )
    trap_borderline_block = False

    if directional.get("hard_block_long"):
        if bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
            bear_pen = float(
                getattr(config, "ADAPTIVE_BEARISH_LONG_CONF_PENALTY", 0.12) or 0.12
            )
            combined = _clamp01(combined * (1.0 - bear_pen))
            trap_penalty = max(trap_penalty, bear_pen * 0.5)
        else:
            hard_veto = True
            hard_reason = hard_reason or "bearish_trend_long_block"

    min_c = float(getattr(config, "PREDICTIVE_MIN_COMBINED_CONFIDENCE", 0.48) or 0.48)
    min_pred_only = float(getattr(config, "PREDICTIVE_MIN_RAW_CONFIDENCE", 0.38) or 0.38)

    allow_entry = (
        combined >= min_c
        and predictive_confidence >= min_pred_only
        and not hard_veto
        and not trap_borderline_block
    )
    if trap_borderline_block:
        hard_reason = hard_reason or "trap_borderline_reject"
    if phase == "full" and signal is not None and exit_b:
        if exit_b.get("tp_reach_probability", 0.5) < float(
            getattr(config, "PREDICTIVE_MIN_TP_REACH", 0.36) or 0.36
        ) and exit_b.get("expected_stagnation_probability", 0) > float(
            getattr(config, "PREDICTIVE_MAX_STAGNATION", 0.72) or 0.72
        ):
            allow_entry = False
            hard_reason = hard_reason or "tp_unlikely_stagnant"

    out: dict[str, Any] = {
        "pair": pair,
        "phase": phase,
        "predictive_confidence": round(predictive_confidence, 4),
        "continuation_probability": round(continuation, 4),
        "breakout_failure_probability": round(br_fail, 4),
        "liquidity_trap_probability": round(micro["liquidity_trap_probability"], 4),
        "spread_expansion_risk": round(micro["spread_expansion_risk"], 4),
        "exhaustion_probability": round(exh, 4),
        "reversal_probability": round(rev, 4),
        "momentum_persistence": round(mom, 4),
        "volatility_expansion_probability": round(vol_exp, 4),
        "market_stress": round(stress, 4),
        "execution_quality_prediction": round(micro["execution_quality_prediction"], 4),
        "slippage_probability": round(micro["slippage_probability"], 4),
        "trap_probability": round(trap, 4),
        "regime_continuation_probability": round(
            regime_p["regime_continuation_probability"], 4
        ),
        "regime_transition_probability": round(regime_p["regime_transition_probability"], 4),
        "chop_risk": round(regime_p["chop_risk"], 4),
        "trend_exhaustion_risk": round(regime_p["trend_exhaustion_risk"], 4),
        "combined_entry_confidence": round(combined, 4),
        "signal_final_score": round(sig_score, 4) if signal is not None else None,
        "allow_entry": bool(allow_entry),
        "hard_veto": bool(hard_veto),
        "hard_veto_reason": hard_reason,
        "direction_bias": str(directional.get("direction_bias", "neutral")),
        "trend_direction": str(getattr(rd, "trend_direction", "flat") if rd else "flat"),
        "direction_warnings": list(directional.get("warnings") or []),
        "trap_veto_threshold": round(trap_veto, 3),
        "trap_penalty": round(trap_penalty, 4),
        "liquidity_unstable": bool(liq_unstable),
        "suppression_reason": hard_reason if hard_veto else (f"trap_penalty={trap_penalty:.2f}" if trap_penalty > 0 else ""),
    }
    out.update({f"exit_{k}": round(v, 4) for k, v in exit_b.items()})

    exec_q = float(micro["execution_quality_prediction"])
    if exec_q < float(getattr(config, "PREDICTIVE_LOW_EXEC_Q_THRESHOLD", 0.32) or 0.32):
        combined = _clamp01(
            combined * float(getattr(config, "PREDICTIVE_LOW_EXEC_Q_MULT", 0.82) or 0.82)
        )
        out["combined_entry_confidence"] = round(combined, 4)

    log.info(
        "[PREDICTIVE] pair=%s phase=%s conf=%.3f combined=%.3f allow=%s veto=%s trap=%.2f exec_q=%.2f",
        pair,
        phase,
        predictive_confidence,
        combined,
        allow_entry,
        hard_veto,
        trap,
        micro["execution_quality_prediction"],
    )
    try:
        from core.intelligence.consensus_engine import apply_consensus_veto_policy

        out = apply_consensus_veto_policy(out)
    except Exception:
        pass
    return out


def predictive_evaluate(
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    rd: Optional[RegimeDetail],
    ob: OrderbookMetrics,
    ticker: dict[str, Any],
    btc_bias: str,
    *,
    equity_quote: float = 0.0,
) -> dict[str, Any]:
    """
    Single-pass predictive: compute core once, return pre + core for later full finalize.
    """
    sc = _stablecoin_predictive_bypass(pair, "pre_signal")
    if sc is not None:
        return {"pre": sc, "core": None, "full": sc}
    if not bool(getattr(config, "PREDICTIVE_LAYER_ENABLED", True)):
        default = {
            "predictive_confidence": 1.0,
            "combined_entry_confidence": 1.0,
            "allow_entry": True,
            "hard_veto": False,
            "hard_veto_reason": "",
            "phase": "pre_signal",
        }
        return {"pre": default, "core": None, "full": default}
    core = compute_predictive_core(pair, df_primary, df_trend, rd, ob, ticker, btc_bias)
    pre = _finalize_predictive_phase(
        core, pair=pair, df_primary=df_primary, rd=rd, ob=ob, signal=None, phase="pre_signal",
    )
    return {"pre": pre, "core": core}


def predictive_finalize_full(
    core: dict[str, Any] | None,
    *,
    pair: str,
    df_primary: pd.DataFrame,
    rd: Optional[RegimeDetail],
    ob: OrderbookMetrics,
    signal: Any,
) -> dict[str, Any]:
    """Finalize full-phase predictive from cached core (no indicator recompute)."""
    if core is None:
        return {}
    return _finalize_predictive_phase(
        core,
        pair=pair,
        df_primary=df_primary,
        rd=rd,
        ob=ob,
        signal=signal,
        phase="full",
    )
