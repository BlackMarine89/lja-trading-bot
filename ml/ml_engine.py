"""
ml_engine.py — Adaptive ML Confidence Engine  (PATCHED: Swing AI)
──────────────────────────────────────────────────────────────────
Architecture:
  Indicators → Feature Extraction → AI Confidence → Weighted Decision

Key improvements:
  • Weighted scoring across all signal components
  • Adaptive weight calibration from trade outcomes
  • Feature snapshot storage for every evaluated setup
  • Trade quality analytics (MAE, MFE, hold quality)
  • AI market memory (recent effectiveness context)
  • Structured [AI SCORE] logging
"""

from __future__ import annotations
import json
import logging
import os
import time
from dataclasses import dataclass, asdict, field
from typing import Any, Optional

import csv
import sqlite3
from collections import Counter

log = logging.getLogger("ml_engine")

_DATA_DIR             = "data"
_SNAPSHOT_FILE        = os.path.join(_DATA_DIR, "ml_feature_snapshots.jsonl")
_WEIGHTS_FILE         = os.path.join(_DATA_DIR, "ml_adaptive_weights.json")
_MARKET_MEMORY_FILE   = os.path.join(_DATA_DIR, "ml_market_memory.json")
_SQLITE_DB = os.path.join(_DATA_DIR, "ml_learning.sqlite3")


