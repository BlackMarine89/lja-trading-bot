"""
Live ranking selector — cross-pair consensus ranking + Top-N entry selection.

Instead of first-fit watchlist order, score all qualified candidates then open
the best N according to available capital slots.
"""

from __future__ import annotations

import logging
from typing import Any

import config
from core.intelligence.consensus_engine import (
    apply_consensus_to_trace,
    consensus_ranking_enabled,
)

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _candidate_regime(c: dict[str, Any]) -> str:
    reg = str(c.get("pre_regime") or "")
    if reg:
        return reg
    trace = c.get("decision_trace") or {}
    reg = str(trace.get("regime") or "")
    if reg:
        return reg
    sig = c.get("signal")
    return str(getattr(sig, "regime", "") or "")


def _candidate_strategy(c: dict[str, Any]) -> str:
    sig = c.get("signal")
    if sig is not None:
        name = str(getattr(sig, "strategy_name", "") or "")
        if name:
            return name
    trace = c.get("decision_trace") or {}
    return str(trace.get("strategy") or trace.get("strategy_name") or "")


def is_candidate_live_committable(c: dict[str, Any]) -> tuple[bool, str]:
    """False when live_commit would reject this candidate (per-strategy live gates)."""
    try:
        from core.risk.strategy_live_gate import is_strategy_live_committable

        ok, reason = is_strategy_live_committable(
            _candidate_strategy(c),
            _candidate_regime(c),
        )
        return ok, reason
    except Exception:
        log.debug("[LIVE_RANK_FILTER] committable check skipped", exc_info=True)
        return True, ""


def filter_live_committable_candidates(
    candidates: list[dict[str, Any]],
    *,
    engine: Any | None = None,
) -> list[dict[str, Any]]:
    """Drop ranking slots for strategies blocked at live_commit (deadlock prevention)."""
    del engine  # reserved for future conviction / full-ml lane filters
    if not candidates:
        return []
    kept: list[dict[str, Any]] = []
    skipped: list[tuple[str, str]] = []
    for c in candidates:
        ok, reason = is_candidate_live_committable(c)
        if ok:
            kept.append(c)
        else:
            skipped.append((str(c.get("pair") or "?"), reason))
    if skipped:
        detail = ", ".join(f"{p}:{r}" for p, r in skipped[:6])
        if len(skipped) > 6:
            detail += "..."
        log.info(
            "[LIVE_RANK_FILTER] skipped=%s kept=%s detail=%s",
            len(skipped),
            len(kept),
            detail,
        )
    return kept


