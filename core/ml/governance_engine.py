"""
Simplified hierarchical governance — 4 layers only.

1. HARD_RISK_VETO     — only true hard blocks (catastrophic conditions)
2. MARKET_QUALITY     — unified score [0,1]; sizing input, not stacked vetoes
3. POSITION_SCALING   — soft multipliers only (floor 0.25, never 0 except layer 1)
4. RATE_CONTROL       — adaptive pacing; reduces frequency, does not freeze

Legacy systems (pair cap, quota, anti-stampede, bootstrap, cluster, exposure tier)
feed layers 3–4 as modifiers or telemetry — they do not independently hard-block.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

SIZE_FLOOR = 0.25
LAYER_HARD_RISK = "hard_risk_veto"
LAYER_MARKET_QUALITY = "market_quality"
LAYER_POSITION_SCALING = "position_scaling"
LAYER_RATE_CONTROL = "rate_control"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def simplified_enabled() -> bool:
    return bool(getattr(config, "GOVERNANCE_SIMPLIFIED_ENABLED", True))


def _is_trending(regime: str) -> bool:
    r = str(regime or "").upper()
    return ("TREND" in r or "BULL" in r or "BREAKOUT" in r) and "COLLAPS" not in r


def compute_market_quality_score(
    *,
    predictive_allow: bool = True,
    predictive_conf: float = 0.0,
    policy_pass: bool = False,
    continuation_pass: bool = False,
    continuation_score: float = 0.0,
    regime: str = "UNKNOWN",
    btc_bias: str = "neutral",
    trap: float = 0.0,
    exec_q: float = 0.5,
    liquidity_score: float = 0.5,
    confidence: float = 0.0,
    confidence_tier: str = "",
) -> dict[str, Any]:
    """Merge continuation, regime, policy, BTC, volatility into one score."""
    tier = str(confidence_tier or "").upper()
    conf = _clamp(max(confidence, predictive_conf))

    cont = _clamp(continuation_score) if continuation_score > 0 else (1.0 if continuation_pass else 0.45)
    policy = 1.0 if policy_pass else 0.42
    if predictive_allow and not policy_pass:
        policy = max(policy, 0.55)
    regime_s = 0.85 if _is_trending(regime) else (0.35 if "LOW_PART" in str(regime).upper() else 0.55)
    btc_s = 0.9 if str(btc_bias).lower() in ("bullish", "bull") else (0.5 if str(btc_bias).lower() == "neutral" else 0.35)
    liq_s = _clamp(liquidity_score if liquidity_score > 0 else exec_q)
    trap_pen = _clamp(1.0 - trap * 1.2)
    tier_boost = 1.0 if tier in ("A", "B") else (0.88 if tier == "C" else 0.75)

    raw = (
        0.22 * cont
        + 0.20 * conf
        + 0.18 * policy
        + 0.14 * regime_s
        + 0.10 * btc_s
        + 0.10 * liq_s
        + 0.06 * trap_pen
    ) * tier_boost
    score = _clamp(raw)

    band = "high" if score >= 0.62 else ("medium" if score >= 0.40 else "low")
    return {
        "market_quality_score": round(score, 4),
        "market_quality_band": band,
        "components": {
            "continuation": round(cont, 3),
            "confidence": round(conf, 3),
            "policy": round(policy, 3),
            "regime": round(regime_s, 3),
            "btc": round(btc_s, 3),
            "liquidity": round(liq_s, 3),
            "trap_penalty": round(trap_pen, 3),
        },
    }


def evaluate_hard_risk_veto(
    *,
    hard_veto: bool = False,
    hard_veto_reason: str = "",
    trap: float = 0.0,
    spread_pct: float = 0.0,
    liquidity_score: float = 0.5,
    market_quality_score: float = 0.5,
    global_exploratory_open: int = 0,
) -> dict[str, Any]:
    """Only layer allowed to set allow=False with size 0."""
    cat_trap = float(getattr(config, "GOVERNANCE_CATASTROPHIC_TRAP", 0.85) or 0.85)
    cat_spread = float(getattr(config, "GOVERNANCE_CATASTROPHIC_SPREAD_PCT", 1.5) or 1.5)
    cat_liq = float(getattr(config, "GOVERNANCE_CATASTROPHIC_LIQ_MIN", 0.12) or 0.12)
    cat_quality = float(getattr(config, "GOVERNANCE_CATASTROPHIC_QUALITY_MIN", 0.18) or 0.18)
    abs_max = int(getattr(config, "SHADOW_ABSOLUTE_MAX_EXPLORATORY_POSITIONS", 12) or 12)
    emergency_mult = float(getattr(config, "GOVERNANCE_EMERGENCY_OPEN_MULT", 1.75) or 1.75)

    reasons: list[str] = []
    if hard_veto:
        reasons.append(str(hard_veto_reason or "hard_veto"))
    if trap >= cat_trap:
        reasons.append("catastrophic_trap")
    if spread_pct >= cat_spread:
        reasons.append("catastrophic_spread")
    if liquidity_score < cat_liq:
        reasons.append("catastrophic_liquidity")
    if market_quality_score < cat_quality:
        reasons.append("catastrophic_market_quality")
    if global_exploratory_open >= int(abs_max * emergency_mult):
        reasons.append("emergency_exploratory_overload")

    blocked = bool(reasons)
    return {
        "layer": LAYER_HARD_RISK,
        "hard_block": blocked,
        "hard_block_reasons": reasons,
        "allow": not blocked,
    }


def compute_position_scale(
    *,
    base_size: float = 1.0,
    market_quality_score: float = 0.5,
    global_open: int = 0,
    pair_expl_count: int = 0,
    regime: str = "UNKNOWN",
    confidence: float = 0.0,
    cluster_mult: float = 1.0,
    bootstrap_active: bool = False,
    exposure_tier_label: str = "FULL",
) -> dict[str, Any]:
    """Soft sizing only — never returns 0."""
    sf = max(SIZE_FLOOR, base_size)
    mods: dict[str, float] = {}

    # Exposure tier → soft steps (BLOCK tier removed as veto)
    tier_map = {
        "FULL": 1.0,
        "REDUCED": float(getattr(config, "GOVERNANCE_SIZE_REDUCED", 0.75) or 0.75),
        "MICRO": float(getattr(config, "GOVERNANCE_SIZE_MICRO", 0.50) or 0.50),
        "BLOCK": float(getattr(config, "GOVERNANCE_SIZE_MICRO", 0.50) or 0.50),
    }
    mods["exposure_tier"] = tier_map.get(str(exposure_tier_label).upper(), 0.75)
    sf *= mods["exposure_tier"]

    # Market quality band
    if market_quality_score >= 0.62:
        mods["market_quality"] = 1.0
    elif market_quality_score >= 0.40:
        mods["market_quality"] = float(getattr(config, "GOVERNANCE_SIZE_MEDIUM", 0.75) or 0.75)
    else:
        mods["market_quality"] = float(getattr(config, "GOVERNANCE_SIZE_LOW", 0.50) or 0.50)
    sf *= mods["market_quality"]

    # Pair cap — telemetry + soft reduce only
    if _is_trending(regime):
        hard_at = int(getattr(config, "SHADOW_PAIR_CAP_TRENDING_HARD_MAX", 3) or 3)
        soft_at = int(getattr(config, "SHADOW_PAIR_CAP_TRENDING_SOFT_AT", 2) or 2)
    else:
        hard_at = int(getattr(config, "SHADOW_PAIR_CAP_DEFAULT_HARD_MAX", 2) or 2)
        soft_at = int(getattr(config, "SHADOW_PAIR_CAP_DEFAULT_SOFT_AT", 1) or 1)
    if pair_expl_count >= hard_at:
        mods["pair_cap"] = float(getattr(config, "SHADOW_PAIR_CAP_SOFT_REDUCE_MULT", 0.35) or 0.35)
    elif pair_expl_count >= soft_at:
        mods["pair_cap"] = float(getattr(config, "SHADOW_PAIR_CAP_SOFT_REDUCE_MULT", 0.35) or 0.35)
    elif pair_expl_count >= 1:
        mods["pair_cap"] = float(getattr(config, "SHADOW_PAIR_CAP_SOFT_SIZE_MULT", 0.45) or 0.45)
    else:
        mods["pair_cap"] = 1.0
    sf *= mods["pair_cap"]

    if cluster_mult < 1.0:
        mods["cluster"] = cluster_mult
        sf *= cluster_mult
    else:
        mods["cluster"] = 1.0

    if bootstrap_active:
        mods["bootstrap"] = min(1.0, float(getattr(config, "GOVERNANCE_BOOTSTRAP_BOOST", 1.05) or 1.05))
        sf = min(1.0, sf * mods["bootstrap"])
    else:
        mods["bootstrap"] = 1.0

    conf_floor = float(getattr(config, "SHADOW_THROTTLE_CONF_FLOOR", 0.55) or 0.55)
    conf_mult = conf_floor + (1.0 - conf_floor) * _clamp(confidence)
    mods["confidence"] = round(conf_mult, 4)
    sf *= conf_mult

    sf = max(SIZE_FLOOR, sf)
    return {
        "layer": LAYER_POSITION_SCALING,
        "size_factor": round(sf, 4),
        "size_modifiers": mods,
        "pair_cap_hard_at": hard_at,
        "pair_cap_soft_at": soft_at,
        "exposure_tier": exposure_tier_label,
    }


def compute_rate_control(
    *,
    regime: str = "UNKNOWN",
    pair_cd_remaining: float = 0.0,
    global_cd_remaining: float = 0.0,
    cycle_entries: int = 0,
    max_cycle: int = 6,
    pair_cd_total_s: float = 600.0,
) -> dict[str, Any]:
    """Adaptive pacing — always returns allow=True with a pacing multiplier."""
    if "VOLAT" in str(regime).upper() or "CHOP" in str(regime).upper():
        regime_mult = float(getattr(config, "GOVERNANCE_RATE_VOLATILE", 0.65) or 0.65)
    elif _is_trending(regime):
        regime_mult = float(getattr(config, "GOVERNANCE_RATE_TRENDING", 0.90) or 0.90)
    else:
        regime_mult = float(getattr(config, "GOVERNANCE_RATE_DEFAULT", 0.80) or 0.80)

    cd_mult = 1.0
    if pair_cd_remaining > 0 and pair_cd_total_s > 0:
        cd_mult = max(0.50, 1.0 - (pair_cd_remaining / pair_cd_total_s) * 0.45)

    stampede = 1.0
    if global_cd_remaining > 0:
        stampede = float(getattr(config, "SHADOW_ANTI_STAMPEDE_SOFT_MULT", 0.85) or 0.85)

    cycle_mult = 1.0
    if cycle_entries >= max_cycle:
        cycle_mult = float(getattr(config, "GOVERNANCE_RATE_CYCLE_CAP", 0.35) or 0.35)

    pacing = max(SIZE_FLOOR, regime_mult * cd_mult * stampede * cycle_mult)
    return {
        "layer": LAYER_RATE_CONTROL,
        "rate_pacing_mult": round(pacing, 4),
        "pair_cd_remaining": round(pair_cd_remaining, 2),
        "global_cd_remaining": round(global_cd_remaining, 2),
        "regime_rate_mult": regime_mult,
        "cooldown_pacing_mult": round(cd_mult, 4),
        "anti_stampede_mult": round(stampede, 4),
        "cycle_pacing_mult": round(cycle_mult, 4),
        "allow": True,
    }


def evaluate_governance(
    pair: str,
    policy_id: str,
    *,
    store: dict[str, Any] | None = None,
    stage: str = "execution",
    cycle: int | None = None,
    entry_type: str = "EXPLORATORY",
    regime: str = "UNKNOWN",
    confidence: float = 0.0,
    predictive_allow: bool = True,
    policy_pass: bool = False,
    confidence_tier: str = "",
    continuation_pass: bool = False,
    continuation_score: float = 0.0,
    btc_bias: str = "neutral",
    trap: float = 0.0,
    exec_q: float = 0.5,
    liquidity_score: float = 0.5,
    spread_pct: float = 0.0,
    hard_veto: bool = False,
    hard_veto_reason: str = "",
    throttle_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Single governance entry point — backward-compatible with evaluate_shadow_throttle output.
    """
    from core.ml import governance_dedup as gdedup

    ctx_id = gdedup.governance_context_id(
        pair, policy_id, stage=stage, cycle=cycle
    )
    cached = gdedup.get_cached_governance(ctx_id)
    if cached is not None:
        gdedup.log_governance_dedup_skip(pair, policy_id, stage=stage)
        return cached

    from core.ml import shadow_throttle as sth

    ts = throttle_state if isinstance(throttle_state, dict) else sth.collect_throttle_inputs(
        pair, policy_id, store=store, entry_type=entry_type, regime=regime, confidence=confidence
    )

    mq = compute_market_quality_score(
        predictive_allow=predictive_allow,
        predictive_conf=confidence,
        policy_pass=policy_pass,
        continuation_pass=continuation_pass,
        continuation_score=continuation_score,
        regime=regime,
        btc_bias=btc_bias,
        trap=trap,
        exec_q=exec_q,
        liquidity_score=liquidity_score,
        confidence=confidence,
        confidence_tier=confidence_tier,
    )
    risk = evaluate_hard_risk_veto(
        hard_veto=hard_veto,
        hard_veto_reason=hard_veto_reason,
        trap=trap,
        spread_pct=spread_pct,
        liquidity_score=liquidity_score,
        market_quality_score=mq["market_quality_score"],
        global_exploratory_open=int(ts.get("global_open") or 0),
    )

    out: dict[str, Any] = {
        "pair": pair,
        "policy_id": policy_id,
        "governance_model": "simplified_v1",
        "throttle_scope": "shadow_only",
        "entry_type_in": str(entry_type or "EXPLORATORY").upper(),
        "regime": str(regime or "UNKNOWN").upper(),
        **ts,
        **mq,
        "governance_layers": {},
    }

    if risk["hard_block"]:
        out.update(
            {
                "allow": False,
                "reason": risk["hard_block_reasons"][0] if risk["hard_block_reasons"] else "hard_risk",
                "block_hard": True,
                "block_soft": False,
                "limit_mode": "HARD_BLOCK",
                "blocking_rule": LAYER_HARD_RISK,
                "hard_block_reasons": risk["hard_block_reasons"],
                "size_factor": 0.0,
                "effective_size_factor": 0.0,
                "exposure_tier": "BLOCK",
                "shadow_quota_pass": False,
                "cooldown_pass": False,
            }
        )
        out["governance_layers"] = {LAYER_HARD_RISK: risk}
        out = gdedup.cache_governance_result(ctx_id, out)
        _emit_governance_flow(out, ctx_id=ctx_id)
        gdedup.log_governance_finalized(pair, policy_id, stage=stage)
        return out

    scale = compute_position_scale(
        base_size=float(ts.get("base_size_factor") or 1.0),
        market_quality_score=mq["market_quality_score"],
        global_open=int(ts.get("global_open") or 0),
        pair_expl_count=int(ts.get("pair_expl_count") or 0),
        regime=str(regime or ""),
        confidence=confidence,
        cluster_mult=float(ts.get("cluster_mult") or 1.0),
        bootstrap_active=bool(ts.get("bootstrap_active")),
        exposure_tier_label=str(ts.get("exposure_tier") or "FULL"),
    )
    rate = compute_rate_control(
        regime=str(regime or ""),
        pair_cd_remaining=float(ts.get("pair_cd_remaining") or 0),
        global_cd_remaining=float(ts.get("global_cd_remaining") or 0),
        cycle_entries=int(ts.get("cycle_entries") or 0),
        max_cycle=int(ts.get("max_cycle") or 6),
        pair_cd_total_s=float(ts.get("expl_cd") or 600),
    )

    eff = max(SIZE_FLOOR, scale["size_factor"] * rate["rate_pacing_mult"])
    eff = min(1.0, eff)

    fresh_factor = float(ts.get("fresh_pair_factor") or 1.0)
    regime_count = int(ts.get("regime_count") or 0)
    regime_sat = 1.0
    if regime_count >= int(getattr(config, "SHADOW_MAX_EXPLORATORY_PER_REGIME", 2) or 2):
        regime_sat = float(getattr(config, "SHADOW_REGIME_SATURATION_FLOOR", 0.35) or 0.35)

    out.update(
        {
            "allow": True,
            "reason": "ok_governance",
            "block_hard": False,
            "block_soft": eff < 0.75,
            "limit_mode": "ALLOW" if eff >= 0.75 else "SOFT_LIMIT",
            "soft_limit_applied": eff < 0.75,
            "size_factor": round(scale["size_factor"], 4),
            "effective_size_factor": round(eff, 4),
            "exposure_tier": scale["exposure_tier"],
            "shadow_quota_pass": True,
            "cooldown_pass": True,
            "cooldown_softened": (
                rate["cooldown_pacing_mult"] < 0.99
                or rate["anti_stampede_mult"] < 0.99
                or float(ts.get("pair_cd_remaining") or 0) > 0
                or float(ts.get("global_cd_remaining") or 0) > 0
            ),
            "anti_stampede_soft": rate["anti_stampede_mult"] < 0.99,
            "size_penalty_applied": eff < 1.0,
            "size_modifiers": scale["size_modifiers"],
            "rate_pacing_mult": rate["rate_pacing_mult"],
            "predictive_allow": predictive_allow,
            "policy_pass": policy_pass,
            "confidence_tier": str(confidence_tier or "").upper(),
            "entry_type_hint": "MICRO_EXPLORATORY" if eff < 0.5 else "EXPLORATORY",
            "global_positions": int(ts.get("global_open") or 0),
            "pair_cooldown_remaining": float(ts.get("pair_cd_remaining") or 0),
            "global_cooldown_remaining": float(ts.get("global_cd_remaining") or 0),
            "fresh_pair_bonus": fresh_factor < 1.0,
            "fresh_pair_factor": fresh_factor,
            "regime_count": regime_count,
            "regime_saturation_mult": regime_sat,
            "regime_saturation_applied": regime_sat < 1.0,
            "regime_hard_softened": regime_sat < 1.0,
            "pair_cluster_mult": float(ts.get("cluster_mult") or 1.0),
            "pair_cluster_open": int(ts.get("pair_cluster_open") or 0),
            "confidence_throttle_mult": scale["size_modifiers"].get("confidence", 1.0),
            "softening_eligible": mq["market_quality_score"] >= 0.40 and policy_pass,
            "soft_throttle_mode": True,
            "bootstrap_active": bool(ts.get("bootstrap_active")),
        }
    )
    out["governance_layers"] = {
        LAYER_HARD_RISK: risk,
        LAYER_MARKET_QUALITY: mq,
        LAYER_POSITION_SCALING: scale,
        LAYER_RATE_CONTROL: rate,
    }
    out = gdedup.cache_governance_result(ctx_id, out)
    _emit_governance_flow(out, ctx_id=ctx_id)
    gdedup.log_governance_finalized(pair, policy_id, stage=stage)
    return out


