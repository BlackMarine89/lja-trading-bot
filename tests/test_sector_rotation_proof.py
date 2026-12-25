"""Tests for sector rotation proof epoch (independent from forensic audit)."""

from __future__ import annotations

from core.sector_rotation_proof import (
    load_sector_proof_state,
    reset_sector_rotation_proof,
    slice_sector_proof_trades,
)


def test_slice_after_reset(monkeypatch, tmp_path):
    proof_path = tmp_path / "sector_rotation_proof_epoch.json"
    monkeypatch.setattr("core.sector_rotation_proof._PROOF_PATH", proof_path)

    trades = [{"pair": "A/USDT"}, {"pair": "B/USDT"}, {"pair": "C/USDT"}]
    monkeypatch.setattr(
        "core.persistence.trade_history_json.load_trade_history_json",
        lambda: list(trades),
    )
    st = reset_sector_rotation_proof(note="test")
    assert st["trade_skip_count"] == 3
    assert slice_sector_proof_trades(trades) == []
    st2 = load_sector_proof_state()
    assert int(st2.get("epoch") or 1) >= 2
