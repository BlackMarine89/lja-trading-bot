"""Tests for Portfolio Intelligence Layer (read-only / shadow)."""

from __future__ import annotations

import json
import os
import tempfile
import time
from types import SimpleNamespace

import pytest

from core.portfolio.pil_cascade import build_cascade_monitor, detect_sl_cluster_events
from core.portfolio.pil_clusters import build_clusters
from core.portfolio.pil_observer import build_portfolio_intelligence_snapshot, pil_enforcement_enabled
from core.portfolio.pil_sectors import classify_sector, sector_exposure_rows
from core.portfolio.pil_shadow import evaluate_entry_shadow, _score_to_recommendation


def _pos(pair: str, qty: float = 1.0, px: float = 100.0):
    return SimpleNamespace(pair=pair, qty=qty, current_price=px, entry_price=px)


def test_classify_sector_meme_l1():
    assert classify_sector("DOGE/USDT") == "MEME"
    assert classify_sector("SOL/USDT") == "L1"
    assert classify_sector("LINK/USDT") == "DEFI"


def test_sector_exposure_rows():
    rows = sector_exposure_rows([_pos("DOGE/USDT"), _pos("PEPE/USDT"), _pos("SOL/USDT")])
    assert rows["MEME"]["count"] == 2
    assert rows["L1"]["count"] == 1
    assert rows["MEME"]["notional_pct"] > rows["L1"]["notional_pct"]


def test_build_clusters_groups_similar():
    positions = [_pos("DOGE/USDT"), _pos("PEPE/USDT"), _pos("SOL/USDT")]
    out = build_clusters(positions, threshold=0.5)
    assert out["cluster_count"] >= 1
    assert out["max_cluster_size"] >= 1


def test_detect_sl_cluster_events():
    now = time.time()
    trades = [
        {"pair": "DOGE/USDT", "exit_reason": "HARD STOP", "closed_at": now - 600, "pnl_quote": -1},
        {"pair": "SOL/USDT", "exit_reason": "HARD STOP", "closed_at": now - 500, "pnl_quote": -2},
        {"pair": "LINK/USDT", "exit_reason": "HARD STOP", "closed_at": now - 400, "pnl_quote": -1.5},
    ]
    events = detect_sl_cluster_events(trades, window_s=900, min_count=3)
    assert len(events) >= 1
    assert events[0]["count"] >= 3


def test_pil_enforcement_default_off():
    assert pil_enforcement_enabled() is False


def test_observer_snapshot_disabled(monkeypatch):
    import config

    monkeypatch.setattr(config, "PIL_OBSERVER_ENABLED", False)
    engine = SimpleNamespace(open_positions=[])
    snap = build_portfolio_intelligence_snapshot(engine)
    assert snap.get("enabled") is False


def test_shadow_recommendation_scores(monkeypatch):
    import config

    monkeypatch.setattr(config, "PIL_SHADOW_RECOMMENDATIONS_ENABLED", True)
    with tempfile.TemporaryDirectory() as td:
        log_path = os.path.join(td, "portfolio_decision.jsonl")
        monkeypatch.setattr(config, "PIL_DECISION_LOG_PATH", log_path)
        engine = SimpleNamespace(
            open_positions=[_pos("DOGE/USDT"), _pos("PEPE/USDT"), _pos("SHIB/USDT")],
            _portfolio_intelligence={
                "loss_cascade": {"hard_stop_last_15m": 2, "sl_cluster_event_count": 1},
                "portfolio_btc_beta_level": "HIGH",
            },
        )
        row = evaluate_entry_shadow("FLOKI/USDT", engine, signal_grade="STRONG", cycle=1)
        assert row.get("recommendation") in ("ALLOW", "CAUTION", "HIGH_RISK", "EXTREME_RISK")
        assert 0.0 <= float(row.get("portfolio_risk_score") or 0) <= 1.0
        assert os.path.isfile(log_path)
        with open(log_path, encoding="utf-8") as fh:
            logged = json.loads(fh.readline())
        assert logged["pair"] == "FLOKI/USDT"
        assert logged["enforcement"] is False


@pytest.mark.parametrize(
    "score,expected",
    [
        (0.1, "ALLOW"),
        (0.5, "CAUTION"),
        (0.75, "HIGH_RISK"),
        (0.9, "EXTREME_RISK"),
    ],
)
def test_score_to_recommendation(score, expected):
    assert _score_to_recommendation(score) == expected
