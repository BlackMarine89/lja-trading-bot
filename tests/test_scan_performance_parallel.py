"""Parallel watchlist screening batch."""

from __future__ import annotations

import time
from unittest.mock import patch

from core.ops.scan_performance import PairScreenOutcome, screen_pairs_batch


def test_screen_pairs_batch_sequential_when_disabled():
    seen: list[str] = []

    def _eval(pair: str) -> str:
        seen.append(pair)
        return pair

    with patch("core.ops.scan_performance.parallel_screening_enabled", return_value=False):
        rows = screen_pairs_batch(["A/USDT", "B/USDT"], _eval, cycle_start=0.0)
    assert [r.pair for r in rows] == ["A/USDT", "B/USDT"]
    assert all(r.outcome == "ok" for r in rows)
    assert seen == ["A/USDT", "B/USDT"]


def test_screen_pairs_batch_parallel_runs_faster_than_serial():
    delays: dict[str, float] = {"A/USDT": 0.12, "B/USDT": 0.12, "C/USDT": 0.12}

    def _eval(pair: str) -> str:
        time.sleep(delays[pair])
        return pair

    t0 = time.monotonic()
    with patch("core.ops.scan_performance.parallel_screening_enabled", return_value=True):
        with patch("core.ops.scan_performance.parallel_screen_workers", return_value=3):
            with patch("core.ops.scan_performance.parallel_screen_max_wall_s", return_value=10.0):
                with patch("core.ops.scan_performance.pair_analysis_timeout_s", return_value=2.0):
                    rows = screen_pairs_batch(
                        list(delays.keys()),
                        _eval,
                        cycle_start=0.0,
                    )
    elapsed = time.monotonic() - t0
    assert len(rows) == 3
    assert all(r.outcome == "ok" for r in rows)
    assert elapsed < 0.35


def test_parallel_screen_workers_capped(monkeypatch):
    import config

    monkeypatch.setattr(config, "PAIR_SCREEN_PARALLEL_WORKERS", 12)
    monkeypatch.setattr(config, "PAIR_SCREEN_PARALLEL_MAX_WORKERS", 4)
    from core.ops.scan_performance import parallel_screen_workers

    assert parallel_screen_workers() == 4


def test_screen_pairs_batch_timeout_outcome():
    def _slow(_pair: str) -> None:
        time.sleep(0.2)

    with patch("core.ops.scan_performance.parallel_screening_enabled", return_value=False):
        with patch("core.ops.scan_performance.pair_analysis_timeout_s", return_value=0.05):
            rows = screen_pairs_batch(["SLOW/USDT"], _slow, cycle_start=0.0)
    assert rows == [PairScreenOutcome("SLOW/USDT", "timeout", result=None, error=None)]


def test_parallel_screen_no_false_timeout_on_global_executor():
    """Parallel workers must not nest run_with_timeout (15s false abort)."""

    def _eval(pair: str) -> str:
        time.sleep(0.18)
        return pair

    with patch("core.ops.scan_performance.parallel_screening_enabled", return_value=True):
        with patch("core.ops.scan_performance.parallel_screen_workers", return_value=2):
            with patch("core.ops.scan_performance.parallel_screen_max_wall_s", return_value=10.0):
                with patch("core.ops.scan_performance.pair_analysis_timeout_s", return_value=2.0):
                    with patch("core.ops.scan_performance._prewarm_screening_ohlcv"):
                        rows = screen_pairs_batch(["A/USDT", "B/USDT"], _eval, cycle_start=0.0)
    assert len(rows) == 2
    assert all(r.outcome == "ok" for r in rows)
    assert {r.result for r in rows} == {"A/USDT", "B/USDT"}


def test_screen_heartbeat_fires_during_parallel_wait():
    hb_calls: list[float] = []

    def _eval(pair: str) -> str:
        time.sleep(0.22)
        return pair

    def _hb() -> None:
        hb_calls.append(time.monotonic())

    with patch("core.ops.scan_performance.parallel_screening_enabled", return_value=True):
        with patch("core.ops.scan_performance.parallel_screen_workers", return_value=2):
            with patch("core.ops.scan_performance.parallel_screen_max_wall_s", return_value=10.0):
                with patch("core.ops.scan_performance.pair_analysis_timeout_s", return_value=2.0):
                    rows = screen_pairs_batch(
                        ["A/USDT", "B/USDT", "C/USDT"],
                        _eval,
                        cycle_start=0.0,
                        heartbeat_fn=_hb,
                        heartbeat_interval_s=0.08,
                    )
    assert len(rows) == 3
    assert all(r.outcome == "ok" for r in rows)
    assert len(hb_calls) >= 2
