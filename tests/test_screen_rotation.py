"""Rotating live screen watchlist + early abort batch."""

from __future__ import annotations

from unittest.mock import patch

import config
from core.ops.screen_rotation import prepare_screen_watchlist
from core.ops.scan_performance import PairScreenOutcome, screen_pairs_batch


def test_prepare_screen_watchlist_rotates():
    pairs = [f"P{i}/USDT" for i in range(10)]
    with patch.object(config, "LIVE_CONSENSUS_SCREEN_MAX_PAIRS", 4):
        with patch.object(config, "LIVE_CONSENSUS_SCREEN_ROTATE", True):
            a = prepare_screen_watchlist(pairs, cycle=0, cap=4)
            b = prepare_screen_watchlist(pairs, cycle=1, cap=4)
    assert a == ["P0/USDT", "P1/USDT", "P2/USDT", "P3/USDT"]
    assert b == ["P4/USDT", "P5/USDT", "P6/USDT", "P7/USDT"]
    assert set(a) != set(b)


def test_prepare_screen_watchlist_no_cap_returns_all():
    pairs = ["A/USDT", "B/USDT"]
    with patch.object(config, "LIVE_CONSENSUS_SCREEN_MAX_PAIRS", 0):
        assert prepare_screen_watchlist(pairs, cycle=3) == pairs


def test_screen_batch_early_abort_when_qualified():
    calls: list[str] = []

    def _eval(pair: str) -> dict | None:
        calls.append(pair)
        if pair.startswith("Q"):
            return {"pair": pair, "consensus_score": 70.0}
        return None

    pairs = [f"Q{i}/USDT" for i in range(6)] + [f"X{i}/USDT" for i in range(6)]

    with patch("core.ops.scan_performance.parallel_screening_enabled", return_value=True):
        with patch("core.ops.scan_performance.parallel_screen_workers", return_value=4):
            with patch("core.ops.scan_performance.parallel_screen_max_wall_s", return_value=10.0):
                with patch("core.ops.scan_performance.pair_analysis_timeout_s", return_value=2.0):
                    with patch("core.ops.scan_performance._prewarm_screening_ohlcv"):
                        with patch.object(config, "SCREEN_EARLY_ABORT_QUALIFIED", 3):
                            rows = screen_pairs_batch(pairs, _eval, cycle_start=0.0)

    early = [r for r in rows if r.outcome == "early_abort"]
    ok = [r for r in rows if r.outcome == "ok"]
    assert len(ok) >= 3
    assert len(early) >= 1
    assert len(calls) <= len(pairs)
