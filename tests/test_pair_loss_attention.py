"""Tests for pair loss attention watchlist."""

from __future__ import annotations

import json
from pathlib import Path

import config
from core.risk import pair_loss_attention as pla


def _write_registry(tmp_path: Path, bases: list[str]) -> None:
    reg = {"version": 1, "pairs": {b: {"source": "test"} for b in bases}}
    p = tmp_path / "pair_loss_attention_registry.json"
    p.write_text(json.dumps(reg), encoding="utf-8")
    pla._REGISTRY_PATH = p  # type: ignore[attr-defined]
    pla.clear_attention_cache()


def test_sign_and_2z_on_attention_list(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    _write_registry(tmp_path, ["SIGN", "2Z", "KMNO"])
    assert pla.is_pair_loss_attention("SIGN/USDT") is True
    assert pla.is_pair_loss_attention("BTC/USDT") is False


def test_blocks_weak_tape_without_score(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_REQUIRE_BULLISH_BTC", True)
    _write_registry(tmp_path, ["SIGN"])
    blocked, reason = pla.pair_loss_attention_entry_blocked(
        "SIGN/USDT",
        score=80.0,
        btc_bias="neutral",
        regime="TRENDING",
    )
    assert blocked is True
    assert "btc_not_bullish" in reason


def test_blocks_low_score_even_with_bullish_btc(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_MIN_SCORE", 72.0)
    _write_registry(tmp_path, ["2Z"])
    blocked, reason = pla.pair_loss_attention_entry_blocked(
        "2Z/USDT",
        score=65.0,
        btc_bias="bullish",
        regime="TRENDING",
    )
    assert blocked is True
    assert "score=" in reason


def test_allows_exception_when_tape_and_score_strong(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_MIN_SCORE", 72.0)
    _write_registry(tmp_path, ["BARD"])
    blocked, _ = pla.pair_loss_attention_entry_blocked(
        "BARD/USDT",
        score=75.0,
        btc_bias="bullish",
        regime="TRENDING",
        breadth_ratio=0.35,
    )
    assert blocked is False


def test_blocks_trending_volatile_regime(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    _write_registry(tmp_path, ["RED"])
    blocked, reason = pla.pair_loss_attention_entry_blocked(
        "RED/USDT",
        score=80.0,
        btc_bias="bullish",
        regime="TRENDING_VOLATILE",
    )
    assert blocked is True
    assert "regime=" in reason


def test_skip_screening_when_tape_bad(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    _write_registry(tmp_path, ["KMNO"])
    skip, reason = pla.pair_loss_attention_skip_screening(
        "KMNO/USDT",
        btc_bias="bearish",
        regime="TRENDING",
    )
    assert skip is True
    assert "pair_loss_attention_screen" in reason


def test_trace_gate_clears_execution_allowed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    _write_registry(tmp_path, ["TNSR"])
    trace = {
        "pair": "TNSR/USDT",
        "final_edge_score": 60.0,
        "_btc_bias": "bullish",
        "regime": "TRENDING",
        "execution_allowed": True,
        "live_allow": True,
        "size_mult": 1.0,
    }
    out = pla.apply_pair_loss_attention_trace_gate(trace)
    assert out.get("execution_allowed") is False
    assert "pair_loss_attention" in str(out.get("reject_reason") or "")


def test_reduced_size_on_exception_allow(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_SIZE_MULT", 0.5)
    _write_registry(tmp_path, ["SIGN"])
    trace = {
        "pair": "SIGN/USDT",
        "final_edge_score": 75.0,
        "_btc_bias": "bullish",
        "regime": "TRENDING",
        "execution_allowed": True,
        "size_mult": 1.0,
    }
    out = pla.apply_pair_loss_attention_trace_gate(trace)
    assert out.get("execution_allowed") is True
    assert float(out.get("size_mult") or 0) == 0.5


def test_catastrophe_hard_blocks_after_threshold(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_CATASTROPHE_BLOCK_COUNT", 2)
    _write_registry(tmp_path, [])
    pla.register_catastrophe_attention(
        "CHZ/USDT",
        pnl_usdt=-8.0,
        signal_source="TREND",
        caller="test",
    )
    blocked, _ = pla.pair_loss_attention_entry_blocked(
        "CHZ/USDT",
        score=90.0,
        btc_bias="bullish",
        regime="TRENDING",
    )
    assert blocked is False
    pla.register_catastrophe_attention(
        "CHZ/USDT",
        pnl_usdt=-9.0,
        signal_source="CONSENSUS_CONT",
        caller="test",
    )
    blocked, reason = pla.pair_loss_attention_entry_blocked(
        "CHZ/USDT",
        score=90.0,
        btc_bias="bullish",
        regime="TRENDING",
    )
    assert blocked is True
    assert "hard_block" in reason
