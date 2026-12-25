"""
Adaptive per-pair entry profile — winners easier, losers stricter, neutral interpolated.

Uses rolling CONSENSUS_CONT pair stats from consensus_adaptive_gate.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _enabled() -> bool:
    return bool(getattr(config, "ADAPTIVE_PAIR_ENTRY_ENABLED", True))


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _pair_stats(pair: str, stats: dict[str, dict[str, Any]] | None) -> dict[str, Any] | None:
    from core.intelligence.consensus_adaptive_gate import pair_trade_stats

    pmap = stats if stats is not None else pair_trade_stats()
    return pmap.get(str(pair or "").strip())


def pair_entry_tier(pair: str, stats: dict[str, dict[str, Any]] | None = None) -> str:
    from core.intelligence.consensus_adaptive_gate import pair_adaptive_tier

    if not _enabled():
        return "off"
    return pair_adaptive_tier(pair, stats)


def _interpolate_neutral(wr: float) -> float:
    """Map WR between bad/good → 0..1 (0=loser side, 1=winner side)."""
    bad = float(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_BAD_WR", 0.35) or 0.35)
    good = float(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_GOOD_WR", 0.55) or 0.55)
    if good <= bad:
        return 0.5
    t = (wr - bad) / (good - bad)
    return max(0.0, min(1.0, t))


def _blend(loser_val: float, winner_val: float, t: float) -> float:
    return loser_val + t * (winner_val - loser_val)


def get_pair_entry_profile(
    pair: str,
    stats: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Per-pair entry adjustments (negative consensus delta = easier entry).
    """
    base: dict[str, Any] = {
        "enabled": _enabled(),
        "pair": str(pair or ""),
        "tier": "off",
        "wr": None,
        "n": 0,
        "pnl": 0.0,
        "consensus_min_delta": 0.0,
        "live_score_threshold_delta": 0.0,
        "sector_early_filter_delta": 0.0,
        "sector_veto_delta": 0.0,
        "sector_weak_delta": 0.0,
        "exceptional_quality": float(
            getattr(config, "SECTOR_COMMANDER_EXCEPTIONAL_QUALITY", 90) or 90
        ),
        "rank_boost_extra": 0.0,
    }
    if not _enabled():
        return base

    tier = pair_entry_tier(pair, stats)
    s = _pair_stats(pair, stats)
    base["tier"] = tier
    if s:
        base["wr"] = round(_f(s.get("wr"), 0.5), 4)
        base["n"] = int(s.get("n") or 0)
        base["pnl"] = round(_f(s.get("pnl")), 4)

    w_cons = float(getattr(config, "ADAPTIVE_PAIR_WINNER_CONSENSUS_DELTA", -10) or -10)
    l_cons = float(getattr(config, "ADAPTIVE_PAIR_LOSER_CONSENSUS_DELTA", 12) or 12)
    w_live = float(getattr(config, "ADAPTIVE_PAIR_WINNER_LIVE_SCORE_DELTA", -0.25) or -0.25)
    l_live = float(getattr(config, "ADAPTIVE_PAIR_LOSER_LIVE_SCORE_DELTA", 0.40) or 0.40)
    w_searly = float(getattr(config, "ADAPTIVE_PAIR_WINNER_SECTOR_EARLY_DELTA", -8) or -8)
    l_searly = float(getattr(config, "ADAPTIVE_PAIR_LOSER_SECTOR_EARLY_DELTA", 5) or 5)
    w_sveto = float(getattr(config, "ADAPTIVE_PAIR_WINNER_SECTOR_VETO_DELTA", -5) or -5)
    l_sveto = float(getattr(config, "ADAPTIVE_PAIR_LOSER_SECTOR_VETO_DELTA", 5) or 5)
    w_exc = float(getattr(config, "ADAPTIVE_PAIR_WINNER_EXCEPTIONAL_QUALITY", 82) or 82)
    l_exc = float(getattr(config, "ADAPTIVE_PAIR_LOSER_EXCEPTIONAL_QUALITY", 95) or 95)
    explore_cons = float(getattr(config, "ADAPTIVE_PAIR_EXPLORE_CONSENSUS_DELTA", -2) or -2)

    if tier == "good":
        base.update(
            {
                "consensus_min_delta": w_cons,
                "live_score_threshold_delta": w_live,
                "sector_early_filter_delta": w_searly,
                "sector_veto_delta": w_sveto,
                "sector_weak_delta": w_sveto,
                "exceptional_quality": w_exc,
                "rank_boost_extra": float(getattr(config, "ADAPTIVE_PAIR_WINNER_RANK_EXTRA", 3) or 3),
            }
        )
    elif tier == "weak":
        base.update(
            {
                "consensus_min_delta": l_cons,
                "live_score_threshold_delta": l_live,
                "sector_early_filter_delta": l_searly,
                "sector_veto_delta": l_sveto,
                "sector_weak_delta": l_sveto,
                "exceptional_quality": l_exc,
                "rank_boost_extra": float(getattr(config, "ADAPTIVE_PAIR_LOSER_RANK_EXTRA", -4) or -4),
            }
        )
    elif tier == "neutral" and s:
        t = _interpolate_neutral(_f(s.get("wr"), 0.5))
        base.update(
            {
                "consensus_min_delta": round(_blend(l_cons, w_cons, t), 2),
                "live_score_threshold_delta": round(_blend(l_live, w_live, t), 3),
                "sector_early_filter_delta": round(_blend(l_searly, w_searly, t), 2),
                "sector_veto_delta": round(_blend(l_sveto, w_sveto, t), 2),
                "sector_weak_delta": round(_blend(l_sveto, w_sveto, t), 2),
                "exceptional_quality": round(_blend(l_exc, w_exc, t), 1),
                "rank_boost_extra": round(_blend(-2.0, 1.5, t), 2),
                "neutral_blend": round(t, 3),
            }
        )
    elif tier == "explore":
        base["consensus_min_delta"] = explore_cons
        base["sector_early_filter_delta"] = -3.0
        base["exceptional_quality"] = float(
            getattr(config, "ADAPTIVE_PAIR_EXPLORE_EXCEPTIONAL_QUALITY", 88) or 88
        )

    return base


