"""Asset classification, pair validation, stablecoin TP caps."""

from __future__ import annotations

import pytest

from core.analysis.asset_classifier import (
    MAJOR_CRYPTO,
    MEME_COIN,
    STABLECOIN_FX,
    TOKENIZED_EQUITY,
    apply_asset_safety_to_signal,
    classify_pair,
    is_stablecoin_twin_pair,
)
from core.analysis.pair_validation import (
    is_valid_trading_pair,
    sanitize_pair_symbol,
    validate_pair_for_trading,
)
from strategy import Signal


def test_classify_usdt_idr_stablecoin():
    aci = classify_pair("USDT/IDR")
    assert aci.asset_class == STABLECOIN_FX
    assert aci.disable_trend_following is True
    assert aci.max_tp_pct <= 0.015


def test_stablecoin_twin_pairs_blocked():
    for pair in ("USDE/USDT", "USDC/USDT", "USDR/USDT", "FDUSD/USDT", "DAI/USDT"):
        assert is_stablecoin_twin_pair(pair) is True
        ok, reason = validate_pair_for_trading(pair)
        assert ok is False
        assert reason in ("disabled_pair", "stablecoin_twin_pair")
    assert is_stablecoin_twin_pair("USDT/IDR") is False
    assert is_stablecoin_twin_pair("BTC/USDT") is False


def test_classify_btc_major():
    aci = classify_pair("BTC/IDR")
    assert aci.asset_class == MAJOR_CRYPTO


def test_classify_meme_doge():
    aci = classify_pair("DOGE/IDR")
    assert aci.asset_class == MEME_COIN


def test_classify_tokenized_equity():
    aci = classify_pair("TSLA/IDR")
    assert aci.asset_class == TOKENIZED_EQUITY
    assert aci.disable_breakout is True


def test_validate_idr_idr_rejected():
    ok, reason = validate_pair_for_trading("IDR/IDR")
    assert ok is False
    assert reason == "invalid_pair_symbol"
    assert sanitize_pair_symbol("IDR/IDR") is None
    assert is_valid_trading_pair("IDR/IDR") is False


def test_sanitize_valid_pair():
    assert sanitize_pair_symbol("btc_idr") == "BTC/IDR"


def test_stablecoin_tp_cap_on_signal():
    aci = classify_pair("USDT/IDR")
    sig = Signal(
        pair="USDT/IDR",
        direction="long",
        entry=16_500.0,
        stop_loss=16_400.0,
        take_profit=17_500.0,
        atr=50.0,
        reason="test",
    )
    apply_asset_safety_to_signal(sig, aci)
    assert sig.take_profit <= sig.entry * (1.0 + aci.max_tp_pct + 1e-9)
    assert sig.asset_class == STABLECOIN_FX


def test_regime_tp_pct_stablecoin_cap():
    from strategy import _regime_tp_pct

    tp = _regime_tp_pct("TRENDING", 0.02, asset_class=STABLECOIN_FX)
    assert tp <= 0.015


def test_stablecoin_skips_trend_engine(monkeypatch):
    """USDT/IDR must not invoke _strategy_trend (dedicated FX path)."""
    import pandas as pd
    import strategy as strat

    n = 80
    df = pd.DataFrame(
        {
            "open": [100.0] * n,
            "high": [101.0] * n,
            "low": [99.0] * n,
            "close": [100.0 + (i % 5) * 0.01 for i in range(n)],
            "volume": [1000.0] * n,
        }
    )
    calls = {"trend": 0}

    def _spy_trend(*a, **k):
        calls["trend"] += 1
        return None

    monkeypatch.setattr(strat, "_strategy_trend", _spy_trend)
    monkeypatch.setattr(
        strat.d,
        "fetch_ticker",
        lambda p: {"last": 16500, "bid": 16499, "ask": 16501},
    )
    strat.generate_signal("USDT/IDR", df, df, current_price_quote=16500.0)
    assert calls["trend"] == 0
