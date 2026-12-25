"""
Full ML experiment lane — up to N live slots where entry is 100% model-driven.

Separate from advisory ML (ML_MODE=ADVISORY_ONLY) and rule-based live gates.
Outcomes feed a dedicated LightGBM bundle + JSONL for isolated evaluation.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_OUTCOMES_PATH = _REPO / "data" / "ml" / "full_ml_outcomes.jsonl"
_STATE_PATH = _REPO / "data" / "ml" / "full_ml_experiment_state.json"
_DEFAULT_BUNDLE = _REPO / "data" / "ml" / "full_ml_model_bundle.joblib"
_LANE_TAG = "FULL_ML"

_BUNDLE_CACHE: dict[str, Any] | None = None
_BUNDLE_MTIME: float = 0.0


def enabled() -> bool:
    return bool(getattr(config, "FULL_ML_EXPERIMENT_ENABLED", False))


def slot_limit() -> int:
    if not enabled():
        return 0
    return max(0, int(getattr(config, "FULL_ML_SLOT_COUNT", 0) or 0))


def reserved_book_slots_for_full_ml() -> int:
    """Slots withheld from rule-based entry ceiling (only when reserve flag is on)."""
    if not enabled():
        return 0
    if not bool(getattr(config, "FULL_ML_RESERVE_SLOTS_FROM_BOOK", False)):
        return 0
    return slot_limit()


def min_probability() -> float:
    return float(getattr(config, "FULL_ML_MIN_PROBABILITY", 0.52) or 0.52)


def unrestricted_probe_enabled() -> bool:
    return enabled() and bool(getattr(config, "FULL_ML_UNRESTRICTED_PROBE", False))


_SALVAGE_REJECT_LAYERS = frozenset({"fusion", "memory"})


def bundle_path() -> Path:
    return Path(str(getattr(config, "FULL_ML_MODEL_PATH", str(_DEFAULT_BUNDLE))))


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "lane": _LANE_TAG,
        "enabled": enabled(),
        "slot_limit": slot_limit(),
        "closes": 0,
        "opens": 0,
        "wins": 0,
        "losses": 0,
        "pnl_quote": 0.0,
        "open_slots": 0,
        "last_open_at": None,
        "last_close_at": None,
        "last_close_pair": "",
        "model_path": str(bundle_path()),
        "notes": "isolated_full_ml_lane",
    }


def load_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return _default_state()
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else _default_state()
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any]) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, _STATE_PATH)


def _unwrap_position(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, tuple) and raw:
        return raw[0]
    return raw


def count_open_full_ml_slots(engine: Any | None) -> int:
    if engine is None:
        return 0
    n = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw)
        if pos is None:
            continue
        if str(getattr(pos, "position_type", "live") or "live") != "live":
            continue
        arm = str(getattr(pos, "experiment_arm", "") or "").upper()
        strat = str(getattr(pos, "strategy_name", "") or "").upper()
        if arm == _LANE_TAG or strat == _LANE_TAG:
            n += 1
    return n


def _load_lane_bundle() -> dict[str, Any] | None:
    global _BUNDLE_CACHE, _BUNDLE_MTIME
    path = bundle_path()
    if not path.is_file():
        return None
    try:
        mtime = path.stat().st_mtime
        if _BUNDLE_CACHE is not None and mtime == _BUNDLE_MTIME:
            return _BUNDLE_CACHE
        import joblib

        bundle = joblib.load(path)
        if not isinstance(bundle, dict) or bundle.get("model") is None:
            return None
        _BUNDLE_CACHE = bundle
        _BUNDLE_MTIME = mtime
        return bundle
    except Exception:
        log.debug("[FULL_ML] bundle load failed", exc_info=True)
        return None


def predict_lane_entry(
    *,
    signal: Any,
    post_pred: dict[str, Any] | None = None,
    decision_trace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """100% model probability — no rule-score blend."""
    from core.ml.adaptive_model import build_feature_row, dissimilarity_index, predict_win_probability, vectorize

    post_pred = post_pred if isinstance(post_pred, dict) else {}
    trace = decision_trace if isinstance(decision_trace, dict) else {}
    regime = str(
        getattr(signal, "regime", "")
        or trace.get("regime")
        or post_pred.get("regime")
        or "UNKNOWN"
    )
    btc_bias = str(
        getattr(signal, "btc_bias", "")
        or trace.get("_btc_bias")
        or post_pred.get("btc_bias")
        or "neutral"
    )
    rule_hint = float(
        getattr(signal, "final_score", 0)
        or trace.get("final_edge_score")
        or post_pred.get("combined_entry_confidence")
        or 0
    )

    base = predict_win_probability(
        regime=regime,
        adx=float(getattr(signal, "adx_at_entry", 0) or post_pred.get("adx") or 20.0),
        atr_pct=float(getattr(signal, "atr_pct", 0) or post_pred.get("atr_pct") or 1.0),
        spread_pct=float(
            getattr(signal, "spread_at_entry", 0) or post_pred.get("spread_pct") or 0.2
        ),
        btc_bias=btc_bias,
        ema_sep=float(getattr(signal, "ema_sep", 0) or 0.5),
        pullback=bool(getattr(signal, "pullback", False)),
        bullish_candle=bool(getattr(signal, "bullish_candle", False)),
        regime_strength=int(getattr(signal, "regime_strength", 0) or 0),
        vol_ratio=float(getattr(signal, "vol_ratio", 0) or 1.0),
        continuation_score=float(getattr(signal, "continuation_score", 0) or 0),
        trend_persistence=bool(getattr(signal, "trend_persistence", False)),
        rsi=float(getattr(signal, "rsi_at_entry", 0) or 50.0),
        trap_at_entry=float(
            getattr(signal, "trap_at_entry", 0) or post_pred.get("trap_probability") or 0
        ),
        exec_quality_at_entry=float(
            getattr(signal, "exec_quality_at_entry", 0)
            or post_pred.get("execution_quality_prediction")
            or 0
        ),
        continuation_exhausted=bool(getattr(signal, "continuation_exhausted", False)),
        policy=_LANE_TAG,
        rule_score_hint=rule_hint,
    )

    lane_bundle = _load_lane_bundle()
    if lane_bundle is not None:
        row = build_feature_row(
            regime=regime,
            adx=float(getattr(signal, "adx_at_entry", 0) or 20.0),
            atr_pct=float(getattr(signal, "atr_pct", 0) or 1.0),
            spread_pct=float(getattr(signal, "spread_at_entry", 0) or 0.2),
            btc_bias=btc_bias,
            ema_sep=float(getattr(signal, "ema_sep", 0) or 0.5),
            regime_strength=int(getattr(signal, "regime_strength", 0) or 0),
            vol_ratio=float(getattr(signal, "vol_ratio", 0) or 1.0),
            continuation_score=float(getattr(signal, "continuation_score", 0) or 0),
            rsi=float(getattr(signal, "rsi_at_entry", 0) or 50.0),
            trap_at_entry=float(getattr(signal, "trap_at_entry", 0) or 0),
            exec_quality_at_entry=float(getattr(signal, "exec_quality_at_entry", 0) or 0),
            policy=_LANE_TAG,
            final_score=rule_hint,
            ml_confidence=rule_hint if rule_hint > 0 else 0.5,
            source_shadow=False,
        )
        vec = vectorize(row)
        di = dissimilarity_index(vec, lane_bundle)
        di_thr = float(getattr(config, "FULL_ML_DI_THRESHOLD", 4.5) or 4.5)
        if di <= di_thr:
            model = lane_bundle["model"]
            raw = model.predict(vec.reshape(1, -1))
            prob = float(raw[0])
            if hasattr(model, "predict_proba"):
                try:
                    prob = float(model.predict_proba(vec.reshape(1, -1))[0][1])
                except Exception:
                    prob = float(raw[0])
            prob = max(0.05, min(0.95, prob))
            return {
                "used_model": True,
                "probability": round(prob, 4),
                "dissimilarity": round(di, 4),
                "model_source": "full_ml_lane_bundle",
                "rule_score_hint": round(rule_hint, 4),
                "base_model": base,
            }

    if base.get("used_model"):
        base["model_source"] = "adaptive_fallback"
        base["rule_score_hint"] = round(rule_hint, 4)
        return base
    return {
        "used_model": False,
        "reason": base.get("reason") or "no_model",
        "rule_score_hint": round(rule_hint, 4),
        "base_model": base,
    }


def _signal_stub_from_trace(
    trace: dict[str, Any],
    *,
    predictive_pre: dict[str, Any] | None = None,
) -> Any:
    from types import SimpleNamespace

    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    return SimpleNamespace(
        regime=str(trace.get("regime") or pre.get("regime") or "UNKNOWN"),
        btc_bias=str(trace.get("_btc_bias") or pre.get("btc_bias") or "neutral"),
        final_score=float(trace.get("final_edge_score") or pre.get("combined_entry_confidence") or 0),
        adx_at_entry=float(pre.get("adx") or trace.get("adx") or 20.0),
        atr_pct=float(pre.get("atr_pct") or trace.get("atr_pct") or 1.0),
        spread_at_entry=float(pre.get("spread_pct") or trace.get("spread_pct") or 0.2),
        ema_sep=float(pre.get("ema_sep") or 0.5),
        pullback=bool(pre.get("pullback")),
        bullish_candle=bool(pre.get("bullish_candle")),
        regime_strength=int(pre.get("regime_strength") or trace.get("regime_strength") or 0),
        vol_ratio=float(pre.get("vol_ratio") or 1.0),
        continuation_score=float(pre.get("continuation_score") or trace.get("structure_score") or 0),
        trend_persistence=bool(pre.get("trend_persistence")),
        rsi_at_entry=float(pre.get("rsi") or 50.0),
        trap_at_entry=float(pre.get("trap_probability") or trace.get("trap_probability") or 0),
        exec_quality_at_entry=float(pre.get("execution_quality_prediction") or 0),
        continuation_exhausted=bool(pre.get("continuation_exhausted")),
    )


def _apply_full_ml_lane_approval(
    trace: dict[str, Any],
    pred: dict[str, Any],
    *,
    open_n: int,
    entry_tag: str,
) -> dict[str, Any]:
    prob = float(pred.get("probability") or 0)
    thr = min_probability()
    trace["full_ml_lane"] = True
    trace["full_ml_probability"] = prob
    trace["full_ml_threshold"] = thr
    trace["full_ml_model_source"] = str(pred.get("model_source") or "")
    trace["full_ml_dissimilarity"] = float(pred.get("dissimilarity") or 0)
    trace["full_ml_rule_score_hint"] = float(pred.get("rule_score_hint") or 0)
    trace["execution_allowed"] = True
    trace["live_allow"] = True
    trace["reject_reason"] = ""
    trace["reject_layer"] = ""
    trace["dominant_reject"] = ""
    trace["execution_qualified"] = True
    trace["final_live_score"] = prob
    trace["final_live_score_threshold"] = thr
    trace["full_ml_open_slots_before"] = open_n
    log.warning(
        "[FULL_ML_ENTRY] tag=%s pair=%s prob=%.3f thr=%.3f open=%s/%s source=%s di=%.2f",
        entry_tag,
        trace.get("pair"),
        prob,
        thr,
        open_n,
        slot_limit(),
        trace.get("full_ml_model_source"),
        float(pred.get("dissimilarity") or 0),
    )
    return trace


def _evaluate_full_ml_lane(
    trace: dict[str, Any],
    *,
    signal: Any,
    engine: Any,
    risk: Any | None,
    post_pred: dict[str, Any] | None,
) -> dict[str, Any]:
    if not enabled():
        return trace
    if engine is None or str(getattr(engine, "mode", "")).lower() != "live":
        return trace

    open_n = count_open_full_ml_slots(engine)
    if open_n >= slot_limit():
        trace["full_ml_lane_block"] = "slots_full"
        return trace

    if risk is not None:
        ok, reason = risk.can_trade(str(trace.get("pair") or ""))
        if not ok:
            trace["full_ml_lane_block"] = f"risk:{reason}"
            return trace

    pred = predict_lane_entry(signal=signal, post_pred=post_pred, decision_trace=trace)
    prob = float(pred.get("probability") or 0)
    thr = min_probability()
    if not pred.get("used_model"):
        trace["full_ml_lane_block"] = str(pred.get("reason") or "model_unavailable")
        return trace
    if prob + 1e-9 < thr:
        trace["full_ml_lane_block"] = f"prob_low:{prob:.3f}<{thr:.3f}"
        trace["full_ml_probability"] = prob
        trace["full_ml_threshold"] = thr
        return trace

    return pred


def try_full_ml_unrestricted_probe(
    trace: dict[str, Any],
    *,
    engine: Any,
    risk: Any | None,
    predictive_pre: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Salvage early pipeline rejects (fusion/memory) into Full ML lane when slots remain.
    Market/structure/predictive rejects are not eligible.
    """
    if not unrestricted_probe_enabled():
        return trace
    if trace.get("proceed_to_signal"):
        return trace
    if engine is None or str(getattr(engine, "mode", "")).lower() != "live":
        return trace

    layer = str(trace.get("reject_layer") or "").lower()
    if layer not in _SALVAGE_REJECT_LAYERS:
        trace["full_ml_lane_block"] = f"probe_layer:{layer or 'none'}"
        return trace

    signal = _signal_stub_from_trace(trace, predictive_pre=predictive_pre)
    pred = _evaluate_full_ml_lane(
        trace,
        signal=signal,
        engine=engine,
        risk=risk,
        post_pred=predictive_pre,
    )
    if not isinstance(pred, dict) or not pred.get("used_model"):
        block = str(trace.get("full_ml_lane_block") or pred.get("reason") if isinstance(pred, dict) else "model_unavailable")
        log.info(
            "[FULL_ML_PROBE] blocked pair=%s reason=%s layer=%s salvage=%s",
            trace.get("pair"),
            block,
            trace.get("reject_layer"),
            trace.get("reject_reason"),
        )
        return trace
    if trace.get("full_ml_lane_block"):
        log.info(
            "[FULL_ML_PROBE] blocked pair=%s reason=%s layer=%s salvage=%s",
            trace.get("pair"),
            trace.get("full_ml_lane_block"),
            trace.get("reject_layer"),
            trace.get("reject_reason"),
        )
        return trace

    salvaged_reason = str(trace.get("reject_reason") or "")
    open_n = count_open_full_ml_slots(engine)
    _apply_full_ml_lane_approval(trace, pred, open_n=open_n, entry_tag="unrestricted_probe")
    trace["full_ml_unrestricted_salvage"] = True
    trace["proceed_to_signal"] = True
    trace["trade_grade"] = "FULL_ML"
    trace["edge_size_multiplier"] = float(
        getattr(config, "FULL_ML_UNRESTRICTED_SIZE_MULT", 0.35) or 0.35
    )
    trace["size_mult"] = trace["edge_size_multiplier"]
    trace["salvaged_from_layer"] = layer
    trace["salvaged_from_reason"] = salvaged_reason
    return trace


