"""Entry gate calibration — replaces exit tuning dashboard window."""

from __future__ import annotations

from core.ops import entry_gate_calibration as egc


def test_calibration_starts_and_records(tmp_path, monkeypatch):
    cal_path = tmp_path / "entry_gate_calibration.json"
    monkeypatch.setattr(egc, "_STATE_PATH", cal_path)
    monkeypatch.setattr(egc.config, "ENTRY_GATE_CALIBRATION_ENABLED", True)
    monkeypatch.setattr(egc.config, "ENTRY_GATE_CALIBRATION_TARGET", 2)
    monkeypatch.setattr(egc, "archive_exit_tuning_experiment", lambda: None)

    st = egc.ensure_started()
    assert st.get("active") is True
    assert st.get("closes") == 0

    egc.record_calibration_close(
        pair="BTC/USDT",
        pnl_quote=1.0,
        won=True,
        exit_reason="PROFIT WATCH",
    )
    st2 = egc.record_calibration_close(
        pair="ETH/USDT",
        pnl_quote=-1.5,
        won=False,
        exit_reason="HARD STOP LOSS",
    )
    assert st2.get("closes") == 2
    assert st2.get("completed") is True
    assert st2.get("hard_stop_count") == 1
    assert float(st2.get("pnl_quote", 0)) == -0.5


def test_trending_threshold_default_450(monkeypatch):
    monkeypatch.delenv("LIVE_SCORE_THRESHOLD_TRENDING", raising=False)
    import importlib

    import config as cfg

    importlib.reload(cfg)
    assert float(cfg.LIVE_SCORE_THRESHOLD_TRENDING) == 4.50