def _sqlite_append_snapshot(row: dict[str, Any]) -> None:
    """Thin mirror of snapshots for local SQL tooling (single table, INSERT only)."""
    try:
        import config as cfg

        if not getattr(cfg, "ENABLE_ML_SQLITE_MIRROR", False):
            return
    except Exception:
        return
    os.makedirs(_DATA_DIR, exist_ok=True)
    con = sqlite3.connect(_SQLITE_DB)
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS feature_snapshots (
              snapshot_id TEXT PRIMARY KEY,
              pair TEXT,
              ts REAL,
              payload TEXT
            )
            """
        )
        sid = str(row.get("snapshot_id") or row.get("pair") or "x")[:64]
        con.execute(
            "INSERT OR REPLACE INTO feature_snapshots VALUES (?,?,?,?)",
            (sid, str(row.get("pair", "")), float(row.get("timestamp", time.time())),
             json.dumps(row, default=str)),
        )
        con.commit()
    finally:
        con.close()


# ─────────────────────────────────────────────────────────────────────────
# FEATURE SNAPSHOT
# ─────────────────────────────────────────────────────────────────────────

@dataclass
class FeatureSnapshot:
    """Full feature vector captured at every signal evaluation."""
    pair:              str   = ""
    timestamp:         float = field(default_factory=time.time)
    snapshot_id:       str   = ""  # correlates Position ↔ learning row on exit
    regime:            str   = "UNKNOWN"
    regime_strength:   int   = 0
    adx:               float = 0.0
    ema_sep_pct:       float = 0.0    # EMA50/EMA200 separation as %
    ema_slope:         float = 0.0    # EMA50 slope (% per 5 bars)
    rsi:               float = 50.0
    atr_pct:           float = 0.0
    btc_bias:          str   = "neutral"
    vol_ratio:         float = 1.0
    spread_pct:        float = 0.0
    continuation_score: float = 0.0
    trend_persistence: bool  = False
    ml_confidence:     float = 0.50
    regime_score:      float = 0.0    # weighted component
    adx_score:         float = 0.0
    ema_cont_score:    float = 0.0
    btc_score:         float = 0.0
    vol_score:         float = 0.0
    final_score:       float = 0.0
    decision:          str   = "SKIP"  # "ALLOW" | "SKIP"
    # Outcome — filled in later by trade_memory
    outcome:           str   = ""      # "win" | "loss" | ""
    pnl_pct:           float = 0.0
    hold_minutes:      float = 0.0
    mae_pct:           float = 0.0    # maximum adverse excursion
    mfe_pct:           float = 0.0    # maximum favourable excursion


def save_feature_snapshot(snap: FeatureSnapshot) -> None:
    """Append one snapshot to JSONL file. Never raises."""
    try:
        os.makedirs(_DATA_DIR, exist_ok=True)
        with open(_SNAPSHOT_FILE, "a") as f:
            f.write(json.dumps(asdict(snap)) + "\n")
        # Mirror to SQLite for offline SQL (optional helper for Copilot / analysis).
        try:
            _sqlite_append_snapshot(asdict(snap))
        except Exception:
            pass
    except Exception as e:
        log.debug(f"[ML] snapshot save failed: {e}")


def load_recent_snapshots(n: int = 100) -> list[dict]:
    """Load last n snapshots from file."""
    try:
        if not os.path.exists(_SNAPSHOT_FILE):
            return []
        lines = []
        with open(_SNAPSHOT_FILE) as f:
            for line in f:
                try:
                    lines.append(json.loads(line))
                except Exception:
                    pass
        return lines[-n:]
    except Exception:
        return []


# ─────────────────────────────────────────────────────────────────────────
# ADAPTIVE WEIGHTS
# ─────────────────────────────────────────────────────────────────────────

_DEFAULT_WEIGHTS = {
    "regime":    0.25,
    "adx":       0.15,
    "ema_cont":  0.15,
    "btc_bias":  0.10,
    "volatility": 0.10,
    "volume":    0.10,
    "ml_conf":   0.15,
}

_weights_cache: Optional[dict] = None
_weights_loaded_at: float = 0.0
_WEIGHTS_TTL = 300   # reload from disk every 5 min


def _load_weights() -> dict:
    global _weights_cache, _weights_loaded_at
    now = time.time()
    if _weights_cache is not None and (now - _weights_loaded_at) < _WEIGHTS_TTL:
        return _weights_cache
    try:
        if os.path.exists(_WEIGHTS_FILE):
            with open(_WEIGHTS_FILE) as f:
                saved = json.load(f)
            # Merge with defaults to handle new keys
            w = dict(_DEFAULT_WEIGHTS)
            w.update({k: v for k, v in saved.items() if k in _DEFAULT_WEIGHTS})
            _weights_cache = w
        else:
            _weights_cache = dict(_DEFAULT_WEIGHTS)
    except Exception:
        _weights_cache = dict(_DEFAULT_WEIGHTS)
    _weights_loaded_at = now
    return _weights_cache


def _save_weights(w: dict) -> None:
    try:
        os.makedirs(_DATA_DIR, exist_ok=True)
        with open(_WEIGHTS_FILE, "w") as f:
            json.dump(w, f, indent=2)
    except Exception as e:
        log.debug(f"[ML] weights save failed: {e}")


def adapt_weights_from_outcome(
    outcome: str,           # "win" | "loss"
    regime: str,
    adx: float,
    btc_bias: str,
    vol_ratio: float,
    continuation_score: float,
) -> None:
    """
    Slightly nudge component weights based on trade outcome.
    Profitable setup combos gain influence; weak ones lose it gradually.
    Bounds are enforced to keep adaptation stable.
    """
    try:
        _cfg_get = lambda k, d: d   # local no-op (avoid import cycle)
        try:
            import config
            lr    = getattr(config, "ML_LEARNING_RATE", 0.05)
            w_min = getattr(config, "ML_WEIGHT_MIN", 0.05)
            w_max = getattr(config, "ML_WEIGHT_MAX", 0.25)
        except ImportError:
            lr, w_min, w_max = 0.05, 0.05, 0.25

        w    = _load_weights()
        sign = 1.0 if outcome == "win" else -1.0

        # Determine which components were "strong" in this trade
        if regime in ("TRENDING", "TRENDING_VOLATILE"):
            w["regime"] = _bounded(w["regime"] + sign * lr * 0.5, w_min, w_max)
        if adx >= 25:
            w["adx"] = _bounded(w["adx"] + sign * lr * 0.5, w_min, w_max)
        if btc_bias == "bullish":
            w["btc_bias"] = _bounded(w["btc_bias"] + sign * lr * 0.3, w_min, w_max)
        elif btc_bias == "neutral":
            # Neutral BTC trades that win increase neutral tolerance
            if outcome == "win":
                w["btc_bias"] = _bounded(w["btc_bias"] - lr * 0.1, w_min, w_max)
        if vol_ratio >= 1.2:
            w["volume"] = _bounded(w["volume"] + sign * lr * 0.3, w_min, w_max)
        if continuation_score >= 0.6:
            w["ema_cont"] = _bounded(w["ema_cont"] + sign * lr * 0.4, w_min, w_max)

        # Renormalize so weights sum to 1.0
        total = sum(w.values())
        if total > 0:
            w = {k: round(v / total, 4) for k, v in w.items()}

        global _weights_cache
        _weights_cache = w
        _weights_loaded_at = time.time()
        _save_weights(w)
        log.debug(f"[ML ADAPT] weights updated after {outcome} | {w}")
    except Exception as e:
        log.debug(f"[ML ADAPT] weight adaptation failed: {e}")


def _bounded(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


# ─────────────────────────────────────────────────────────────────────────
# MARKET MEMORY
# ─────────────────────────────────────────────────────────────────────────

def update_market_memory(
    regime: str,
    outcome: str,
    btc_bias: str,
    continuation_quality: float,
    hold_minutes: float,
) -> None:
    """
    Maintain a rolling summary of recent market conditions and their
    effectiveness. Used to inform AI confidence adjustments.
    """
    try:
        os.makedirs(_DATA_DIR, exist_ok=True)
        mem = {}
        if os.path.exists(_MARKET_MEMORY_FILE):
            with open(_MARKET_MEMORY_FILE) as f:
                mem = json.load(f)

        now_str = time.strftime("%Y-%m-%dT%H:%M:%S")

        # Rolling list of last 50 outcomes per regime
        key = f"regime_{regime}"
        history = mem.get(key, [])
        history.append({"outcome": outcome, "ts": now_str})
        mem[key] = history[-50:]

        # BTC neutral effectiveness
        if btc_bias == "neutral":
            ntrl = mem.get("btc_neutral", [])
            ntrl.append({"outcome": outcome, "ts": now_str})
            mem["btc_neutral"] = ntrl[-30:]

        # Continuation effectiveness
        cont_key = "cont_high" if continuation_quality >= 0.6 else "cont_low"
        cont_h = mem.get(cont_key, [])
        cont_h.append({"outcome": outcome, "ts": now_str})
        mem[cont_key] = cont_h[-30:]

        # Hold quality
        avg_hold = mem.get("avg_hold_minutes", hold_minutes)
        mem["avg_hold_minutes"] = round((avg_hold * 0.9 + hold_minutes * 0.1), 1)

        with open(_MARKET_MEMORY_FILE, "w") as f:
            json.dump(mem, f, indent=2)
    except Exception as e:
        log.debug(f"[ML MEMORY] update failed: {e}")


def get_market_memory_context() -> dict:
    """Return recent market effectiveness context dict."""
    try:
        if not os.path.exists(_MARKET_MEMORY_FILE):
            return {}
        with open(_MARKET_MEMORY_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def recent_regime_win_rate(regime: str, lookback: int = 20) -> float:
    """Win rate for a given regime over recent memory. Returns 0.5 if unknown."""
    mem = get_market_memory_context()
    history = mem.get(f"regime_{regime}", [])[-lookback:]
    if len(history) < 3:
        return 0.5
    wins = sum(1 for h in history if h.get("outcome") == "win")
    return wins / len(history)


def recent_btc_neutral_win_rate(lookback: int = 20) -> float:
    mem = get_market_memory_context()
    history = mem.get("btc_neutral", [])[-lookback:]
    if len(history) < 3:
        return 0.5
    wins = sum(1 for h in history if h.get("outcome") == "win")
    return wins / len(history)


# ─────────────────────────────────────────────────────────────────────────
# MAIN CONFIDENCE ENGINE
# ─────────────────────────────────────────────────────────────────────────

def estimate_trade_probability(
    regime:             str   = "UNKNOWN",
    adx:                float = 20.0,
    atr_pct:            float = None,   # PATCHED: was positional 1.0, now optional None
    spread_pct:         float = 0.2,
    btc_bias:           str   = "neutral",
    ema_sep:            float = 0.5,
    pullback:           bool  = False,
    bullish_candle:     bool  = False,
    regime_strength:    int   = 0,
    vol_ratio:          float = 1.0,
    continuation_score: float = 0.0,
    trend_persistence:  bool  = False,
    rsi:                float = 50.0,
    # Legacy positional compat: old callers passed atr as 3rd positional arg named 'atr'
    atr:                float = None,
) -> float:
    """
    Adaptive probabilistic confidence engine.
    Returns 0.05-0.95 probability of a profitable setup.

    atr_pct: ATR as a percentage of price (e.g. 2.5 means 2.5%).
             Accepts None, NaN, or any invalid value — falls back to neutral.
             Legacy callers may pass as positional arg 'atr' or keyword 'atr_pct'.
    """
    score = 0.50

    # ── Regime component ──────────────────────────────────────────────
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        score += 0.08
        if regime_strength >= 60:
            score += 0.04
        elif regime_strength >= 40:
            score += 0.02

    # ── ADX component ─────────────────────────────────────────────────
    if adx >= 30:
        score += 0.08
    elif adx >= 22:
        score += 0.04
    elif adx < 15:
        score -= 0.04

    # ── ATR volatility component (PATCHED: new intelligence) ──────────
    # Sanitize: accept None, NaN, negative, or any bad value gracefully.
    # atr_pct is in percentage units (e.g. 2.5 = 2.5%).
    # Legacy 'atr' kwarg is also accepted for backward compat.
    try:
        _atr_raw = atr_pct if atr_pct is not None else atr
        if _atr_raw is None:
            _atr_val = None
        else:
            import math
            _atr_val = float(_atr_raw)
            if math.isnan(_atr_val) or math.isinf(_atr_val) or _atr_val < 0:
                _atr_val = None
    except Exception:
        _atr_val = None

    if _atr_val is not None:
        # Low ATR (<1.5%): quiet market — neutral, no bonus or penalty
        # Healthy expansion (1.5%–3.5%): mild positive if trend is strong
        # High ATR (3.5%–5.0%): slightly positive for TRENDING_VOLATILE, neutral otherwise
        # Extreme ATR (>5.0%): reduce confidence unless ADX and persistence are very strong
        if _atr_val < 1.5:
            pass  # neutral — no adjustment
        elif _atr_val <= 3.5:
            # Healthy expansion zone — boost when trend is confirmed
            if regime in ("TRENDING", "TRENDING_VOLATILE") and adx >= 20:
                score += 0.03
            else:
                score += 0.01   # mild boost even without confirmed trend
        elif _atr_val <= 5.0:
            # Elevated volatility — acceptable for TRENDING_VOLATILE
            if regime == "TRENDING_VOLATILE":
                score += 0.01   # regime already priced this in, small extra
            elif regime == "TRENDING" and adx >= 25:
                pass  # neutral — trending regime handles it
            else:
                score -= 0.02   # sideways + high ATR = choppy, reduce confidence
        else:
            # Extreme ATR (>5%): panic/spike zone — reduce unless very strong trend
            if regime in ("TRENDING", "TRENDING_VOLATILE") and adx >= 30 and trend_persistence:
                score -= 0.02   # small penalty even in strong trends
            else:
                score -= 0.06   # significant penalty in weak/unknown regimes

    # ── Spread cost awareness ─────────────────────────────────────────
    if spread_pct <= 0.20:
        score += 0.04
    elif spread_pct >= 0.50:
        score -= 0.06

    # ── BTC bias — soft influence only ───────────────────────────────
    if btc_bias == "bullish":
        score += 0.05
    elif btc_bias == "bearish":
        score -= 0.04
    # neutral = 0

    # ── EMA separation ────────────────────────────────────────────────
    if ema_sep >= 1.5:
        score += 0.04
    elif ema_sep >= 0.5:
        score += 0.02

    # ── Pullback entry quality ────────────────────────────────────────
    if pullback:
        score += 0.04
    if bullish_candle:
        score += 0.04

    # ── Volume participation ──────────────────────────────────────────
    if vol_ratio >= 1.3:
        score += 0.03
    elif vol_ratio < 0.7:
        score -= 0.06

    # ── Continuation quality ──────────────────────────────────────────
    score += continuation_score * 0.06

    # ── Trend persistence ─────────────────────────────────────────────
    if trend_persistence:
        score += 0.04

    # ── RSI momentum ─────────────────────────────────────────────────
    if 45 <= rsi <= 65:
        score += 0.02
    elif rsi > 75:
        score -= 0.03
    elif rsi < 35:
        score -= 0.02

    # ── Market memory adjustment ──────────────────────────────────────
    try:
        regime_wr = recent_regime_win_rate(regime)
        if regime_wr > 0.6:
            score += 0.03
        elif regime_wr < 0.4:
            score -= 0.03

        if btc_bias == "neutral":
            ntrl_wr = recent_btc_neutral_win_rate()
            if ntrl_wr > 0.55:
                score += 0.02
            elif ntrl_wr < 0.40:
                score -= 0.02
    except Exception:
        pass

    rule_score = round(max(0.05, min(score, 0.95)), 4)
    try:
        from core.ml.adaptive_model import blend_with_rule_score, predict_win_probability

        model_result = predict_win_probability(
            regime=regime,
            adx=adx,
            atr_pct=_atr_val if _atr_val is not None else 1.0,
            spread_pct=spread_pct,
            btc_bias=btc_bias,
            ema_sep=ema_sep,
            pullback=pullback,
            bullish_candle=bullish_candle,
            regime_strength=regime_strength,
            vol_ratio=vol_ratio,
            continuation_score=continuation_score,
            trend_persistence=trend_persistence,
            rsi=rsi,
            rule_score_hint=rule_score,
        )
        blended, detail = blend_with_rule_score(rule_score, model_result)
        if model_result.get("used_model"):
            log.info(
                "[ADAPTIVE_ML] rule=%.3f model=%.3f blend=%.3f di=%.2f",
                detail.get("rule_score", rule_score),
                detail.get("model_probability", 0),
                detail.get("blend", 0),
                detail.get("dissimilarity", 0),
            )
            return blended
    except Exception:
        log.debug("[ADAPTIVE_ML] predict skipped", exc_info=True)

    return rule_score


def compute_final_trade_score(
    regime:             str   = "UNKNOWN",
    adx:                float = 20.0,
    ema_sep:            float = 0.5,
    ema_gap_pct:        float = 0.0,   # fast_ema vs slow_ema gap (positive = bullish)
    btc_bias:           str   = "neutral",
    atr_pct:            float = 1.0,
    vol_ratio:          float = 1.0,
    spread_pct:         float = 0.2,
    continuation_score: float = 0.0,
    regime_strength:    int   = 0,
    ml_confidence:      float = 0.50,
    trend_persistence:  bool  = False,
    pair:               str   = "",
) -> tuple[float, dict]:
    """
    Weighted multi-component trade score. Returns (score, breakdown_dict).
    Score range: 0.0-1.0. Threshold set in config.MIN_SIGNAL_SCORE.

    Component weights loaded from adaptive weight file so they evolve
    with trade outcomes over time.
    """
    w = _load_weights()

    # ── 1. Regime score (0-1) ──────────────────────────────────────────
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        regime_raw = 0.70 + min(0.30, regime_strength / 100 * 0.30)
    elif regime == "SIDEWAYS":
        regime_raw = 0.40
    else:
        regime_raw = 0.30
    regime_score = regime_raw * w.get("regime", 0.25)

    # ── 2. ADX score (0-1) ─────────────────────────────────────────────
    if adx >= 35:
        adx_raw = 1.0
    elif adx >= 25:
        adx_raw = 0.80
    elif adx >= 18:
        adx_raw = 0.60
    elif adx >= 12:
        adx_raw = 0.40
    else:
        adx_raw = 0.20
    adx_score = adx_raw * w.get("adx", 0.15)

    # ── 3. EMA continuation score (0-1) ───────────────────────────────
    # Positive ema_gap = fast above slow = bullish alignment
    if ema_gap_pct > 0.003:
        ema_cont_raw = 0.80 + continuation_score * 0.20
    elif ema_gap_pct > 0.0:
        ema_cont_raw = 0.60 + continuation_score * 0.20
    elif ema_gap_pct > -0.003:
        # Minor negative gap = healthy pullback territory
        ema_cont_raw = 0.50 + continuation_score * 0.30
    elif ema_gap_pct > -0.010:
        ema_cont_raw = 0.30
    else:
        ema_cont_raw = 0.10   # deep bearish — only extremes penalized
    ema_cont_score = ema_cont_raw * w.get("ema_cont", 0.15)

    # ── 4. BTC bias score (0-1) ───────────────────────────────────────
    # Strong trend override: in TRENDING + ADX >= threshold → neutral BTC = 0 penalty
    try:
        import config
        allow_override = getattr(config, "ALLOW_NEUTRAL_BTC_IN_STRONG_TREND", True)
        adx_override   = getattr(config, "BTC_NEUTRAL_ADX_OVERRIDE", 28)
    except ImportError:
        allow_override = True
        adx_override   = 28

    strong_trend = (regime in ("TRENDING", "TRENDING_VOLATILE") and adx >= adx_override)

    if btc_bias == "bullish":
        btc_raw = 0.90
    elif btc_bias == "neutral":
        btc_raw = 0.65 if strong_trend else 0.50
    else:   # bearish — moderated suppression (alt rotations can continue)
        btc_raw = float(getattr(config, "BTC_BEARISH_SCORE_STRONG_TREND", 0.42) or 0.42)
        if not strong_trend:
            btc_raw = float(getattr(config, "BTC_BEARISH_SCORE_DEFAULT", 0.32) or 0.32)
    btc_score = btc_raw * w.get("btc_bias", 0.10)

    # ── 5. Volatility score (0-1) ──────────────────────────────────────
    if 0.005 <= atr_pct <= 0.030:
        vol_raw = 0.90       # ideal swing volatility range
    elif 0.002 <= atr_pct < 0.005:
        vol_raw = 0.65
    elif atr_pct > 0.030:
        vol_raw = 0.60       # volatile but tradeable
    else:
        vol_raw = 0.20       # too quiet
    vol_score = vol_raw * w.get("volatility", 0.10)

    # ── 6. Volume score (0-1) ─────────────────────────────────────────
    if vol_ratio >= 1.5:
        volume_raw = 1.0
    elif vol_ratio >= 1.0:
        volume_raw = 0.75
    elif vol_ratio >= 0.7:
        volume_raw = 0.50
    else:
        volume_raw = 0.25
    volume_score = volume_raw * w.get("volume", 0.10)

    # ── 7. ML confidence score (0-1) ──────────────────────────────────
    ml_score = ml_confidence * w.get("ml_conf", 0.15)

    # ── Final weighted sum ─────────────────────────────────────────────
    final = (regime_score + adx_score + ema_cont_score + btc_score
             + vol_score + volume_score + ml_score)

    # Trend persistence bonus (unweighted, capped)
    if trend_persistence and regime == "TRENDING":
        final += 0.02

    final = round(min(1.0, max(0.0, final)), 4)

    breakdown = {
        "regime_score":   round(regime_score, 4),
        "adx_score":      round(adx_score, 4),
        "ema_cont_score": round(ema_cont_score, 4),
        "btc_score":      round(btc_score, 4),
        "vol_score":      round(vol_score, 4),
        "volume_score":   round(volume_score, 4),
        "ml_score":       round(ml_score, 4),
        "final":          final,
        "strong_trend_override": strong_trend,
    }

    log.info(
        f"[AI SCORE] pair={pair} "
        f"regime_strength={regime_strength} "
        f"regime_score={regime_score:.3f} "
        f"adx_score={adx_score:.3f} "
        f"btc_score={btc_score:.3f} "
        f"ema_cont={ema_cont_score:.3f} "
        f"ml_confidence={ml_confidence:.3f} "
        f"final_score={final:.3f} "
        f"decision={'ALLOW' if final >= _min_score() else 'SKIP'}"
    )

    return final, breakdown


def _min_score() -> float:
    try:
        import config
        return getattr(config, "MIN_SIGNAL_SCORE", 0.52)
    except ImportError:
        return 0.52


def adaptive_min_ml_probability(
    *,
    streak_losses: float | int = 0,
    prediction_stress: float | None = None,
) -> float:
    """
    Raised floor for raw ML probability when predictive rejects cluster or streak hurts.

    Final composite score already embeds ML; this blocks obvious low-confidence churn.
    """
    try:
        import config as cfg

        base = float(getattr(cfg, "ML_MIN_PROBABILITY", 0.52) or 0.52)
        if prediction_stress is None:
            try:
                from core.prediction.prediction_accuracy_store import (
                    prediction_decision_stress,
                )

                n = int(getattr(cfg, "PREDICTION_STRESS_LOOKBACK", 120) or 120)
                prediction_stress = prediction_decision_stress(n)
            except Exception:
                prediction_stress = 0.0

        bump = float(
            getattr(cfg, "MIN_ML_PROBABILITY_STRESS_STEP", 0.045) or 0.045
        ) * float(prediction_stress or 0)

        streak = float(streak_losses or 0)
        if streak >= float(getattr(cfg, "ML_MIN_PROB_STREAK_SOFT", 2.0) or 2):
            bump += float(getattr(cfg, "ML_MIN_PROB_STREAK_STEP", 0.03) or 0.03)
        if streak >= float(getattr(cfg, "ML_MIN_PROB_STREAK_HARD", 4.0) or 4):
            bump += float(getattr(cfg, "ML_MIN_PROB_STREAK_STEP2", 0.04) or 0.04)

        ml_cap = float(getattr(cfg, "ML_MIN_PROBABILITY_CAP", 0.72) or 0.72)
        return round(max(base, min(ml_cap, base + bump)), 4)
    except Exception:
        return 0.52


def adaptive_min_score(
    *,
    streak_losses: float | int = 0,
    prediction_stress: float | None = None,
) -> float:
    """
    Return the effective minimum score threshold.
    Relaxes slightly during signal droughts to prevent paralysis --
    unless prediction stress / loss streak demand a higher bar.
    """
    base = _min_score()
    try:
        import config as cfg

        if prediction_stress is None:
            try:
                from core.prediction.prediction_accuracy_store import (
                    prediction_decision_stress,
                )

                n = int(getattr(cfg, "PREDICTION_STRESS_LOOKBACK", 120) or 120)
                prediction_stress = prediction_decision_stress(n)
            except Exception:
                prediction_stress = 0.0

        stress_lift = float(
            getattr(cfg, "MIN_SCORE_PREDICTION_STRESS_STEP", 0.04) or 0.04
        ) * float(prediction_stress or 0)

        streak = float(streak_losses or 0)
        streak_lift = 0.0
        if streak >= float(getattr(cfg, "MIN_SCORE_STREAK_SOFT", 2.0) or 2):
            streak_lift += float(getattr(cfg, "MIN_SCORE_STREAK_STEP", 0.03) or 0.03)
        if streak >= float(getattr(cfg, "MIN_SCORE_STREAK_HARD", 4.0) or 4):
            streak_lift += float(getattr(cfg, "MIN_SCORE_STREAK_STEP2", 0.04) or 0.04)

        base = round(base + stress_lift + streak_lift, 4)

        if not getattr(cfg, "ADAPTIVE_RELAXATION_ENABLED", True):
            return base

        drought_h    = getattr(cfg, "SIGNAL_DROUGHT_RELAXATION_HOURS", 4.0)
        max_relax    = getattr(cfg, "MAX_RELAXATION_FACTOR", 0.85)
        decay_rate   = getattr(cfg, "RELAXATION_DECAY_RATE", 0.01)

        # Load last signal timestamp from market memory
        mem = get_market_memory_context()
        last_sig_ts = mem.get("last_signal_ts", time.time())
        hours_silent = (time.time() - last_sig_ts) / 3600.0

        relax_ok = float(prediction_stress or 0) < 0.35 and streak < 2.0

        if relax_ok and hours_silent > drought_h:
            excess_h  = hours_silent - drought_h
            relax_fac = max(max_relax, 1.0 - decay_rate * excess_h)
            relaxed   = round(base * relax_fac, 4)
            if relaxed < base:
                log.info(
                    f"[ML RELAX] Signal drought={hours_silent:.1f}h | "
                    f"threshold relaxed {base:.3f} → {relaxed:.3f}"
                )
            return relaxed
    except Exception:
        pass
    return base


def record_signal_generated() -> None:
    """Call when a trade signal is actually generated — resets drought timer."""
    try:
        mem = get_market_memory_context()
        mem["last_signal_ts"] = time.time()
        os.makedirs(_DATA_DIR, exist_ok=True)
        with open(_MARKET_MEMORY_FILE, "w") as f:
            json.dump(mem, f, indent=2)
    except Exception:
        pass


def record_trade_learning_outcome(pos: Any) -> None:
    """
    Labelled training row: joins entry feature payload (if present on Position) + exit stats.

    Stored as JSONL for pandas / offline training; optional weekly loss summary.
    """
    try:
        import config as cfg

        path = str(getattr(cfg, "ML_TRADE_LEARNING_JSONL", "data/ml_trade_learning.jsonl"))
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        entry = float(getattr(pos, "entry_price", 0) or 0)
        qty = float(getattr(pos, "qty", 0) or 0)
        cost = max(entry * qty, 1e-9)
        pnl = float(getattr(pos, "pnl", 0) or 0)
        pnl_pct = 100.0 * pnl / cost
        oc = "flat"
        if pnl > 1e-9:
            oc = "win"
        elif pnl < -1e-9:
            oc = "loss"
        feats = getattr(pos, "feature_payload", None) or getattr(pos, "features_at_entry", None)
        row = {
            "ts_close": time.time(),
            "snapshot_id": str(getattr(pos, "feature_snapshot_id", "") or ""),
            "pair": str(getattr(pos, "pair", "") or ""),
            "strategy": str(getattr(pos, "strategy_name", "") or ""),
            "regime": str(getattr(pos, "regime", "") or ""),
            "asset_class": str(getattr(pos, "asset_class", "") or ""),
            "strategy_type": str(getattr(pos, "strategy_type", "") or ""),
            "final_score_open": float(getattr(pos, "final_score", 0) or 0),
            "ml_confidence_open": float(getattr(pos, "ml_confidence", 0) or 0),
            "trap_at_entry": float(getattr(pos, "trap_at_entry", 0) or 0),
            "exec_quality_at_entry": float(getattr(pos, "exec_quality_at_entry", 0) or 0),
            "spread_at_entry": float(getattr(pos, "spread_at_entry", 0) or 0),
            "direction_bias": str(getattr(pos, "direction_bias", "") or ""),
            "continuation_exhausted": bool(getattr(pos, "continuation_exhausted", False)),
            "outcome": oc,
            "pnl_quote": pnl,
            "pnl_pct": round(pnl_pct, 5),
            "hold_minutes": round(float(getattr(pos, "hold_minutes", 0) or 0), 3),
            "features": feats,
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")

        # Optional CSV mirror (flat keys for spreadsheet users).
        csv_path = str(getattr(cfg, "ML_DATASET_PATH", "") or "")
        if csv_path and bool(getattr(cfg, "ML_APPEND_LABELED_CSV", False)):
            feats = row.get("features") or {}
            flat = {f"f_{k}": v for k, v in feats.items() if isinstance(k, str)}
            csv_row = {
                "snapshot_id": row["snapshot_id"],
                "pair": row["pair"],
                "outcome": row["outcome"],
                "pnl_pct": row["pnl_pct"],
                **flat,
            }
            new_file = not os.path.isfile(csv_path)
            with open(csv_path, "a", newline="", encoding="utf-8") as cf:
                w = csv.DictWriter(cf, fieldnames=list(csv_row.keys()))
                if new_file:
                    w.writeheader()
                w.writerow(csv_row)

        _sqlite_append_labeled(row)
        maybe_refresh_weekly_trade_learning_summary()
        try:
            from core.ml.adaptive_model import maybe_schedule_retrain

            maybe_schedule_retrain(reason="trade_close")
        except Exception:
            log.debug("[ADAPTIVE_ML] retrain hook skipped", exc_info=True)
    except Exception:
        log.debug("[ML] record_trade_learning_outcome failed", exc_info=True)


def _sqlite_append_labeled(row: dict[str, Any]) -> None:
    try:
        import config as cfg

        if not getattr(cfg, "ENABLE_ML_SQLITE_MIRROR", False):
            return
        os.makedirs(_DATA_DIR, exist_ok=True)
        con = sqlite3.connect(_SQLITE_DB)
        try:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS labeled_trades (
                  snapshot_id TEXT PRIMARY KEY,
                  pair TEXT,
                  ts_close REAL,
                  outcome TEXT,
                  pnl_pct REAL,
                  payload TEXT
                )
                """
            )
            con.execute(
                "INSERT OR REPLACE INTO labeled_trades VALUES (?,?,?,?,?,?)",
                (
                    str(row.get("snapshot_id") or "")[:64],
                    str(row.get("pair", "")),
                    float(row.get("ts_close", time.time())),
                    str(row.get("outcome", "")),
                    float(row.get("pnl_pct", 0)),
                    json.dumps(row, default=str),
                ),
            )
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def maybe_refresh_weekly_trade_learning_summary(force: bool = False) -> None:
    """
    Once per ISO week, append top feature keys seen in losing rows (local log only).
    """
    try:
        import config as cfg
        from datetime import datetime, timezone

        log_path = str(
            getattr(cfg, "ML_WEEKLY_SUMMARY_LOG", "data/ml_weekly_learning_summary.log")
        )
        marker = log_path + ".week"
        iso = datetime.now(timezone.utc).isocalendar()
        week_key = f"{iso.year}-W{iso.week:02d}"
        if os.path.isfile(marker) and not force:
            try:
                with open(marker, encoding="utf-8") as mf:
                    if mf.read().strip() == week_key:
                        return
            except OSError:
                pass

        learn_path = str(getattr(cfg, "ML_TRADE_LEARNING_JSONL", "data/ml_trade_learning.jsonl"))
        if not os.path.isfile(learn_path):
            return

        losers: list[dict[str, Any]] = []
        with open(learn_path, encoding="utf-8") as lf:
            for ln in lf.readlines()[-8000:]:
                try:
                    o = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                if not isinstance(o, dict):
                    continue
                if str(o.get("outcome")) != "loss":
                    continue
                losers.append(o)

        ctr: Counter[str] = Counter()
        numeric_hits: Counter[str] = Counter()
        for row in losers[-400:]:
            feats = row.get("features")
            if not isinstance(feats, dict):
                continue
            for k, v in feats.items():
                kk = str(k)
                if isinstance(v, bool):
                    if v:
                        ctr[f"bool:{kk}=True"] += 1
                elif isinstance(v, str):
                    ctr[f"{kk}={v[:24]}"] += 1
                elif isinstance(v, (int, float)):
                    if float(v) < getattr(cfg, "ML_WEEKLY_NUMERIC_LOSS_THRESH", 0.45):
                        numeric_hits[f"low:{kk}"] += 1

        top = ctr.most_common(12)
        top_n = numeric_hits.most_common(8)
        os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
        line = (
            f"{time.strftime('%Y-%m-%d %H:%M')}Z week={week_key} "
            f"loss_rows_sampled={len(losers)} "
            f"top_categorical={top} top_numeric_low={top_n}\n"
        )
        with open(log_path, "a", encoding="utf-8") as wf:
            wf.write(line)
        with open(marker, "w", encoding="utf-8") as mf:
            mf.write(week_key)
    except Exception:
        log.debug("[ML] weekly summary skipped", exc_info=True)