def try_full_ml_execution_override(
    trace: dict[str, Any],
    *,
    signal: Any,
    engine: Any,
    risk: Any | None,
    post_pred: dict[str, Any] | None,
) -> dict[str, Any]:
    """
    When rule-based execution gate rejects, offer a Full ML lane if slots remain.
    Sets live_allow + execution_allowed from raw model probability only.
    """
    if not enabled():
        return trace
    if engine is None or str(getattr(engine, "mode", "")).lower() != "live":
        return trace
    if trace.get("execution_allowed") or trace.get("live_allow"):
        return trace

    pred = _evaluate_full_ml_lane(
        trace,
        signal=signal,
        engine=engine,
        risk=risk,
        post_pred=post_pred,
    )
    if not isinstance(pred, dict) or not pred.get("used_model"):
        return trace
    if trace.get("full_ml_lane_block"):
        return trace

    open_n = count_open_full_ml_slots(engine)
    return _apply_full_ml_lane_approval(trace, pred, open_n=open_n, entry_tag="exec_override")


def note_full_ml_open(engine: Any | None, *, pair: str, probability: float) -> None:
    st = load_state()
    st["opens"] = int(st.get("opens", 0) or 0) + 1
    st["open_slots"] = count_open_full_ml_slots(engine)
    st["last_open_at"] = time.time()
    st["last_open_pair"] = pair
    st["last_open_probability"] = round(float(probability), 4)
    save_state(st)


