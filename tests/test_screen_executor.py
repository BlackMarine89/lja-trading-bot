"""Dedicated screening executor — isolated from aux prewarm pool."""

from __future__ import annotations

from unittest.mock import patch

import config
from core.ops import screen_executor


def test_screen_pool_workers_respects_cap(monkeypatch):
    monkeypatch.setattr(config, "PAIR_SCREEN_PARALLEL_WORKERS", 12, raising=False)
    monkeypatch.setattr(config, "PAIR_SCREEN_PARALLEL_MAX_WORKERS", 10, raising=False)
    monkeypatch.setattr(config, "SCREEN_CPU_RESERVE_THREADS", 2, raising=False)
    with patch.object(screen_executor, "_cpu_cores", return_value=10):
        assert screen_executor.screen_pool_workers() == 10


def test_screen_pool_workers_uses_cpu_auto_floor(monkeypatch):
    monkeypatch.setattr(config, "PAIR_SCREEN_PARALLEL_WORKERS", 6, raising=False)
    monkeypatch.setattr(config, "PAIR_SCREEN_PARALLEL_MAX_WORKERS", 12, raising=False)
    monkeypatch.setattr(config, "SCREEN_CPU_RESERVE_THREADS", 2, raising=False)
    with patch.object(screen_executor, "_cpu_cores", return_value=10):
        assert screen_executor.screen_pool_workers() == 8