# ─────────────────────────────────────────────────────────────────────────
# LEGACY / BACKWARD-COMPAT FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────

def phase6_probability_cap(probability: float, bullish: bool = True,
                            volume_ratio: float = 1.0) -> float:
    if not bullish:
        probability -= 0.05
    if volume_ratio < 0.7:
        probability -= 0.07
    return max(0.05, min(probability, 0.88))


def phase7_calibrated_probability(
    regime:       str   = "UNKNOWN",
    adx:          float = 20,
    spread_pct:   float = 0.2,
    volume_ratio: float = 1.0,
    bullish:      bool  = False,
    weak_market:  bool  = False,
) -> float:
    probability = 0.50
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        probability += 0.06
    if adx >= 30:
        probability += 0.05
    elif adx >= 20:
        probability += 0.02
    if spread_pct <= 0.20:
        probability += 0.04
    if bullish:
        probability += 0.05
    if volume_ratio < 0.7:
        probability -= 0.12
    if weak_market:
        probability -= 0.14
    return round(max(0.05, min(probability, 0.82)), 2)


def dynamic_rr_threshold(probability: float = 0.50, regime: str = "UNKNOWN",
                          adx: float = 20) -> float:
    rr = 1.10
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        rr -= 0.10
    if adx >= 30:
        rr -= 0.05
    if probability >= 0.72:
        rr = 0.80
    elif probability >= 0.65:
        rr = 0.90
    elif probability >= 0.58:
        rr = 1.00
    return round(max(0.75, rr), 2)


def swing_trade_probability(
    trend_strength:    float = 0.5,
    volume_strength:   float = 0.5,
    structure_quality: float = 0.5,
    momentum_quality:  float = 0.5,
    btc_regime:        str   = "neutral",
) -> float:
    score = (
        (trend_strength    * 0.35)
        + (volume_strength   * 0.25)
        + (structure_quality * 0.25)
        + (momentum_quality  * 0.15)
    )
    if btc_regime == "bullish":
        score += 0.06
    elif btc_regime == "bearish":
        score -= 0.08
    return round(max(0.05, min(score, 0.95)), 4)
