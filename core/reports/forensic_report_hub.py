"""
Forensic report hub — dashboard summaries + PDF export for audits & experiments.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]

REPORT_CATALOG: list[dict[str, Any]] = [
    {
        "id": "post_patch_validation",
        "title": "Validasi Post-Patch (Risk & Sizing)",
        "category": "experiment",
        "description": "ER live OFF · grade sizing A/B/C · 12 slots · entry gate frozen · 50-trade window",
        "pdf": True,
        "dynamic": True,
    },
    {
        "id": "entry_gate_calibration_audit",
        "title": "Entry Gate Calibration Audit (archived)",
        "category": "experiment",
        "description": "Window 50/50 selesai — gate precision 75%, payoff failure diagnosis",
        "path": "laporan/01_entry_exit/ENTRY_GATE_CALIBRATION_AUDIT.md",
        "json_path": "data/ops/entry_gate_calibration_audit.json",
        "pdf": True,
    },
    {
        "id": "exit_experiment",
        "title": "Exit Tuning Experiment (archived)",
        "category": "experiment",
        "description": "Trailing disabled 50-trade window — selesai, diganti entry gate calibration",
        "path": "laporan/01_entry_exit/EXIT_TUNING_EXPERIMENT_50_TRADE.md",
        "pdf": True,
    },
    {
        "id": "entry_exit",
        "title": "Entry & Exit Forensic Audit",
        "category": "trade",
        "description": "Strategi, exit leakage, SL forensics, entry feature edge",
        "path": "laporan/01_entry_exit/ENTRY_EXIT_FORENSIC_AUDIT.md",
        "json_path": "data/ops/entry_exit_forensic_latest.json",
        "pdf": True,
    },
    {
        "id": "portfolio_intelligence",
        "title": "Portfolio Intelligence Forensic",
        "category": "strategic",
        "description": "Correlation cascade, cluster loss, replay simulation GO/NO-GO",
        "path": "laporan/05_ml_shadow_portfolio/PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md",
        "pdf": True,
    },
    {
        "id": "realtime_system",
        "title": "Realtime System Audit",
        "category": "system",
        "description": "WS, API budget, realtime exit plane",
        "path": "laporan/03_audit_menyeluruh/AUDIT_REALTIME_2026-06-16.md",
        "pdf": True,
    },
    {
        "id": "dead_config",
        "title": "Dead Config Audit",
        "category": "system",
        "description": "Config flags tidak terpakai / obsolete",
        "path": "laporan/04_konfigurasi_edge/DEAD_CONFIG_AUDIT.md",
        "pdf": True,
    },
    {
        "id": "combined",
        "title": "Laporan Lengkap (Semua Audit)",
        "category": "bundle",
        "description": "Gabungan experiment + entry/exit + portfolio + ringkasan sistem",
        "pdf": True,
        "dynamic": True,
    },
]


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _read_text_preview(path: Path, *, max_chars: int = 2400) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + "\n\n… (pratinjau dipotong — unduh PDF untuk lengkap)"
    except Exception:
        return ""


def _file_mtime_str(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except OSError:
        return ""


def build_post_patch_validation_dashboard() -> dict[str, Any]:
    try:
        from core.ops.post_patch_validation import dashboard_snapshot

        validation = dashboard_snapshot()
    except Exception as exc:
        validation = {"error": str(exc)[:200]}
    try:
        from core.analytics.post_exit_runner import build_audit_summary

        runner = build_audit_summary()
    except Exception as exc:
        runner = {"error": str(exc)[:200], "ready": False}
    return {
        "updated_at": time.time(),
        "post_patch_validation": validation,
        "post_exit_runner": runner,
        "config": dict(validation.get("config") or {}),
    }


def build_entry_gate_calibration_dashboard() -> dict[str, Any]:
    """Legacy — entry gate window complete; use post-patch validation."""
    return build_post_patch_validation_dashboard()


def build_exit_experiment_dashboard() -> dict[str, Any]:
    """Dashboard experiment panel — post-patch risk/sizing validation."""
    return build_post_patch_validation_dashboard()


def _report_row(spec: dict[str, Any]) -> dict[str, Any]:
    rel_md = str(spec.get("path") or "")
    rel_json = str(spec.get("json_path") or "")
    md_path = _REPO / rel_md if rel_md else None
    json_path = _REPO / rel_json if rel_json else None
    available = bool(spec.get("dynamic")) or (md_path and md_path.is_file())
    if spec.get("id") == "post_patch_validation":
        st = _read_json(_REPO / "data" / "ops" / "post_patch_validation.json")
        available = bool(st.get("started_at") or st.get("active") or spec.get("dynamic"))
    return {
        "id": spec["id"],
        "title": spec["title"],
        "category": spec["category"],
        "description": spec.get("description", ""),
        "available": available,
        "pdf": bool(spec.get("pdf")),
        "updated_at": _file_mtime_str(md_path) if md_path else "",
        "preview": _read_text_preview(md_path) if md_path and md_path.is_file() else "",
        "has_json": json_path.is_file() if json_path else False,
    }


def build_forensic_hub() -> dict[str, Any]:
    reports = [_report_row(s) for s in REPORT_CATALOG]
    experiment = build_exit_experiment_dashboard()
    return {
        "updated_at": time.time(),
        "updated_at_str": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "reports": reports,
        "experiment": experiment,
        "categories": {
            "experiment": "Validasi & Eksperimen",
            "trade": "Audit Trade",
            "strategic": "Audit Strategis",
            "system": "Audit Sistem",
            "bundle": "Gabungan",
        },
    }


def report_spec(report_id: str) -> dict[str, Any] | None:
    for s in REPORT_CATALOG:
        if s["id"] == report_id:
            return s
    return None


def generate_report_pdf_bytes(report_id: str) -> tuple[bytes, str]:
    """Return (pdf_bytes, filename). Raises ValueError on unknown id."""
    from core.reports.forensic_pdf_generator import build_pdf_bytes

    spec = report_spec(report_id)
    if not spec or not spec.get("pdf"):
        raise ValueError(f"unknown report: {report_id}")
    data = build_pdf_bytes(report_id)
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    fname = f"jarvis_{report_id}_{ts}.pdf"
    return data, fname
