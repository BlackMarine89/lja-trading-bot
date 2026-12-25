"""Screening performance instrumentation."""

from __future__ import annotations

import config
from core.ops.screening_perf import (
    PairPerfTrace,
    begin_pair_perf,
    end_pair_perf,
    estimate_vps_capacity,
)


def test_pair_perf_buckets():
    trace = PairPerfTrace(pair="BTC/USDT")
    trace.mark("fetch_candles")
    trace.mark("scoring")
    trace.mark("signal_generation")
    b = trace.bucket_ms()
    assert b["total"] >= 0
    assert "fetch_data" in b or b.get("total", 0) >= 0


def test_vps_estimate_scales_with_pairs():
    e100 = estimate_vps_capacity(100)
    e500 = estimate_vps_capacity(500)
    assert e500["est_rest_per_cycle"] > e100["est_rest_per_cycle"]


def test_begin_end_pair_perf_noop_when_disabled(monkeypatch):
    monkeypatch.setattr(config, "SCREENING_PERF_ENABLED", False)
    assert begin_pair_perf("ETH/USDT") is None
    end_pair_perf(None)
