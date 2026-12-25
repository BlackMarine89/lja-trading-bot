"""Tests for dashboard ops trigger dispatcher."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from dashboard.ops_triggers import authorize_client, build_ops_status, dispatch_trigger


def test_authorize_localhost_without_token():
    assert authorize_client("127.0.0.1", None) is True
    assert authorize_client("8.8.8.8", None) is False


def test_dispatch_unknown_action():
    out = dispatch_trigger("not_a_real_job")
    assert out.get("ok") is False


def test_build_ops_status_shape():
    status = build_ops_status()
    assert "jobs" in status
    assert "running" in status
    assert "ts" in status
    assert "audit_commands" in status
    assert len(status["audit_commands"]) >= 5


def test_dispatch_forensic_audit_actions():
    mock_thread = MagicMock()
    with patch("dashboard.ops_triggers.threading.Thread", return_value=mock_thread):
        for action in (
            "entry_exit_audit",
            "portfolio_intel_audit",
            "exit_mfe_audit",
            "post_exit_runner_audit",
            "entry_feature_edge",
        ):
            out = dispatch_trigger(action)
            assert out.get("ok") is True, action
            assert out.get("job_id") == action
    assert mock_thread.start.call_count == 5
