"""Generate forensic / experiment PDF reports for dashboard download."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]


def _safe_text(text: str) -> str:
    """FPDF core fonts are Latin-1 — strip/replace unsupported chars."""
    if not text:
        return ""
    text = text.replace("\u2014", "-").replace("\u2013", "-")
    text = text.replace("\u2192", "->").replace("\u2026", "...")
    text = re.sub(r"[^\x00-\xff]", "?", text)
    return text


class _ReportPDF:
    def __init__(self) -> None:
        from fpdf import FPDF

        self._pdf = FPDF()
        self._pdf.set_auto_page_break(auto=True, margin=14)

    def add_page(self) -> None:
        self._pdf.add_page()

    def title(self, text: str) -> None:
        self._pdf.set_font("Helvetica", "B", 14)
        self._pdf.cell(0, 10, _safe_text(text), new_x="LMARGIN", new_y="NEXT")
        self._pdf.ln(2)

    def subtitle(self, text: str) -> None:
        self._pdf.set_font("Helvetica", "", 9)
        self._pdf.cell(0, 5, _safe_text(text), new_x="LMARGIN", new_y="NEXT")

    def section(self, title: str) -> None:
        self._pdf.ln(3)
        self._pdf.set_font("Helvetica", "B", 11)
        self._pdf.cell(0, 7, _safe_text(title), new_x="LMARGIN", new_y="NEXT")
        self._pdf.set_font("Helvetica", "", 9)

    def bullet(self, text: str) -> None:
        w = self._pdf.w - self._pdf.l_margin - self._pdf.r_margin
        self._pdf.multi_cell(w, 4.5, _safe_text(f"  - {text}"))

    def paragraph(self, text: str) -> None:
        w = self._pdf.w - self._pdf.l_margin - self._pdf.r_margin
        for line in text.splitlines():
            line = line.strip()
            if not line:
                self._pdf.ln(2)
                continue
            if line.startswith("#"):
                self.section(line.lstrip("#").strip())
                continue
            if line.startswith("|") and "---" not in line:
                self.bullet(line.strip("| "))
                continue
            if line.startswith("- ") or line.startswith("* "):
                self.bullet(line[2:].strip())
                continue
            self._pdf.multi_cell(w, 4.5, _safe_text(line))

    def table_row(self, cols: list[str]) -> None:
        self.bullet(" | ".join(str(c) for c in cols))

    def output_bytes(self) -> bytes:
        out = self._pdf.output()
        if isinstance(out, (bytes, bytearray)):
            return bytes(out)
        return str(out).encode("latin-1", errors="replace")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _read_md(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _header(pdf: _ReportPDF, title: str) -> None:
    pdf.add_page()
    pdf.title(title)
    pdf.subtitle(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Jarvis Trading Bot")
    pdf.subtitle(f"Repository: {_REPO}")


def _section_post_patch_validation(pdf: _ReportPDF) -> None:
    from core.ops.post_patch_validation import dashboard_snapshot
    from core.analytics.post_exit_runner import build_audit_summary

    val = dashboard_snapshot()
    runner = build_audit_summary()
    cfg = val.get("config") or {}
    chk = val.get("checklist") or {}

    pdf.section("Validasi Post-Patch (Risk & Sizing)")
    pdf.bullet(f"Active: {val.get('active')} | Progress: {val.get('closes')}/{val.get('target')}")
    pdf.bullet(f"Completed: {val.get('completed')}")
    pdf.bullet(f"PnL: {val.get('pnl_quote')} USDT | W/L: {val.get('wins')}/{val.get('losses')} | WR: {val.get('win_rate_pct')}%")
    pdf.bullet(f"Hard stops: {val.get('hard_stop_count')} | ER excluded: {val.get('excluded_exchange_recovery')}")
    pdf.bullet(f"EXCHANGE_RECOVERY live: {cfg.get('exchange_recovery_live_enabled')}")
    pdf.bullet(f"Grade sizing: {cfg.get('grade_position_sizing_enabled')} (A/B/C {cfg.get('size_grade_a_mult')}/{cfg.get('size_grade_b_mult')}/{cfg.get('size_grade_c_mult')})")
    pdf.bullet(f"MAX_OPEN_POSITIONS: {cfg.get('max_open_positions')}")
    pdf.bullet(
        "Checklist: ER off={er} grade={gs} slots={sl} gate_frozen={gf}".format(
            er=chk.get("exchange_recovery_off"),
            gs=chk.get("grade_sizing_on"),
            sl=chk.get("max_open_positions_12"),
            gf=chk.get("entry_gate_frozen"),
        )
    )

    pdf.section("Exit counts (validation window)")
    for k, v in sorted((val.get("exit_counts") or {}).items(), key=lambda x: -x[1]):
        pdf.bullet(f"{k}: {v}")

    pdf.section("POST_EXIT_RUNNER")
    if runner.get("ready"):
        pdf.bullet(f"Samples: {runner.get('n')} | Runner >=2%: {runner.get('runner_2pct_rate_pct')}%")
    else:
        pdf.bullet(runner.get("message", "Pending"))


def _section_entry_gate_calibration(pdf: _ReportPDF) -> None:
    from core.ops.entry_gate_calibration import dashboard_snapshot
    from core.analytics.post_exit_runner import build_audit_summary

    cal = dashboard_snapshot()
    runner = build_audit_summary()
    st = _read_json(_REPO / "data" / "ops" / "entry_gate_calibration.json")
    cfg = cal.get("config") or {}

    pdf.section("Entry Gate Calibration")
    pdf.bullet(f"Active: {cal.get('active')} | Progress: {cal.get('closes')}/{cal.get('target')}")
    pdf.bullet(f"Completed: {cal.get('completed')}")
    pdf.bullet(f"PnL: {cal.get('pnl_quote')} USDT | W/L: {cal.get('wins')}/{cal.get('losses')}")
    pdf.bullet(f"Hard stops: {cal.get('hard_stop_count')}")
    pdf.bullet(f"TRENDING threshold: {cfg.get('live_score_threshold_trending', 4.5)}")
    pdf.bullet(f"Microstructure gate: {cfg.get('microstructure_gate_enabled')}")
    pdf.bullet(f"EARLY_MOMENTUM live: {cfg.get('early_momentum_live_enabled')}")
    pdf.bullet(f"Trailing mode: {cal.get('trailing_mode')}")

    pdf.section("Exit counts (calibration window)")
    for k, v in sorted((cal.get("exit_counts") or {}).items(), key=lambda x: -x[1]):
        pdf.bullet(f"{k}: {v}")

    pdf.section("POST_EXIT_RUNNER")
    if runner.get("ready"):
        pdf.bullet(f"Samples: {runner.get('n')} | Runner >=2%: {runner.get('runner_2pct_rate_pct')}%")
    else:
        pdf.bullet(runner.get("message", "Pending"))

    if st.get("prior_exit_tuning_archived"):
        pdf.section("Exit tuning (archived)")
        arch = st.get("prior_exit_tuning_archived") or {}
        summ = arch.get("summary") or {}
        pdf.bullet(f"Prior closes: {summ.get('closes')} | PnL: {summ.get('pnl_quote')} USDT")


def _section_exit_experiment(pdf: _ReportPDF) -> None:
    from core.ops.exit_tuning_experiment import dashboard_snapshot
    from core.analytics.post_exit_runner import build_audit_summary

    tuning = dashboard_snapshot()
    runner = build_audit_summary()
    st = _read_json(_REPO / "data" / "ops" / "exit_tuning_experiment.json")

    pdf.section("Status Eksperimen")
    pdf.bullet(f"Trailing disabled now: {tuning.get('trailing_disabled_now')}")
    pdf.bullet(f"Progress: {tuning.get('closes')}/{tuning.get('target')} closes")
    pdf.bullet(f"Completed: {tuning.get('completed')}")
    pdf.bullet(f"Experiment PnL: {tuning.get('pnl_quote')} USDT")
    pdf.bullet(f"W/L: {tuning.get('wins')}/{tuning.get('losses')}")
    pdf.bullet(f"Profit floor min peak: {tuning.get('profit_floor_min_peak_pct', 0.01)*100:.1f}%")
    pdf.bullet(
        f"Trailing only after profit watch arm: {tuning.get('trailing_only_after_profit_watch_arm')}"
    )

    pdf.section("Exit counts (experiment window)")
    for k, v in sorted((tuning.get("exit_counts") or {}).items(), key=lambda x: -x[1]):
        pdf.bullet(f"{k}: {v}")

    pdf.section("POST_EXIT_RUNNER")
    if runner.get("ready"):
        pdf.bullet(f"Samples finalized: {runner.get('n')}")
        pdf.bullet(f"Runner >=2% after exit: {runner.get('runner_2pct_rate_pct')}%")
        pdf.bullet(
            f"Winner left on table: {runner.get('winner_left_on_table')} "
            f"({runner.get('winner_left_on_table_pct')}%)"
        )
        for prof, cnt in (runner.get("profiles") or {}).items():
            pdf.bullet(f"{prof}: {cnt}")
    else:
        pdf.bullet(runner.get("message", "Pending checkpoints 30m / 120m"))

    pdf.section("Catatan")
    pdf.bullet("TRAILING_STOP dimatikan sementara selama eksperimen.")
    pdf.bullet("PROFIT_FLOOR hanya aktif setelah peak >= 1% + profit watch armed.")
    pdf.bullet("PROFIT_WATCH tidak diubah pada eksperimen ini.")
    if st.get("completed_at"):
        pdf.bullet(f"Experiment completed at epoch ts: {st.get('completed_at')}")


def _section_markdown_file(pdf: _ReportPDF, path: Path, *, max_lines: int = 200) -> None:
    text = _read_md(path)
    if not text:
        pdf.bullet("File laporan belum tersedia.")
        return
    lines = text.splitlines()[:max_lines]
    pdf.paragraph("\n".join(lines))


def _section_entry_exit_json(pdf: _ReportPDF) -> None:
    data = _read_json(_REPO / "data/ops/entry_exit_forensic_latest.json")
    if not data:
        return
    o = data.get("overall") or {}
    pdf.section("Ringkasan Metrik")
    pdf.bullet(f"Trades: {o.get('n')} | WR: {o.get('wr')}% | PF: {o.get('pf')}")
    pdf.bullet(f"PnL: {o.get('pnl_quote')} USDT | Hard stops: {o.get('hard_stop_count')}")
    pdf.section("Strategi")
    for r in (data.get("entry") or {}).get("strategy_rows") or []:
        pdf.bullet(
            f"{r.get('strategy')}: n={r.get('n')} WR={r.get('wr')}% PF={r.get('pf')} "
            f"PnL={r.get('pnl_quote')}"
        )
    pdf.section("Exit reasons")
    for r in (data.get("exit") or {}).get("exit_rows") or []:
        pdf.bullet(
            f"{r.get('exit_reason')}: n={r.get('n')} WR={r.get('wr')}% PnL={r.get('pnl_quote')}"
        )
    go = data.get("go_no_go") or {}
    if go:
        pdf.section("GO / NO-GO")
        for issue in go.get("issues") or []:
            pdf.bullet(f"ISSUE: {issue}")
        for rec in go.get("recommendations") or []:
            pdf.bullet(f"REC: {rec}")


def build_pdf_bytes(report_id: str) -> bytes:
    pdf = _ReportPDF()

    if report_id == "post_patch_validation":
        _header(pdf, "Validasi Post-Patch (Risk & Sizing)")
        _section_post_patch_validation(pdf)
        return pdf.output_bytes()

    if report_id == "entry_gate_calibration_audit":
        _header(pdf, "Entry Gate Calibration Audit (archived)")
        _section_markdown_file(pdf, _REPO / "laporan/01_entry_exit/ENTRY_GATE_CALIBRATION_AUDIT.md", max_lines=120)
        return pdf.output_bytes()

    if report_id == "entry_gate_calibration":
        _header(pdf, "Entry Gate Calibration Report (archived)")
        _section_entry_gate_calibration(pdf)
        _section_markdown_file(pdf, _REPO / "laporan/02_forensik_komponen/FINAL_SCORE_FORENSIC_AUDIT.md", max_lines=60)
        return pdf.output_bytes()

    if report_id == "exit_experiment":
        _header(pdf, "Exit Tuning Experiment Report (archived)")
        _section_exit_experiment(pdf)
        return pdf.output_bytes()

    if report_id == "entry_exit":
        _header(pdf, "Entry & Exit Forensic Audit")
        _section_entry_exit_json(pdf)
        pdf.section("Laporan Markdown")
        _section_markdown_file(pdf, _REPO / "laporan/01_entry_exit/ENTRY_EXIT_FORENSIC_AUDIT.md")
        return pdf.output_bytes()

    if report_id == "portfolio_intelligence":
        _header(pdf, "Portfolio Intelligence Forensic Audit")
        _section_markdown_file(pdf, _REPO / "laporan/05_ml_shadow_portfolio/PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md")
        return pdf.output_bytes()

    if report_id == "realtime_system":
        _header(pdf, "Realtime System Audit")
        _section_markdown_file(pdf, _REPO / "laporan/03_audit_menyeluruh/AUDIT_REALTIME_2026-06-16.md")
        return pdf.output_bytes()

    if report_id == "dead_config":
        _header(pdf, "Dead Config Audit")
        _section_markdown_file(pdf, _REPO / "laporan/04_konfigurasi_edge/DEAD_CONFIG_AUDIT.md", max_lines=180)
        return pdf.output_bytes()

    if report_id == "combined":
        _header(pdf, "Jarvis — Laporan Forensik Lengkap")
        _section_post_patch_validation(pdf)
        _section_markdown_file(pdf, _REPO / "laporan/01_entry_exit/ENTRY_GATE_CALIBRATION_AUDIT.md", max_lines=40)
        pdf.add_page()
        pdf.title("Entry & Exit Forensic")
        _section_entry_exit_json(pdf)
        _section_markdown_file(pdf, _REPO / "laporan/01_entry_exit/ENTRY_EXIT_FORENSIC_AUDIT.md", max_lines=80)
        pdf.add_page()
        pdf.title("Portfolio Intelligence")
        _section_markdown_file(pdf, _REPO / "laporan/05_ml_shadow_portfolio/PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md", max_lines=80)
        pdf.add_page()
        pdf.title("System Audits (ringkas)")
        _section_markdown_file(pdf, _REPO / "laporan/03_audit_menyeluruh/AUDIT_REALTIME_2026-06-16.md", max_lines=40)
        return pdf.output_bytes()

    raise ValueError(f"unknown report_id: {report_id}")
