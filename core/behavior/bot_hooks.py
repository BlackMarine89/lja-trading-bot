"""Single import point for behavior + missed-opp wiring from main/strategy."""

from __future__ import annotations

import logging
import time
from typing import Any

import config
from core.behavior.behavioral_regime import classify_behavioral_regime
from core.behavior.market_behavior_memory import derived_metrics, maybe_persist_behavior_memory, record_cycle_tick
from core.behavior.pair_personality import classify_pair_personality
from core.ml import missed_opportunity_tracker as mot
from core.ml import online_learning_feedback as olf

log = logging.getLogger(__name__)


def build_behavior_dashboard_snapshot(
    *,
    pair: str,
    predictive_pre: dict[str, Any] | None,
    btc_context: str,
) -> dict[str, Any]:
    der = derived_metrics(pair)
    beh = classify_behavioral_regime(pair, predictive_pre=predictive_pre or {})
    personality, pconf = classify_pair_personality(pair, predictive_hard_veto=False)
    return {
        "pair": pair,
        "behavioral_regime": beh,
        "personality_tag": personality,
        "personality_confidence": pconf,
        "persistent_ask_pressure": der.get("persistent_ask_pressure"),
        "trap_acceleration": der.get("trap_acceleration"),
        "behavior_stability_score": der.get("behavior_stability_score"),
        "btc_context": btc_context,
        "missed_opp_stats": mot.stats_recent(),
        "online_learning": {
            "trap_soft_adj": olf.trap_soft_threshold_adjustment(),
            "continuation_penalty_mult": olf.continuation_penalty_multiplier(),
        },
    }


def on_pair_price_observed(pair: str, mid_price: float) -> None:
    mot.observe_price(pair, mid_price, time.time())
    try:
        from core.ml import blocked_continuation_tracker as bct

        bct.observe_price(pair, mid_price, time.time())
    except Exception:
        pass
    try:
        from core.analytics import missed_edge_tracker as met

        met.observe_price(pair, mid_price, time.time())
        met.finalize_due(time.time())
    except Exception:
        pass
    try:
        from core.ml import missed_opportunity_engine as smoe

        smoe.observe_price(pair, mid_price)
    except Exception:
        pass
    mot.finalize_due(time.time())


def record_skip_event(payload: dict[str, Any]) -> None:
    # ── PATCH-27B: rekam penolakan gate untuk audit (murni observasi) ──
    try:
        from core.analytics import gate_veto_ledger as _gvl

        _pair = str(payload.get("pair") or payload.get("symbol") or "")
        _raw_reason = str(payload.get("reason") or payload.get("detail") or
                          payload.get("skip_reason") or payload.get("message") or "skip")
        # nama gate = potongan sebelum ':' ; sisanya = detail
        _gate = str(payload.get("gate") or payload.get("stage") or "").strip()
        if not _gate:
            _gate = _raw_reason.split(":", 1)[0].strip()[:60] or "skip"
        _reason = (_raw_reason.split(":", 1)[1].strip()
                   if ":" in _raw_reason else _raw_reason)
        # HARGA: cocokkan SEMUA nama yang mungkin dipakai bot
        _price = 0.0
        for _k in ("price_at_skip", "price", "mid_price", "price_quote",
                   "current_price_quote", "px", "last_price"):
            try:
                _v = payload.get(_k)
                if _v is not None and float(_v) > 0:
                    _price = float(_v)
                    break
            except Exception:
                continue
        _gvl.record(pair=_pair, gate=_gate, reason=_reason, price=_price,
                    regime=str(payload.get("regime") or ""),
                    btc_bias=str(payload.get("btc_context") or payload.get("btc_bias") or ""))
    except Exception:
        pass


def tick_behavior_cycle(
    *,
    pair: str,
    ob_met: Any,
    predictive_pre: dict[str, Any],
    rd_detail: Any,
    personality_tag: str = "",
) -> dict[str, Any]:
    if not bool(getattr(config, "BEHAVIOR_INTELLIGENCE_ENABLED", True)):
        return {}
    imb = float(getattr(ob_met, "imbalance_ratio", 1.0) or 1.0) if ob_met is not None else 1.0
    spr = float(getattr(ob_met, "spread_pct", 0.0) or 0.0) if ob_met is not None else 0.0
    trap_p = float(predictive_pre.get("trap_probability") or 0)
    exec_q = float(predictive_pre.get("execution_quality_prediction") or 0)
    sw = bool(getattr(ob_met, "sell_wall_present", False)) if ob_met is not None else False
    bs = bool(getattr(ob_met, "buy_support_present", False)) if ob_met is not None else False
    regime = ""
    atr_pct = 0.02
    if rd_detail is not None:
        regime = str(getattr(rd_detail, "regime", "") or "")
        atr_pct = float(getattr(rd_detail, "atr_pct", 0.02) or 0.02)

    vol_label = "NORMAL"
    if atr_pct >= float(getattr(config, "REGIME_ATR_HIGH_PCT", 0.025) or 0.025):
        vol_label = "HIGH"
    elif atr_pct <= 0.012:
        vol_label = "LOW"

    record_cycle_tick(
        pair,
        imbalance=imb,
        spread_pct=spr,
        trap_probability=trap_p,
        exec_quality=exec_q,
        sell_wall=sw,
        buy_support=bs,
        regime=regime,
        atr_pct=atr_pct,
        volatility_state=vol_label,
    )
    maybe_persist_behavior_memory()
    br = classify_behavioral_regime(pair, predictive_pre=predictive_pre or {})
    personality, pconf = classify_pair_personality(pair, predictive_hard_veto=bool(predictive_pre.get("hard_veto")))
    return {
        "behavioral_regime": br,
        "personality_tag": personality,
        "personality_confidence": pconf,
    }
