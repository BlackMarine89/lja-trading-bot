"""Pilihan jenis akun Bybit, dipakai layar awal dan dialog Ganti API Key supaya keduanya selalu sama."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QLabel, QRadioButton, QVBoxLayout, QWidget

from .keystore import NAMA_AKUN
from .theme import TEKS_REDUP

_KETERANGAN = {
    "demo": "Dana latihan. Kunci dibuat di www.bybit.com → Demo Trading → API.",
    "asli": "Untuk akun yang didaftarkan di www.bybit.com. Kunci dibuat di Profil → API.",
    "indonesia": "Untuk akun yang didaftarkan di www.bybit.id. Belum ada akun demo untuk wilayah ini; "
                 "berlatihlah dengan mode simulasi. Bot memakai saldo USDT, bukan Rupiah.",
}


class PilihanAkun(QWidget):
    berubah = Signal(str)

    def __init__(self, jenis: str = "", parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(QLabel("Jenis akun Bybit"))
        self._grup = QButtonGroup(self)
        self.tombol: dict[str, QRadioButton] = {}
        for j, nama in NAMA_AKUN.items():
            rb = QRadioButton(nama)
            self._grup.addButton(rb)
            self.tombol[j] = rb
            v.addWidget(rb)
        self._ket = QLabel("")
        self._ket.setWordWrap(True)
        self._ket.setTextFormat(Qt.RichText)
        self._ket.setAlignment(Qt.AlignTop)
        self._ket.setMinimumHeight(self._ket.fontMetrics().lineSpacing() * 4)   # teks terpanjang muat; tinggi tidak berubah saat pilihan diganti
        v.addWidget(self._ket)
        self._grup.buttonToggled.connect(self._ganti)
        self.tombol[jenis if jenis in self.tombol else "demo"].setChecked(True)

    def jenis(self) -> str:
        return next(j for j, rb in self.tombol.items() if rb.isChecked())

    def _ganti(self, _rb, aktif: bool) -> None:
        if aktif:
            j = self.jenis()
            self._ket.setText(f"<span style='color:{TEKS_REDUP}'>{_KETERANGAN[j]}</span>")
            self.berubah.emit(j)