def record_full_ml_close(pos: Any, rec_dict: dict[str, Any] | None = None) -> None:
    arm = str(getattr(pos, "experiment_arm", "") or "").upper()
    strat = str(getattr(pos, "strategy_name", "") or "").upper()
    if arm != _LANE_TAG and strat != _LANE_TAG:
        return

    rec = dict(rec_dict or {})
    pnl = float(getattr(pos, "pnl", 0) or rec.get("pnl_quote") or 0)
    ep = float(getattr(pos, "entry_price", 0) or 0)
    qty = float(getattr(pos, "qty", 0) or 0)
    notional = ep * qty
    pnl_pct = float(rec.get("pnl_pct") or getattr(pos, "pnl_pct", 0) or 0)
    if not pnl_pct and notional > 0:
        pnl_pct = (pnl / notional) * 100.0
    won = bool(rec.get("won"))
    if not won and not rec.get("lost"):
        won = pnl > 0

    row = {
        "ts": time.time(),
        "pair": str(getattr(pos, "pair", "") or ""),
        "won": won,
        "pnl_quote": round(pnl, 4),
        "pnl_pct": round(pnl_pct, 4),
        "exit_reason": str(getattr(pos, "exit_reason", "") or ""),
        "regime": str(getattr(pos, "regime", "") or ""),
        "strategy": _LANE_TAG,
        "ml_probability_at_entry": float(getattr(pos, "final_score", 0) or 0),
        "trap_at_entry": float(getattr(pos, "trap_at_entry", 0) or 0),
        "exec_quality_at_entry": float(getattr(pos, "exec_quality_at_entry", 0) or 0),
        "spread_at_entry": float(getattr(pos, "spread_at_entry", 0) or 0),
        "btc_bias": str(getattr(pos, "btc_bias", "") or ""),
        "hold_minutes": float(getattr(pos, "hold_minutes", 0) or 0),
    }
    _OUTCOMES_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _OUTCOMES_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")

    st = load_state()
    st["closes"] = int(st.get("closes", 0) or 0) + 1
    st["pnl_quote"] = round(float(st.get("pnl_quote", 0) or 0) + pnl, 4)
    if won:
        st["wins"] = int(st.get("wins", 0) or 0) + 1
    else:
        st["losses"] = int(st.get("losses", 0) or 0) + 1
    st["last_close_at"] = time.time()
    st["last_close_pair"] = row["pair"]
    st["open_slots"] = max(0, slot_limit() - 0)  # refreshed on next open
    save_state(st)
    maybe_schedule_full_ml_retrain()


