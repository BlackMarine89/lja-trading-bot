"""Trading intelligence layer — unit tests."""

import pandas as pd

from core.behavior import trade_quality_memory as tqm
from core.behavior.trade_quality_memory import evaluate_pair_memory
from core.ml import confidence_calibrator as cc
from core.ml.confidence_calibrator import calibrate_confidence
from core.portfolio.portfolio_intelligence import analyze_portfolio
from core.protection.adaptive_veto_engine import evaluate_adaptive_veto
from core.scanner.opportunity_scanner import score_opportunity


def _ohlcv(n: int = 80) -> pd.DataFrame:
    import numpy as np

    c = 1000.0 * (1 + np.arange(n) * 0.002)
    return pd.DataFrame(
        {
            "open": c * 0.999,
            "high": c * 1.002,
            "low": c * 0.998,
            "close": c,
            "volume": np.full(n, 1200.0),
        }
    )


def test_evaluate_pair_memory_returns_keys(monkeypatch, tmp_path):
    monkeypatch.setattr(tqm, "_MEMORY_PATH", str(tmp_path / "mem.json"))
    tqm.rebuild_memory()
    out = evaluate_pair_memory("BTC/IDR", regime="TRENDING", setup_type="continuation")
    assert "pair_expectancy" in out
    assert "final_memory_adjustment" in out


def test_adaptive_veto_allow_low_risk():
    out = evaluate_adaptive_veto(
        pair="SOL/IDR",
        predictive_pre={
            "trap_probability": 0.25,
            "execution_quality_prediction": 0.75,
            "allow_entry": True,
        },
        cex={"blocked": False, "penalty": 0, "vertical_candle": False},
        mce={
            "continuation_score": 0.68,
            "momentum_state": "HEALTHY_RUNNER",
            "euphoria_risk": 0.2,
            "rv_score": 1.8,
            "expansion_quality": 0.6,
        },
        memory={"trap_frequency": 0.3},
        portfolio={"correlation_stress": 0.1, "concentration_risk": 0.1},
    )
    assert out["decision"] in ("ALLOW", "PENALIZE")
    assert out["veto_probability"] < 0.86


def test_opportunity_scanner_scores():
    df = _ohlcv()
    out = score_opportunity("TEST/IDR", df, df)
    assert "opportunity_score" in out
    assert 0 <= float(out["opportunity_score"]) <= 1


def test_calibrate_confidence(monkeypatch, tmp_path):
    monkeypatch.setattr(cc, "_CALIB_PATH", str(tmp_path / "cal.json"))
    cc._CACHE = None
    cc._CACHE_TS = 0
    out = calibrate_confidence(0.72, pair="BTC/IDR", regime="TRENDING")
    assert "calibrated_confidence" in out


def test_portfolio_intelligence_empty():
    out = analyze_portfolio([], btc_bias="neutral")
    assert out["open_count"] == 0
