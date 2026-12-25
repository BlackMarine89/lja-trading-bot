"""
Market Conviction Engine — macro gate before pair ranking.

Answers: "Should capital be deployed today?" before "Which pair should be traded?"

Evaluates eight input scores (0–100 each) → MARKET_CONVICTION_SCORE (0–100)
→ state classification → entry caps, consensus floor boost, position size scaling.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "market_conviction_state.json"

_STATES = ("HOSTILE", "DEFENSIVE", "NEUTRAL", "FAVORABLE", "HIGH_CONVICTION")

_BTC_TREND_SCORES = {
    "strong_bullish": 92.0,
    "bullish": 78.0,
    "neutral": 50.0,
    "bearish": 28.0,
    "strong_bearish": 12.0,
}

_STATE_POLICY: dict[str, dict[str, Any]] = {
    "HOSTILE": {
        "block_entries": True,
        "max_entries_per_cycle": 0,
        "consensus_floor_boost": 0.0,
        "position_size_mult": 0.25,
        "risk_mode": "CAPITAL_PRESERVATION",
        "deploy_recommendation": "Do not deploy — hostile tape. Exits only.",
    },
    "DEFENSIVE": {
        "block_entries": False,
        "max_entries_per_cycle": 1,
        "consensus_floor_boost": 20.0,
        "position_size_mult": 0.50,
        "risk_mode": "DEFENSIVE",
        "deploy_recommendation": "Minimal deployment — max 1 entry, raised quality bar.",
    },
    "NEUTRAL": {
        "block_entries": False,
        "max_entries_per_cycle": None,
        "consensus_floor_boost": 0.0,
        "position_size_mult": 0.75,
        "risk_mode": "BALANCED",
        "deploy_recommendation": "Selective deployment — normal ranking with reduced size.",
    },
    "FAVORABLE": {
        "block_entries": False,
        "max_entries_per_cycle": None,
        "consensus_floor_boost": 0.0,
        "position_size_mult": 1.0,
        "risk_mode": "NORMAL",
        "deploy_recommendation": "Deploy on ranked candidates — standard allocation.",
    },
    "HIGH_CONVICTION": {
        "block_entries": False,
        "max_entries_per_cycle": None,
        "consensus_floor_boost": 0.0,
        "position_size_mult": 1.0,
        "risk_mode": "OFFENSIVE",
        "deploy_recommendation": "Full allocation allowed — high-conviction macro tape.",
    },
}


def _enabled() -> bool:
    return bool(getattr(config, "MARKET_CONVICTION_ENABLED", True))


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _input_weights() -> dict[str, float]:
    keys = (
        "breadth",
        "sector_health",
        "btc_trend",
        "btc_momentum",
        "market_participation",
        "volume_participation",
        "risk_environment",
        "hard_stop_environment",
    )
    raw = {
        k: _f(getattr(config, f"MARKET_CONVICTION_WEIGHT_{k.upper()}", 1.0), 1.0)
        for k in keys
    }
    total = sum(raw.values()) or 1.0
    return {k: v / total for k, v in raw.items()}


def classify_conviction_state(score: float) -> str:
    s = _clamp(_f(score, 50.0))
    if s <= 20:
        return "HOSTILE"
    if s <= 40:
        return "DEFENSIVE"
    if s <= 60:
        return "NEUTRAL"
    if s <= 80:
        return "FAVORABLE"
    return "HIGH_CONVICTION"


def _btc_trend_score(btc_bias: str) -> float:
    bias = str(btc_bias or "neutral").strip().lower()
    if bias in _BTC_TREND_SCORES:
        return _BTC_TREND_SCORES[bias]
    for key, val in _BTC_TREND_SCORES.items():
        if key in bias:
            return val
    return 50.0


def _btc_momentum_score(engine: Any, sentiment: dict[str, Any], btc_bias: str) -> float:
    mq = _f(sentiment.get("momentum_quality_index"), -1.0)
    if mq >= 0:
        base = _clamp(mq * 100.0)
    else:
        base = 50.0
    bias = str(btc_bias or "neutral").lower()
    if "strong_bullish" in bias:
        base += 8.0
    elif "bullish" in bias:
        base += 4.0
    elif "strong_bearish" in bias:
        base -= 8.0
    elif "bearish" in bias:
        base -= 4.0
    tick = getattr(engine, "_btc_momentum_tick", None) if engine else None
    if isinstance(tick, dict):
        rsi = _f(tick.get("rsi"), -1.0)
        if rsi >= 0:
            base = 0.6 * base + 0.4 * _clamp(rsi)
    return _clamp(base)


def _breadth_score(sentiment: dict[str, Any]) -> float:
    br = sentiment.get("breadth_ratio")
    if br is not None:
        return _clamp(_f(br) * 100.0)
    bullish = _f(sentiment.get("bullish_count"))
    bearish = _f(sentiment.get("bearish_count"))
    total = bullish + bearish
    if total > 0:
        return _clamp(100.0 * bullish / total)
    return 50.0


def _sector_health_score(engine: Any) -> float:
    snap = getattr(engine, "_sector_commander", None) if engine else None
    sectors: dict[str, Any] = {}
    if isinstance(snap, dict):
        sectors = snap.get("sectors") or {}
    if not sectors:
        try:
            from core.intelligence.sector_commander import load_state

            sectors = (load_state().get("sectors") or {})
        except Exception:
            sectors = {}
    scores = [_f(v.get("sector_health_score"), 50.0) for v in sectors.values() if isinstance(v, dict)]
    if not scores:
        return 50.0
    return _clamp(sum(scores) / len(scores))


def _market_participation_score(engine: Any, sentiment: dict[str, Any]) -> float:
    target = max(8, int(getattr(config, "LIVE_CONSENSUS_SCREEN_MAX_PAIRS", 20) or 20))
    cand = int(sentiment.get("candidate_count") or 0)
    scan_part = _clamp(100.0 * cand / target) if cand > 0 else 50.0

    snap = getattr(engine, "_sector_commander", None) if engine else None
    sector_parts: list[float] = []
    if isinstance(snap, dict):
        for row in (snap.get("sectors") or {}).values():
            if not isinstance(row, dict):
                continue
            comp = row.get("components") or {}
            part = _f(comp.get("participation"), -1.0)
            if part < 0:
                breadth = _f(comp.get("breadth"), 50.0)
                part = _clamp(breadth / 100.0)
            sector_parts.append(_clamp(part * 100.0))
    sector_part = sum(sector_parts) / len(sector_parts) if sector_parts else 50.0
    return _clamp(0.55 * scan_part + 0.45 * sector_part)


def _volume_participation_score(sentiment: dict[str, Any]) -> float:
    rv = _f(sentiment.get("avg_relative_volume"), -1.0)
    if rv >= 0:
        return _clamp(rv * 100.0)
    pct = _f(sentiment.get("pct_rv_gt_1_5"), 0.0)
    return _clamp(pct * 1.2)


def _risk_environment_score(engine: Any, risk: Any, sentiment: dict[str, Any]) -> float:
    risk_index = _f(sentiment.get("risk_index"), 50.0)
    base = _clamp(100.0 - risk_index)

    try:
        from core.intelligence.consensus_adaptive_gate import consensus_stress_state

        stress = consensus_stress_state()
        level = str(stress.get("level") or "normal")
        if level == "severe":
            base -= 25.0
        elif level == "elevated":
            base -= 12.0
    except Exception:
        pass

    try:
        from core.risk.adaptive_compression import should_block_standard_entry_for_compression
        from core.risk.exposure_governance import effective_exposure_count

        eff = effective_exposure_count(risk=risk, engine=engine)
        bias = str(getattr(engine, "current_btc_bias", None) or "neutral")
        blocked, _ = should_block_standard_entry_for_compression(risk, eff, btc_bias=bias)
        if blocked:
            base -= 20.0
    except Exception:
        pass

    streak = 0.0
    if risk is not None:
        streak = _f(getattr(getattr(risk, "state", None), "consecutive_losses", 0))
    if streak >= 5:
        base -= 15.0
    elif streak >= 3:
        base -= 8.0

    try:
        from core.ops.tripwire_monitor import dashboard_snapshot

        tw = dashboard_snapshot()
        if tw.get("entries_paused"):
            base -= 30.0
        elif _f(tw.get("equity"), 9999) <= _f(
            getattr(config, "TRIPWIRE_EQUITY_FLOOR", 1000), 1000
        ) + 15:
            base -= 10.0
    except Exception:
        pass

    return _clamp(base)


def _hard_stop_environment_score() -> float:
    base = 85.0
    try:
        from core.forensics.hard_stop_forensic_engine import load_state

        state = load_state()
        defense = state.get("defense") or {}
        if defense.get("active"):
            base -= 25.0
        rolling = state.get("rolling", {}).get("7d") or {}
        hs_count = int(rolling.get("count") or rolling.get("hard_stops") or 0)
        if hs_count >= 8:
            base -= 30.0
        elif hs_count >= 5:
            base -= 20.0
        elif hs_count >= 3:
            base -= 12.0
        elif hs_count >= 1:
            base -= 6.0
        daily = state.get("daily_report") or {}
        today = int(daily.get("hard_stops_today") or 0)
        if today >= 3:
            base -= 20.0
        elif today >= 2:
            base -= 12.0
        elif today >= 1:
            base -= 6.0
    except Exception:
        pass
    return _clamp(base)


def compute_input_scores(
    *,
    engine: Any | None = None,
    risk: Any | None = None,
    btc_bias: str = "neutral",
) -> dict[str, float]:
    sentiment = getattr(engine, "_market_sentiment", None) if engine else None
    if not isinstance(sentiment, dict) or not sentiment:
        sentiment = {}

    return {
        "market_breadth_score": round(_breadth_score(sentiment), 2),
        "sector_health_score": round(_sector_health_score(engine), 2),
        "btc_trend_score": round(_btc_trend_score(btc_bias), 2),
        "btc_momentum_score": round(_btc_momentum_score(engine, sentiment, btc_bias), 2),
        "market_participation_score": round(_market_participation_score(engine, sentiment), 2),
        "volume_participation_score": round(_volume_participation_score(sentiment), 2),
        "risk_environment_score": round(_risk_environment_score(engine, risk, sentiment), 2),
        "hard_stop_environment_score": round(_hard_stop_environment_score(), 2),
    }


def compute_market_conviction_score(inputs: dict[str, float]) -> float:
    weights = _input_weights()
    key_map = {
        "market_breadth_score": "breadth",
        "sector_health_score": "sector_health",
        "btc_trend_score": "btc_trend",
        "btc_momentum_score": "btc_momentum",
        "market_participation_score": "market_participation",
        "volume_participation_score": "volume_participation",
        "risk_environment_score": "risk_environment",
        "hard_stop_environment_score": "hard_stop_environment",
    }
    total = 0.0
    for field, wkey in key_map.items():
        total += weights[wkey] * _f(inputs.get(field), 50.0)
    return round(_clamp(total), 1)


def evaluate_market_conviction(
    engine: Any | None = None,
    *,
    risk: Any | None = None,
    btc_bias: str = "neutral",
    cycle: int = 0,
    persist: bool = True,
) -> dict[str, Any]:
    """
    Full conviction evaluation. Caches on engine._market_conviction when engine provided.
    """
    if not _enabled():
        neutral = _neutral_payload(btc_bias=btc_bias)
        if engine is not None:
            setattr(engine, "_market_conviction", neutral)
        return neutral

    inputs = compute_input_scores(engine=engine, risk=risk, btc_bias=btc_bias)
    score = compute_market_conviction_score(inputs)
    state = classify_conviction_state(score)
    policy = dict(_STATE_POLICY.get(state) or _STATE_POLICY["NEUTRAL"])

    defensive_boost = float(
        getattr(config, "MARKET_CONVICTION_DEFENSIVE_CONSENSUS_BOOST", 20.0) or 20.0
    )
    if state == "DEFENSIVE":
        policy["consensus_floor_boost"] = defensive_boost

    payload: dict[str, Any] = {
        "enabled": True,
        "timestamp": time.time(),
        "cycle": int(cycle or 0),
        "market_conviction_score": score,
        "market_state": state,
        "classification": state,
        "inputs": inputs,
        "weights": _input_weights(),
        "entries_blocked": bool(policy.get("block_entries")),
        "entries_block_reason": (
            f"market_conviction_hostile:{score:.0f}" if policy.get("block_entries") else ""
        ),
        "max_entries_per_cycle": policy.get("max_entries_per_cycle"),
        "consensus_floor_boost": _f(policy.get("consensus_floor_boost")),
        "position_size_mult": _f(policy.get("position_size_mult"), 1.0),
        "risk_mode": str(policy.get("risk_mode") or "BALANCED"),
        "capital_deploy_recommendation": str(policy.get("deploy_recommendation") or ""),
        "should_deploy_capital": state not in ("HOSTILE", "DEFENSIVE")
        or (state == "DEFENSIVE" and not policy.get("block_entries")),
        "btc_bias": str(btc_bias or "neutral"),
    }

    if engine is not None:
        setattr(engine, "_market_conviction", payload)

    if persist:
        _save_state(payload)

    emit_every = max(1, int(getattr(config, "MARKET_CONVICTION_LOG_EVERY_N", 5) or 5))
    if cycle == 0 or int(cycle) % emit_every == 1:
        log.info(
            "[MARKET_CONVICTION] cycle=%s score=%.0f state=%s deploy=%s "
            "block=%s max_n=%s size_mult=%.2f consensus_boost=%+.0f "
            "breadth=%.0f sector=%.0f btc_trend=%.0f risk=%.0f hs_env=%.0f",
            cycle,
            score,
            state,
            "yes" if payload.get("should_deploy_capital") else "no",
            payload.get("entries_blocked"),
            payload.get("max_entries_per_cycle"),
            payload.get("position_size_mult"),
            payload.get("consensus_floor_boost"),
            inputs.get("market_breadth_score"),
            inputs.get("sector_health_score"),
            inputs.get("btc_trend_score"),
            inputs.get("risk_environment_score"),
            inputs.get("hard_stop_environment_score"),
        )

    return payload


def _neutral_payload(*, btc_bias: str = "neutral") -> dict[str, Any]:
    inputs = {k: 50.0 for k in (
        "market_breadth_score",
        "sector_health_score",
        "btc_trend_score",
        "btc_momentum_score",
        "market_participation_score",
        "volume_participation_score",
        "risk_environment_score",
        "hard_stop_environment_score",
    )}
    return {
        "enabled": False,
        "timestamp": time.time(),
        "market_conviction_score": 50.0,
        "market_state": "NEUTRAL",
        "classification": "NEUTRAL",
        "inputs": inputs,
        "entries_blocked": False,
        "entries_block_reason": "",
        "max_entries_per_cycle": None,
        "consensus_floor_boost": 0.0,
        "position_size_mult": 1.0,
        "risk_mode": "BALANCED",
        "capital_deploy_recommendation": "Engine disabled — neutral defaults.",
        "should_deploy_capital": True,
        "btc_bias": btc_bias,
    }


def get_market_conviction(engine: Any | None = None) -> dict[str, Any]:
    if engine is not None:
        cached = getattr(engine, "_market_conviction", None)
        if isinstance(cached, dict) and (
            cached.get("timestamp")
            or cached.get("market_conviction_score") is not None
            or cached.get("market_state")
        ):
            return cached
    return load_state()


def entries_blocked_by_conviction(engine: Any | None = None) -> tuple[bool, str]:
    ctx = get_market_conviction(engine)
    if not ctx.get("enabled", True):
        return False, ""
    if ctx.get("entries_blocked"):
        return True, str(ctx.get("entries_block_reason") or "market_conviction_hostile")
    return False, ""


def cap_entry_slots_by_conviction(slots: int, engine: Any | None = None) -> int:
    ctx = get_market_conviction(engine)
    if not ctx.get("enabled", True):
        return max(0, int(slots))
    if ctx.get("entries_blocked"):
        return 0
    cap = ctx.get("max_entries_per_cycle")
    if cap is None:
        return max(0, int(slots))
    return max(0, min(int(slots), int(cap)))


def conviction_consensus_floor_boost(engine: Any | None = None) -> float:
    ctx = get_market_conviction(engine)
    if not ctx.get("enabled", True):
        return 0.0
    return max(0.0, _f(ctx.get("consensus_floor_boost")))


def conviction_position_size_mult(engine: Any | None = None) -> float:
    ctx = get_market_conviction(engine)
    if not ctx.get("enabled", True):
        return 1.0
    mult = max(0.1, min(1.0, _f(ctx.get("position_size_mult"), 1.0)))
    # 2026-08-31: lantai bisa diatur lewat env. Audit menemukan pengali ini
    # (NEUTRAL=0.75, hardcoded di _STATE_POLICY) ikut menekan utilisasi modal
    # bersama edge_size_multiplier. Default 0.0 = perilaku lama tak berubah.
    floor = float(getattr(config, "CONVICTION_SIZE_MULT_FLOOR", 0.0) or 0.0)
    return max(mult, min(1.0, floor))


def _save_state(payload: dict[str, Any]) -> None:
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, _STATE_PATH)
    except Exception:
        log.debug("[MARKET_CONVICTION] state save failed", exc_info=True)


def load_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return _neutral_payload()
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return _neutral_payload()


def build_dashboard_payload() -> dict[str, Any]:
    state = load_state()
    score = _f(state.get("market_conviction_score"), 50.0)
    mstate = str(state.get("market_state") or classify_conviction_state(score))
    policy = _STATE_POLICY.get(mstate) or _STATE_POLICY["NEUTRAL"]
    inputs = state.get("inputs") or {}
    return {
        "enabled": bool(state.get("enabled", _enabled())),
        "ts": _f(state.get("timestamp"), time.time()),
        "market_conviction_score": score,
        "market_state": mstate,
        "classification": mstate,
        "risk_mode": str(state.get("risk_mode") or policy.get("risk_mode")),
        "capital_deploy_recommendation": str(
            state.get("capital_deploy_recommendation") or policy.get("deploy_recommendation")
        ),
        "should_deploy_capital": bool(state.get("should_deploy_capital", mstate not in ("HOSTILE",))),
        "entries_blocked": bool(state.get("entries_blocked")),
        "max_entries_per_cycle": state.get("max_entries_per_cycle"),
        "consensus_floor_boost": _f(state.get("consensus_floor_boost")),
        "position_size_mult": _f(state.get("position_size_mult"), 1.0),
        "inputs": inputs,
        "input_rows": [
            {"key": k, "label": k.replace("_", " ").title(), "score": _f(v)}
            for k, v in sorted(inputs.items())
        ],
        "bands": [
            {"state": "HOSTILE", "range": "0–20"},
            {"state": "DEFENSIVE", "range": "21–40"},
            {"state": "NEUTRAL", "range": "41–60"},
            {"state": "FAVORABLE", "range": "61–80"},
            {"state": "HIGH_CONVICTION", "range": "81–100"},
        ],
        "btc_bias": str(state.get("btc_bias") or "neutral"),
    }
