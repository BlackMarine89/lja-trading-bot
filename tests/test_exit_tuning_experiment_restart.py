"""Exit tuning experiment must not auto-restart after completion."""

from __future__ import annotations

import pytest

from core.ops import exit_tuning_experiment as ete


def test_completed_experiment_not_reactivated(monkeypatch, tmp_path):
    path = tmp_path / "exit_tuning.json"
    monkeypatch.setattr(ete, "_STATE_PATH", path)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_TRAILING_DISABLED", True)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_EXPERIMENT_TARGET", 2)

    ete.ensure_started()
    ete.record_experiment_close(pair="A", pnl_quote=-1, won=False, exit_reason="HARD_STOP")
    ete.record_experiment_close(pair="B", pnl_quote=1, won=True, exit_reason="PROFIT_WATCH")

    st = ete.load_state()
    assert st.get("completed") is True
    assert st.get("active") is False

    restarted = ete.ensure_started()
    assert restarted.get("completed") is True
    assert restarted.get("active") is False
    assert ete.trailing_disabled_experiment() is False


def test_active_experiment_stays_active(monkeypatch, tmp_path):
    path = tmp_path / "exit_tuning.json"
    monkeypatch.setattr(ete, "_STATE_PATH", path)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_TRAILING_DISABLED", True)
    monkeypatch.setattr(ete.config, "EXIT_TUNING_EXPERIMENT_TARGET", 50)

    ete.ensure_started()
    st = ete.ensure_started()
    assert st.get("active") is True
    assert st.get("completed") is False
    assert ete.trailing_disabled_experiment() is True
