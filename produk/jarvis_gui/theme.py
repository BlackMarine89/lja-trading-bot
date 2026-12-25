"""Tema gelap — menyerupai dashboard HTML yang sudah ada."""

from __future__ import annotations

BG = "#0d1117"
BG_PANEL = "#161b22"
BG_HOVER = "#21262d"
GARIS = "#30363d"
TEKS = "#e6edf3"
TEKS_REDUP = "#8b949e"
HIJAU = "#3fb950"
MERAH = "#f85149"
KUNING = "#d29922"
BIRU = "#58a6ff"

QSS = f"""
QWidget {{
    background-color: {BG};
    color: {TEKS};
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}}
QLabel#judul     {{ font-size: 20px; font-weight: 600; }}
QLabel#subjudul  {{ color: {TEKS_REDUP}; font-size: 12px; }}
QLabel#angka     {{ font-size: 24px; font-weight: 600; }}
QLabel#angkaKecil{{ font-size: 16px; font-weight: 600; }}

QFrame#kartu {{
    background-color: {BG_PANEL};
    border: 1px solid {GARIS};
    border-radius: 8px;
}}

QPushButton {{
    background-color: {BG_HOVER};
    border: 1px solid {GARIS};
    border-radius: 6px;
    padding: 8px 16px;
}}
QPushButton:hover    {{ background-color: #2d333b; }}
QPushButton:disabled {{ color: {TEKS_REDUP}; background-color: {BG_PANEL}; }}
QPushButton#utama {{
    background-color: #238636; border-color: #2ea043; font-weight: 600;
}}
QPushButton#utama:hover    {{ background-color: #2ea043; }}
QPushButton#utama:disabled {{ background-color: #1a3a22; color: {TEKS_REDUP}; }}
QPushButton#bahaya {{ background-color: #da3633; border-color: #f85149; }}

QLineEdit {{
    background-color: {BG};
    border: 1px solid {GARIS};
    border-radius: 6px;
    padding: 8px;
    selection-background-color: {BIRU};
}}
QLineEdit:focus {{ border-color: {BIRU}; }}

QLabel, QCheckBox {{ background: transparent; }}
QRadioButton {{ background: transparent; spacing: 8px; }}
QRadioButton::indicator {{
    width: 12px; height: 12px; border: 2px solid {TEKS_REDUP}; border-radius: 8px; background-color: {BG};
}}
QRadioButton::indicator:checked {{ border-color: {BIRU}; background-color: {BIRU}; }}
QRadioButton:disabled {{ color: {TEKS_REDUP}; }}

QTableWidget {{
    background-color: {BG_PANEL};
    border: 1px solid {GARIS};
    border-radius: 8px;
    gridline-color: {GARIS};
}}
QHeaderView::section {{
    background-color: {BG_HOVER};
    border: none;
    border-bottom: 1px solid {GARIS};
    padding: 8px;
    font-weight: 600;
    color: {TEKS_REDUP};
}}
QTableWidget::item {{ padding: 6px; }}

QTabWidget::pane {{ border: 1px solid {GARIS}; border-radius: 8px; }}
QTabBar::tab {{
    background: transparent; padding: 10px 18px;
    border-bottom: 2px solid transparent; color: {TEKS_REDUP};
}}
QTabBar::tab:selected {{ color: {TEKS}; border-bottom-color: {BIRU}; }}

QPlainTextEdit {{
    background-color: #010409;
    border: 1px solid {GARIS};
    border-radius: 8px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
}}
QProgressBar {{
    background-color: {BG}; border: 1px solid {GARIS};
    border-radius: 6px; height: 8px; text-align: center;
}}
QProgressBar::chunk {{ background-color: {BIRU}; border-radius: 5px; }}

QMenuBar {{
    background-color: {BG_PANEL};
    border-bottom: 1px solid {GARIS};
    padding: 2px;
}}
QMenuBar::item {{ padding: 6px 12px; background: transparent; }}
QMenuBar::item:selected {{ background-color: {BG_HOVER}; border-radius: 4px; }}
QMenu {{
    background-color: {BG_PANEL};
    border: 1px solid {GARIS};
    border-radius: 6px;
    padding: 4px;
}}
QMenu::item {{ padding: 7px 24px 7px 14px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: {BG_HOVER}; }}
QMenu::separator {{ height: 1px; background: {GARIS}; margin: 4px 8px; }}

QDialog {{ background-color: {BG}; }}
"""


def warna_pnl(v: float | None) -> str:
    if v is None:
        return TEKS_REDUP
    if v > 0:
        return HIJAU
    if v < 0:
        return MERAH
    return TEKS_REDUP
