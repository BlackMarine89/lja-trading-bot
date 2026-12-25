"""
Rank shadow policies by expectancy-first composite score with sample confidence.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import config
from core.ml import shadow_portfolio_engine as spe
from core.ml.shadow_policy_manager import POLICY_IDS

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _sample_confidence(trades: int, observation_samples: int = 0) -> float:
    """Down-rank policies with insufficient closed-trade samples."""
    if trades <= 0:
        if observation_samples > 0:
            return max(0.30, min(0.65, 0.28 + observation_samples * 0.04))
        return 0.22
    conf = 1.0 - math.exp(-trades / 8.0)
    return max(0.22, min(1.0, conf))


def _recency_weighted_expectancy(port: dict[str, Any], fallback_exp: float) -> float:
    closed = port.get("closed_trades") or []
    if not closed:
        return fallback_exp
    decay_half_life = float(getattr(config, "SHADOW_RANK_RECENCY_HALF_LIFE_TRADES", 60) or 60)
    if decay_half_life <= 0:
        return fallback_exp
    alpha = math.log(2.0) / max(1.0, decay_half_life)
    wsum = 0.0
    xsum = 0.0
    n = min(len(closed), 250)
    recent = closed[-n:]
    for i, row in enumerate(reversed(recent)):
        pnl = _f((row or {}).get("pnl"))
        w = math.exp(-alpha * i)
        wsum += w
        xsum += pnl * w
    if wsum <= 0:
        return fallback_exp
    recency_exp = xsum / wsum
    blend = max(0.0, min(1.0, float(getattr(config, "SHADOW_RANK_RECENCY_BLEND", 0.65) or 0.65)))
    return fallback_exp * (1.0 - blend) + recency_exp * blend


def rank_policies(
    store: dict[str, Any] | None = None,
    *,
    observation_samples: int = 0,
) -> list[dict[str, Any]]:
    from core.ml.shadow_accounting import (
        accounting_forensic_mode,
        is_learning_frozen,
        metrics_suspect,
    )

    store = store or spe.load_store()
    ranked: list[dict[str, Any]] = []
    obs = int(observation_samples or 0)
    try:
        from core.ml.adaptive_learning import ranking_read_only

        read_only = ranking_read_only() or accounting_forensic_mode()
    except Exception:
        read_only = is_learning_frozen() or accounting_forensic_mode()

    try:
        from core.ml.trend_conviction_filter import active_shadow_policies

        rank_ids = active_shadow_policies()
        if not rank_ids:
            rank_ids = POLICY_IDS
        else:
            rank_ids = tuple(dict.fromkeys(tuple(rank_ids) + tuple(POLICY_IDS)))
    except Exception:
        rank_ids = POLICY_IDS

    for pid in rank_ids:
        port = spe.get_portfolio(store, pid)
        st = port.get("stats") or {}
        from core.ml.safe_stats import clamp_expectancy

        suspect = metrics_suspect(port)
        exp_hist = clamp_expectancy(
            _f(st.get("expectancy")), context="policy_ranking", policy=pid
        )
        exp = clamp_expectancy(
            _recency_weighted_expectancy(port, exp_hist),
            context="policy_ranking_recency",
            policy=pid,
        )
        neg_clamp = float(getattr(config, "SHADOW_RANK_NEGATIVE_EXPECTANCY_CLAMP", -25.0) or -25.0)
        exp = max(neg_clamp, exp)
        try:
            from core.ml.shadow_governance import current_portfolio_drawdown_frac

            dd = round(current_portfolio_drawdown_frac(port) * 100.0, 4)
        except Exception:
            dd = _f(st.get("max_drawdown_pct"))
        pf = _f(st.get("profit_factor"))
        wr = _f(st.get("winrate"))
        trades = int(st.get("trade_count") or 0)
        sharpe = _f(st.get("sharpe_like"))
        rar = _f(st.get("risk_adjusted_return"))
        avg_r = _f(st.get("avg_r_multiple"))

        wr_stability = 1.0 - abs(wr - 0.5) * 2.0
        dd_pen = (dd / 100.0) * float(getattr(config, "SHADOW_RANK_DD_PENALTY", 4.0) or 4.0)
        vol_pen = max(0.0, 1.0 - min(pf, 2.0) / 2.0) * float(
            getattr(config, "SHADOW_RANK_VOL_PENALTY", 0.35) or 0.35
        )
        consistency = wr_stability * float(
            getattr(config, "SHADOW_RANK_CONSISTENCY_WEIGHT", 0.25) or 0.25
        )
        raw_score = (
            exp * float(getattr(config, "SHADOW_RANK_EXPECTANCY_WEIGHT", 2.0) or 2.0)
            + min(pf, 3.0) * 0.10
            + sharpe * 0.08
            + rar * 0.06
            + min(avg_r, 2.5) * 0.08
            + consistency
            - dd_pen
            - vol_pen
        )
        if exp < 0:
            raw_score += max(neg_clamp, exp) * 0.25
        if dd > float(getattr(config, "SHADOW_RANK_DD_DISQUALIFY_PCT", 40.0) or 40.0):
            raw_score -= 2.0
        if wr < 0.35 and trades >= 8:
            raw_score -= 0.8
        bootstrap_min = int(getattr(config, "SHADOW_POLICY_BOOTSTRAP_MIN_TRADES", 8) or 8)
        prior_exp = float(
            getattr(config, "SHADOW_POLICY_BOOTSTRAP_EXPECTANCY_PRIOR", 0.02) or 0.02
        )
        bootstrap_bonus = float(
            getattr(config, "SHADOW_POLICY_BOOTSTRAP_SCORE_BONUS", 0.08) or 0.08
        )
        if trades < bootstrap_min:
            progress = max(0.0, min(1.0, 1.0 - (trades / max(1.0, float(bootstrap_min)))))
            raw_score += (prior_exp * 2.5 + bootstrap_bonus) * progress

        conf = _sample_confidence(trades, observation_samples=obs)
        score = raw_score * conf
        if trades < bootstrap_min:
            score = max(score, bootstrap_bonus * conf)
        elif trades < 3:
            score *= 0.5
        if suspect or read_only:
            score *= 0.01
            conf = min(conf, 0.15)
        # 0-trade policies must rank BELOW all trading policies regardless of
        # bootstrap bonus. They have no observed performance — a tiny positive
        # score caused by the bootstrap prior must not beat negative-expectancy
        # policies that have actual trade history.
        if trades == 0:
            score = -999.0 + (score * 0.001)  # sentinel: below everything, preserve relative order

        ranked.append(
            {
                "policy_id": pid,
                "rank_score": round(score, 4),
                "raw_rank_score": round(raw_score, 4),
                "ranking_confidence": round(conf, 4),
                "metrics_invalid": suspect,
                "ranking_read_only": read_only,
                "expectancy": round(exp, 4),
                "expectancy_historical": round(exp_hist, 4),
                "winrate": round(wr, 4),
                "max_drawdown_pct": round(dd, 4),
                "profit_factor": round(pf, 4),
                "sharpe_like": round(sharpe, 4),
                "risk_adjusted_return": round(rar, 4),
                "avg_r_multiple": round(avg_r, 4),
                "trade_count": trades,
                "equity_quote": round(_f(port.get("equity_quote")), 0),
                "open_positions": len(port.get("positions") or {}),
            }
        )

    ranked.sort(key=lambda x: x["rank_score"], reverse=True)
    for i, row in enumerate(ranked, 1):
        row["rank"] = i

    if ranked:
        top = ranked[0]
        log.info(
            "[POLICY_RANK] top=%s expectancy=%+.2f dd=%.1f%% trades=%s conf=%.2f score=%.3f",
            top.get("policy_id"),
            top.get("expectancy", 0),
            top.get("max_drawdown_pct", 0),
            top.get("trade_count", 0),
            top.get("ranking_confidence", 0),
            top.get("rank_score", 0),
        )
    return ranked
