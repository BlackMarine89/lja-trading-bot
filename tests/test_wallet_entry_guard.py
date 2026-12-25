"""Wallet entry guard — buy-storm prevention."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config
from core.execution.wallet_entry_guard import (
    live_entry_orphan_prevention_blocked,
    live_wallet_entry_blocked,
    summarize_untracked_wallet_exposure,
    untracked_exposure_blocks_live_entry,
    wallet_surplus_notional,
)
from ui.utils.dashboard_metrics import compute_risk_exposure


def test_blocks_entry_when_wallet_orphan_material() -> None:
    engine = SimpleNamespace(mode="live", open_positions=[])
    with patch(
        "core.execution.wallet_entry_guard.wallet_orphan_notional",
        return_value=42.0,
    ):
        blocked, reason = live_wallet_entry_blocked(engine, "S/USDT", price=0.03)
    assert blocked is True
    assert "wallet_orphan_blocked" in reason


def test_allows_when_pair_already_tracked() -> None:
    pos = SimpleNamespace(
        pair="S/USDT",
        position_type="live",
        is_paper=False,
    )
    engine = SimpleNamespace(mode="live", open_positions=[pos])
    blocked, _ = live_wallet_entry_blocked(engine, "S/USDT", price=0.03)
    assert blocked is False


def test_untracked_exposure_blocks_when_over_limit(monkeypatch) -> None:
    monkeypatch.setattr(config, "UNTRACKED_EXPOSURE_ENTRY_BLOCK_PCT", 0.25, raising=False)
    engine = SimpleNamespace(_dashboard_equity=1000.0, open_positions=[])
    with patch(
        "core.execution.wallet_entry_guard.summarize_untracked_wallet_exposure",
        return_value={"untracked_notional_quote": 300.0, "untracked_pairs": [], "untracked_count": 2},
    ):
        blocked, reason = untracked_exposure_blocks_live_entry(engine)
    assert blocked is True
    assert "untracked_exposure_block" in reason


def test_compute_risk_exposure_includes_untracked() -> None:
    out = compute_risk_exposure(
        [{"entry": 100.0, "qty": 0.1, "stop_loss": 95.0, "direction": "long"}],
        equity_quote=1000.0,
        total_unrealized_quote=0.0,
        total_realized_quote=0.0,
        untracked_wallet={
            "untracked_notional_quote": 200.0,
            "untracked_pairs": [{"pair": "S/USDT", "notional_quote": 200.0}],
            "untracked_count": 1,
        },
    )
    assert out["tracked_exposure_pct"] == 1.0
    assert out["wallet_exposure_pct"] == 21.0
    assert out["exposure_pct"] == 21.0
    assert out["untracked_wallet_notional_quote"] == 200.0


def test_blocks_reentry_when_pair_already_open(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_BLOCK_REENTRY_ON_OPEN_PAIR", True, raising=False)
    pos = SimpleNamespace(pair="ETH/USDT", position_type="live", is_paper=False, qty=1.0, real_qty=1.0)
    engine = SimpleNamespace(mode="live", open_positions=[pos], _dashboard_equity=1000.0)
    with patch(
        "core.execution.wallet_entry_guard.summarize_untracked_wallet_exposure",
        return_value={"untracked_count": 0, "untracked_pairs": [], "untracked_notional_quote": 0},
    ):
        blocked, reason = live_entry_orphan_prevention_blocked(engine, "ETH/USDT", price=3000.0)
    assert blocked is True
    assert "pair_already_open" in reason


def test_blocks_when_wallet_surplus_on_tracked_pair(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_BLOCK_REENTRY_ON_OPEN_PAIR", False, raising=False)
    monkeypatch.setattr(config, "WALLET_BLOCK_SURPLUS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "WALLET_ZERO_ORPHAN_ENTRY_BLOCK", False, raising=False)
    pos = SimpleNamespace(pair="LTC/USDT", position_type="live", is_paper=False, qty=0.4, real_qty=0.4)
    engine = SimpleNamespace(mode="live", open_positions=[pos], _dashboard_equity=1000.0)
    with patch(
        "core.execution.wallet_entry_guard.wallet_surplus_notional",
        return_value=5.0,
    ), patch(
        "core.execution.wallet_entry_guard.summarize_untracked_wallet_exposure",
        return_value={"untracked_count": 0, "untracked_pairs": [], "untracked_notional_quote": 0},
    ):
        blocked, reason = live_entry_orphan_prevention_blocked(engine, "LTC/USDT", price=42.0)
    assert blocked is True
    assert "wallet_surplus_blocked" in reason


def test_zero_orphan_policy_blocks_any_entry(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_ZERO_ORPHAN_ENTRY_BLOCK", True, raising=False)
    monkeypatch.setattr(config, "WALLET_ZERO_ORPHAN_MAX_ADOPT_ATTEMPTS", 1, raising=False)
    engine = SimpleNamespace(mode="live", open_positions=[], _dashboard_equity=1000.0)
    engine._untracked_adopt_fail_streak = 1
    with patch(
        "core.execution.wallet_entry_guard.summarize_untracked_wallet_exposure",
        return_value={
            "untracked_count": 1,
            "untracked_pairs": [{"pair": "S/USDT", "notional_quote": 50.0}],
            "untracked_notional_quote": 50.0,
        },
    ):
        blocked, reason = live_entry_orphan_prevention_blocked(engine, "BTC/USDT", price=60000.0)
    assert blocked is True
    assert "zero_orphan_policy" in reason


def test_wallet_surplus_zero_when_wallet_matches_tracked() -> None:
    pos = SimpleNamespace(pair="LTC/USDT", position_type="live", is_paper=False, qty=0.5, real_qty=0.5)
    engine = MagicMock()
    engine.open_positions = [pos]
    with patch("core.execution.wallet_entry_guard.wallet_base_free_qty", return_value=0.5):
        assert wallet_surplus_notional(engine, "LTC/USDT", price=42.0) == 0.0


def test_summarize_untracked_skips_tracked_pairs() -> None:
    pos = SimpleNamespace(pair="ETH/USDT", position_type="live", is_paper=False)
    engine = MagicMock()
    engine.open_positions = [pos]
    engine.fetch_all_balances.return_value = {"ETH": 0.01, "S": 100.0}
    with patch("data.fetch_ticker") as ft:
        ft.side_effect = lambda p: {
            "last": 3000.0 if "ETH" in p else 0.03,
        }
        snap = summarize_untracked_wallet_exposure(engine)
    pairs = {r["pair"] for r in snap.get("untracked_pairs", [])}
    assert "ETH/USDT" not in pairs
    assert "S/USDT" in pairs
