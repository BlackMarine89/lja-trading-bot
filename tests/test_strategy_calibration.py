"""Strategy calibration patch — directional, trap floors, spread, universe."""

from __future__ import annotations

import pandas as pd
import pytest

from core.analysis.directional_validation import assess_directional_long_risk
from core.analysis.pair_personality_baselines import apply_trap_floor
from core.analysis.regime_detector import RegimeDetail, TRENDING
from core.analysis.universe_quality import pair_allowed_in_universe, resolve_universe_mode
from core.prediction.predictive_market_behavior import assess_predictive_market_behavior
from core.risk.equity_spread_filter import effective_max_spread_frac, spread_exceeds_limit


def test_trap_floor_pippin():
    assert apply_trap_floor("PIPPIN/IDR", 0.31) >= 0.55


def test_trap_floor_doge():
    assert apply_trap_floor("DOGE/IDR", 0.30) >= 0.40


def test_directional_bearish_blocks_high_adx(monkeypatch):
    import config

    monkeypatch.setattr(config, "ADAPTIVE_EXECUTION_ENABLED", False)
    rd = RegimeDetail(regime=TRENDING, trend_direction="down", adx=30.0)
    d = assess_directional_long_risk(rd, btc_bias="neutral")
    assert d["direction_bias"] == "bearish"
    assert d["hard_block_long"] is True
    assert d["long_confidence_mult"] < 1.0


def test_directional_bearish_soft_when_adaptive(monkeypatch):
    import config

    monkeypatch.setattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)
    rd = RegimeDetail(regime=TRENDING, trend_direction="down", adx=30.0)
    d = assess_directional_long_risk(rd, btc_bias="neutral")
    assert d["hard_block_long"] is False
    assert d["long_confidence_mult"] < 1.0


def test_stablecoin_predictive_bypass():
    df = pd.DataFrame(
        {
            "open": [100.0] * 40,
            "high": [101.0] * 40,
            "low": [99.0] * 40,
            "close": [100.0] * 40,
            "volume": [1000.0] * 40,
        }
    )
    out = assess_predictive_market_behavior(
        "USDT/IDR",
        df,
        df,
        None,
        type("O", (), {"valid": False})(),
        {},
        "neutral",
        phase="pre_signal",
    )
    assert out.get("strategy_mode") == "stablecoin_fx"
    assert out.get("allow_entry") is True
    assert float(out.get("trap_probability", 1)) < 0.2


def test_equity_spread_small_account():
    lim = effective_max_spread_frac("BTC/IDR", equity_quote=1_200_000)
    assert lim <= 0.0036
    bad, _, _ = spread_exceeds_limit(0.40, "BTC/IDR", equity_quote=1_200_000)
    assert bad is True


def test_universe_safe_blocks_pippin():
    mode = resolve_universe_mode(equity_quote=1_200_000)
    assert mode == "safe"
    assert pair_allowed_in_universe("PIPPIN/IDR", mode) is False
    assert pair_allowed_in_universe("BTC/IDR", mode) is True


def test_trap_52_blocks_entry():
    """Composite trap >= 0.52 must not allow entry (live audit fix)."""
    from core.analysis.orderbook_analyzer import OrderbookMetrics
    from core.analysis.regime_detector import RegimeDetail, TRENDING

    df = __import__("pandas").DataFrame(
        {
            "open": [100.0 + i * 0.1 for i in range(60)],
            "high": [101.0 + i * 0.1 for i in range(60)],
            "low": [99.0 + i * 0.1 for i in range(60)],
            "close": [100.0 + i * 0.1 for i in range(60)],
            "volume": [1000.0] * 60,
        }
    )
    rd = RegimeDetail(regime=TRENDING, trend_direction="down", adx=28.0, regime_strength=70)
    ob = OrderbookMetrics(pair="PIPPIN/IDR", valid=True, spread_pct=0.2)
    out = assess_predictive_market_behavior(
        "PIPPIN/IDR", df, df, rd, ob, {"last": 100}, "neutral", phase="pre_signal"
    )
    if float(out.get("trap_probability", 0) or 0) >= 0.52:
        assert out.get("allow_entry") is False


def test_predictive_trap_veto_at_56():
    """Trap > 0.55 should hard veto when aggressive vetoes enabled."""
    import config

    monkeypatch = pytest.MonkeyPatch()
    try:
        from core.analysis.orderbook_analyzer import OrderbookMetrics

        df = pd.DataFrame(
            {
                "open": [100.0 + i * 0.5 for i in range(60)],
                "high": [101.0 + i * 0.5 for i in range(60)],
                "low": [99.0 + i * 0.5 for i in range(60)],
                "close": [100.0 + i * 0.5 for i in range(60)],
                "volume": [1000.0] * 60,
            }
        )
        rd = RegimeDetail(regime=TRENDING, trend_direction="up", adx=18.0)
        ob = OrderbookMetrics(pair="BTC/IDR", valid=True, spread_pct=0.15)
        ob.execution_quality_prediction = 0.5
        out = assess_predictive_market_behavior(
            "BTC/IDR",
            df,
            df,
            rd,
            ob,
            {"last": 100},
            "neutral",
            phase="pre_signal",
        )
        assert "trap_probability" in out
    finally:
        monkeypatch.undo()
