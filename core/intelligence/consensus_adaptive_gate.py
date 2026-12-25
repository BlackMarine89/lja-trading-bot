"""
Adaptive CONSENSUS pair selection + strategy stress governance.

Pair ranking boosts proven winners and deprioritizes losers. When rolling
CONSENSUS_CONT win rate collapses, stress governance raises entry bars,
reduces Top-N, and can block the relaxed consensus-fallback path so the bot
routes through regime strategies (TREND / MEAN_REV / BREAKOUT / EARLY_MOMENTUM).
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_TRADES_JSONL = _REPO / "data" / "trades.jsonl"


def _enabled() -> bool:
    return bool(getattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True))


def _pair_window() -> int:
    return max(10, int(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_WINDOW", 40) or 40))


def _min_trades() -> int:
    return max(2, int(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_MIN_TRADES", 3) or 3))


def _load_recent_consensus_trades(max_rows: int = 500) -> list[dict[str, Any]]:
    if not _TRADES_JSONL.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with _TRADES_JSONL.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    t = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(t.get("strategy") or "") != "CONSENSUS_CONT":
                    continue
                if "counts_toward_strategy_learning" in t:
                    if not bool(t.get("counts_toward_strategy_learning")):
                        continue
                elif str(t.get("trade_outcome_class") or "") in ("excluded", "system_failure"):
                    continue
                rows.append(t)
    except OSError:
        return []
    return rows[-max_rows:]


def pair_trade_stats(*, window: int | None = None) -> dict[str, dict[str, Any]]:
    """Per-pair WR and counts over recent CONSENSUS closes."""
    win = _pair_window() if window is None else max(10, int(window))
    rows = _load_recent_consensus_trades(max_rows=max(120, win * 3))
    by_pair: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in rows:
        pair = str(t.get("pair") or "").strip()
        if pair:
            by_pair[pair].append(t)

    out: dict[str, dict[str, Any]] = {}
    for pair, all_rows in by_pair.items():
        sample = all_rows[-win:]
        wins = losses = be = 0
        pnl = 0.0
        for t in sample:
            r = str(t.get("result") or "").lower()
            if r == "win":
                wins += 1
            elif r == "loss":
                losses += 1
            else:
                be += 1
            for k in ("realized_pnl_quote", "pnl_quote"):
                try:
                    pnl += float(t.get(k) or 0)
                    break
                except (TypeError, ValueError):
                    pass
        decided = wins + losses
        wr = (wins / decided) if decided > 0 else 0.5
        out[pair] = {
            "n": len(sample),
            "wins": wins,
            "losses": losses,
            "breakeven": be,
            "wr": wr,
            "pnl": round(pnl, 4),
        }
    return out


def effective_explore_boost() -> float:
    """Shrink exploration when global CONSENSUS WR is weak."""
    base = float(getattr(config, "CONSENSUS_ADAPTIVE_EXPLORE_BOOST", 0.5) or 0.5)
    stressed = float(
        getattr(config, "CONSENSUS_ADAPTIVE_WR_EXPLORE_STRESSED", 0.5) or 0.5
    )
    floor_wr = float(
        getattr(config, "CONSENSUS_ADAPTIVE_WR_EXPLORE_FLOOR", 0.40) or 0.40
    )
    if not _enabled():
        return base
    roll = rolling_consensus_wr()
    wr = float(roll.get("wr") or 0.5)
    if wr < floor_wr:
        return stressed
    if wr < 0.45:
        return base * 0.5
    return base


def celah_rank_boost(
    pair: str,
    candidate: dict[str, Any] | None = None,
    *,
    engine: Any | None = None,
) -> float:
    """Boost ranking for decoupled-alpha (celah) pairs under stress."""
    if not bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
        return 0.0
    if not bool(getattr(config, "CONSENSUS_ADAPTIVE_CELAH_RANK_ENABLED", True)):
        return 0.0

    tier = "NONE"
    if candidate:
        trace = candidate.get("decision_trace") or {}
        celah = trace.get("celah") or {}
        tier = str(celah.get("tier") or "NONE")
        if tier == "NONE" and bool(celah.get("is_celah")):
            score = float(celah.get("score") or 0)
            strong = float(getattr(config, "STRESS_CELAH_STRONG_MIN", 0.62) or 0.62)
            moderate = float(getattr(config, "STRESS_CELAH_MODERATE_MIN", 0.48) or 0.48)
            if score >= strong:
                tier = "STRONG"
            elif score >= moderate:
                tier = "MODERATE"

    if tier == "NONE" and engine is not None:
        try:
            from core.intelligence.opportunity_under_stress import lookup_celah_from_scanner

            celah = lookup_celah_from_scanner(engine, pair)
            tier = str(celah.get("celah_tier") or "NONE")
            if tier == "NONE" and bool(celah.get("is_celah")):
                sc = float(celah.get("celah_score") or 0)
                if sc >= float(getattr(config, "STRESS_CELAH_STRONG_MIN", 0.62) or 0.62):
                    tier = "STRONG"
                elif sc >= float(getattr(config, "STRESS_CELAH_MODERATE_MIN", 0.48) or 0.48):
                    tier = "MODERATE"
        except Exception:
            pass

    if tier == "STRONG":
        return float(getattr(config, "CONSENSUS_ADAPTIVE_CELAH_BOOST_STRONG", 4.0) or 4.0)
    if tier == "MODERATE":
        return float(getattr(config, "CONSENSUS_ADAPTIVE_CELAH_BOOST_MODERATE", 2.0) or 2.0)
    return 0.0


def adaptive_pair_boost(pair: str, stats: dict[str, dict[str, Any]] | None = None) -> float:
    """
    Score adjustment for ranking — positive favors pair, negative deprioritizes.
    Never hard-blocks; churn ban / min score still apply separately.
    """
    if not _enabled():
        return 0.0
    ps = str(pair or "").strip()
    if not ps:
        return 0.0

    good_wr = float(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_GOOD_WR", 0.55) or 0.55)
    bad_wr = float(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_BAD_WR", 0.35) or 0.35)
    boost_max = float(getattr(config, "CONSENSUS_ADAPTIVE_BOOST_MAX", 6.0) or 6.0)
    penalty_max = float(getattr(config, "CONSENSUS_ADAPTIVE_PENALTY_MAX", 6.0) or 6.0)
    explore = effective_explore_boost()

    pmap = stats if stats is not None else pair_trade_stats()
    s = pmap.get(ps)
    if not s or int(s.get("n") or 0) < _min_trades():
        return explore

    wr = float(s.get("wr") or 0.5)
    n = int(s.get("n") or 0)
    if wr >= good_wr:
        strength = min(1.0, (wr - good_wr) / max(0.01, 1.0 - good_wr))
        sample_mult = min(1.0, n / max(_min_trades() * 2, 1))
        return min(boost_max, 2.0 + strength * (boost_max - 2.0) * sample_mult)
    if wr <= bad_wr:
        strength = min(1.0, (bad_wr - wr) / max(0.01, bad_wr))
        return -min(penalty_max, 1.5 + strength * (penalty_max - 1.5))
    return 0.0


def pair_adaptive_tier(pair: str, stats: dict[str, dict[str, Any]] | None = None) -> str:
    if not _enabled():
        return "off"
    pmap = stats if stats is not None else pair_trade_stats()
    s = pmap.get(str(pair or "").strip())
    if not s or int(s.get("n") or 0) < _min_trades():
        return "explore"
    wr = float(s.get("wr") or 0.5)
    good_wr = float(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_GOOD_WR", 0.55) or 0.55)
    bad_wr = float(getattr(config, "CONSENSUS_ADAPTIVE_PAIR_BAD_WR", 0.35) or 0.35)
    if wr >= good_wr:
        return "good"
    if wr <= bad_wr:
        return "weak"
    return "neutral"


def apply_adaptive_ranking(
    candidates: list[dict[str, Any]],
    *,
    engine: Any | None = None,
) -> list[dict[str, Any]]:
    """Attach pair + celah boosts and adaptive_rank_score to each candidate."""
    if not candidates or not _enabled():
        return candidates
    stats = pair_trade_stats()
    out: list[dict[str, Any]] = []
    for c in candidates:
        row = dict(c)
        pair = str(row.get("pair") or "")
        pair_boost = adaptive_pair_boost(pair, stats)
        celah_boost = celah_rank_boost(pair, row, engine=engine)
        base = float(row.get("consensus_score") or 0)
        row["adaptive_pair_boost"] = round(pair_boost, 3)
        row["adaptive_celah_boost"] = round(celah_boost, 3)
        row["adaptive_rank_score"] = round(base + pair_boost + celah_boost, 3)
        row["adaptive_pair_tier"] = pair_adaptive_tier(pair, stats)
        try:
            from core.sector_rotation_entry import apply_sector_ranking_boost

            row = apply_sector_ranking_boost(row, engine)
            try:
                from core.capital_flow.entry_integration import apply_capital_flow_ranking_boost

                row = apply_capital_flow_ranking_boost(row, engine)
            except Exception:
                pass
            try:
                from core.intelligence.sector_commander import apply_sector_commander_ranking_boost

                row = apply_sector_commander_ranking_boost(row, engine)
            except Exception:
                pass
            try:
                from core.intelligence.cross_sectional_alpha import apply_cross_sectional_ranking_boost

                row = apply_cross_sectional_ranking_boost(row, engine)
            except Exception:
                pass
            try:
                from core.intelligence.adaptive_pair_entry_profile import apply_pair_profile_to_ranking_row

                row = apply_pair_profile_to_ranking_row(row)
            except Exception:
                pass
        except Exception:
            pass
        out.append(row)
    return out


def _stress_governance_enabled() -> bool:
    return bool(getattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", True))


def _asym_guard_stress_mode() -> bool:
    try:
        from core.strategy.asym_guard import asym_guard_stress_mode_enabled

        return asym_guard_stress_mode_enabled()
    except Exception:
        return False


def consensus_stress_state(*, window: int | None = None) -> dict[str, Any]:
    """
    Rolling CONSENSUS_CONT health → normal | elevated | severe.

    severe: block relaxed fallback; highest score/top-N tightening.
    elevated: tighter bars but fallback may still run on strong consensus.

    When ASYM_GUARD is enabled, stress uses a quarantined ASYM-era window only
    (see core.strategy.asym_guard.rolling_asym_stress_wr).
    """
    roll = rolling_consensus_wr(window=window)
    n = int(roll.get("n") or 0)
    wr = float(roll.get("wr") or 1.0)
    if _asym_guard_stress_mode():
        min_sample = max(1, int(getattr(config, "STRESS_MIN_SAMPLE", 10) or 10))
        if n < min_sample:
            log.info(
                "[CONSENSUS_STRESS] stress=neutral (asym_guard window n=%s<%s)",
                n,
                min_sample,
            )
            return {
                "level": "normal",
                "active": False,
                "wr": wr,
                "n": n,
                "min_score_boost": 0.0,
                "fallback_min_score_boost": 0.0,
                "top_n_reduce": 0,
                "block_fallback": False,
                "rolling": roll,
                "asym_guard_quarantine": True,
                "asym_guard_warming": True,
            }
        min_sample = max(min_sample, 5)
    else:
        min_sample = max(5, int(getattr(config, "CONSENSUS_STRESS_MIN_SAMPLE", 15) or 15))
    wr_elev = float(getattr(config, "CONSENSUS_STRESS_WR_ELEVATED", 0.40) or 0.40)
    wr_sev = float(getattr(config, "CONSENSUS_STRESS_WR_SEVERE", 0.32) or 0.32)

    if not _stress_governance_enabled() or n < min_sample:
        return {
            "level": "normal",
            "active": False,
            "wr": wr,
            "n": n,
            "min_score_boost": 0.0,
            "fallback_min_score_boost": 0.0,
            "top_n_reduce": 0,
            "block_fallback": False,
            "rolling": roll,
        }

    if wr < wr_sev:
        level = "severe"
        min_boost = float(
            getattr(config, "CONSENSUS_STRESS_MIN_SCORE_BOOST_SEVERE", 12.0) or 12.0
        )
        fb_boost = float(
            getattr(config, "CONSENSUS_STRESS_FALLBACK_MIN_SCORE_BOOST_SEVERE", 12.0) or 12.0
        )
        top_reduce = int(getattr(config, "CONSENSUS_STRESS_TOP_N_REDUCE_SEVERE", 2) or 2)
        block_fb = bool(getattr(config, "CONSENSUS_STRESS_BLOCK_FALLBACK_SEVERE", True))
    elif wr < wr_elev:
        level = "elevated"
        min_boost = float(
            getattr(config, "CONSENSUS_STRESS_MIN_SCORE_BOOST_ELEVATED", 5.0) or 5.0
        )
        fb_boost = float(
            getattr(config, "CONSENSUS_STRESS_FALLBACK_MIN_SCORE_BOOST_ELEVATED", 6.0) or 6.0
        )
        top_reduce = int(getattr(config, "CONSENSUS_STRESS_TOP_N_REDUCE_ELEVATED", 1) or 1)
        block_fb = False
    else:
        level = "normal"
        min_boost = fb_boost = 0.0
        top_reduce = 0
        block_fb = False

    return {
        "level": level,
        "active": level != "normal",
        "wr": wr,
        "n": n,
        "min_score_boost": min_boost,
        "fallback_min_score_boost": fb_boost,
        "top_n_reduce": top_reduce,
        "block_fallback": block_fb,
        "rolling": roll,
    }


def effective_consensus_min_score() -> float:
    """Base CONSENSUS_MIN_SCORE + stress boost when CONSENSUS_CONT is underperforming."""
    base = float(getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0)
    if not _enabled():
        return base
    stress = consensus_stress_state()
    boost = float(stress.get("min_score_boost") or 0.0)
    try:
        from core.forensics.hard_stop_forensic_engine import forensic_score_boost

        boost += forensic_score_boost()
    except Exception:
        pass
    try:
        from core.intelligence.market_conviction_engine import conviction_consensus_floor_boost

        boost += conviction_consensus_floor_boost()
    except Exception:
        pass
    return round(base + boost, 2)


def _portfolio_deploy_fraction(risk: Any | None, engine: Any | None) -> float | None:
    """Approximate deployed notional / equity for slot headroom boost."""
    if risk is None:
        return None
    try:
        equity = float(getattr(getattr(risk, "state", None), "current_capital", 0) or 0)
    except Exception:
        equity = 0.0
    if equity <= 0:
        return None
    notional = 0.0
    if engine is not None:
        try:
            from execution import _unwrap_position

            for raw in getattr(engine, "open_positions", []) or []:
                pos = _unwrap_position(raw) or raw
                if pos is None:
                    continue
                if getattr(pos, "is_paper", False):
                    continue
                if str(getattr(pos, "position_type", "live") or "live") != "live":
                    continue
                ep = float(getattr(pos, "entry_price", 0) or 0)
                qty = float(getattr(pos, "qty", 0) or 0)
                if ep > 0 and qty > 0:
                    notional += ep * qty
        except Exception:
            pass
    return max(0.0, min(1.0, notional / equity))


def compute_consensus_top_n(
    risk: Any | None = None,
    engine: Any | None = None,
) -> tuple[int, dict[str, Any]]:
    """
    Adaptive entries-per-cycle limit.

    Stress governance may reduce slots when CONSENSUS_CONT WR is weak; healthy
    book conditions (normal stress, good WR, low loss streak, deploy headroom)
    can boost back up toward CONSENSUS_TOP_N_MAX. CONSENSUS_TOP_N_FLOOR prevents
    elevated stress from collapsing to a single slot unless level is severe.
    """
    base = int(getattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 4) or 4)
    cap = max(base, int(getattr(config, "CONSENSUS_TOP_N_MAX", 5) or 5))
    floor = max(0, int(getattr(config, "CONSENSUS_TOP_N_FLOOR", 2) or 2))
    detail: dict[str, Any] = {
        "base": base,
        "cap": cap,
        "floor": floor,
        "stress_reduce": 0,
        "boost": 0,
        "stress_level": "normal",
    }
    if not _enabled():
        n = max(0, min(cap, base))
        detail["final"] = n
        return n, detail

    stress = consensus_stress_state()
    level = str(stress.get("level") or "normal")
    detail["stress_level"] = level
    stress_reduce = int(stress.get("top_n_reduce") or 0)
    detail["stress_reduce"] = stress_reduce
    n = base - stress_reduce

    boost = 0
    if bool(getattr(config, "CONSENSUS_TOP_N_ADAPTIVE_ENABLED", True)):
        roll = stress.get("rolling") or rolling_consensus_wr()
        wr = float(roll.get("wr") or 0)
        wr_thr = float(getattr(config, "CONSENSUS_TOP_N_BOOST_WR", 0.48) or 0.48)
        if level == "normal" and wr >= wr_thr:
            boost += int(getattr(config, "CONSENSUS_TOP_N_BOOST_NORMAL", 1) or 1)
        streak_max = int(getattr(config, "CONSENSUS_TOP_N_BOOST_STREAK_MAX", 1) or 1)
        if risk is not None:
            streak = float(
                getattr(getattr(risk, "state", None), "consecutive_losses", 0) or 0
            )
            if streak <= streak_max:
                boost += int(getattr(config, "CONSENSUS_TOP_N_BOOST_LOW_STREAK", 1) or 1)
        deploy_frac = _portfolio_deploy_fraction(risk, engine)
        if deploy_frac is not None:
            detail["deploy_frac"] = round(deploy_frac, 4)
            if deploy_frac < float(
                getattr(config, "CONSENSUS_TOP_N_BOOST_DEPLOY_LT", 0.35) or 0.35
            ):
                boost += int(getattr(config, "CONSENSUS_TOP_N_BOOST_HEADROOM", 1) or 1)
    try:
        from core.intelligence.consensus_regime_gate import (
            consensus_regime_gate_enabled,
            preferred_top_n_bonus,
        )

        if consensus_regime_gate_enabled() and level == "normal":
            rb = preferred_top_n_bonus()
            if rb > 0:
                boost += rb
                detail["regime_bonus"] = rb
    except Exception:
        pass
    try:
        from core.ops.wib_trading_session import session_execution_readiness

        sread = session_execution_readiness()
        session_boost = int(sread.get("top_n_boost") or 0)
        if session_boost > 0:
            boost += session_boost
            detail["session_top_n_boost"] = session_boost
    except Exception:
        pass
    detail["boost"] = boost
    n += boost

    if level != "severe":
        n = max(n, floor)
    n = max(0, min(cap, n))
    detail["final"] = n
    return n, detail


def effective_consensus_top_n(
    risk: Any | None = None,
    engine: Any | None = None,
) -> int:
    """Effective new-entry cap this cycle (see ``compute_consensus_top_n``)."""
    n, _ = compute_consensus_top_n(risk=risk, engine=engine)
    return n


def effective_consensus_fallback_min_score() -> float:
    """Raise fallback bar under stress — harder to enter via relaxed CONSENSUS_CONT."""
    base = float(getattr(config, "CONSENSUS_FALLBACK_MIN_SCORE", 55.0) or 55.0)
    if not _enabled():
        return base
    stress = consensus_stress_state()
    return round(base + float(stress.get("fallback_min_score_boost") or 0.0), 2)


def consensus_fallback_stress_allowed() -> tuple[bool, str]:
    """Whether relaxed CONSENSUS_CONT fallback may build a signal."""
    if not _stress_governance_enabled():
        return True, ""
    stress = consensus_stress_state()
    if stress.get("block_fallback"):
        wr = float(stress.get("wr") or 0) * 100.0
        return False, f"consensus_stress_severe_wr={wr:.1f}%"
    return True, ""


def rolling_consensus_wr(*, window: int | None = None) -> dict[str, Any]:
    """Global rolling CONSENSUS_CONT win rate (or ASYM-era window when ASYM_GUARD active)."""
    if _asym_guard_stress_mode():
        try:
            from core.strategy.asym_guard import rolling_asym_stress_wr

            return rolling_asym_stress_wr(window=window)
        except Exception:
            log.debug("[CONSENSUS_STRESS] asym rolling fallback", exc_info=True)
    win = int(getattr(config, "CONSENSUS_ADAPTIVE_WR_WINDOW", 25) or 25)
    if window is not None:
        win = max(5, int(window))
    rows = _load_recent_consensus_trades(max_rows=max(80, win * 4))
    sample = rows[-win:]
    wins = losses = be = 0
    for t in sample:
        r = str(t.get("result") or "").lower()
        if r == "win":
            wins += 1
        elif r == "loss":
            losses += 1
        else:
            be += 1
    decided = wins + losses
    wr = (wins / decided) if decided > 0 else 1.0
    return {
        "n": len(sample),
        "wins": wins,
        "losses": losses,
        "breakeven": be,
        "wr": wr,
        "window": win,
    }


def adaptive_consensus_limits() -> dict[str, Any]:
    """Observability + effective entry limits (pair ranking + stress governance)."""
    base_top = int(getattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 3) or 3)
    base_min = float(getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0)
    stress = consensus_stress_state()
    eff_top = effective_consensus_top_n()
    eff_min = effective_consensus_min_score()
    stats = pair_trade_stats()
    good_pairs = sorted(
        [p for p, s in stats.items() if pair_adaptive_tier(p, stats) == "good"],
        key=lambda p: float(stats[p].get("wr") or 0),
        reverse=True,
    )[:8]
    weak_pairs = sorted(
        [p for p, s in stats.items() if pair_adaptive_tier(p, stats) == "weak"],
        key=lambda p: float(stats[p].get("wr") or 0),
    )[:8]
    roll = rolling_consensus_wr()
    if _enabled() and (good_pairs or stress.get("active")):
        log.info(
            "[CONSENSUS_ADAPTIVE] stress=%s wr=%.1f%% top_n=%s→%s min=%.1f→%.1f "
            "block_fallback=%s good=%s weak=%s",
            stress.get("level"),
            float(roll.get("wr") or 0) * 100.0,
            base_top,
            eff_top,
            base_min,
            eff_min,
            bool(stress.get("block_fallback")),
            ",".join(good_pairs[:5]),
            ",".join(weak_pairs[:5]),
        )
    return {
        "active": _enabled(),
        "mode": "pair_ranking+stress_governance",
        "top_n": eff_top,
        "top_n_base": base_top,
        "min_score": eff_min,
        "min_score_base": base_min,
        "min_score_boost": float(stress.get("min_score_boost") or 0.0),
        "stress": stress,
        "good_pairs": good_pairs,
        "weak_pairs": weak_pairs,
        "pair_stats_count": len(stats),
        "rolling": roll,
    }


def log_adaptive_ranking(selected: list[dict[str, Any]]) -> None:
    if not _enabled() or not selected:
        return
    parts = []
    for c in selected[:5]:
        parts.append(
            f"{c.get('pair','?')} pair={c.get('adaptive_pair_boost', 0):+.1f} "
            f"celah={c.get('adaptive_celah_boost', 0):+.1f} "
            f"tier={c.get('adaptive_pair_tier', '?')}"
        )
    if parts:
        log.info("[CONSENSUS_ADAPTIVE_SELECT] %s", " | ".join(parts))