def _emit_governance_flow(out: dict[str, Any], *, ctx_id: str = "") -> None:
    if not bool(getattr(config, "GOVERNANCE_FLOW_LOG", True)):
        return
    try:
        from core.ml import governance_dedup as gdedup

        cid = ctx_id or str(out.get("governance_context_id") or "")
        if cid and gdedup.should_skip_governance_emit(cid):
            return
        if cid:
            gdedup.mark_governance_emitted(cid)
    except Exception:
        pass
    try:
        from core.ops.shadow_log_efficiency import log_verbose_info

        log_verbose_info(
            log,
            "[GOVERNANCE_FLOW] pair=%s policy=%s decision=%s size=%.4f "
            "mq_score=%.3f mq_band=%s hard_block=%s rule=%s "
            "pair_pos=%s rate_mult=%.3f scope=%s",
            out.get("pair"),
            out.get("policy_id"),
            "ALLOW" if out.get("allow") else "HARD_BLOCK",
            float(out.get("effective_size_factor") or 0),
            float(out.get("market_quality_score") or 0),
            out.get("market_quality_band"),
            out.get("block_hard"),
            out.get("blocking_rule") or out.get("reason"),
            out.get("pair_positions"),
            float(out.get("rate_pacing_mult") or 1),
            out.get("throttle_scope"),
        )
    except Exception:
        pass
