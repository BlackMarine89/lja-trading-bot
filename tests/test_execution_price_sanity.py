"""Quality-based price sanity — low IDR prices must not block valid assets."""

from __future__ import annotations

from core.execution.live_sanity import validate_live_price
from core.ml.price_sanity import is_invalid_market_price
from core.ml.synthetic_signal import synthetic_price_suspect


def test_low_idr_meme_prices_valid():
    for pair, price in (("AURA/IDR", 286.0), ("PENGU/IDR", 161.0)):
        invalid, reason = is_invalid_market_price(price, pair=pair)
        assert invalid is False, f"{pair} rejected: {reason}"
        assert synthetic_price_suspect(price, pair) is False
        ok, _ = validate_live_price(pair, price)
        assert ok is True


def test_btc_idr_feed_scale_still_rejects():
    invalid, reason = is_invalid_market_price(1.0, pair="BTC/IDR")
    assert invalid is True
    assert "major" in reason or "scale" in reason
    ok, _ = validate_live_price("BTC/IDR", 1.0)
    assert ok is False


def test_non_positive_rejects():
    invalid, _ = is_invalid_market_price(0.0, pair="X/IDR")
    assert invalid is True


def test_impossible_jump_rejects():
    invalid, reason = is_invalid_market_price(
        500.0,
        pair="AURA/IDR",
        previous_price=100.0,
    )
    assert invalid is True
    assert "jump" in reason
