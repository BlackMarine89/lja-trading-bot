"""Dialog Pengaturan AI: pengguna memilih bot berjalan tanpa AI atau dengan AI."""
from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton, QVBoxLayout,
)

from . import ai_setelan, keystore
from .theme import BIRU, HIJAU, KUNING, MERAH, TEKS_REDUP


class _Uji(QThread):
    selesai = Signal(bool, str)

    def __init__(self, pilihan: str, model: str, kunci: str):
        super().__init__()
        self._a = (pilihan, model, kunci)

    def run(self) -> None:
        try:
            self.selesai.emit(*ai_setelan.uji(*self._a))
        except Exception as e:                                     # noqa: BLE001
            self.selesai.emit(False, f"Kesalahan: {type(e).__name__}")


class DialogAI(QDialog):
    def __init__(self, parent=None, bot_berjalan: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Pengaturan AI")
        self.setMinimumWidth(540)
        self._bot_berjalan = bot_berjalan
        self._pekerja: _Uji | None = None
        self._diuji: tuple[str, str, str] | None = None
        kini = ai_setelan.baca()

        v = QVBoxLayout(self)
        v.setContentsMargins(22, 22, 22, 22)
        v.setSpacing(10)
        v.addWidget(QLabel("<b>Siapa yang memutuskan kapan membuka posisi?</b>"))
        self.rb = {
            "tanpa": QRadioButton("Tanpa AI — mesin aturan bawaan, tanpa biaya tambahan"),
            "cloud": QRadioButton("Dengan AI — Ollama Cloud (perlu akun dan kunci, bisa berbayar)"),
            "lokal": QRadioButton("Dengan AI — Ollama di PC ini (tanpa kunci, perlu PC yang kuat)"),
        }
        grup = QButtonGroup(self)
        for r in self.rb.values():
            grup.addButton(r)
            v.addWidget(r)

        self.lbl_model = QLabel("Nama model")
        self.inp_model = QLineEdit(kini["model"])
        self.lbl_kunci = QLabel("Kunci AI" + (" (sudah tersimpan; isi hanya untuk mengganti)" if ai_setelan.ada_kunci() else ""))
        self.inp_kunci = QLineEdit()
        self.inp_kunci.setEchoMode(QLineEdit.Password)
        for w in (self.lbl_model, self.inp_model, self.lbl_kunci, self.inp_kunci):
            v.addWidget(w)
        self.catatan = self._label(
            f"<span style='color:{TEKS_REDUP}'>AI bisa salah dan tidak menjamin keuntungan. Bila AI tidak menjawab, bot tidak membuka "
            "posisi baru; stop loss tetap berjalan. Dengan Ollama Cloud, data pasar, saldo, dan posisi Anda dikirim ke Ollama "
            "untuk dinilai. Kunci Bybit tidak pernah dikirim.</span>")
        v.addWidget(self.catatan)
        self.lbl = self._label("")
        v.addWidget(self.lbl)

        baris = QHBoxLayout()
        self.btn_hapus = QPushButton("Hapus kunci AI")
        self.btn_hapus.setObjectName("bahaya")
        self.btn_hapus.setEnabled(ai_setelan.ada_kunci())
        self.btn_hapus.clicked.connect(self._hapus)
        baris.addWidget(self.btn_hapus)
        baris.addStretch()
        tutup = QPushButton("Tutup")
        tutup.clicked.connect(self.reject)
        baris.addWidget(tutup)
        self.btn_simpan = QPushButton("Simpan")
        self.btn_simpan.setObjectName("utama")
        self.btn_simpan.clicked.connect(self._simpan)
        baris.addWidget(self.btn_simpan)
        v.addLayout(baris)

        self.rb[kini["pilihan"] or "tanpa"].setChecked(True)
        grup.buttonClicked.connect(lambda _b: self._sesuaikan(ganti_model=True))
        self._sesuaikan()

    @staticmethod
    def _label(teks: str) -> QLabel:
        x = QLabel(teks)
        x.setWordWrap(True)
        x.setTextFormat(Qt.RichText)
        return x

    def _pilihan(self) -> str:
        return next(k for k, r in self.rb.items() if r.isChecked())

    def _sesuaikan(self, ganti_model: bool = False) -> None:
        p = self._pilihan()
        if p != "tanpa" and (ganti_model or not self.inp_model.text().strip()):
            self.inp_model.setText(ai_setelan.MODEL_BAWAAN[p])
        for w in (self.lbl_model, self.inp_model, self.catatan):
            w.setVisible(p != "tanpa")
        for w in (self.lbl_kunci, self.inp_kunci):
            w.setVisible(p == "cloud")
        self.btn_simpan.setText("Simpan" if p == "tanpa" else "Uji && Simpan")

    def _simpan(self) -> None:
        p, model = self._pilihan(), self.inp_model.text().strip()
        if p == "tanpa":
            self._selesai_simpan(p, "", "")
            return
        if not model:
            self._pesan("Isi nama model terlebih dahulu.", MERAH)
            return
        kunci = self.inp_kunci.text().strip() if p == "cloud" else ""
        self.btn_simpan.setEnabled(False)
        self._pesan("Menguji AI… model di PC bisa perlu satu menit saat pertama kali dimuat.", BIRU)
        self._pekerja = _Uji(p, model, kunci)
        self._diuji = (p, model, kunci)
        self._pekerja.selesai.connect(self._hasil)          # metode, bukan lambda: harus berjalan di utas GUI
        self._pekerja.start()

    def _hasil(self, ok: bool, pesan: str) -> None:
        self._pekerja.wait(2000)
        self.btn_simpan.setEnabled(True)
        diuji, self._diuji = self._diuji, None
        if ok:
            self._selesai_simpan(*diuji)
        else:
            self._pesan(pesan + " Pilihan belum disimpan.", MERAH)

    def _selesai_simpan(self, p: str, model: str, kunci: str) -> None:
        try:
            ai_setelan.simpan(p, model, kunci)
        except (keystore.KeystoreError, OSError) as e:
            self._pesan(str(e), MERAH)
            return
        self.inp_kunci.clear()
        self.btn_hapus.setEnabled(ai_setelan.ada_kunci())
        if self._bot_berjalan:
            self._pesan("<b>Tersimpan.</b> Klik Restart Bot agar pilihan ini dipakai.", HIJAU)
        else:
            self.accept()

    def _hapus(self) -> None:
        if QMessageBox.question(self, "Hapus kunci AI", "Hapus kunci AI tersimpan? Bila Ollama Cloud sedang dipilih, bot kembali ke Tanpa AI.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        ai_setelan.hapus_kunci()
        self.btn_hapus.setEnabled(False)
        self.rb[ai_setelan.baca()["pilihan"] or "tanpa"].setChecked(True)
        self._sesuaikan()
        self._pesan("Kunci AI dihapus.", KUNING)

    def done(self, hasil: int) -> None:
        if self._pekerja is not None and self._pekerja.isRunning():    # QThread tidak boleh dihancurkan saat berjalan
            self._pesan("Tunggu sampai pengujian selesai.", KUNING)
            return
        super().done(hasil)

    def _pesan(self, teks: str, warna: str) -> None:
        self.lbl.setText(f"<span style='color:{warna}'>{teks}</span>")
