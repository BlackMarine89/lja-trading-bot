"""Analytics watermark — incremental ingest, no per-cycle historical replay."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import config
from core.analytics import analytics_watermark as awm
from core.analytics import post_trade_analytics as pta


def _reset_state(monkeypatch, tmp_path: Path) -> None:
    wm_path = tmp_path / "analytics_watermark.json"
    snap_path = tmp_path / "post_trade_analytics.json"
    monkeypatch.setattr(awm, "WATERMARK_PATH", str(wm_path))
    monkeypatch.setattr(pta, "_ANALYTICS_PATH", str(snap_path))
    # H84b: mock analytics rebuild lease supaya test tidak diblokir
    from core.ops import runtime_authority as _ra
    monkeypatch.setattr(_ra, "acquire_analytics_rebuild_lease", lambda: True)
    pta.reset_analytics_ingest_cache()
    awm.reset_watermark_for_tests()
    pta._STARTUP_REBUILD_DONE = False
    pta._WM_CACHE = None
    pta._DUP_LOG._suppressed = 0
    pta._DUP_LOG._last_emit = 0.0


def test_watermark_persistence(tmp_path, monkeypatch):
    _reset_state(monkeypatch, tmp_path)
    awm.finalize_after_full_rebuild(
        ["uuid-a", "uuid-b"],
        last_close_uuid="uuid-b",
        last_ts=1000.0,
    )
    wm = awm.load_watermark()
    assert wm["historical_rebuild_completed"] is True
    assert wm["ingested_count"] == 2
    assert "uuid-a" in awm.processed_keys_set(wm)


def test_should_reprocess_trade_respects_watermark(tmp_path, monkeypatch):
    _reset_state(monkeypatch, tmp_path)
    wm = awm.finalize_after_full_rebuild(["key-1"], last_close_uuid="cu-1", last_ts=500.0)
    assert awm.should_reprocess_trade("cu-1", 500.0, "key-1", wm=wm) is False
    assert awm.should_reprocess_trade("cu-new", 600.0, "key-new", wm=wm) is True


def test_incremental_returns_cached_without_full_scan(tmp_path, monkeypatch):
    _reset_state(monkeypatch, tmp_path)
    cached = {
        "version": 2,
        "trade_count": 99,
        "continuation_expectancy": 0.42,
        "breakout_expectancy": 0.11,
    }
    Path(pta._ANALYTICS_PATH).write_text(json.dumps(cached), encoding="utf-8")
    awm.finalize_after_full_rebuild(["k1"], last_ts=9999.0)
    pta._STARTUP_REBUILD_DONE = True
    pta._WM_CACHE = awm.load_watermark()
    pta._hydrate_ingest_seen_from_watermark(pta._WM_CACHE)

    with patch.object(pta, "_has_new_closes_since_watermark", return_value=False):
        with patch.object(pta, "_load_shadow_lifecycle_rows") as mock_load:
            snap = pta.compute_analytics_snapshot(persist=False, incremental=True)
            mock_load.assert_not_called()
    assert snap["trade_count"] == 99


def test_startup_rebuild_only_once(tmp_path, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    _reset_state(monkeypatch, tmp_path)
    fake_snap = {
        "trade_count": 10,
        "continuation_expectancy": 0.1,
        "breakout_expectancy": 0.2,
    }
    calls = {"n": 0}

    def _fake_rebuild(**_kw):
        calls["n"] += 1
        awm.finalize_after_full_rebuild(["x"], last_ts=1.0)
        return fake_snap

    monkeypatch.setattr(pta, "rebuild_analytics_from_clean_history", _fake_rebuild)
    pta.ensure_analytics_startup_rebuild()
    pta.ensure_analytics_startup_rebuild()
    assert calls["n"] == 1
    assert any("[ANALYTICS_STARTUP_REBUILD]" in r.message for r in caplog.records)


def test_duplicate_log_throttle(tmp_path, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    _reset_state(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "POST_ANALYTICS_DUP_LOG_WINDOW_S", 0.0)
    pta._DUP_LOG._window_s = 0.0
    pta._DUP_LOG._last_emit = 0.0
    awm.finalize_after_full_rebuild(["dup-key"], last_ts=100.0)
    pta._WM_CACHE = awm.load_watermark()

    trade = {
        "pair": "BTC/IDR",
        "close_uuid": "dup-key",
        "closed_at": 100.0,
        "pnl_quote": 1,
        "return_pct": 0.01,
    }
    for _ in range(5):
        pta._ingest_shadow_row(trade, policy_id="P", quiet=False)
    assert any("suppressed=" in r.message for r in caplog.records)


def test_new_close_triggers_rebuild_not_cached(tmp_path, monkeypatch):
    _reset_state(monkeypatch, tmp_path)
    Path(pta._ANALYTICS_PATH).write_text(
        json.dumps({"trade_count": 1, "continuation_expectancy": 0, "breakout_expectancy": 0}),
        encoding="utf-8",
    )
    awm.finalize_after_full_rebuild(["old"], last_ts=1.0)
    pta._STARTUP_REBUILD_DONE = True
    pta._WM_CACHE = awm.load_watermark()

    rebuilt = {"trade_count": 2, "continuation_expectancy": 0.5, "breakout_expectancy": 0.3}

    with patch.object(pta, "_has_new_closes_since_watermark", return_value=True):
        with patch.object(pta, "rebuild_analytics_from_clean_history", return_value=rebuilt) as mock_rb:
            snap = pta.compute_analytics_snapshot(persist=False, incremental=True)
            mock_rb.assert_called_once()
    assert snap["trade_count"] == 2
