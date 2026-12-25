"""Dialog modal awal simulasi. Mode live selalu memakai saldo akun Bybit, bukan angka ini."""
from __future__ import annotations

import math

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout,
)


class DialogCapital(QDialog):
    berubah = Signal()

    def __init__(self, parent=None, ctl=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setWindowTitle("Modal Simulasi")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Modal awal simulasi (USDT):"))
        self.input = QLineEdit(f"{ctl.modal_simulasi() or 300:g}")
        lay.addWidget(self.input)

        terkunci = ctl.simulasi_sudah_dimulai()
        info = QLabel(
            "Simulasi sudah dimulai, jadi modal awalnya tidak bisa diubah lagi."
            if terkunci else
            "Berlaku saat simulasi pertama kali dijalankan. Mode live memakai saldo akun Bybit Anda, bukan angka ini."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        bar = QHBoxLayout()
        self.btn_simpan = QPushButton("Simpan")
        self.btn_simpan.clicked.connect(self._simpan)
        batal = QPushButton("Tutup")
        batal.clicked.connect(self.reject)
        bar.addWidget(self.btn_simpan)
        bar.addWidget(batal)
        lay.addLayout(bar)
        self.input.setEnabled(not terkunci)
        self.btn_simpan.setEnabled(not terkunci)

    def _simpan(self) -> None:
        try:
            nilai = float(self.input.text().strip().replace(",", "."))
        except ValueError:
            nilai = 0.0
        if not math.isfinite(nilai) or nilai <= 0:
            QMessageBox.warning(self, "Modal Simulasi", "Masukkan angka lebih dari 0, tanpa pemisah ribuan.")
            return
        self.ctl.simpan_modal_simulasi(nilai)
        self.berubah.emit()
        self.accept()
