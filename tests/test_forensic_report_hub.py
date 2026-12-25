"""Tests for forensic report hub."""

from __future__ import annotations


def test_build_forensic_hub_has_reports():
    from core.reports.forensic_report_hub import build_forensic_hub

    hub = build_forensic_hub()
    assert "reports" in hub
    assert len(hub["reports"]) >= 5
    assert "experiment" in hub


def test_generate_post_patch_validation_pdf():
    from core.reports.forensic_report_hub import generate_report_pdf_bytes

    data, fname = generate_report_pdf_bytes("post_patch_validation")
    assert len(data) > 500
    assert fname.endswith(".pdf")
    assert data[:4] == b"%PDF"


def test_generate_exit_experiment_pdf():
    from core.reports.forensic_report_hub import generate_report_pdf_bytes

    data, fname = generate_report_pdf_bytes("exit_experiment")
    assert len(data) > 500
    assert fname.endswith(".pdf")
    assert data[:4] == b"%PDF"
