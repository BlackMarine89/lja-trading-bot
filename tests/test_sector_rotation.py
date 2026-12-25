"""Tests for Sector Rotation Intelligence (observer mode)."""

from __future__ import annotations

import pandas as pd

from core.sector_map import classify_sector, resolve_sector
from core.sector_rotation import (
    compute_sector_strength_rows,
    sector_rotation_enforcement_enabled,
    strength_priority,
)


def test_resolve_sector_examples():
    assert resolve_sector("BTC/USDT") == "STORE_OF_VALUE"
    assert resolve_sector("SUI/USDT") == "L1"
    assert resolve_sector("TAO/USDT") == "AI"
    assert resolve_sector("DOGE/USDT") == "MEME"
    assert resolve_sector("UNKNOWNCOIN/USDT") == "OTHER"
    assert classify_sector("ONDO/USDT") in ("RWA", "REAL_WORLD_ASSETS")


def test_enforcement_enabled_by_default():
    assert sector_rotation_enforcement_enabled() is True


def test_compute_sector_strength_rows():
    def _df(closes: list[float]) -> pd.DataFrame:
        return pd.DataFrame({"close": closes, "volume": [100.0] * len(closes)})

    ohlcv = [
        {
            "pair": "TAO/USDT",
            "df_primary": _df([10, 10.5, 11, 11.5, 12, 12.5]),
            "df_trend": _df([10, 10.2, 10.5, 11, 11.2, 11.5]),
            "vol_ratio": 2.0,
        },
        {
            "pair": "FET/USDT",
            "df_primary": _df([1, 1.05, 1.1, 1.15, 1.2, 1.25]),
            "df_trend": _df([1, 1.02, 1.05, 1.08, 1.1, 1.12]),
            "vol_ratio": 1.8,
        },
        {
            "pair": "SOL/USDT",
            "df_primary": _df([100, 99, 98, 97, 96, 95]),
            "df_trend": _df([100, 99.5, 99, 98.5, 98, 97.5]),
            "vol_ratio": 0.8,
        },
    ]
    rows = compute_sector_strength_rows(ohlcv)
    assert rows
    by_sec = {r["sector"]: r for r in rows}
    assert "AI" in by_sec
    assert "L1" in by_sec
    assert by_sec["AI"]["strength_score"] >= by_sec["L1"]["strength_score"]


def test_strength_priority_tiers():
    vals = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0]
    assert strength_priority(80.0, vals) == "HIGH_PRIORITY"
    assert strength_priority(10.0, vals) == "LOW_PRIORITY"
    assert strength_priority(45.0, vals) == "NORMAL_PRIORITY"


def test_sector_forensic_report_shape():
    from core.portfolio.sector_rotation_forensic import run_sector_performance_audit

    trades = [
        {"pair": "TAO/USDT", "result": "win", "pnl_quote": 2.0, "pnl_pct": 1.5},
        {"pair": "TAO/USDT", "result": "loss", "pnl_quote": -1.0, "pnl_pct": -0.8},
        {"pair": "SOL/USDT", "result": "loss", "pnl_quote": -2.0, "pnl_pct": -1.2},
    ]
    report = run_sector_performance_audit(trades, min_trades_for_proof=100)
    assert report["trade_count"] == 3
    assert report["proof_ready"] is False
    assert any(r["sector"] == "AI" for r in report["sectors"])
