"""
Full ML exit model — LightGBM exit-urgency for FULL_ML lane positions.

Trained from historical closes (giveback / capture labels). Rule-based soft exits
are bypassed for FULL_ML when enabled; hard stop remains safety net.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_DEFAULT_BUNDLE = _REPO / "data" / "ml" / "full_ml_exit_model_bundle.joblib"
_META_PATH = _REPO / "data" / "ml" / "full_ml_exit_model_meta.json"
_TICKS_PATH = _REPO / "data" / "ml" / "full_ml_exit_ticks.jsonl"

_BUNDLE_CACHE: dict[str, Any] | None = None
_BUNDLE_MTIME: float = 0.0

EXIT_NUMERIC_FEATURES = (
    "cur_pnl_pct",
    "peak_pnl_pct",
    "retrace_from_peak_pct",
    "mfe_pct",
    "hold_minutes",
    "dist_to_sl_pct",
    "dist_to_tp_pct",
    "trap_at_entry",
    "exec_quality_at_entry",
    "spread_at_entry",
    "entry_ml_prob",
    "profit_watch_active",
    "trailing_active",
)

_REGIMES = ("TRENDING", "TRENDING_VOLATILE", "SIDEWAYS", "HIGH_VOLATILITY", "LOW_PARTICIPATION", "UNKNOWN")


def _cfg(name: str, default: Any) -> Any:
    return getattr(config, name, default)


def enabled() -> bool:
    if not bool(_cfg("FULL_ML_EXPERIMENT_ENABLED", False)):
        return False
    return bool(_cfg("FULL_ML_EXIT_ENABLED", True))


def bundle_path() -> Path:
    return Path(str(_cfg("FULL_ML_EXIT_MODEL_PATH", str(_DEFAULT_BUNDLE))))


def is_full_ml_position(pos: Any) -> bool:
    arm = str(getattr(pos, "experiment_arm", "") or "").upper()
    strat = str(getattr(pos, "strategy_name", "") or "").upper()
    return arm == "FULL_ML" or strat == "FULL_ML"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _bool01(x: Any) -> float:
    return 1.0 if bool(x) else 0.0


def _signed_pnl_pct(pos: Any, current: float) -> float:
    entry = _f(getattr(pos, "entry_price", 0))
    if entry <= 0 or current <= 0:
        return 0.0
    direction = str(getattr(pos, "direction", "long") or "long").lower()
    if direction == "short":
        return ((entry - current) / entry) * 100.0
    return ((current - entry) / entry) * 100.0


def exit_feature_names() -> list[str]:
    names = list(EXIT_NUMERIC_FEATURES)
    for r in _REGIMES:
        names.append(f"regime_{r}")
    return names


def build_exit_feature_row(pos: Any, current: float) -> dict[str, float]:
    cur = _signed_pnl_pct(pos, current)
    peak = _f(getattr(pos, "peak_profit_pct", 0)) * 100.0
    mfe = _f(getattr(pos, "mfe_pct", 0) or getattr(pos, "peak_profit_pct", 0)) * 100.0
    retrace = max(0.0, peak - cur) if peak > 0 else 0.0
    entry = _f(getattr(pos, "entry_price", 0))
    hs = _f(getattr(pos, "hard_stop_loss", 0) or getattr(pos, "stop_loss", 0))
    tp = _f(getattr(pos, "take_profit", 0))
    dist_sl = ((current - hs) / entry) * 100.0 if entry > 0 and hs > 0 and current > 0 else 0.0
    dist_tp = ((tp - current) / entry) * 100.0 if entry > 0 and tp > 0 and current > 0 else 0.0
    regime = str(getattr(pos, "regime", "") or "UNKNOWN").strip().upper()
    row: dict[str, float] = {
        "cur_pnl_pct": round(cur, 4),
        "peak_pnl_pct": round(peak, 4),
        "retrace_from_peak_pct": round(retrace, 4),
        "mfe_pct": round(mfe, 4),
        "hold_minutes": round(_f(getattr(pos, "hold_minutes", 0)), 4),
        "dist_to_sl_pct": round(dist_sl, 4),
        "dist_to_tp_pct": round(dist_tp, 4),
        "trap_at_entry": round(_f(getattr(pos, "trap_at_entry", 0)), 4),
        "exec_quality_at_entry": round(_f(getattr(pos, "exec_quality_at_entry", 0)), 4),
        "spread_at_entry": round(_f(getattr(pos, "spread_at_entry", 0)), 4),
        "entry_ml_prob": round(_f(getattr(pos, "final_score", 0)), 4),
        "profit_watch_active": _bool01(getattr(pos, "profit_watch_active", False)),
        "trailing_active": _bool01(getattr(pos, "trailing_active", False)),
    }
    for r in _REGIMES:
        row[f"regime_{r}"] = 1.0 if regime == r else 0.0
    return row


def vectorize_exit(row: dict[str, float]) -> Any:
    import numpy as np

    return np.array([_f(row.get(n), 0.0) for n in exit_feature_names()], dtype=np.float64)


def _derive_exit_label(
    *,
    pnl_pct: float,
    peak_pct: float,
    exit_reason: str,
    outcome: str = "",
) -> int | None:
    """1 = exit now was correct / should have exited sooner; 0 = hold longer was ok."""
    er = str(exit_reason or "").upper()
    oc = str(outcome or "").lower()
    peak = _f(peak_pct)
    pnl = _f(pnl_pct)

    if any(k in er for k in ("PROFIT", "TAKE PROFIT", "TRAIL", "SPIKE", "FULL ML")):
        return 1
    if pnl >= 0.25:
        return 1
    if peak >= 0.8 and pnl < peak - 0.35:
        return 1
    if "HARD STOP" in er or "STOP LOSS" in er:
        if pnl <= -1.2 or (peak < 0.4 and pnl < -0.6):
            return 1
        return 0
    if oc == "win":
        return 1
    if oc == "loss" and pnl < -0.8:
        return 1
    if abs(pnl) < 0.15 and peak < 0.3:
        return 0
    return None


def _close_row_to_exit_sample(row: dict[str, Any]) -> tuple[dict[str, float], int] | None:
    pnl_pct = _f(row.get("pnl_pct"))
    peak_pct = _f(row.get("max_profit_pct") or row.get("mfe_pct") or row.get("peak_profit_pct") or row.get("peak_pnl_pct"))
    if 0 < peak_pct <= 1.5:
        peak_pct *= 100.0
    label = _derive_exit_label(
        pnl_pct=pnl_pct,
        peak_pct=peak_pct,
        exit_reason=str(row.get("exit_reason") or ""),
        outcome=str(row.get("outcome") or row.get("result") or ""),
    )
    if label is None:
        return None
    regime = str(row.get("regime") or "UNKNOWN").upper()
    feat = {
        "cur_pnl_pct": pnl_pct,
        "peak_pnl_pct": peak_pct,
        "retrace_from_peak_pct": max(0.0, peak_pct - pnl_pct) if peak_pct > 0 else 0.0,
        "mfe_pct": peak_pct,
        "hold_minutes": _f(row.get("hold_minutes")),
        "dist_to_sl_pct": 0.0,
        "dist_to_tp_pct": 0.0,
        "trap_at_entry": _f(row.get("trap_at_entry")),
        "exec_quality_at_entry": _f(row.get("exec_quality_at_entry")),
        "spread_at_entry": _f(row.get("spread_at_entry")),
        "entry_ml_prob": _f(row.get("final_score_open") or row.get("ml_probability_at_entry")),
        "profit_watch_active": 0.0,
        "trailing_active": 0.0,
    }
    for r in _REGIMES:
        feat[f"regime_{r}"] = 1.0 if regime == r else 0.0
    return feat, int(label)


def collect_exit_training_samples() -> tuple[Any, Any, dict[str, Any]]:
    import numpy as np

    paths = [
        _REPO / "data" / "ml" / "full_ml_exit_outcomes.jsonl",
        _REPO / "data" / "ml" / "full_ml_outcomes.jsonl",
        _REPO / "data" / "trades.jsonl",
        _REPO / "data" / "ml_trade_learning.jsonl",
        _REPO / "training" / "datasets" / "jarvistradingcrypto" / "combined" / "ml_trade_learning.jsonl",
    ]
    pairs: list[tuple[dict[str, float], int]] = []
    for path in paths:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            sample = _close_row_to_exit_sample(row)
            if sample:
                pairs.append(sample)
    stats = {"samples": len(pairs), "sources": [str(p) for p in paths if p.is_file()]}
    if not pairs:
        return np.empty((0, len(exit_feature_names()))), np.array([]), stats
    X = np.array([vectorize_exit(f) for f, _ in pairs], dtype=np.float64)
    y = np.array([lbl for _, lbl in pairs], dtype=np.int8)
    stats["positive_rate"] = round(float(y.mean()), 4) if len(y) else 0.0
    return X, y, stats


def _load_bundle() -> dict[str, Any] | None:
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
        log.debug("[FULL_ML_EXIT] bundle load failed", exc_info=True)
        return None


def predict_exit_probability(pos: Any, current: float) -> dict[str, Any]:
    bundle = _load_bundle()
    if bundle is None:
        return {"used_model": False, "reason": "no_bundle"}
    row = build_exit_feature_row(pos, current)
    vec = vectorize_exit(row)
    mean = bundle.get("scaler_mean")
    std = bundle.get("scaler_std")
    if mean is not None and std is not None:
        import numpy as np

        std_a = np.where(np.asarray(std) < 1e-9, 1.0, np.asarray(std))
        vec = (vec - np.asarray(mean)) / std_a
    model = bundle["model"]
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
        "features": row,
        "sample_count": int(bundle.get("sample_count") or 0),
    }


def evaluate_full_ml_exit(pos: Any, current: float) -> str:
    """
    Return exit reason when ML says exit; empty string to hold.
    Hard stop is handled separately in execution._check_exit_core.
    """
    if not enabled() or not is_full_ml_position(pos) or current <= 0:
        return ""

    min_hold = float(_cfg("FULL_ML_EXIT_MIN_HOLD_MINUTES", 3.0) or 3.0)
    if _f(getattr(pos, "hold_minutes", 0)) < min_hold:
        return ""

    pred = predict_exit_probability(pos, current)
    if not pred.get("used_model"):
        return ""

    prob = float(pred.get("probability") or 0)
    thr = float(_cfg("FULL_ML_EXIT_MIN_PROBABILITY", 0.55) or 0.55)
    cur = _signed_pnl_pct(pos, current)
    peak = _f(getattr(pos, "peak_profit_pct", 0)) * 100.0

    # Loss-protection: lower bar when underwater with no peak
    if cur < -0.6 and peak < 0.25:
        thr = min(thr, float(_cfg("FULL_ML_EXIT_LOSS_CUT_PROB", 0.48) or 0.48))
    # Giveback protection: peak was meaningful, retrace deep
    if peak >= 0.7 and (peak - cur) >= 0.45:
        thr = min(thr, float(_cfg("FULL_ML_EXIT_GIVEBACK_PROB", 0.50) or 0.50))

    if prob + 1e-9 < thr:
        return ""

    _append_exit_tick(pos, current, prob, thr, fired=True)
    log.warning(
        "[FULL_ML_EXIT] pair=%s prob=%.3f thr=%.3f cur=%.2f%% peak=%.2f%% hold=%.1fm",
        getattr(pos, "pair", "?"),
        prob,
        thr,
        cur,
        peak,
        _f(getattr(pos, "hold_minutes", 0)),
    )
    return f"FULL ML EXIT (prob={prob:.2f} cur={cur:.2f}% peak={peak:.2f}%)"


def _append_exit_tick(pos: Any, current: float, prob: float, thr: float, *, fired: bool) -> None:
    try:
        row = {
            "ts": time.time(),
            "pair": str(getattr(pos, "pair", "") or ""),
            "prob": round(prob, 4),
            "threshold": round(thr, 4),
            "fired": fired,
            "cur_pnl_pct": round(_signed_pnl_pct(pos, current), 4),
            "peak_pnl_pct": round(_f(getattr(pos, "peak_profit_pct", 0)) * 100.0, 4),
            "hold_minutes": round(_f(getattr(pos, "hold_minutes", 0)), 2),
        }
        _TICKS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _TICKS_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:
        pass


def record_full_ml_exit_close(pos: Any) -> None:
    if not is_full_ml_position(pos):
        return
    try:
        pnl_pct = _f(getattr(pos, "pnl_pct", 0))
        if not pnl_pct:
            ep = _f(getattr(pos, "entry_price", 0))
            qty = _f(getattr(pos, "qty", 0))
            pnl_pct = (_f(getattr(pos, "pnl", 0)) / max(ep * qty, 1e-9)) * 100.0
        row = {
            "ts": time.time(),
            "pair": str(getattr(pos, "pair", "") or ""),
            "exit_reason": str(getattr(pos, "exit_reason", "") or ""),
            "pnl_pct": round(pnl_pct, 4),
            "peak_pnl_pct": round(_f(getattr(pos, "peak_profit_pct", 0)) * 100.0, 4),
            "hold_minutes": round(_f(getattr(pos, "hold_minutes", 0)), 2),
            "trap_at_entry": _f(getattr(pos, "trap_at_entry", 0)),
            "exec_quality_at_entry": _f(getattr(pos, "exec_quality_at_entry", 0)),
            "spread_at_entry": _f(getattr(pos, "spread_at_entry", 0)),
            "ml_probability_at_entry": _f(getattr(pos, "final_score", 0)),
            "regime": str(getattr(pos, "regime", "") or ""),
            "outcome": "win" if _f(getattr(pos, "pnl", 0)) > 0 else "loss",
        }
        path = _REPO / "data" / "ml" / "full_ml_exit_outcomes.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:
        log.debug("[FULL_ML_EXIT] close record skipped", exc_info=True)
    maybe_schedule_exit_retrain()


def maybe_schedule_exit_retrain() -> bool:
    if not bool(_cfg("FULL_ML_EXIT_AUTO_RETRAIN_ENABLED", True)):
        return False
    every = int(_cfg("FULL_ML_EXIT_RETRAIN_EVERY_N_CLOSES", 15) or 15)
    meta = _read_meta()
    closes = int(meta.get("close_count", 0) or 0) + 1
    meta["close_count"] = closes
    _write_meta(meta)
    if closes % every != 0:
        return False
    script = _REPO / "scripts" / "train_full_ml_exit_model.py"
    if not script.is_file():
        return False
    try:
        import subprocess
        import sys

        subprocess.Popen(
            [sys.executable, str(script)],
            cwd=str(_REPO),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.warning("[FULL_ML_EXIT] scheduled retrain after %s closes", closes)
        return True
    except Exception:
        return False


def _read_meta() -> dict[str, Any]:
    if not _META_PATH.is_file():
        return {}
    try:
        raw = json.loads(_META_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_meta(meta: dict[str, Any]) -> None:
    _META_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _META_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    os.replace(tmp, _META_PATH)


def mark_exit_retrain_complete(meta_result: dict[str, Any] | None = None) -> None:
    meta = _read_meta()
    meta.pop("retrain_in_progress", None)
    meta["last_retrain_at"] = time.time()
    if meta_result:
        meta["last_retrain"] = meta_result
    _write_meta(meta)
    global _BUNDLE_CACHE, _BUNDLE_MTIME
    _BUNDLE_CACHE = None
    _BUNDLE_MTIME = 0.0


def dashboard_snapshot() -> dict[str, Any]:
    meta = _read_meta()
    return {
        "enabled": enabled(),
        "bundle_exists": bundle_path().is_file(),
        "min_probability": float(_cfg("FULL_ML_EXIT_MIN_PROBABILITY", 0.55) or 0.55),
        "min_hold_minutes": float(_cfg("FULL_ML_EXIT_MIN_HOLD_MINUTES", 3.0) or 3.0),
        "close_count": int(meta.get("close_count", 0) or 0),
        "last_retrain": meta.get("last_retrain"),
        "metrics": (meta.get("last_retrain") or {}).get("metrics") if isinstance(meta.get("last_retrain"), dict) else None,
    }