def build_entry_candidate(
    *,
    pair: str,
    signal: Any,
    decision_trace: dict[str, Any],
    post_pred: dict[str, Any],
    pre_pred: dict[str, Any] | None = None,
    current_price_quote: float = 0.0,
    pre_regime: str = "",
    ob_met: Any = None,
    eff: int = 0,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """Package a fully qualified pair for ranking / deferred commit."""
    trace = apply_consensus_to_trace(
        dict(decision_trace),
        predictive_pre=post_pred or pre_pred,
        btc_bias=btc_bias,
    )
    return {
        "pair": pair,
        "signal": signal,
        "decision_trace": trace,
        "post_pred": post_pred,
        "pre_pred": pre_pred or {},
        "current_price_quote": float(current_price_quote or 0),
        "pre_regime": str(pre_regime or ""),
        "ob_met": ob_met,
        "eff": int(eff or 0),
        "btc_bias": str(btc_bias or "neutral"),
        "consensus_score": _f(trace.get("consensus_score")),
        "final_edge_score": _f(trace.get("final_edge_score")),
        "final_live_score": _f(trace.get("final_live_score")),
        "trade_grade": str(trace.get("trade_grade") or ""),
        "execution_confidence": _f(trace.get("execution_confidence")),
    }


def rank_entry_candidates(
    candidates: list[dict[str, Any]],
    *,
    engine: Any | None = None,
) -> list[dict[str, Any]]:
    """Sort by adaptive rank score (consensus + pair + celah), then edge/live."""
    candidates = filter_live_committable_candidates(candidates, engine=engine)
    try:
        from core.intelligence.consensus_adaptive_gate import (
            apply_adaptive_ranking,
            effective_consensus_min_score,
        )
        from core.intelligence.consensus_regime_gate import (
            consensus_regime_gate_enabled,
            effective_consensus_min_score_for_regime,
        )

        min_sc = effective_consensus_min_score()
        ranked_in = apply_adaptive_ranking(candidates, engine=engine)
    except Exception:
        min_sc = float(getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0)
        ranked_in = candidates
        consensus_regime_gate_enabled = lambda: False  # type: ignore
        effective_consensus_min_score_for_regime = lambda _r: min_sc  # type: ignore

    try:
        from core.intelligence.entry_quality_commander import apply_entry_quality_ranking

        ranked_in = apply_entry_quality_ranking(ranked_in, engine=engine)
    except Exception:
        log.debug("[ENTRY_QUALITY] ranking apply skipped", exc_info=True)

    def _floor_for(c: dict[str, Any]) -> float:
        pair = str(c.get("pair") or "")
        reg = str(
            c.get("pre_regime")
            or (c.get("decision_trace") or {}).get("regime")
            or ""
        )
        try:
            from core.intelligence.adaptive_pair_entry_profile import effective_consensus_min_for_pair

            floor, _prof = effective_consensus_min_for_pair(pair, reg)
            return floor
        except Exception:
            return (
                effective_consensus_min_score_for_regime(reg)
                if consensus_regime_gate_enabled()
                else min_sc
            )

    def _key(c: dict[str, Any]) -> tuple:
        try:
            from core.intelligence.entry_quality_commander import ranking_sort_key

            return ranking_sort_key(c, floor=_floor_for(c))
        except Exception:
            cs = _f(c.get("adaptive_rank_score", c.get("consensus_score")))
            if _f(c.get("consensus_score")) < _floor_for(c):
                cs = cs - 1000.0
            return (
                cs,
                _f(c.get("final_edge_score")),
                _f(c.get("final_live_score")),
                _f(c.get("execution_confidence")),
            )

    ranked = sorted(ranked_in, key=_key, reverse=True)
    try:
        from core.intelligence.sector_commander import prioritize_candidates_by_sector

        return prioritize_candidates_by_sector(ranked, engine)
    except Exception:
        return ranked


def entry_slots_for_cycle(
    risk: Any,
    engine: Any,
    *,
    btc_bias: str | None = None,
) -> int:
    """How many new entries this cycle may open."""
    from core.risk.adaptive_compression import should_block_standard_entry_for_compression
    from core.risk.exposure_governance import (
        effective_exposure_count,
        standard_entry_ceiling,
        using_bullish_reserve_band,
    )

    eff = effective_exposure_count(risk=risk, engine=engine)
    bias = str(
        btc_bias
        or getattr(engine, "current_btc_bias", None)
        or "neutral"
    )
    ceiling, base_tgt, reserve_n, _ml_reserved = standard_entry_ceiling(risk=risk, btc_bias=bias)

    if eff >= ceiling:
        return 0

    blocked, reason = should_block_standard_entry_for_compression(
        risk, eff, btc_bias=bias
    )
    if blocked:
        return 0

    slot_detail: dict = {}
    try:
        from core.intelligence.consensus_adaptive_gate import compute_consensus_top_n

        per_cycle, slot_detail = compute_consensus_top_n(risk=risk, engine=engine)
    except Exception:
        per_cycle = int(getattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 4) or 4)
    headroom = max(0, int(ceiling) - int(eff))
    slots = max(0, min(per_cycle, headroom))

    try:
        from core.intelligence.market_conviction_engine import cap_entry_slots_by_conviction

        slots = cap_entry_slots_by_conviction(slots, engine)
    except Exception:
        pass

    if slot_detail or per_cycle != int(getattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 4) or 4):
        log.info(
            "[ENTRY_SLOTS] per_cycle=%s base=%s stress=%s boost=%s floor=%s cap=%s "
            "stress_level=%s eff=%s ceiling=%s headroom=%s final=%s deploy_frac=%s",
            per_cycle,
            slot_detail.get("base", "?"),
            slot_detail.get("stress_reduce", 0),
            slot_detail.get("boost", 0),
            slot_detail.get("floor", "?"),
            slot_detail.get("cap", "?"),
            slot_detail.get("stress_level", "?"),
            eff,
            ceiling,
            headroom,
            slots,
            slot_detail.get("deploy_frac", "n/a"),
        )

    if slots > 0 and using_bullish_reserve_band(eff=eff, risk=risk, btc_bias=bias):
        log.info(
            "[BULLISH_RESERVE] eff=%s base=%s ceiling=%s reserve=%s slots=%s btc=%s",
            eff,
            base_tgt,
            ceiling,
            reserve_n,
            slots,
            bias,
        )
    elif slots <= 0 and eff >= base_tgt and reserve_n > 0:
        log.debug(
            "[BULLISH_RESERVE] inactive eff=%s base=%s btc=%s reason=%s",
            eff,
            base_tgt,
            bias,
            reason or "not_bullish_or_at_ceiling",
        )
    return slots


