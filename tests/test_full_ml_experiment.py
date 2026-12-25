"""Tests for Full ML experiment lane."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from core.ml import full_ml_experiment as fml


def _engine_with_positions(arms: list[str]) -> MagicMock:
    eng = MagicMock()
    eng.mode = "live"
    positions = []
    for arm in arms:
        pos = MagicMock()
        pos.position_type = "live"
        pos.experiment_arm = arm
        pos.strategy_name = arm
        positions.append(pos)
    eng.open_positions = positions
    return eng


def test_slot_limit_zero_when_disabled(monkeypatch):
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", False)
    assert fml.slot_limit() == 0


def test_count_open_full_ml_slots():
    eng = _engine_with_positions(["FULL_ML", "FULL_ML", ""])
    assert fml.count_open_full_ml_slots(eng) == 2


def test_try_full_ml_override_when_prob_high(monkeypatch):
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_SLOT_COUNT", 2)
    monkeypatch.setattr(config, "FULL_ML_MIN_PROBABILITY", 0.52)
    eng = _engine_with_positions([])
    risk = MagicMock()
    risk.can_trade.return_value = (True, "")
    signal = MagicMock()
    signal.regime = "TRENDING"
    signal.btc_bias = "neutral"
    signal.final_score = 3.2
    trace = {"pair": "HYPE/USDT", "execution_allowed": False, "live_allow": False}
    with patch.object(
        fml,
        "predict_lane_entry",
        return_value={"used_model": True, "probability": 0.61, "dissimilarity": 1.0},
    ):
        out = fml.try_full_ml_execution_override(
            trace, signal=signal, engine=eng, risk=risk, post_pred={}
        )
    assert out.get("full_ml_lane") is True
    assert out.get("live_allow") is True
    assert out.get("execution_allowed") is True
    assert float(out.get("full_ml_probability") or 0) == 0.61


def test_try_full_ml_blocked_when_slots_full(monkeypatch):
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_SLOT_COUNT", 2)
    eng = _engine_with_positions(["FULL_ML", "FULL_ML"])
    trace = {"pair": "VVV/USDT", "execution_allowed": False, "live_allow": False}
    out = fml.try_full_ml_execution_override(
        trace, signal=MagicMock(), engine=eng, risk=None, post_pred={}
    )
    assert out.get("full_ml_lane_block") == "slots_full"


def test_unrestricted_probe_salvages_fusion_reject(monkeypatch):
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_UNRESTRICTED_PROBE", True)
    monkeypatch.setattr(config, "FULL_ML_SLOT_COUNT", 2)
    monkeypatch.setattr(config, "FULL_ML_MIN_PROBABILITY", 0.52)
    eng = _engine_with_positions([])
    risk = MagicMock()
    risk.can_trade.return_value = (True, "")
    trace = {
        "pair": "HYPE/USDT",
        "proceed_to_signal": False,
        "reject_layer": "fusion",
        "reject_reason": "EDGE_BELOW_MINIMUM",
        "regime": "TRENDING",
        "_btc_bias": "neutral",
        "final_edge_score": 0.31,
    }
    with patch.object(
        fml,
        "predict_lane_entry",
        return_value={"used_model": True, "probability": 0.58, "dissimilarity": 1.0},
    ):
        out = fml.try_full_ml_unrestricted_probe(
            trace, engine=eng, risk=risk, predictive_pre={"regime": "TRENDING"}
        )
    assert out.get("full_ml_lane") is True
    assert out.get("full_ml_unrestricted_salvage") is True
    assert out.get("proceed_to_signal") is True
    assert out.get("salvaged_from_layer") == "fusion"


def test_unrestricted_probe_skips_market_reject(monkeypatch):
    monkeypatch.setattr(config, "FULL_ML_EXPERIMENT_ENABLED", True)
    monkeypatch.setattr(config, "FULL_ML_UNRESTRICTED_PROBE", True)
    eng = _engine_with_positions([])
    trace = {
        "pair": "BTC/USDT",
        "proceed_to_signal": False,
        "reject_layer": "market",
        "reject_reason": "PAIR_BLACKLIST",
    }
    out = fml.try_full_ml_unrestricted_probe(trace, engine=eng, risk=None, predictive_pre={})
    assert out.get("full_ml_lane") is not True
    assert out.get("full_ml_lane_block", "").startswith("probe_layer:")


def test_record_full_ml_close_updates_state(tmp_path, monkeypatch):
    monkeypatch.setattr(fml, "_OUTCOMES_PATH", tmp_path / "outcomes.jsonl")
    monkeypatch.setattr(fml, "_STATE_PATH", tmp_path / "state.json")
    pos = MagicMock()
    pos.experiment_arm = "FULL_ML"
    pos.strategy_name = "FULL_ML"
    pos.pair = "MNT/USDT"
    pos.pnl = 1.25
    pos.entry_price = 1.0
    pos.qty = 100.0
    pos.exit_reason = "PROFIT WATCH"
    pos.regime = "TRENDING"
    pos.final_score = 0.58
    pos.trap_at_entry = 0.1
    pos.exec_quality_at_entry = 0.5
    pos.spread_at_entry = 0.05
    pos.btc_bias = "neutral"
    pos.hold_minutes = 12.0
    monkeypatch.setattr(fml, "maybe_schedule_full_ml_retrain", lambda: False)
    fml.record_full_ml_close(pos)
    st = fml.load_state()
    assert st["closes"] == 1
    assert st["wins"] == 1
    assert (tmp_path / "outcomes.jsonl").is_file()