def effective_consensus_min_for_pair(
    pair: str,
    regime: str,
    *,
    stats: dict[str, dict[str, Any]] | None = None,
) -> tuple[float, dict[str, Any]]:
    from core.intelligence.consensus_regime_gate import effective_consensus_min_score_for_regime

    base = effective_consensus_min_score_for_regime(regime)
    prof = get_pair_entry_profile(pair, stats)
    adj = round(max(45.0, base + _f(prof.get("consensus_min_delta"))), 2)
    prof["consensus_min_base"] = base
    prof["consensus_min_effective"] = adj
    return adj, prof


def sector_thresholds_for_pair(
    pair: str,
    stats: dict[str, dict[str, Any]] | None = None,
) -> dict[str, float]:
    prof = get_pair_entry_profile(pair, stats)
    early_base = float(getattr(config, "SECTOR_COMMANDER_EARLY_FILTER_SCORE", 35) or 35)
    veto_base = float(getattr(config, "SECTOR_COMMANDER_VETO_SCORE", 30) or 30)
    weak_base = float(getattr(config, "SECTOR_COMMANDER_WEAK_SCORE", 40) or 40)
    return {
        "early_filter_floor": max(12.0, early_base + _f(prof.get("sector_early_filter_delta"))),
        "veto_score": max(15.0, veto_base + _f(prof.get("sector_veto_delta"))),
        "weak_score": max(20.0, weak_base + _f(prof.get("sector_weak_delta"))),
        "exceptional_quality": _f(prof.get("exceptional_quality"), 90.0),
    }


