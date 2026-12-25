"""
Test SHORT LANE (2026-08-18).

Yang dikunci di sini:
  - aritmetika PnL short benar (untung saat harga TURUN)
  - stop di ATAS entry, target di BAWAH entry (kebalikan long)
  - trailing mengikuti harga terendah, hanya mengetat
  - fee selalu dipotong
  - batas slot & kas dihormati
  - lane MATI secara default dan tidak menulis apa pun
  - kegagalan feed harga tidak menutup posisi secara keliru
"""

import json

import pytest

import config
from core.experiments import short_lane


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(short_lane, "_STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(short_lane, "_TRADES_PATH", str(tmp_path / "trades.jsonl"))
    monkeypatch.setattr(short_lane, "_state", None, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_CAPITAL", 10000.0, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_POSITION_PCT", 0.10, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_MAX_POSITIONS", 6, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_STOP_PCT", 0.03, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_TARGET_PCT", 0.04, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_TRAIL_ARM_PCT", 0.025, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_TRAIL_PCT", 0.015, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_FEE_ROUND_TRIP", 0.002, raising=False)
    monkeypatch.setattr(config, "SHORT_LANE_MAX_HOLD_S", 64800.0, raising=False)
    monkeypatch.setattr(short_lane, "_STALE_MAX_AGE_S", 0.0)     # posisi dianggap sudah melewati masa curiga harga basi
    yield tmp_path


def _trades(tmp_path):
    p = tmp_path / "trades.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().strip().splitlines() if x]


# ── entry ────────────────────────────────────────────────────────────────────

def test_entry_sets_inverted_brackets():
    assert short_lane.consider_entry("X/USDT", 100.0)
    pos = short_lane._load()["positions"]["X/USDT"]
    assert pos["direction"] == "short"
    assert pos["stop_price"] == pytest.approx(103.0)    # stop DI ATAS
    assert pos["target_price"] == pytest.approx(96.0)   # target DI BAWAH
    assert short_lane._load()["cash"] == pytest.approx(9000.0)


def test_no_duplicate_pair():
    assert short_lane.consider_entry("X/USDT", 100.0)
    assert not short_lane.consider_entry("X/USDT", 101.0)


def test_max_positions_respected():
    for i in range(6):
        assert short_lane.consider_entry(f"P{i}/USDT", 100.0)
    assert not short_lane.consider_entry("P9/USDT", 100.0)


def test_rejects_bad_price():
    assert not short_lane.consider_entry("X/USDT", 0)
    assert not short_lane.consider_entry("", 100.0)


def test_disabled_by_default(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SHORT_LANE_ENABLED", False, raising=False)
    assert not short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 100.0)
    assert _trades(tmp_path) == []


# ── aritmetika PnL ───────────────────────────────────────────────────────────

def test_short_profits_when_price_falls(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 96.0)          # kena target −4%
    t = _trades(isolate)[-1]
    assert t["exit_reason"] == "TARGET"
    assert t["gross_pct"] == pytest.approx(4.0)
    assert t["net_pct"] == pytest.approx(3.8)   # 4% − fee 0,2%
    assert t["pnl"] == pytest.approx(1000 * 0.038)


def test_short_loses_when_price_rises(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 103.0)         # kena stop +3%
    t = _trades(isolate)[-1]
    assert t["exit_reason"] == "STOP"
    assert t["gross_pct"] == pytest.approx(-3.0)
    assert t["net_pct"] == pytest.approx(-3.2)  # rugi + fee


def test_cash_restored_after_close(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 96.0)
    st = short_lane._load()
    assert st["cash"] == pytest.approx(10000 + 1000 * 0.038)
    assert st["positions"] == {}
    assert st["closed_count"] == 1


# ── trailing ─────────────────────────────────────────────────────────────────

def test_trail_arms_and_tightens_on_new_low(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 97.0)          # untung 3% -> trail arm (>=2,5%)
    pos = short_lane._load()["positions"]["X/USDT"]
    assert pos["trail_armed"] is True
    assert pos["best_price"] == pytest.approx(97.0)
    assert pos["stop_price"] == pytest.approx(97.0 * 1.015)   # mengetat dari 103


def test_trail_never_loosens(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 97.0)
    tight = short_lane._load()["positions"]["X/USDT"]["stop_price"]
    short_lane.manage(lambda p: 97.5)          # harga naik sedikit, belum kena stop
    assert short_lane._load()["positions"]["X/USDT"]["stop_price"] == pytest.approx(tight)


def test_trail_stop_exit_labelled(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 97.0)          # arm
    short_lane.manage(lambda p: 98.5)          # >= 97*1.015 = 98.455 -> kena
    t = _trades(isolate)[-1]
    assert t["exit_reason"] == "TRAIL_STOP"
    assert t["pnl"] > 0                         # tetap untung: keluar di bawah entry


# ── ketahanan ────────────────────────────────────────────────────────────────

def test_missing_price_does_not_close(isolate):
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 0)             # feed mati
    assert "X/USDT" in short_lane._load()["positions"]
    assert _trades(isolate) == []


def test_lompatan_harga_saat_baru_dibuka_ditunda_bukan_diabaikan(isolate, monkeypatch):
    monkeypatch.setattr(short_lane, "_STALE_MAX_AGE_S", 30.0)
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 104.0)
    assert _trades(isolate) == []
    short_lane._load()["positions"]["X/USDT"]["opened_at"] -= 31
    short_lane.manage(lambda p: 104.0)
    assert _trades(isolate)[-1]["exit_reason"] == "STOP"


def test_price_lookup_exception_is_safe(isolate):
    short_lane.consider_entry("X/USDT", 100.0)

    def boom(p):
        raise RuntimeError("feed error")

    short_lane.manage(boom)                    # tidak boleh melempar
    assert "X/USDT" in short_lane._load()["positions"]


def test_time_stop(isolate, monkeypatch):
    short_lane.consider_entry("X/USDT", 100.0)
    pos = short_lane._load()["positions"]["X/USDT"]
    pos["opened_at"] -= 70000                  # lewat max hold 64800s
    short_lane.manage(lambda p: 99.0)
    assert _trades(isolate)[-1]["exit_reason"] == "TIME_STOP"


def test_snapshot_shape():
    short_lane.consider_entry("X/USDT", 100.0)
    short_lane.manage(lambda p: 99.0)
    s = short_lane.snapshot()
    assert s["enabled"] is True
    assert s["capital_initial"] == 10000.0
    assert s["open_positions"] == 1
    assert "pnl_pct" in s
