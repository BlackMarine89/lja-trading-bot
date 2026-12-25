"""
Consensus-aware continuation signal fallback.

When the decision pipeline + consensus approve a pair but regime handlers
(_strategy_trend / mean / breakout) return None, build a minimal continuation
signal so ranking can commit — specialists already agreed; missing only signal format.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def consensus_fallback_min_score() -> float:
    try:
        from core.intelligence.consensus_adaptive_gate import effective_consensus_fallback_min_score

        return effective_consensus_fallback_min_score()
    except Exception:
        return float(getattr(config, "CONSENSUS_FALLBACK_MIN_SCORE", 55.0) or 55.0)


def consensus_fallback_enabled() -> bool:
    return bool(getattr(config, "CONSENSUS_FALLBACK_ENABLED", True)) and bool(
        getattr(config, "CONSENSUS_MODE_ENABLED", True)
    )


def consensus_fallback_min_rr() -> float:
    return float(getattr(config, "CONSENSUS_FALLBACK_MIN_RR", 1.35) or 1.35)


def _build_consensus_fallback_sltp(
    *,
    entry: float,
    atr_val: float,
    df: pd.DataFrame,
    regime: str = "",
) -> tuple[float, float, str]:
    """
    Dedicated SL/TP for consensus continuation — uses CONSENSUS_FALLBACK_MIN_RR
    instead of global MIN_RISK_REWARD (2.0) which blocks most alt setups.
    """
    from strategy import _regime_tp_pct, _swing_low, valid_df

    if entry <= 0 or atr_val <= 0:
        return 0.0, 0.0, "invalid_entry_atr"

    min_rr = consensus_fallback_min_rr()
    max_tp = entry * (1.0 + float(getattr(config, "CONSENSUS_FALLBACK_MAX_TP_PCT", 0.055) or 0.055))

    if valid_df(df, min_rows=2):
        close_u = float(df["close"].iloc[-1])
        atr_pct = atr_val / close_u if close_u > 0 else atr_val / entry
    else:
        atr_pct = atr_val / entry
    atr_abs = entry * atr_pct

    sl = entry - atr_abs * 1.0
    if valid_df(df, min_rows=10):
        try:
            from strategy import _STRUCTURE_BUFFER

            swing = float(_swing_low(df, 20)) * (1.0 - _STRUCTURE_BUFFER)
            if 0 < swing < entry:
                sl = min(sl, swing)
        except Exception:
            pass

    sl = max(sl, entry * 0.965)
    risk = entry - sl
    if risk <= 0:
        return 0.0, 0.0, "sl_at_entry"

    tp = entry + risk * min_rr
    tp_frac = _regime_tp_pct(regime=regime or "TRENDING", atr_pct=atr_pct)
    tp = max(tp, entry * (1.0 + tp_frac))
    tp = min(tp, max_tp)

    if tp <= entry:
        return 0.0, 0.0, "tp_at_entry"

    risk_needed = (tp - entry) / min_rr
    if risk_needed > 0 and risk_needed < risk:
        sl = entry - risk_needed
        risk = entry - sl

    if risk <= 0 or sl >= entry:
        return 0.0, 0.0, "sl_invalid"

    rr = (tp - entry) / risk
    if rr + 1e-9 < min_rr:
        return 0.0, 0.0, "rr_too_low"

    return sl, tp, ""


def diagnose_consensus_fallback_sltp(
    *,
    pair: str,
    df_primary: pd.DataFrame,
    current_price_quote: float,
    decision_ctx: dict[str, Any],
    regime: str,
    atr_pct: float,
) -> dict[str, Any]:
    """Forensic SLTP path — reports which builder failed and approximate RR."""
    from strategy import _adaptive_sltp, _prepare, _simple_sltp, valid_df

    out: dict[str, Any] = {"pair": pair, "stages": []}
    ok, reason = fallback_eligible(decision_ctx)
    if not ok:
        out["reject"] = reason
        return out

    if not valid_df(df_primary, min_rows=config.MIN_CANDLE_BARS):
        out["reject"] = "invalid_df"
        return out

    df = _prepare(df_primary)
    last = df.iloc[-1]
    entry = float(current_price_quote) if current_price_quote > 0 else float(last["close"])
    atr_val = float(last["atr"])
    if entry <= 0 or atr_val <= 0:
        out["reject"] = "invalid_entry_atr"
        return out

    reg = str(regime or decision_ctx.get("regime") or "TRENDING")

    builders = (
        ("consensus_dedicated", lambda: _build_consensus_fallback_sltp(
            entry=entry, atr_val=atr_val, df=df, regime=reg)),
        ("adaptive", lambda: (_adaptive_sltp(pair, entry, atr_val, df, regime=reg) + ("",))[:3]),
        ("simple", lambda: (_simple_sltp(pair, entry, atr_val, regime=reg, df=df) + ("",))[:3]),
    )
    for name, fn in builders:
        sl, tp, stage = fn()
        stage = stage or ("ok" if sl > 0 and tp > 0 else "zero")
        rr = (tp - entry) / max(entry - sl, 1e-9) if sl > 0 and tp > entry else 0.0
        out["stages"].append({"builder": name, "sl": sl, "tp": tp, "rr": round(rr, 2), "stage": stage})
        if sl > 0 and tp > 0:
            out["reject"] = ""
            out["sltp_stage"] = "ok"
            out["builder"] = name
            out["rr"] = round(rr, 2)
            return out

    out["reject"] = "sltp_failed"
    out["sltp_stage"] = out["stages"][-1]["stage"] if out["stages"] else "sltp_failed"
    return out


def fallback_eligible(decision_ctx: dict[str, Any]) -> tuple[bool, str]:
    """Check whether consensus fallback may build a signal."""
    if not consensus_fallback_enabled():
        return False, "fallback_disabled"
    try:
        from core.intelligence.consensus_adaptive_gate import consensus_fallback_stress_allowed

        ok_stress, stress_reason = consensus_fallback_stress_allowed()
        if not ok_stress:
            return False, stress_reason
    except Exception:
        pass
    reg = str(decision_ctx.get("regime") or "")
    try:
        from core.intelligence.consensus_regime_gate import (
            is_consensus_fallback_blocked,
            log_consensus_regime_skip,
        )

        if is_consensus_fallback_blocked(reg):
            log_consensus_regime_skip(
                str(decision_ctx.get("pair") or "?"),
                reg,
                route="fallback_eligible",
            )
            return False, f"consensus_regime_blocked:{reg}"
    except Exception:
        pass
    try:
        from core.ops.forensic_experiment import check_consensus_fallback_allowed

        ok_exp, exp_reason = check_consensus_fallback_allowed(reg)
        if not ok_exp:
            return False, exp_reason
    except Exception:
        pass
    if not decision_ctx.get("proceed_to_signal"):
        return False, "pipeline_not_proceed"
    cs = _f(decision_ctx.get("consensus_score"))
    reg = str(decision_ctx.get("regime") or "")
    try:
        from core.intelligence.consensus_regime_gate import (
            effective_consensus_fallback_min_score_for_regime,
        )

        min_cs = effective_consensus_fallback_min_score_for_regime(reg)
    except Exception:
        min_cs = consensus_fallback_min_score()
    consensus_ok = bool(decision_ctx.get("consensus_pass")) or cs + 1e-9 >= min_cs
    if not consensus_ok:
        return False, f"consensus_below_{min_cs:.0f}"
    edge = _f(decision_ctx.get("final_edge_score"))
    req = _f(decision_ctx.get("required_edge"), 0.45)
    if edge + 1e-9 < req and not decision_ctx.get("consensus_pass"):
        return False, "edge_below_required"
    pre = decision_ctx.get("_predictive_pre") or {}
    exec_q = _f(
        pre.get("execution_quality_prediction"),
        _f(decision_ctx.get("execution_quality"), 0.5),
    )
    min_exec = float(getattr(config, "CONSENSUS_FALLBACK_MIN_EXEC_Q", 0.22) or 0.22)
    if exec_q < min_exec:
        return False, "exec_quality_low"
    if pre.get("hard_veto"):
        return False, "predictive_hard_veto"
    return True, ""


def try_consensus_continuation_fallback(
    *,
    pair: str,
    df_primary: pd.DataFrame,
    current_price_quote: float,
    decision_ctx: dict[str, Any],
    regime: str,
    atr_pct: float,
    btc_bias: str = "neutral",
    ob_metrics: Any = None,
) -> Optional[Any]:
    """
    Build a continuation-style long signal when primary strategy handlers return None.
    Returns strategy.Signal or None.
    """
    ok, reason = fallback_eligible(decision_ctx)
    if not ok:
        log.debug("[%s] consensus_fallback_skip reason=%s", pair, reason)
        return None

    from strategy import (
        Signal,
        _adaptive_sltp,
        _prepare,
        _regime_tp_pct,
        _spread_ok,
        _validate_sltp,
        valid_df,
    )

    if not valid_df(df_primary, min_rows=config.MIN_CANDLE_BARS):
        return None

    df = _prepare(df_primary)
    last = df.iloc[-1]
    entry_usdt = float(last["close"])
    if current_price_quote > 0:
        entry = float(current_price_quote)
    elif entry_usdt > 0:
        entry = entry_usdt
    else:
        return None

    atr_val = float(last["atr"])
    if atr_val <= 0 or entry <= 0:
        return None

    if not _spread_ok(pair):
        log.info("[%s] consensus_fallback_skip spread", pair)
        return None

    reg = str(regime or decision_ctx.get("regime") or "TRENDING")
    atr_frac = float(atr_pct or atr_val / max(entry, 1))
    min_rr = consensus_fallback_min_rr()
    max_tp = entry * (1.0 + float(getattr(config, "CONSENSUS_FALLBACK_MAX_TP_PCT", 0.055) or 0.055))

    sl, tp, sltp_stage = _build_consensus_fallback_sltp(
        entry=entry, atr_val=atr_val, df=df, regime=reg
    )
    builder = "consensus_dedicated"
    if sl == 0.0 and tp == 0.0:
        sl, tp = _adaptive_sltp(
            pair, entry, atr_val, df, lookback_sl=20, lookback_tp=20, regime=reg
        )
        builder = "adaptive"
        sltp_stage = sltp_stage or "adaptive"
    if sl == 0.0 and tp == 0.0:
        from strategy import _simple_sltp

        sl, tp = _simple_sltp(pair, entry, atr_val, regime=reg, df=df)
        builder = "simple"
        sltp_stage = "simple"
    if sl == 0.0 and tp == 0.0:
        log.info("[%s] consensus_fallback_skip sltp_failed stage=%s", pair, sltp_stage or "all")
        return None

    try:
        adx_hint = _f(getattr(decision_ctx.get("_rd_detail"), "adx", 0))
    except Exception:
        adx_hint = 0.0

    tp_frac = _regime_tp_pct(
        regime=reg,
        atr_pct=atr_frac,
        btc_bias=str(btc_bias or "neutral"),
        adx=adx_hint,
        vol_ratio=1.0,
    )
    tp = max(tp, entry * (1.0 + tp_frac))
    tp = min(tp, max_tp)

    risk = entry - sl
    if risk > 0 and tp > entry:
        rr = (tp - entry) / risk
        if rr + 1e-9 < min_rr:
            risk_needed = (tp - entry) / min_rr
            if risk_needed > 0 and risk_needed < risk:
                sl = entry - risk_needed
                risk = entry - sl

    if not _validate_sltp(pair, entry, sl, tp):
        log.info("[%s] consensus_fallback_skip invalid_sltp builder=%s", pair, builder)
        return None

    risk = entry - sl
    if risk <= 0 or (tp - entry) / risk + 1e-9 < min_rr:
        log.info(
            "[%s] consensus_fallback_skip rr_too_low builder=%s rr=%.2f min=%.2f",
            pair,
            builder,
            (tp - entry) / max(risk, 1e-9),
            min_rr,
        )
        return None

    cs = _f(decision_ctx.get("consensus_score"))
    edge = _f(decision_ctx.get("final_edge_score"))
    atr_display = float(atr_pct or atr_val / max(entry, 1)) * 100.0

    reason_txt = (
        f"CONSENSUS_CONT | consensus={cs:.1f} edge={edge:.3f} "
        f"grade={decision_ctx.get('trade_grade')} ATR={atr_display:.2f}% "
        f"regime={reg} sltp={builder}"
    )
    log.info("[%s] ✅ consensus_continuation_fallback | %s", pair, reason_txt)

    sig = Signal(
        pair=pair,
        direction="long",
        entry=entry,
        stop_loss=sl,
        take_profit=tp,
        atr=atr_val,
        reason=reason_txt,
    )
    sig.strategy_name = "CONSENSUS_CONT"
    sig.signal_score = max(1, int(cs / 10))
    sig.regime = reg
    sig.final_score = edge
    sig.consensus_fallback = True  # type: ignore[attr-defined]
    return sig