def rank_and_select(
    candidates: list[dict[str, Any]],
    *,
    max_n: int,
    min_consensus_score: float | None = None,
    engine: Any | None = None,
) -> list[dict[str, Any]]:
    """Rank all candidates and return top max_n above consensus floor."""
    if not candidates or max_n <= 0:
        return []
    ranked = rank_entry_candidates(candidates, engine=engine)
    if min_consensus_score is not None:
        min_sc = float(min_consensus_score)
    else:
        try:
            from core.intelligence.consensus_adaptive_gate import effective_consensus_min_score

            min_sc = effective_consensus_min_score()
        except Exception:
            min_sc = float(getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0)
    try:
        from core.intelligence.consensus_regime_gate import (
            consensus_regime_gate_enabled,
            effective_consensus_min_score_for_regime,
        )
    except Exception:
        consensus_regime_gate_enabled = lambda: False  # type: ignore
        effective_consensus_min_score_for_regime = lambda _r: min_sc  # type: ignore

    conviction_boost = 0.0
    try:
        from core.intelligence.market_conviction_engine import conviction_consensus_floor_boost

        conviction_boost = conviction_consensus_floor_boost(engine)
    except Exception:
        pass

    def _floor(c: dict[str, Any]) -> float:
        if min_consensus_score is not None:
            base_floor = min_sc
        else:
            pair = str(c.get("pair") or "")
            reg = str(
                c.get("pre_regime")
                or (c.get("decision_trace") or {}).get("regime")
                or ""
            )
            try:
                from core.intelligence.adaptive_pair_entry_profile import effective_consensus_min_for_pair

                base_floor, _ = effective_consensus_min_for_pair(pair, reg)
            except Exception:
                if consensus_regime_gate_enabled():
                    base_floor = effective_consensus_min_score_for_regime(reg)
                else:
                    base_floor = min_sc
        return round(max(45.0, base_floor + conviction_boost), 2)

    eligible = [c for c in ranked if _f(c.get("consensus_score")) >= _floor(c)]
    picked = eligible[:max_n]
    try:
        from core.intelligence.consensus_adaptive_gate import log_adaptive_ranking

        log_adaptive_ranking(picked)
    except Exception:
        pass
    return picked


def log_consensus_ranking(
    selected: list[dict[str, Any]],
    all_candidates: list[dict[str, Any]],
    *,
    engine: Any | None = None,
) -> None:
    """Emit hedge-fund style ranking table to log."""
    ranked = rank_entry_candidates(all_candidates, engine=engine)
    if not ranked:
        return
    lines = ["CONSENSUS_RANKING | pair consensus quality final_rank edge live grade"]
    for i, c in enumerate(ranked[:15], start=1):
        mark = "→" if c in selected else " "
        lines.append(
            f"  {mark} #{i:2d} {c.get('pair','?'):14s} "
            f"{_f(c.get('consensus_score')):5.1f} "
            f"{_f(c.get('entry_quality_score')):5.1f} "
            f"{_f(c.get('final_rank_score', c.get('consensus_score'))):5.1f} "
            f"{_f(c.get('final_edge_score')):5.3f} "
            f"{_f(c.get('final_live_score')):4.2f} "
            f"{c.get('trade_grade','')}"
        )
    log.info("\n".join(lines))
    try:
        from core.intelligence.entry_quality_commander import log_entry_quality_ranking

        log_entry_quality_ranking(ranked, selected=selected)
    except Exception:
        pass


def ranking_enabled_for_engine(engine: Any) -> bool:
    if not consensus_ranking_enabled():
        return False
    return str(getattr(engine, "mode", "") or "").lower() == "live"
