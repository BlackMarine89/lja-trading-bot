"""Adaptive exposure governance (target / soft / hard) and orphan recovery headroom."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


def test_hard_ceiling_blocks_can_trade(monkeypatch):
    import config
    from core.risk.risk import RiskManager

    monkeypatch.setattr(config, "SAFE_MODE", False, raising=False)
    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", True, raising=False)
    for nama in ("HYBRID_COMFORT_TARGET_SLOTS", "HYBRID_COMFORT_SOFT_SLOTS", "HYBRID_COMFORT_HARD_SLOTS"):
        monkeypatch.setattr(config, nama, 0, raising=False)      # pakai TARGET/SOFT/HARD di bawah
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 5, raising=False)
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 4, raising=False)
    monkeypatch.setattr(config, "SOFT_LIMIT_OPEN_POSITIONS", 6, raising=False)
    monkeypatch.setattr(config, "HARD_SAFETY_LIMIT_OPEN_POSITIONS", 10, raising=False)

    rm = RiskManager()
    rm.state.open_positions = 10
    ok, reason = rm.can_trade("BTC/IDR")
    assert ok is False
    assert "Hard exposure" in reason


def test_can_trade_allows_above_target_below_hard(monkeypatch):
    import config
    from core.risk.risk import RiskManager

    monkeypatch.setattr(config, "SAFE_MODE", False, raising=False)
    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", True, raising=False)
    for nama in ("HYBRID_COMFORT_TARGET_SLOTS", "HYBRID_COMFORT_SOFT_SLOTS", "HYBRID_COMFORT_HARD_SLOTS"):
        monkeypatch.setattr(config, nama, 0, raising=False)      # pakai TARGET/SOFT/HARD di bawah
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 5, raising=False)
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 4, raising=False)
    monkeypatch.setattr(config, "SOFT_LIMIT_OPEN_POSITIONS", 6, raising=False)
    monkeypatch.setattr(config, "HARD_SAFETY_LIMIT_OPEN_POSITIONS", 10, raising=False)

    rm = RiskManager()
    rm.state.open_positions = 5
    ok, _ = rm.can_trade("BTC/IDR")
    assert ok is True


def test_standard_entry_score_rises_in_soft_zone(monkeypatch):
    import core.risk.exposure_governance as eg
    import config

    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", True, raising=False)
    for nama in ("HYBRID_COMFORT_TARGET_SLOTS", "HYBRID_COMFORT_SOFT_SLOTS", "HYBRID_COMFORT_HARD_SLOTS"):
        monkeypatch.setattr(config, nama, 0, raising=False)      # pakai TARGET/SOFT/HARD di bawah
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 5, raising=False)
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 4, raising=False)
    monkeypatch.setattr(config, "SOFT_LIMIT_OPEN_POSITIONS", 6, raising=False)
    monkeypatch.setattr(config, "HARD_SAFETY_LIMIT_OPEN_POSITIONS", 10, raising=False)

    assert eg.standard_entry_min_final_score(3) == 0.0
    assert eg.standard_entry_min_final_score(5) > 0.0
    assert eg.standard_entry_min_final_score(7) >= eg.standard_entry_min_final_score(5)


def test_recovery_headroom_bypasses_soft(monkeypatch):
    """Orphan recovery uses hard ceiling, not target/soft."""
    import data

    monkeypatch.setattr(
        data,
        "fetch_ticker",
        lambda pair: {"last": 50_000.0, "bid": 49_000.0},
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery._orphan_excluded_assets",
        lambda: set(),
    )
    import config

    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 4, raising=False)
    monkeypatch.setattr(config, "SOFT_LIMIT_OPEN_POSITIONS", 4, raising=False)
    monkeypatch.setattr(config, "HARD_SAFETY_LIMIT_OPEN_POSITIONS", 10, raising=False)

    from core.recovery.position_recovery import reconstruct_positions_from_exchange_wallet

    class _Eng:
        open_positions: list = []
        _exchange = None
        _exchange_ready = False

    eng = _Eng()
    # Four placeholder "managed" positions already at soft==target
    for i in range(4):
        from execution import Position

        eng.open_positions.append(
            Position(
                id=f"p{i}",
                pair=f"X{i}/IDR",
                direction="long",
                entry_price=1.0,
                qty=1.0,
                real_qty=1.0,
                stop_loss=0.9,
                take_profit=1.1,
                atr=0.01,
                position_type="live",
            )
        )
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 4
    prices: dict = {}
    monkeypatch.setattr("core.execution.position_manager.is_dust", lambda q, p: False)

    rows = reconstruct_positions_from_exchange_wallet(
        eng,
        risk,
        {"SUI": 1.0},
        prices,
        backup_rows=[],
    )
    assert len(rows) == 1
    assert risk.state.open_positions == 5


def test_effective_exposure_matches_risk_counter():
    from core.risk.exposure_governance import effective_exposure_count

    r = MagicMock()
    r.state = MagicMock()
    r.state.open_positions = 3
    assert effective_exposure_count(risk=r) == 3


def test_compute_risk_exposure_merges_snapshot():
    from ui.utils.dashboard_metrics import compute_risk_exposure

    snap = {
        "effective_exposure": 5,
        "target_limit": 4,
        "soft_limit": 6,
        "hard_limit": 10,
        "exposure_pressure": "ELEVATED",
        "exposure_pressure_ratio": 1.25,
        "distinct_pairs_open": 5,
        "recovered_positions": 1,
    }
    out = compute_risk_exposure(
        [{"pair": "A", "entry": 1, "qty": 1, "stop_loss": 0.9, "take_profit": 1.1}],
        equity_quote=1e9,
        total_unrealized_quote=0.0,
        total_realized_quote=0.0,
        exposure_snapshot=snap,
    )
    assert out["effective_exposure"] == 5
    assert out["soft_limit"] == 6


def test_standard_entry_ceiling_no_full_ml_reserve(monkeypatch):
    import config
    import core.risk.exposure_governance as eg

    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "FULL_ML_SLOT_COUNT", 0, raising=False)
    monkeypatch.setattr(config, "FULL_ML_RESERVE_SLOTS_FROM_BOOK", False, raising=False)
    monkeypatch.setattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 12, raising=False)
    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS_ENABLED", False, raising=False)

    ceiling, base, reserve, ml_reserved = eg.standard_entry_ceiling(risk=None, btc_bias="neutral")
    assert ml_reserved == 0
    assert ceiling == 12
    assert base == 12
    assert reserve == 0


def test_standard_entry_ceiling_with_full_ml_reserve(monkeypatch):
    import config
    import core.risk.exposure_governance as eg

    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "FULL_ML_SLOT_COUNT", 2, raising=False)
    monkeypatch.setattr(config, "FULL_ML_RESERVE_SLOTS_FROM_BOOK", True, raising=False)
    monkeypatch.setattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 12, raising=False)
    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS_ENABLED", False, raising=False)

    ceiling, base, reserve, ml_reserved = eg.standard_entry_ceiling(risk=None, btc_bias="neutral")
    assert ml_reserved == 2
    assert ceiling == 10
    assert base == 10