def maybe_schedule_full_ml_retrain() -> bool:
    if not bool(getattr(config, "FULL_ML_AUTO_RETRAIN_ENABLED", True)):
        return False
    every = int(getattr(config, "FULL_ML_RETRAIN_EVERY_N_CLOSES", 10) or 10)
    if every <= 0:
        return False
    st = load_state()
    closes = int(st.get("closes", 0) or 0)
    if closes < int(getattr(config, "FULL_ML_MIN_SAMPLES", 20) or 20):
        return False
    if closes % every != 0:
        return False
    if st.get("retrain_in_progress"):
        return False
    st["retrain_in_progress"] = True
    st["retrain_requested_at"] = time.time()
    save_state(st)
    script = _REPO / "scripts" / "train_full_ml_model.py"
    if not script.is_file():
        st.pop("retrain_in_progress", None)
        save_state(st)
        return False
    try:
        subprocess.Popen(
            [sys.executable, str(script)],
            cwd=str(_REPO),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.warning("[FULL_ML] scheduled lane retrain after %s closes", closes)
        return True
    except Exception:
        log.warning("[FULL_ML] retrain spawn failed", exc_info=True)
        st.pop("retrain_in_progress", None)
        save_state(st)
        return False


def mark_full_ml_retrain_complete(meta: dict[str, Any] | None = None) -> None:
    st = load_state()
    st.pop("retrain_in_progress", None)
    st["last_retrain_at"] = time.time()
    if meta:
        st["last_retrain"] = meta
    save_state(st)
    global _BUNDLE_CACHE, _BUNDLE_MTIME
    _BUNDLE_CACHE = None
    _BUNDLE_MTIME = 0.0


def dashboard_snapshot(engine: Any | None = None) -> dict[str, Any]:
    st = load_state()
    st["enabled"] = enabled()
    st["slot_limit"] = slot_limit()
    st["min_probability"] = min_probability()
    st["open_slots"] = count_open_full_ml_slots(engine)
    st["slots_available"] = max(0, slot_limit() - int(st["open_slots"]))
    st["bundle_exists"] = bundle_path().is_file()
    st["unrestricted_probe"] = unrestricted_probe_enabled()
    return st
