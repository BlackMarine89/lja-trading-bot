"""Post-patch validation window — risk/sizing after ER off + grade sizing."""

from __future__ import annotations

from core.ops import post_patch_validation as ppv


def test_record_skips_exchange_recovery(tmp_path, monkeypatch):
    state_path = tmp_path / "post_patch_validation.json"
    monkeypatch.setattr(ppv, "_STATE_PATH", state_path)
    monkeypatch.setattr(ppv.config, "POST_PATCH_VALIDATION_ENABLED", True)
    monkeypatch.setattr(ppv.config, "POST_PATCH_VALIDATION_TARGET", 3)
    monkeypatch.setattr(ppv.config, "EXCHANGE_RECOVERY_LIVE_ENABLED", False)
    monkeypatch.setattr(ppv.config, "GRADE_POSITION_SIZING_ENABLED", True)
    monkeypatch.setattr(ppv.config, "MAX_OPEN_POSITIONS", 12)
    monkeypatch.setattr(ppv.config, "ENTRY_GATE_CALIBRATION_ENABLED", False)

    ppv.record_validation_close(
        pair="IO/USDT",
        strategy="EXCHANGE_RECOVERY",
        pnl_quote=-1.0,
        won=False,
        exit_reason="HARD STOP LOSS",
    )
    ppv.record_validation_close(
        pair="LINK/USDT",
        strategy="CONSENSUS_CONT",
        pnl_quote=0.5,
        won=True,
        exit_reason="TAKE PROFIT",
    )
    snap = ppv.dashboard_snapshot()
    assert snap["closes"] == 1
    assert snap["excluded_exchange_recovery"] == 1
    assert snap["checklist"]["exchange_recovery_off"] is True
    assert snap["checklist"]["grade_sizing_on"] is True
