"""Adaptive IDR dashboard price formatting."""

from __future__ import annotations

from core.quote_price_format import format_idr_price, price_ladder_detail


def test_low_prices_distinct_integers() -> None:
    assert format_idr_price(1972) == "1972"
    assert format_idr_price(2013) == "2013"
    assert format_idr_price(2031) == "2031"
    assert format_idr_price(9999) == "9999"


def test_compact_threshold_and_k() -> None:
    assert format_idr_price(10_000) == "10k"
    assert format_idr_price(12_345) == "12.35k"
    assert format_idr_price(1_000_000) == "1.00M"
    assert format_idr_price(1_400_000_000) == "1.40B"


def test_price_ladder_doge_example() -> None:
    s = price_ladder_detail("DOGE/IDR", 1972.0, 2013.0, 2031.0)
    assert "1972" in s and "2013" in s and "2031" in s
    assert "DOGE" in s
    assert "TP" in s


def test_non_compact_always_integer() -> None:
    assert format_idr_price(50_000_000, compact=False) == "50000000"
