"""ASYM_GUARD experiment-integrity patches P1–P3."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import config
import pytest

from core.intelligence.consensus_adaptive_gate import consensus_stress_state, rolling_consensus_wr
from core.strategy import asym_guard as ag


class _Sig:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _Pos:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.opened_at = kw.get("opened_at", time.time())
        self.direction = kw.get("direction", "long")
        self.position_type = "paper"


@pytest.fixture
def asym_env(tmp_path, monkeypatch):
    state = tmp_path / "asym_guard_state.json"
    trades = tmp_path / "trades.jsonl"
    monkeypatch.setattr(ag, "_STATE_PATH", state)
    monkeypatch.setattr(ag, "_TRADES_PATH", trades)
    monkeypatch.setattr(ag, "_DAILY_SUMMARY_PATH", tmp_path / "asym_analytics.jsonl")
    monkeypatch.setattr(ag, "_DAILY_ROLLUP_PATH", tmp_path / "asym_daily_summary.jsonl")
    monkeypatch.setattr(config, "ASYM_GUARD_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_PHASE", "B")
    monkeypatch.setattr(config, "ASYM_GUARD_ALLOWED_SOURCES", "")
    monkeypatch.setattr(config, "STRESS_MIN_SAMPLE", 10)
    monkeypatch.setattr(config, "ASYM_GUARD_RESET_STRESS", False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_WR_WINDOW", 25)
    yield trades


def test_p1_signal_source_survives_open_to_close(asym_env):
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="TREND",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.5,
        take_profit=105.0,
        atr=0.8,
    )
    meta = ag.apply_entry_stops(sig)
    pos = _Pos(
        pair="BTC/USDT",
        entry_price=100.0,
        exit_price=101.0,
        atr=0.8,
        regime="TRENDING",
        hard_stop_loss=meta["initial_sl"],
        pnl_pct=1.0,
    )
    ag.tag_position(pos, sig, meta)
    rec = {"strategy": "TREND", "pnl_pct": 1.0, "rr_planned": 2.1}
    out = ag.enrich_trade_record(rec, pos)
    assert out["signal_source"] == "TREND"
    assert out["asym_guard_phase"] == "B"
    assert out["regime_at_entry"] == "TRENDING"
    assert out["planned_rr"] >= 2.0
    assert out["strategy"] == "ASYM_GUARD"
    assert out["legacy_pre_asym"] is False


def test_p3_legacy_carryover_tagged(asym_env):
    activated = time.time()
    st = ag._default_state()
    st.activated_at = activated
    st.stress_window_epoch = activated
    ag._save_state(st)

    old_pos = _Pos(
        pair="FIL/USDT",
        strategy_name="TREND",
        opened_at=activated - 3600,
    )
    engine = SimpleNamespace(open_positions=[old_pos])
    n = ag.mark_legacy_carryover_positions(engine)
    assert n == 1
    assert old_pos.legacy_pre_asym is True
    assert old_pos.signal_source == "TREND"


def test_p2_stress_neutral_until_min_sample(asym_env, monkeypatch):
    activated = time.time()
    st = ag._default_state()
    st.activated_at = activated
    st.stress_window_epoch = activated
    ag._save_state(st)

    # Legacy CONSENSUS trades would have caused severe stress — must be ignored
    legacy_rows = []
    for i in range(20):
        legacy_rows.append(
            {
                "strategy": "CONSENSUS_CONT",
                "result": "loss",
                "pnl_quote": -5.0,
                "closed_at": activated - 100 + i,
                "closed_at_str": "2026-06-26 12:00:00",
                "legacy_pre_asym": False,
            }
        )
    asym_env.write_text("\n".join(json.dumps(r) for r in legacy_rows) + "\n")

    roll = rolling_consensus_wr()
    assert roll["n"] == 0
    stress = consensus_stress_state()
    assert stress["level"] == "normal"
    assert stress.get("asym_guard_warming") is True


def test_p2_stress_uses_asym_era_only(asym_env):
    activated = time.time()
    st = ag._default_state()
    st.activated_at = activated
    st.stress_window_epoch = activated
    ag._save_state(st)

    rows = []
    for i in range(12):
        rows.append(
            {
                "strategy": "ASYM_GUARD",
                "signal_source": "TREND",
                "result": "win" if i % 2 == 0 else "loss",
                "pnl_quote": 2.0 if i % 2 == 0 else -1.0,
                "closed_at": activated + 10 + i,
                "closed_at_str": "2026-06-27 12:00:00",
                "legacy_pre_asym": False,
            }
        )
    asym_env.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    roll = rolling_consensus_wr()
    assert roll["n"] >= 10
    stress = consensus_stress_state()
    assert stress.get("asym_guard_warming") is not True
    assert stress["level"] in ("normal", "elevated", "severe")


def test_daily_summary_splits_legacy(asym_env):
    activated = time.time()
    st = ag._default_state()
    st.activated_at = activated
    st.stress_window_epoch = activated
    st.utc_day = ag._utc_day()
    ag._save_state(st)

    day = st.utc_day
    rows = [
        {
            "strategy": "ASYM_GUARD",
            "signal_source": "TREND",
            "result": "win",
            "pnl_quote": 3.0,
            "capture_ratio": 0.55,
            "closed_at": activated + 1,
            "closed_at_str": f"{day} 10:00:00",
            "legacy_pre_asym": False,
        },
        {
            "strategy": "TREND",
            "signal_source": "TREND",
            "result": "loss",
            "pnl_quote": -8.0,
            "capture_ratio": 0.1,
            "closed_at": activated - 100,
            "closed_at_str": f"{day} 11:00:00",
            "legacy_pre_asym": True,
        },
    ]
    asym_env.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    ag.maybe_emit_daily_summary()

    lines = ag._DAILY_ROLLUP_PATH.read_text(encoding="utf-8").strip().split("\n")
    assert lines
    summary = json.loads(lines[-1])
    assert summary["asym_guard_era"]["trades"] == 1
    assert "TREND" in summary["asym_guard_era"]["by_signal_source"]
    assert summary["legacy_carryover"]["trades"] == 1
