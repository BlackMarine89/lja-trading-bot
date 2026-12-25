"""Tests for sector strength ranking excluding OTHER."""

from __future__ import annotations

import pandas as pd

from core.sector_rotation import compute_sector_strength_rows


def _df(closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"close": closes, "volume": [100.0] * len(closes)})


def test_other_excluded_from_ranked_rows():
    ohlcv = [
        {
            "pair": "FET/USDT",
            "df_primary": _df([1, 1.1, 1.2, 1.3, 1.4, 1.5]),
            "df_trend": _df([1, 1.05, 1.1, 1.15, 1.2, 1.25]),
            "vol_ratio": 2.0,
        },
        {
            "pair": "UNKNOWNXYZ/USDT",
            "df_primary": _df([1, 1.5, 1.6, 1.7, 1.8, 1.9]),
            "df_trend": _df([1, 1.2, 1.3, 1.4, 1.5, 1.6]),
            "vol_ratio": 3.0,
        },
    ]
    rows = compute_sector_strength_rows(ohlcv)
    ranked = [r for r in rows if r.get("rank") is not None]
    sectors = [r["sector"] for r in ranked]
    assert "OTHER" not in sectors
    other_row = next((r for r in rows if r.get("sector") == "OTHER"), None)
    assert other_row is not None
    assert other_row.get("monitoring_only") is True
    assert other_row.get("rank") is None
