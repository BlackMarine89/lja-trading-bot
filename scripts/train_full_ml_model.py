#!/usr/bin/env python3
"""Train dedicated Full ML lane LightGBM from full_ml_outcomes.jsonl (+ optional shadow rows)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def _rows_from_full_ml_jsonl(path: Path) -> list[tuple[dict, int]]:
    from core.ml.adaptive_model import build_feature_row

    rows: list[tuple[dict, int]] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        won = rec.get("won")
        if won is None:
            pnl = float(rec.get("pnl_quote") or 0)
            label = 1 if pnl > 0 else 0 if pnl < 0 else None
        else:
            label = 1 if bool(won) else 0
        if label is None:
            continue
        feat = build_feature_row(
            regime=str(rec.get("regime") or "UNKNOWN"),
            adx=20.0,
            atr_pct=1.0,
            spread_pct=float(rec.get("spread_at_entry") or 0.2),
            btc_bias=str(rec.get("btc_bias") or "neutral"),
            ema_sep=0.5,
            regime_strength=0,
            vol_ratio=1.0,
            continuation_score=0.0,
            rsi=50.0,
            trap_at_entry=float(rec.get("trap_at_entry") or 0),
            exec_quality_at_entry=float(rec.get("exec_quality_at_entry") or 0),
            policy="FULL_ML",
            final_score=float(rec.get("ml_probability_at_entry") or 0.5),
            ml_confidence=float(rec.get("ml_probability_at_entry") or 0.5),
            source_shadow=False,
        )
        rows.append((feat, label))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Train Full ML lane model")
    parser.add_argument("--min-samples", type=int, default=0)
    args = parser.parse_args()

    import numpy as np

    import config
    from core.ml import adaptive_model as am
    from core.ml.full_ml_experiment import bundle_path, mark_full_ml_retrain_complete

    outcomes = _REPO / "data" / "ml" / "full_ml_outcomes.jsonl"
    pairs = _rows_from_full_ml_jsonl(outcomes)

    min_samples = int(args.min_samples or getattr(config, "FULL_ML_MIN_SAMPLES", 20) or 20)
    if len(pairs) < min_samples:
        print(f"skip: need>={min_samples} full_ml outcomes, got {len(pairs)}")
        return 0

    X = np.array([am.vectorize(f) for f, _ in pairs], dtype=np.float64)
    y = np.array([lbl for _, lbl in pairs], dtype=np.int8)

    model, metrics = am._train_lightgbm(X, y)
    scaler_mean = X.mean(axis=0)
    scaler_std = np.where(X.std(axis=0) < 1e-9, 1.0, X.std(axis=0))

    import joblib
    import time

    out = bundle_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "version": 1,
        "model": model,
        "feature_names": am.feature_names(),
        "scaler_mean": scaler_mean,
        "scaler_std": scaler_std,
        "trained_at": time.time(),
        "sample_count": int(len(y)),
        "lane": "FULL_ML",
    }
    joblib.dump(bundle, out)

    meta = {
        "trained_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "sample_count": int(len(y)),
        "metrics": metrics,
        "bundle_path": str(out),
        "source": str(outcomes),
    }
    mark_full_ml_retrain_complete(meta)
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
