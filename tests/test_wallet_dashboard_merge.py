"""Untracked wallet rows must appear even when other positions are open."""

from __future__ import annotations

import pytest


class _Engine:
    open_positions = []


def test_merge_appends_orphan_when_other_positions_exist(monkeypatch):
    from core.recovery import position_recovery as pr

    tracked = [{"pair": "BTC/USDT", "entry_price": 60000, "qty": 0.01}]
    orphan = [
        {
            "pair": "W/USDT",
            "qty": 8000.0,
            "orphan_untracked": True,
            "entry_amount_quote": 95.0,
        }
    ]
    monkeypatch.setattr(pr, "build_wallet_orphan_dashboard_rows", lambda eng: orphan)
    monkeypatch.setattr(
        "core.execution.live_min_notional_gate.live_pair_quarantined",
        lambda eng, pair: (True, "reentry_cooldown:3600s"),
    )
    merged = pr.merge_untracked_wallet_dashboard_rows(tracked, _Engine())
    assert len(merged) == 2
    w = next(r for r in merged if r["pair"] == "W/USDT")
    assert w.get("wallet_quarantined") is True
    assert "blocked" in str(w.get("health_label") or "")


def test_merge_skips_duplicate_pair(monkeypatch):
    from core.recovery import position_recovery as pr

    tracked = [{"pair": "W/USDT", "entry_price": 0.012, "qty": 100}]
    monkeypatch.setattr(
        pr,
        "build_wallet_orphan_dashboard_rows",
        lambda eng: [{"pair": "W/USDT", "orphan_untracked": True}],
    )
    merged = pr.merge_untracked_wallet_dashboard_rows(tracked, _Engine())
    assert len(merged) == 1
