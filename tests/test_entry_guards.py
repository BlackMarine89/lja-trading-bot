"""Tests for core/execution/entry_guards.py (2026-07-15)."""

import json
import types

import pandas as pd
import pytest

import config
from core.execution import entry_guards


class FakePos:
    def __init__(self, pair):
        self.pair = pair


class FakeEngine:
    def __init__(self, pairs):
        self.open_positions = [FakePos(p) for p in pairs]


def _df(rows):
    return pd.DataFrame(rows)


# ── majors_slot_guard ────────────────────────────────────────────────────────

def test_majors_guard_off_by_default(monkeypatch):
    monkeypatch.setattr(config, "MAJORS_RESERVED_SLOTS", 0, raising=False)
    ok, reason = entry_guards.majors_slot_guard("PEPE/USDT", FakeEngine(["A/USDT"] * 20))
    assert ok and reason == ""


def test_majors_guard_blocks_alt_when_full(monkeypatch):
    monkeypatch.setattr(config, "MAJORS_RESERVED_SLOTS", 4, raising=False)
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 12, raising=False)
    # 8 alt terbuka = alt_cap (12-4) penuh
    eng = FakeEngine([f"ALT{i}/USDT" for i in range(8)])
    ok, reason = entry_guards.majors_slot_guard("DOGE/USDT", eng)
    assert not ok and "alt_slots_full" in reason


def test_majors_guard_allows_major_when_alt_full(monkeypatch):
    monkeypatch.setattr(config, "MAJORS_RESERVED_SLOTS", 4, raising=False)
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 12, raising=False)
    eng = FakeEngine([f"ALT{i}/USDT" for i in range(10)])
    ok, _ = entry_guards.majors_slot_guard("BTC/USDT", eng)
    assert ok


def test_majors_guard_allows_alt_with_headroom(monkeypatch):
    monkeypatch.setattr(config, "MAJORS_RESERVED_SLOTS", 4, raising=False)
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 12, raising=False)
    eng = FakeEngine(["ALT1/USDT", "BTC/USDT", "ETH/USDT"])  # 1 alt < 8
    ok, _ = entry_guards.majors_slot_guard("PEPE/USDT", eng)
    assert ok


def test_majors_guard_counts_only_alts(monkeypatch):
    monkeypatch.setattr(config, "MAJORS_RESERVED_SLOTS", 4, raising=False)
    monkeypatch.setattr(config, "MAX_OPEN_POSITIONS", 12, raising=False)
    # 8 majors terbuka — alt masih boleh (alt count 0)
    eng = FakeEngine(["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT",
                      "XRP/USDT", "ADA/USDT", "AVAX/USDT", "LINK/USDT"])
    ok, _ = entry_guards.majors_slot_guard("PEPE/USDT", eng)
    assert ok


# ── candle_confirmation_guard ────────────────────────────────────────────────

def test_candle_guard_off_by_default(monkeypatch):
    monkeypatch.setattr(config, "ENTRY_CANDLE_CONFIRMATION_ENABLED", False, raising=False)
    ok, _ = entry_guards.candle_confirmation_guard("X/USDT", None)
    assert ok


def test_candle_guard_blocks_red_candle(monkeypatch):
    monkeypatch.setattr(config, "ENTRY_CANDLE_CONFIRMATION_ENABLED", True, raising=False)
    df = _df([
        {"open": 10.0, "close": 10.5},
        {"open": 10.5, "close": 10.1},  # closed candle: MERAH
        {"open": 10.1, "close": 10.2},  # forming
    ])
    ok, reason = entry_guards.candle_confirmation_guard("X/USDT", df)
    assert not ok and "last_candle_red" in reason


def test_candle_guard_allows_green_candle(monkeypatch):
    monkeypatch.setattr(config, "ENTRY_CANDLE_CONFIRMATION_ENABLED", True, raising=False)
    df = _df([
        {"open": 10.0, "close": 9.9},
        {"open": 9.9, "close": 10.3},   # closed candle: HIJAU
        {"open": 10.3, "close": 10.2},  # forming
    ])
    ok, _ = entry_guards.candle_confirmation_guard("X/USDT", df)
    assert ok


def test_candle_guard_fail_open_on_bad_data(monkeypatch):
    monkeypatch.setattr(config, "ENTRY_CANDLE_CONFIRMATION_ENABLED", True, raising=False)
    assert entry_guards.candle_confirmation_guard("X/USDT", None)[0]
    assert entry_guards.candle_confirmation_guard("X/USDT", _df([{"open": 1, "close": 1}]))[0]
    df_bad = _df([{"open": 0, "close": 0}, {"open": 0, "close": 0}, {"open": 0, "close": 0}])
    assert entry_guards.candle_confirmation_guard("X/USDT", df_bad)[0]


def test_feature_snapshot_reaches_lesson_extractor():
    """Regresi 2026-08-01: fitur keputusan pernah tercatat 0 di semua trade."""
    from core.ml.trade_lesson_shared import extract_entry_context

    dt = {"trap_probability": 0.23, "predictive_confidence": 0.76,
          "continuation_score": 0.62, "momentum_state": "EXPANDING", "buang": "x"}
    pre = {"execution_quality_prediction": 0.58}

    class Sig:
        feature_payload = None

    s = Sig()
    entry_guards.attach_feature_snapshot(s, dt, pre)
    ctx = extract_entry_context({"pair": "X/USDT", "feature_payload": s.feature_payload})
    assert ctx["trap_probability"] == 0.23
    assert ctx["predictive_confidence"] == 0.76
    assert ctx["execution_quality"] == 0.58
    assert ctx["continuation_score"] == 0.62
    assert "buang" not in json.dumps(s.feature_payload)  # whitelist


def test_feature_snapshot_non_destructive_and_fail_open():
    class Sig:
        feature_payload = {"decision_trace": {"lama": 1}, "other": "x"}

    s = Sig()
    entry_guards.attach_feature_snapshot(s, {"trap_probability": 0.5}, None)
    assert s.feature_payload["other"] == "x"
    assert s.feature_payload["decision_trace"]["lama"] == 1
    assert s.feature_payload["decision_trace"]["trap_probability"] == 0.5

    class Bad:
        @property
        def feature_payload(self):
            raise RuntimeError("boom")

    entry_guards.attach_feature_snapshot(Bad(), {"trap_probability": 0.5}, None)  # no raise


def test_block_logging_writes_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr(entry_guards, "_BLOCK_LOG_PATH", str(tmp_path / "blocks.jsonl"))
    monkeypatch.setattr(config, "ENTRY_CANDLE_CONFIRMATION_ENABLED", True, raising=False)
    df = _df([
        {"open": 10.0, "close": 10.5},
        {"open": 10.5, "close": 10.0},
        {"open": 10.0, "close": 10.1},
    ])
    entry_guards.candle_confirmation_guard("Y/USDT", df)
    import json
    lines = open(tmp_path / "blocks.jsonl").read().strip().splitlines()
    rec = json.loads(lines[-1])
    assert rec["guard"] == "candle_confirmation" and rec["pair"] == "Y/USDT"
