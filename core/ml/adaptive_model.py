"""
Jarvis FreqAI v1 — LightGBM win-probability model with auto-retrain hooks.

Trains from labeled trade rows + shadow closes; serves predictions in ml_engine.
Falls back to rule-based confidence when model missing or out-of-distribution (DI).
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_DEFAULT_BUNDLE = _REPO / "data" / "ml" / "adaptive_model_bundle.joblib"
_DEFAULT_META = _REPO / "data" / "ml" / "adaptive_model_meta.json"
_TRAINING_DATASET = _REPO / "training" / "datasets" / "jarvistradingcrypto" / "combined"

_BUNDLE_CACHE: dict[str, Any] | None = None
_BUNDLE_MTIME: float = 0.0

_REGIMES = ("TRENDING", "TRENDING_VOLATILE", "SIDEWAYS", "HIGH_VOLATILITY", "LOW_PARTICIPATION", "UNKNOWN")
_BTC_BIASES = ("bullish", "bearish", "neutral")
_POLICIES = (
    "CONSERVATIVE",
    "BALANCED",
    "MOMENTUM_HUNTER",
    "BREAKOUT_HUNTER",
    "MEAN_REVERSION",
    "ADAPTIVE_ML",
)

_NUMERIC_FEATURES = (
    "adx",
    "atr_pct",
    "spread_pct",
    "ema_sep",
    "regime_strength",
    "vol_ratio",
    "continuation_score",
    "rsi",
    "final_score",
    "ml_confidence",
    "trap_at_entry",
    "exec_quality_at_entry",
    "pullback",
    "bullish_candle",
    "trend_persistence",
    "continuation_exhausted",
)


def _cfg(name: str, default: Any) -> Any:
    try:
        import config

        return getattr(config, name, default)
    except Exception:
        return default


def bundle_path() -> Path:
    return Path(str(_cfg("ADAPTIVE_ML_MODEL_PATH", str(_DEFAULT_BUNDLE))))


def meta_path() -> Path:
    p = bundle_path()
    return p.with_name("adaptive_model_meta.json")


def feature_names() -> list[str]:
    names = list(_NUMERIC_FEATURES)
    for r in _REGIMES:
        names.append(f"regime_{r}")
    for b in _BTC_BIASES:
        names.append(f"btc_{b}")
    for p in _POLICIES:
        names.append(f"policy_{p}")
    names.append("source_shadow")
    return names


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


def _one_hot_regime(value: str) -> dict[str, float]:
    val = str(value or "UNKNOWN").strip().upper()
    return {f"regime_{cat}": 1.0 if val == cat else 0.0 for cat in _REGIMES}


def _one_hot_btc(value: str) -> dict[str, float]:
    val = str(value or "neutral").strip().lower()
    return {f"btc_{cat}": 1.0 if val == cat else 0.0 for cat in _BTC_BIASES}


def _one_hot_policy(value: str) -> dict[str, float]:
    val = str(value or "").strip().upper()
    return {f"policy_{cat}": 1.0 if val == cat else 0.0 for cat in _POLICIES}


def build_feature_row(
    *,
    regime: str = "UNKNOWN",
    adx: float = 20.0,
    atr_pct: float = 1.0,
    spread_pct: float = 0.2,
    btc_bias: str = "neutral",
    ema_sep: float = 0.5,
    pullback: bool = False,
    bullish_candle: bool = False,
    regime_strength: int = 0,
    vol_ratio: float = 1.0,
    continuation_score: float = 0.0,
    trend_persistence: bool = False,
    rsi: float = 50.0,
    final_score: float = 0.0,
    ml_confidence: float = 0.5,
    trap_at_entry: float = 0.0,
    exec_quality_at_entry: float = 0.0,
    continuation_exhausted: bool = False,
    policy: str = "",
    source_shadow: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, float]:
    row: dict[str, float] = {
        "adx": _f(adx, 20.0),
        "atr_pct": _f(atr_pct, 1.0),
        "spread_pct": _f(spread_pct, 0.2),
        "ema_sep": _f(ema_sep, 0.5),
        "regime_strength": _f(regime_strength, 0.0),
        "vol_ratio": _f(vol_ratio, 1.0),
        "continuation_score": _f(continuation_score, 0.0),
        "rsi": _f(rsi, 50.0),
        "final_score": _f(final_score, 0.0),
        "ml_confidence": _f(ml_confidence, 0.5),
        "trap_at_entry": _f(trap_at_entry, 0.0),
        "exec_quality_at_entry": _f(exec_quality_at_entry, 0.0),
        "pullback": _bool01(pullback),
        "bullish_candle": _bool01(bullish_candle),
        "trend_persistence": _bool01(trend_persistence),
        "continuation_exhausted": _bool01(continuation_exhausted),
        "source_shadow": 1.0 if source_shadow else 0.0,
    }
    row.update(_one_hot_regime(regime))
    row.update(_one_hot_btc(btc_bias))
    row.update(_one_hot_policy(policy))
    if extra:
        for k, v in extra.items():
            if k in row:
                row[k] = _f(v, row[k])
    return row


def vectorize(row: dict[str, float]) -> np.ndarray:
    names = feature_names()
    return np.array([_f(row.get(n), 0.0) for n in names], dtype=np.float64)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
            except json.JSONDecodeError:
                continue
    return rows


def _load_snapshot_index(path: Path, wanted: set[str]) -> dict[str, dict[str, Any]]:
    if not wanted or not path.is_file():
        return {}
    found: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if len(found) >= len(wanted):
                break
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            sid = str(row.get("snapshot_id") or "").strip()
            if sid and sid in wanted:
                found[sid] = row
    return found


def _label_from_outcome(outcome: Any, pnl_pct: Any = None) -> int | None:
    oc = str(outcome or "").strip().lower()
    if oc == "win":
        return 1
    if oc == "loss":
        return 0
    if pnl_pct is not None:
        p = _f(pnl_pct)
        if p > 0.01:
            return 1
        if p < -0.01:
            return 0
    return None


def _rows_from_learning_jsonl(path: Path, snap_index: dict[str, dict[str, Any]]) -> list[tuple[dict[str, float], int]]:
    out: list[tuple[dict[str, float], int]] = []
    for row in _read_jsonl(path):
        label = _label_from_outcome(row.get("outcome"), row.get("pnl_pct"))
        if label is None:
            continue
        snap = snap_index.get(str(row.get("snapshot_id") or "").strip(), {})
        feats = row.get("features") if isinstance(row.get("features"), dict) else {}
        merged = {**snap, **feats}
        feature_row = build_feature_row(
            regime=str(row.get("regime") or merged.get("regime") or "UNKNOWN"),
            adx=_f(merged.get("adx"), 20.0),
            atr_pct=_f(merged.get("atr_pct"), 1.0),
            spread_pct=_f(row.get("spread_at_entry") or merged.get("spread_pct"), 0.2),
            btc_bias=str(merged.get("btc_bias") or "neutral"),
            ema_sep=_f(merged.get("ema_sep_pct") or merged.get("ema_sep"), 0.5),
            regime_strength=int(_f(merged.get("regime_strength"), 0)),
            vol_ratio=_f(merged.get("vol_ratio"), 1.0),
            continuation_score=_f(merged.get("continuation_score"), 0.0),
            trend_persistence=bool(merged.get("trend_persistence")),
            rsi=_f(merged.get("rsi"), 50.0),
            final_score=_f(row.get("final_score_open") or merged.get("final_score"), 0.0),
            ml_confidence=_f(row.get("ml_confidence_open") or merged.get("ml_confidence"), 0.5),
            trap_at_entry=_f(row.get("trap_at_entry"), 0.0),
            exec_quality_at_entry=_f(row.get("exec_quality_at_entry"), 0.0),
            continuation_exhausted=bool(row.get("continuation_exhausted")),
            policy=str(row.get("strategy") or ""),
        )
        out.append((feature_row, label))
    return out


def _rows_from_shadow_jsonl(path: Path, *, max_rows: int) -> list[tuple[dict[str, float], int]]:
    out: list[tuple[dict[str, float], int]] = []
    rows = _read_jsonl(path)
    if max_rows > 0 and len(rows) > max_rows:
        rows = rows[-max_rows:]
    for row in rows:
        label = _label_from_outcome(None, row.get("pnl_pct"))
        if label is None:
            continue
        feature_row = build_feature_row(
            regime=str(row.get("regime") or "UNKNOWN"),
            adx=20.0,
            atr_pct=1.0,
            spread_pct=0.2,
            btc_bias="neutral",
            ema_sep=0.5,
            regime_strength=0,
            vol_ratio=1.0,
            continuation_score=0.0,
            trend_persistence=False,
            rsi=50.0,
            final_score=_f(row.get("confidence"), 0.0),
            ml_confidence=_f(row.get("confidence"), 0.5),
            policy=str(row.get("policy") or row.get("policy_id") or ""),
            source_shadow=True,
        )
        out.append((feature_row, label))
    return out


def collect_training_samples(
    *,
    learning_paths: list[Path] | None = None,
    shadow_paths: list[Path] | None = None,
    snapshot_paths: list[Path] | None = None,
    max_shadow_rows: int = 15000,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    learning_paths = learning_paths or [
        _REPO / "data" / "ml_trade_learning.jsonl",
        _TRAINING_DATASET / "ml_trade_learning.jsonl",
    ]
    shadow_paths = shadow_paths or [
        _REPO / "data" / "ml" / "shadow_trades.jsonl",
        _TRAINING_DATASET / "shadow_trades.jsonl",
    ]
    snapshot_paths = snapshot_paths or [
        _REPO / "data" / "ml_feature_snapshots.jsonl",
        _REPO / "training" / "datasets" / "jarvistradingcrypto" / "raw" / "ml_feature_snapshots.jsonl",
    ]

    learn_rows: list[dict[str, Any]] = []
    for p in learning_paths:
        learn_rows.extend(_read_jsonl(p))

    wanted = {
        str(r.get("snapshot_id") or "").strip()
        for r in learn_rows
        if str(r.get("snapshot_id") or "").strip()
    }
    snap_index: dict[str, dict[str, Any]] = {}
    for sp in snapshot_paths:
        snap_index.update(_load_snapshot_index(sp, wanted))

    pairs: list[tuple[dict[str, float], int]] = []
    for p in learning_paths:
        pairs.extend(_rows_from_learning_jsonl(p, snap_index))
    for p in shadow_paths:
        pairs.extend(_rows_from_shadow_jsonl(p, max_rows=max_shadow_rows))

    stats: dict[str, Any] = {
        "learning_files": [str(p) for p in learning_paths if p.is_file()],
        "shadow_files": [str(p) for p in shadow_paths if p.is_file()],
        "snapshot_joins": len(snap_index),
        "raw_pairs": len(pairs),
    }

    if not pairs:
        return np.empty((0, len(feature_names()))), np.empty((0,)), stats

    # dedupe by feature hash (keep last)
    dedup: dict[str, tuple[dict[str, float], int]] = {}
    for feat, label in pairs:
        key = json.dumps(feat, sort_keys=True)
        dedup[key] = (feat, label)

    X = np.vstack([vectorize(f) for f, _ in dedup.values()])
    y = np.array([lbl for _, lbl in dedup.values()], dtype=np.int32)
    stats["samples"] = int(len(y))
    stats["win_rate"] = round(float(y.mean()), 4) if len(y) else 0.0
    return X, y, stats


def _train_lightgbm(X: np.ndarray, y: np.ndarray) -> tuple[Any, dict[str, Any]]:
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import accuracy_score, roc_auc_score

    metrics: dict[str, Any] = {}
    if len(y) < 40:
        raise ValueError(f"insufficient samples for training: {len(y)} < 40")

    stratify = y if len(np.unique(y)) > 1 and min(np.bincount(y)) >= 5 else None
    X_train, X_val, y_train, y_val = train_test_split(
        X, y, test_size=0.2, random_state=42, stratify=stratify
    )

    model: Any
    try:
        import lightgbm as lgb

        metrics["backend"] = "lightgbm"
        train_set = lgb.Dataset(X_train, label=y_train, feature_name=feature_names())
        val_set = lgb.Dataset(X_val, label=y_val, feature_name=feature_names(), reference=train_set)
        params = {
            "objective": "binary",
            "metric": "auc",
            "verbosity": -1,
            "learning_rate": 0.05,
            "num_leaves": 31,
            "min_data_in_leaf": max(5, len(y_train) // 50),
            "feature_fraction": 0.85,
            "bagging_fraction": 0.85,
            "bagging_freq": 5,
            "seed": 42,
        }
        model = lgb.train(
            params,
            train_set,
            num_boost_round=int(_cfg("ADAPTIVE_ML_TRAIN_ROUNDS", 250) or 250),
            valid_sets=[val_set],
            callbacks=[lgb.early_stopping(stopping_rounds=30, verbose=False)],
        )
        val_prob = model.predict(X_val)
    except Exception as lgb_exc:
        from sklearn.ensemble import HistGradientBoostingClassifier

        log.warning("[ADAPTIVE_ML] LightGBM unavailable (%s) — using sklearn HGB", lgb_exc)
        metrics["backend"] = "sklearn_hist_gb"
        model = HistGradientBoostingClassifier(
            max_iter=200,
            learning_rate=0.06,
            max_depth=6,
            random_state=42,
        )
        model.fit(X_train, y_train)
        val_prob = model.predict_proba(X_val)[:, 1]

    val_pred = (val_prob >= 0.5).astype(int)
    metrics["val_accuracy"] = round(float(accuracy_score(y_val, val_pred)), 4)
    if len(np.unique(y_val)) > 1:
        metrics["val_auc"] = round(float(roc_auc_score(y_val, val_prob)), 4)
    metrics["train_samples"] = int(len(y_train))
    metrics["val_samples"] = int(len(y_val))
    return model, metrics


def train_and_save(
    *,
    output: Path | None = None,
    max_shadow_rows: int | None = None,
) -> dict[str, Any]:
    import joblib

    out = output or bundle_path()
    out.parent.mkdir(parents=True, exist_ok=True)

    max_shadow = int(
        max_shadow_rows
        if max_shadow_rows is not None
        else _cfg("ADAPTIVE_ML_MAX_SHADOW_TRAIN_ROWS", 15000) or 15000
    )
    X, y, load_stats = collect_training_samples(max_shadow_rows=max_shadow)
    min_samples = int(_cfg("ADAPTIVE_ML_MIN_SAMPLES", 80) or 80)
    if len(y) < min_samples:
        raise ValueError(f"need >= {min_samples} labeled samples, got {len(y)}")

    model, train_metrics = _train_lightgbm(X, y)
    scaler_mean = X.mean(axis=0)
    scaler_std = np.where(X.std(axis=0) < 1e-9, 1.0, X.std(axis=0))

    bundle = {
        "version": 1,
        "model": model,
        "feature_names": feature_names(),
        "scaler_mean": scaler_mean,
        "scaler_std": scaler_std,
        "trained_at": time.time(),
        "sample_count": int(len(y)),
    }
    joblib.dump(bundle, out)

    meta = {
        "version": 1,
        "trained_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "trained_at_ts": bundle["trained_at"],
        "bundle_path": str(out),
        "sample_count": int(len(y)),
        "load_stats": load_stats,
        "metrics": train_metrics,
        "feature_names": feature_names(),
    }
    meta_p = meta_path()
    meta_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = meta_p.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(meta_p)

    global _BUNDLE_CACHE, _BUNDLE_MTIME
    _BUNDLE_CACHE = None
    _BUNDLE_MTIME = 0.0

    log.info(
        "[ADAPTIVE_ML] trained samples=%s val_auc=%s path=%s",
        len(y),
        train_metrics.get("val_auc"),
        out,
    )
    return meta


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
        if not isinstance(bundle, dict) or "model" not in bundle:
            return None
        _BUNDLE_CACHE = bundle
        _BUNDLE_MTIME = mtime
        return bundle
    except Exception:
        log.debug("[ADAPTIVE_ML] bundle load failed", exc_info=True)
        return None


def dissimilarity_index(feature_vec: np.ndarray, bundle: dict[str, Any]) -> float:
    mean = bundle.get("scaler_mean")
    std = bundle.get("scaler_std")
    if mean is None or std is None:
        return 0.0
    # Ignore features with near-zero training variance (e.g. shadow defaults).
    mask = np.asarray(std) > 0.05
    if not bool(np.any(mask)):
        return 0.0
    z = np.abs((feature_vec[mask] - mean[mask]) / std[mask])
    return float(np.max(z))


def predict_win_probability(
    *,
    regime: str = "UNKNOWN",
    adx: float = 20.0,
    atr_pct: float = 1.0,
    spread_pct: float = 0.2,
    btc_bias: str = "neutral",
    ema_sep: float = 0.5,
    pullback: bool = False,
    bullish_candle: bool = False,
    regime_strength: int = 0,
    vol_ratio: float = 1.0,
    continuation_score: float = 0.0,
    trend_persistence: bool = False,
    rsi: float = 50.0,
    trap_at_entry: float = 0.0,
    exec_quality_at_entry: float = 0.0,
    continuation_exhausted: bool = False,
    policy: str = "",
    rule_score_hint: float | None = None,
) -> dict[str, Any]:
    """
    Returns dict with probability, di, used_model, blended hint fields.
    """
    if not bool(_cfg("ENABLE_ADAPTIVE_ML_MODEL", False)):
        return {"used_model": False, "reason": "disabled"}

    bundle = _load_bundle()
    if bundle is None:
        return {"used_model": False, "reason": "no_bundle"}

    score_hint = _f(rule_score_hint, 0.0) if rule_score_hint is not None else 0.0
    row = build_feature_row(
        regime=regime,
        adx=adx,
        atr_pct=atr_pct,
        spread_pct=spread_pct,
        btc_bias=btc_bias,
        ema_sep=ema_sep,
        pullback=pullback,
        bullish_candle=bullish_candle,
        regime_strength=regime_strength,
        vol_ratio=vol_ratio,
        continuation_score=continuation_score,
        trend_persistence=trend_persistence,
        rsi=rsi,
        trap_at_entry=trap_at_entry,
        exec_quality_at_entry=exec_quality_at_entry,
        continuation_exhausted=continuation_exhausted,
        policy=policy,
        final_score=score_hint,
        ml_confidence=score_hint if score_hint > 0 else 0.5,
    )
    vec = vectorize(row)
    di = dissimilarity_index(vec, bundle)
    di_threshold = float(_cfg("ADAPTIVE_ML_DI_THRESHOLD", 3.5) or 3.5)
    if di > di_threshold:
        return {
            "used_model": False,
            "reason": "out_of_distribution",
            "dissimilarity": round(di, 4),
            "di_threshold": di_threshold,
        }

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
        "dissimilarity": round(di, 4),
        "sample_count": int(bundle.get("sample_count") or 0),
    }


def blend_with_rule_score(rule_score: float, model_result: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    try:
        from core.ops.phase1_validation import effective_ml_blend_weight

        blend = effective_ml_blend_weight()
    except Exception:
        blend = float(_cfg("ADAPTIVE_ML_BLEND_WEIGHT", 0.65) or 0.65)
    blend = max(0.0, min(1.0, blend))
    if not model_result.get("used_model"):
        return rule_score, {"blend": 0.0, "rule_score": rule_score, **model_result}
    model_prob = float(model_result.get("probability") or rule_score)
    blended = (1.0 - blend) * float(rule_score) + blend * model_prob
    blended = max(0.05, min(0.95, blended))
    detail = {
        "blend": blend,
        "rule_score": round(float(rule_score), 4),
        "model_probability": model_prob,
        "blended": round(blended, 4),
        **model_result,
    }
    return round(blended, 4), detail


def _read_meta() -> dict[str, Any]:
    p = meta_path()
    if not p.is_file():
        return {}
    try:
        with p.open(encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_meta(meta: dict[str, Any]) -> None:
    p = meta_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(p)


def maybe_schedule_retrain(*, reason: str = "trade_close") -> bool:
    """Trigger background retrain when trade count crosses threshold."""
    if not bool(_cfg("ENABLE_ADAPTIVE_ML_AUTO_RETRAIN", True)):
        return False
    every = int(_cfg("ADAPTIVE_ML_RETRAIN_EVERY_N_TRADES", 50) or 50)
    if every <= 0:
        return False

    meta = _read_meta()
    count = int(meta.get("live_close_count") or 0) + 1
    meta["live_close_count"] = count
    meta["last_close_reason"] = reason
    meta["last_close_ts"] = time.time()
    _write_meta(meta)

    if count % every != 0:
        return False
    if meta.get("retrain_in_progress"):
        return False

    meta["retrain_in_progress"] = True
    meta["retrain_requested_at"] = time.time()
    _write_meta(meta)

    script = _REPO / "scripts" / "train_adaptive_model.py"
    if not script.is_file():
        meta.pop("retrain_in_progress", None)
        _write_meta(meta)
        return False

    try:
        subprocess.Popen(
            [sys.executable, str(script), "--incremental"],
            cwd=str(_REPO),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.info("[ADAPTIVE_ML] scheduled retrain after %s closes (every=%s)", count, every)
        return True
    except Exception:
        log.warning("[ADAPTIVE_ML] retrain spawn failed", exc_info=True)
        meta.pop("retrain_in_progress", None)
        _write_meta(meta)
        return False


def mark_retrain_complete(meta_result: dict[str, Any] | None = None) -> None:
    meta = _read_meta()
    meta.pop("retrain_in_progress", None)
    meta["last_retrain_at"] = time.time()
    if meta_result:
        meta["last_retrain"] = meta_result
    _write_meta(meta)
