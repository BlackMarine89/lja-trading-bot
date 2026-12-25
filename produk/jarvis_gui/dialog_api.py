"""
Dialog ganti / hapus API key — dipanggil dari menu Pengaturan.

KENAPA INI WAJIB ADA
════════════════════════════════════════════════════════════════════════
Versi pertama hanya punya wizard sekali-jalan. Kalau pengguna salah
ketik satu karakter, atau ingin menukar kunci, satu-satunya jalan adalah
uninstall lalu pasang ulang — dan itu jenis kebuntuan yang membuat orang
menyerah sebelum bot sempat dicoba.

Kunci API juga punya masa berlaku di Bybit (umumnya 90 hari). Tanpa
dialog ini, setiap pengguna pasti buntu ketika kuncinya kedaluwarsa.

ATURAN YANG SAMA DENGAN WIZARD
────────────────────────────────────────────────────────────────────────
Kunci baru tetap harus lolos validasi penuh — termasuk PENOLAKAN kunci
ber-izin penarikan dana. Jalur "ganti kunci" tidak boleh jadi pintu
belakang yang melewati pemeriksaan yang dijaga ketat di pintu depan.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QVBoxLayout,
)

from . import bybit_check, keystore
from .pilihan_akun import PilihanAkun
from .theme import BIRU, HIJAU, KUNING, MERAH, TEKS_REDUP


class _Pekerja(QThread):
    selesai = Signal(object)

    def __init__(self, key: str, secret: str, jenis: str = "demo"):
        super().__init__()
        self._k, self._s, self._jenis = key, secret, jenis

    def run(self) -> None:
        try:
            self.selesai.emit(bybit_check.validate(
                self._k, self._s, demo=self._jenis == "demo", indonesia=self._jenis == "indonesia"))
        except Exception as e:
            self.selesai.emit(bybit_check.HasilValidasi(pesan=f"Kesalahan: {e}"))


class DialogApi(QDialog):
    berubah = Signal()

    def __init__(self, parent=None, bot_berjalan: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Pengaturan API Key")
        self.setMinimumWidth(520)
        self._pekerja: _Pekerja | None = None
        self._bot_berjalan = bot_berjalan

        v = QVBoxLayout(self)
        v.setContentsMargins(22, 22, 22, 22)
        v.setSpacing(12)

        meta = keystore.baca_meta()
        last4 = meta.get("key_last4") or ""
        jenis = keystore.jenis_aktif()
        if last4:
            nama = f" — {keystore.NAMA_AKUN[jenis]}" if jenis else ""
            terpasang = QLabel(f"Kunci terpasang saat ini: <b>••••{last4}</b>{nama}")
            terpasang.setWordWrap(True)
            v.addWidget(terpasang)
        else:
            v.addWidget(QLabel("Belum ada kunci tersimpan."))

        if bot_berjalan:
            per = QLabel(
                f"<span style='color:{KUNING}'>Bot sedang berjalan. Kunci baru "
                f"baru dipakai setelah bot dihentikan dan dijalankan lagi.</span>"
            )
            per.setWordWrap(True)
            per.setTextFormat(Qt.RichText)
            v.addWidget(per)

        self.akun = PilihanAkun(jenis)
        v.addWidget(self.akun)

        v.addWidget(QLabel("API Key baru"))
        self.inp_key = QLineEdit()
        v.addWidget(self.inp_key)

        v.addWidget(QLabel("API Secret baru"))
        self.inp_secret = QLineEdit()
        self.inp_secret.setEchoMode(QLineEdit.Password)
        v.addWidget(self.inp_secret)

        catatan = QLabel(
            f"<span style='color:{TEKS_REDUP}'>Gunakan kunci dengan izin "
            f"<b>Trade saja</b>. Kunci ber-izin penarikan dana akan ditolak.</span>"
        )
        catatan.setWordWrap(True)
        catatan.setTextFormat(Qt.RichText)
        v.addWidget(catatan)

        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        self.lbl.setTextFormat(Qt.RichText)
        v.addWidget(self.lbl)

        baris = QHBoxLayout()
        self.btn_hapus = QPushButton("Hapus kunci tersimpan")
        self.btn_hapus.setObjectName("bahaya")
        self.btn_hapus.clicked.connect(self._hapus)
        self.btn_hapus.setEnabled(bool(last4))
        baris.addWidget(self.btn_hapus)
        baris.addStretch()

        btn_tutup = QPushButton("Tutup")
        btn_tutup.clicked.connect(self.reject)
        baris.addWidget(btn_tutup)

        self.btn_simpan = QPushButton("Uji && Simpan")
        self.btn_simpan.setObjectName("utama")
        self.btn_simpan.clicked.connect(self._simpan)
        baris.addWidget(self.btn_simpan)
        v.addLayout(baris)

    # ── aksi ─────────────────────────────────────────────────────────
    def _simpan(self) -> None:
        k = self.inp_key.text().strip()
        s = self.inp_secret.text().strip()
        if not k or not s:
            self._pesan("Isi API key dan secret terlebih dahulu.", MERAH)
            return
        self._jenis_uji = self.akun.jenis()      # pilihan dikunci selama pemeriksaan
        lama = keystore.jenis_aktif()
        if lama and lama != self._jenis_uji and QMessageBox.question(
            self, "Pindah akun",
            f"Pindah dari {keystore.NAMA_AKUN[lama]} ke {keystore.NAMA_AKUN[self._jenis_uji]}?\n\n"
            "Setelah pindah, bot TIDAK lagi menjaga posisi di akun lama. "
            "Tutup dulu semua posisi di akun lama lewat Bybit.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.akun.setEnabled(False)
        self.btn_simpan.setEnabled(False)
        self._pesan("Menghubungi Bybit dan memeriksa izin kunci…", BIRU)
        self._pekerja = _Pekerja(k, s, self._jenis_uji)
        self._pekerja.selesai.connect(self._hasil)
        self._pekerja.start()

    def _hasil(self, h) -> None:
        self.akun.setEnabled(True)
        self.btn_simpan.setEnabled(True)

        # Pemeriksaan yang SAMA dengan wizard. Jalur ganti-kunci bukan
        # pintu belakang.
        if not h.aman_disimpan:
            self._pesan(h.pesan.replace("\n", "<br>"), MERAH)
            return
        jenis = self._jenis_uji
        try:
            keystore.simpan_kredensial(
                self.inp_key.text().strip(), self.inp_secret.text().strip(), jenis
            )
        except keystore.KeystoreError as e:
            self._pesan(str(e), MERAH)
            return
        if jenis in keystore.JENIS_UANG_ASLI:
            try:                                   # kunci asli baru = persetujuan uang sungguhan diminta ulang
                from .botctl import BotController
                BotController.__new__(BotController).cabut_uang_asli()
            except Exception:
                pass

        self.inp_secret.clear()
        self.inp_key.clear()
        self.berubah.emit()
        catatan = ("<br>Hentikan lalu jalankan bot lagi agar kunci baru dipakai."
                   if self._bot_berjalan else "")
        self._pesan(f"<b>Kunci baru tersimpan.</b>{catatan}", HIJAU)

    def _hapus(self) -> None:
        if QMessageBox.question(
            self, "Hapus kunci",
            "Hapus kunci API tersimpan?\n\n"
            "Bot tidak akan bisa dijalankan sampai Anda memasukkan kunci "
            "baru. Posisi yang sudah terbuka di bursa TIDAK ikut tertutup.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        keystore.hapus_kredensial()
        self.btn_hapus.setEnabled(False)
        self.berubah.emit()
        self._pesan("Kunci dihapus dari Credential Manager.", KUNING)

    def _pesan(self, teks: str, warna: str) -> None:
        self.lbl.setText(f"<span style='color:{warna}'>{teks}</span>")
