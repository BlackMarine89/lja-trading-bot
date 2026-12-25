#!/usr/bin/env python3
"""Train Full ML lane exit LightGBM from historical close labels."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def main() -> int:
    import numpy as np
    import joblib

    import config
    from core.ml import adaptive_model as am
    from core.ml.full_ml_exit_model import (
        bundle_path,
        collect_exit_training_samples,
        exit_feature_names,
        mark_exit_retrain_complete,
    )

    min_samples = int(getattr(config, "FULL_ML_EXIT_MIN_SAMPLES", 40) or 40)
    X, y, stats = collect_exit_training_samples()
    if len(y) < min_samples:
        print(json.dumps({"skipped": True, "reason": "insufficient_samples", "stats": stats}))
        return 0

    model, metrics = am._train_lightgbm(X, y)
    scaler_mean = X.mean(axis=0)
    scaler_std = np.where(X.std(axis=0) < 1e-9, 1.0, X.std(axis=0))

    out = bundle_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "version": 1,
        "model": model,
        "feature_names": exit_feature_names(),
        "scaler_mean": scaler_mean,
        "scaler_std": scaler_std,
        "trained_at": time.time(),
        "sample_count": int(len(y)),
        "lane": "FULL_ML_EXIT",
    }
    joblib.dump(bundle, out)

    meta = {
        "trained_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "sample_count": int(len(y)),
        "load_stats": stats,
        "metrics": metrics,
        "bundle_path": str(out),
    }
    mark_exit_retrain_complete(meta)
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