def pair_execution_gate_adjustments(
    pair: str,
    stats: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Per-pair execution gate deltas (negative = easier pass).

  Proven repeat winners keep trading under strict global gates; losers get tighter.
    """
    out: dict[str, Any] = {
        "enabled": _enabled(),
        "pair": str(pair or ""),
        "tier": "off",
        "wr": None,
        "n": 0,
        "min_exec_conf_delta": 0.0,
        "min_exec_q_delta": 0.0,
        "microstructure_exec_delta": 0.0,
    }
    if not _enabled():
        return out

    tier = pair_entry_tier(pair, stats)
    s = _pair_stats(pair, stats)
    out["tier"] = tier
    if s:
        out["wr"] = round(_f(s.get("wr"), 0.5), 4)
        out["n"] = int(s.get("n") or 0)

    w_conf = float(getattr(config, "ADAPTIVE_PAIR_WINNER_EXEC_CONF_DELTA", -0.06) or -0.06)
    l_conf = float(getattr(config, "ADAPTIVE_PAIR_LOSER_EXEC_CONF_DELTA", 0.05) or 0.05)
    w_eq = float(getattr(config, "ADAPTIVE_PAIR_WINNER_EXEC_Q_DELTA", -0.08) or -0.08)
    l_eq = float(getattr(config, "ADAPTIVE_PAIR_LOSER_EXEC_Q_DELTA", 0.06) or 0.06)
    w_micro = float(getattr(config, "ADAPTIVE_PAIR_WINNER_MICRO_EXEC_DELTA", -0.05) or -0.05)
    l_micro = float(getattr(config, "ADAPTIVE_PAIR_LOSER_MICRO_EXEC_DELTA", 0.04) or 0.04)
    explore_conf = float(getattr(config, "ADAPTIVE_PAIR_EXPLORE_EXEC_CONF_DELTA", -0.02) or -0.02)
    explore_eq = float(getattr(config, "ADAPTIVE_PAIR_EXPLORE_EXEC_Q_DELTA", -0.03) or -0.03)

    if tier == "good":
        out["min_exec_conf_delta"] = w_conf
        out["min_exec_q_delta"] = w_eq
        out["microstructure_exec_delta"] = w_micro
    elif tier == "weak":
        out["min_exec_conf_delta"] = l_conf
        out["min_exec_q_delta"] = l_eq
        out["microstructure_exec_delta"] = l_micro
    elif tier == "neutral" and s:
        t = _interpolate_neutral(_f(s.get("wr"), 0.5))
        out["min_exec_conf_delta"] = round(_blend(l_conf, w_conf, t), 4)
        out["min_exec_q_delta"] = round(_blend(l_eq, w_eq, t), 4)
        out["microstructure_exec_delta"] = round(_blend(l_micro, w_micro, t), 4)
        out["neutral_blend"] = round(t, 3)
    elif tier == "explore":
        out["min_exec_conf_delta"] = explore_conf
        out["min_exec_q_delta"] = explore_eq

    return out


def combined_execution_gate_thresholds(
    pair: str,
    *,
    base_min_conf: float,
    base_min_exec_q: float,
    base_micro_exec: float,
    stats: dict[str, dict[str, Any]] | None = None,
) -> tuple[float, float, float, dict[str, Any]]:
    """Apply pair memory + busy-session readiness to execution floors."""
    padj = pair_execution_gate_adjustments(pair, stats)
    try:
        from core.ops.wib_trading_session import session_execution_readiness

        sadj = session_execution_readiness()
    except Exception:
        sadj = {"enabled": False, "min_exec_conf_delta": 0.0, "min_exec_q_delta": 0.0}

    conf_floor = float(
        getattr(config, "WIB_SESSION_BUSY_EXEC_CONF_FLOOR", 0.40) or 0.40
    )
    q_floor = float(getattr(config, "WIB_SESSION_BUSY_EXEC_Q_FLOOR", 0.35) or 0.35)
    micro_floor = 0.25

    min_conf = max(
        conf_floor,
        base_min_conf
        + _f(padj.get("min_exec_conf_delta"))
        + _f(sadj.get("min_exec_conf_delta")),
    )
    min_exec_q = max(
        q_floor,
        base_min_exec_q
        + _f(padj.get("min_exec_q_delta"))
        + _f(sadj.get("min_exec_q_delta")),
    )
    min_micro = max(
        micro_floor,
        base_micro_exec + _f(padj.get("microstructure_exec_delta")),
    )
    detail = {
        "pair_adjustments": padj,
        "session_readiness": sadj,
        "effective_min_exec_conf": round(min_conf, 4),
        "effective_min_exec_q": round(min_exec_q, 4),
        "effective_micro_exec": round(min_micro, 4),
    }
    return min_conf, min_exec_q, min_micro, detail


def apply_pair_profile_to_ranking_row(row: dict[str, Any]) -> dict[str, Any]:
    if not _enabled():
        return row
    pair = str(row.get("pair") or "")
    prof = get_pair_entry_profile(pair)
    extra = _f(prof.get("rank_boost_extra"))
    if abs(extra) < 1e-6:
        row["adaptive_pair_entry_profile"] = prof
        return row
    out = dict(row)
    base = _f(out.get("adaptive_rank_score") or out.get("consensus_score"))
    out["adaptive_rank_score"] = round(base + extra, 3)
    out["adaptive_pair_entry_extra"] = round(extra, 3)
    out["adaptive_pair_entry_profile"] = prof
    return out
