"""
Safe statistical helpers — finite guards, stable expectancy, anomaly logging.

Used by shadow portfolio stats, regime mapping, and ranking engines.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import config

log = logging.getLogger(__name__)


def finite(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def safe_div(numerator: float, denominator: float, *, default: float = 0.0, min_den: float = 1e-9) -> float:
    num = finite(numerator)
    den = max(finite(denominator), min_den)
    return num / den


def max_expectancy_quote() -> float:
    cap0 = float(getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000)
    frac = float(getattr(config, "SHADOW_ACCOUNTING_MAX_EXPECTANCY_FRAC", 0.5) or 0.5)
    explicit = float(
        getattr(config, "SHADOW_SAFE_MAX_EXPECTANCY_QUOTE", 0)
        or getattr(config, "SHADOW_SAFE_MAX_EXPECTANCY_IDR", 0)
        or 0
    )
    if explicit > 0:
        return explicit
    return cap0 * frac


def max_regime_pnl_quote() -> float:
    cap0 = float(getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000)
    mult = float(getattr(config, "SHADOW_SAFE_MAX_REGIME_PNL_MULT", 3.0) or 3.0)
    return cap0 * mult


def min_trades_for_expectancy() -> int:
    return int(getattr(config, "SHADOW_SAFE_MIN_TRADES_EXPECTANCY", 3) or 3)


def clamp_expectancy(exp: float, *, context: str = "", pair: str = "", policy: str = "") -> float:
    cap = max_expectancy_quote()
    v = finite(exp)
    if abs(v) <= cap:
        return v
    clamped = max(-cap, min(cap, v))
    log.warning(
        "[EXPECTANCY_ANOMALY] context=%s pair=%s policy=%s raw=%.4f clamped=%.4f cap=%.0f",
        context or "-",
        pair or "-",
        policy or "-",
        v,
        clamped,
        cap,
    )
    return clamped


def sanitize_trade_pnl(
    trade: dict[str, Any],
    *,
    notional: float = 0.0,
    entry_price: float = 0.0,
    exit_price: float = 0.0,
) -> float:
    """Reject absurd per-trade PnL from bad ticks before it poisons aggregates."""
    pnl = finite(trade.get("pnl_quote"))
    cap0 = float(getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000)
    max_trade = cap0 * float(getattr(config, "SHADOW_SAFE_MAX_TRADE_PNL_MULT", 0.25) or 0.25)
    n = finite(notional or trade.get("notional_quote"))
    ep = finite(entry_price or trade.get("entry_price"))
    xp = finite(exit_price or trade.get("exit_price"))

    if ep > 0 and xp > 0:
        ret = abs((xp - ep) / ep)
        max_ret = float(getattr(config, "SHADOW_SAFE_MAX_RETURN_FRAC", 0.5) or 0.5)
        if ret > max_ret and n > 0:
            capped = max(-max_trade, min(max_trade, n * max_ret * (1 if xp >= ep else -1)))
            log.warning(
                "[EXPECTANCY_ANOMALY] trade_pnl_clamped pair=%s ret=%.4f pnl=%.0f->%.0f",
                trade.get("pair"),
                ret,
                pnl,
                capped,
            )
            return round(capped, 2)

    if abs(pnl) > max_trade:
        capped = max(-max_trade, min(max_trade, pnl))
        log.warning(
            "[EXPECTANCY_ANOMALY] trade_pnl_abs_cap pair=%s pnl=%.0f->%.0f",
            trade.get("pair"),
            pnl,
            capped,
        )
        return round(capped, 2)
    return round(pnl, 2)


def compute_expectancy_winloss(closed: list[dict[str, Any]]) -> dict[str, float]:
    """Win/loss weighted expectancy with outlier-resistant trade PnL."""
    if not closed:
        return {
            "expectancy": 0.0,
            "winrate": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "profit_factor": 0.0,
            "avg_r": 0.0,
            "sample_ok": False,
        }

    min_n = min_trades_for_expectancy()
    pnls: list[float] = []
    for t in closed:
        if not isinstance(t, dict):
            continue
        pnls.append(sanitize_trade_pnl(t))

    n = len(pnls)
    if n < min_n:
        return {
            "expectancy": 0.0,
            "winrate": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "profit_factor": 0.0,
            "avg_r": sum(finite(t.get("r_multiple")) for t in closed if isinstance(t, dict))
            / max(1, n),
            "sample_ok": False,
        }

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    pw = len(wins) / n
    pl = len(losses) / n
    aw = sum(wins) / max(1, len(wins)) if wins else 0.0
    al = abs(sum(losses) / max(1, len(losses))) if losses else 0.0
    exp = clamp_expectancy((pw * aw) - (pl * al), context="policy_winloss")
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = safe_div(gross_win, gross_loss, default=0.0, min_den=1.0)
    pf = min(pf, float(getattr(config, "SHADOW_ACCOUNTING_MAX_PROFIT_FACTOR", 20.0) or 20.0))
    r_vals = [finite(t.get("r_multiple")) for t in closed if isinstance(t, dict) and t.get("r_multiple") is not None]
    avg_r = sum(r_vals) / max(1, len(r_vals)) if r_vals else 0.0
    return {
        "expectancy": exp,
        "winrate": pw,
        "avg_win": aw,
        "avg_loss": al,
        "profit_factor": pf,
        "avg_r": avg_r,
        "sample_ok": True,
    }


def regime_expectancy_from_bucket(
    pnl_quote: float,
    trades: int,
    *,
    regime: str = "",
    policy: str = "",
) -> float:
    """Stable mean PnL per trade for regime buckets."""
    t = int(trades or 0)
    if t < min_trades_for_expectancy():
        return 0.0
    pnl = finite(pnl_quote)
    max_pnl = max_regime_pnl_quote()
    if abs(pnl) > max_pnl:
        log.warning(
            "[EXPECTANCY_ANOMALY] regime_pnl_clamped regime=%s policy=%s pnl=%.0f cap=%.0f",
            regime,
            policy,
            pnl,
            max_pnl,
        )
        pnl = max(-max_pnl, min(max_pnl, pnl))
    exp = safe_div(pnl, t, default=0.0, min_den=1.0)
    return clamp_expectancy(exp, context=f"regime:{regime}", policy=policy)


def expectancy_survival_floor(
    raw_expectancy: float,
    sample_count: int,
    *,
    context: str = "",
) -> tuple[float, float, bool]:
    """
    Prevent expectancy collapse from over-penalizing tiny datasets.

    When sample_count < MIN_EXPECTANCY_SAMPLES:
      - penalty_scale = 0.30  (only 30% of normal expectancy penalty applied)
      - floor = 0.15          (never collapse below this)
    When sample_count >= MIN_EXPECTANCY_SAMPLES:
      - floor = 0.05

    Returns (adjusted_expectancy, penalty_scale, floor_applied).
    """
    min_samples = int(getattr(config, "MIN_EXPECTANCY_SAMPLES", 30) or 30)
    raw = finite(raw_expectancy)
    n = int(sample_count or 0)

    low_conf_samples = int(getattr(config, "EXPECTANCY_LOW_CONF_MIN_SAMPLES", 50) or 50)
    prior_expectancy = float(getattr(config, "EXPECTANCY_PRIOR_EXPECTANCY", 0.25) or 0.25)
    prior_weight = max(1.0, float(getattr(config, "EXPECTANCY_PRIOR_WEIGHT", 30) or 30))

    # Bayesian smoothing: prevent tiny-sample expectancy collapse.
    adjusted = ((raw * n) + (prior_expectancy * prior_weight)) / max(1.0, n + prior_weight)
    if n < min_samples:
        penalty_scale = float(
            getattr(config, "EXPECTANCY_LOW_SAMPLE_PENALTY_SCALE", 0.30) or 0.30
        )
    else:
        penalty_scale = 1.0

    floor_applied = False
    floor = float(getattr(config, "EXPECTANCY_MIN_FLOOR", 0.15) or 0.15)
    if n >= low_conf_samples:
        floor = float(getattr(config, "EXPECTANCY_NORMAL_FLOOR", 0.05) or 0.05)
    if adjusted < floor:
        floor_applied = True
        adjusted = floor

    if floor_applied or penalty_scale < 1.0:
        log.info(
            "[EXPECTANCY_SURVIVAL_FLOOR] context=%s raw=%.4f adjusted=%.4f "
            "samples=%s prior=%.4f prior_w=%.1f low_conf=%s penalty_scale=%.2f floor=%.4f floor_applied=%s",
            context or "-",
            raw,
            adjusted,
            n,
            prior_expectancy,
            prior_weight,
            n < low_conf_samples,
            penalty_scale,
            floor,
            floor_applied,
        )

    return adjusted, penalty_scale, floor_applied


def risk_adjusted_return(expectancy: float, drawdown_frac: float, *, peak_dd_frac: float = 0.0) -> float:
    """
    RAR = expectancy / max(effective_dd, floor).

    Uses max(peak_dd, current_dd) so tiny instantaneous DD does not explode RAR.
    """
    dd = max(finite(drawdown_frac), finite(peak_dd_frac))
    floor = float(getattr(config, "SHADOW_SAFE_RAR_DD_FLOOR", 0.05) or 0.05)
    denom = max(dd, floor)
    rar = safe_div(expectancy, denom)
    cap = max_expectancy_quote() / floor
    return clamp_expectancy(rar, context="risk_adjusted_return")


def rebuild_regime_stats_from_closed(port: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Recompute regime_stats from closed_trades — fixes corrupted incremental sums."""
    agg: dict[str, dict[str, Any]] = {}
    for t in port.get("closed_trades") or []:
        if not isinstance(t, dict):
            continue
        rg = str(t.get("regime") or "UNKNOWN").upper()
        pnl = sanitize_trade_pnl(t)
        bucket = agg.setdefault(rg, {"trades": 0, "pnl_quote": 0.0, "wins": 0})
        bucket["trades"] = int(bucket["trades"]) + 1
        bucket["pnl_quote"] = round(finite(bucket["pnl_quote"]) + pnl, 2)
        if pnl > 0:
            bucket["wins"] = int(bucket.get("wins", 0)) + 1
    for rg, bucket in agg.items():
        t = int(bucket.get("trades") or 0)
        bucket["expectancy"] = round(
            regime_expectancy_from_bucket(bucket["pnl_quote"], t, regime=rg),
            4,
        )
    return agg
