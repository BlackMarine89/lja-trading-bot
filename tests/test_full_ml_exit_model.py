"""Tests for Full ML exit model."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from core.ml import full_ml_exit_model as ex


def _pos(**kw) -> MagicMock:
    p = MagicMock()
    p.experiment_arm = "FULL_ML"
    p.strategy_name = "FULL_ML"
    p.entry_price = 1.0
    p.direction = "long"
    p.peak_profit_pct = 0.012
    p.mfe_pct = 0.012
    p.hold_minutes = 10.0
    p.trap_at_entry = 0.2
    p.exec_quality_at_entry = 0.6
    p.spread_at_entry = 0.05
    p.final_score = 0.58
    p.regime = "TRENDING"
    p.hard_stop_loss = 0.95
    p.stop_loss = 0.95
    p.take_profit = 1.05
    p.profit_watch_active = False
    p.trailing_active = False
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def test_derive_exit_label_profit_exit():
    assert ex._derive_exit_label(pnl_pct=1.2, peak_pct=1.5, exit_reason="PROFIT WATCH", outcome="win") == 1


def test_derive_exit_label_giveback():
    assert ex._derive_exit_label(pnl_pct=-0.5, peak_pct=1.2, exit_reason="HARD STOP LOSS", outcome="loss") == 1


def test_evaluate_full_ml_exit_fires(monkeypatch):
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_EXIT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_EXIT_MIN_PROBABILITY", 0.55)
    monkeypatch.setattr(config, "FULL_ML_EXIT_MIN_HOLD_MINUTES", 1.0)
    pos = _pos()
    with patch.object(ex, "predict_exit_probability", return_value={"used_model": True, "probability": 0.72}):
        reason = ex.evaluate_full_ml_exit(pos, 1.008)
    assert "FULL ML EXIT" in reason


def test_full_ml_rules_only_skips_profit_watch(monkeypatch):
    """FULL_ML lane with rules_only uses ML + hard stop only."""
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_EXIT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_EXIT_RULES_ONLY", True)
    monkeypatch.setattr(config, "FULL_ML_EXIT_MIN_HOLD_MINUTES", 1.0)
    from execution import PaperExecutionEngine, Position

    eng = PaperExecutionEngine()
    pos = Position(
        id="x1",
        pair="HYPE/USDT",
        direction="long",
        entry_price=1.0,
        qty=10.0,
        real_qty=10.0,
        stop_loss=0.98,
        take_profit=1.1,
        atr=0.02,
        peak_profit_pct=0.015,
        profit_watch_active=True,
    )
    pos.hard_stop_loss = 0.98
    pos.experiment_arm = "FULL_ML"
    pos.strategy_name = "FULL_ML"
    with patch.object(ex, "evaluate_full_ml_exit", return_value=""):
        reason = eng._check_exit_core(pos, 1.009)
    assert "PROFIT WATCH" not in (reason or "")
