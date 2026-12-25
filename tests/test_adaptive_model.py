"""Tests for Jarvis FreqAI v1 adaptive model."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import config
from core.ml import adaptive_model as am


def test_feature_vector_shape():
    row = am.build_feature_row(regime="TRENDING", btc_bias="bullish", policy="MOMENTUM_HUNTER")
    vec = am.vectorize(row)
    assert vec.shape == (len(am.feature_names()),)
    assert row["regime_TRENDING"] == 1.0
    assert row["btc_bullish"] == 1.0
    assert row["policy_MOMENTUM_HUNTER"] == 1.0


def test_collect_training_samples_from_shadow(tmp_path):
    shadow = tmp_path / "shadow_trades.jsonl"
    rows = [
        {
            "pair": "BTC/USDT",
            "policy": "BALANCED",
            "regime": "TRENDING",
            "pnl_pct": 2.1,
            "confidence": 0.7,
        },
        {
            "pair": "ETH/USDT",
            "policy": "MOMENTUM_HUNTER",
            "regime": "SIDEWAYS",
            "pnl_pct": -1.2,
            "confidence": 0.55,
        },
    ]
    shadow.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    X, y, stats = am.collect_training_samples(
        learning_paths=[tmp_path / "missing.jsonl"],
        shadow_paths=[shadow],
        snapshot_paths=[],
        max_shadow_rows=10,
    )
    assert stats["samples"] == 2
    assert X.shape[0] == 2
    assert set(y.tolist()) == {0, 1}


def test_blend_with_rule_score(monkeypatch):
    monkeypatch.setattr(config, "ML_MODE", "LIVE_INFLUENCE")
    blended, detail = am.blend_with_rule_score(
        0.60,
        {"used_model": True, "probability": 0.80},
    )
    assert 0.60 < blended < 0.80
    assert detail["used_model"] is True


def test_predict_without_bundle(monkeypatch):
    monkeypatch.setattr(am, "_load_bundle", lambda: None)
    out = am.predict_win_probability(regime="TRENDING")
    assert out["used_model"] is False


@pytest.mark.skipif(
    not Path(am._REPO / "training" / "datasets" / "jarvistradingcrypto" / "combined" / "shadow_trades.jsonl").is_file(),
    reason="imported training dataset not present",
)
def test_train_and_save_integration(tmp_path, monkeypatch):
    out = tmp_path / "model.joblib"
    monkeypatch.setattr(am, "bundle_path", lambda: out)
    monkeypatch.setattr(am, "meta_path", lambda: tmp_path / "meta.json")
    meta = am.train_and_save(output=out, max_shadow_rows=2000)
    assert out.is_file()
    assert meta["sample_count"] >= am._cfg("ADAPTIVE_ML_MIN_SAMPLES", 80)
    bundle = __import__("joblib").load(out)
    vec = am.vectorize(am.build_feature_row(regime="TRENDING", adx=28))
    model = bundle["model"]
    if hasattr(model, "predict_proba"):
        prob = float(model.predict_proba(vec.reshape(1, -1))[0][1])
    else:
        prob = float(model.predict(vec.reshape(1, -1))[0])
    assert 0.0 <= prob <= 1.0
