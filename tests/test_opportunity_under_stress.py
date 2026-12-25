"""Tests for opportunity under stress (celah pasar)."""

from __future__ import annotations

import pandas as pd

import config
from core.intelligence import opportunity_under_stress as ous


def _df(closes: list[float], vols: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    vols = vols or [100.0] * n
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": vols,
        }
    )


def test_rs_vs_btc_outperformance():
    coin = _df([100, 100, 100, 100, 100, 102, 103])
    btc = _df([100, 100, 100, 100, 100, 99, 98])
    rs = ous.compute_rs_vs_btc(coin, btc, lookback=4)
    assert rs["rs_spread"] > 0
    assert rs["rs_score"] > 0.5


def test_celah_strong_when_decoupled():
    config.STRESS_CELAH_ENABLED = True
    coin = _df([100, 100, 100, 100, 100, 103, 104], [80, 80, 80, 80, 80, 200, 220])
    btc = _df([100, 100, 100, 100, 100, 98, 97], [100, 100, 100, 100, 100, 110, 105])
    out = ous.score_celah_opportunity("TEST/USDT", coin, btc, coin_vol_ratio=2.5)
    assert out["celah_tier"] in ("STRONG", "MODERATE")
    assert out.get("is_celah") is True


def test_extreme_fear_tier_c_blocked_without_celah():
    config.STRESS_CELAH_ENABLED = True

    class _E:
        _market_sentiment = {"classification": "Extreme Fear", "score": 20.0}

    trace = {"pair": "X/USDT", "celah": {"tier": "NONE", "score": 0.2}}
    ok, min_c, note = ous.apply_stress_execution_gate(
        confidence=0.52,
        tier="C",
        trace=trace,
        engine=_E(),
    )
    assert ok is False
    assert min_c > 0.48


def test_extreme_fear_allows_celah_tier_a():
    class _E:
        _market_sentiment = {"classification": "Extreme Fear", "score": 15.0}

    trace = {"pair": "HYPE/USDT", "celah": {"tier": "STRONG", "score": 0.7}}
    ok, _, note = ous.apply_stress_execution_gate(
        confidence=0.76,
        tier="A",
        trace=trace,
        engine=_E(),
    )
    assert ok is True
    assert note == "celah_tier_ab_ok"
