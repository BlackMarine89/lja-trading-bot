"""
Wizard pemasangan pertama.

TIGA LANGKAH
════════════════════════════════════════════════════════════════════════
 1. Pengungkapan risiko — pembeli harus membacanya sebelum apa pun.
 2. Masukkan API key    — divalidasi, ditolak kalau punya izin withdraw.
 3. Mulai mode paper    — live terkunci sampai syarat terpenuhi.

KENAPA LANGKAH 1 BUKAN SEKADAR FORMALITAS
────────────────────────────────────────────────────────────────────────
Isinya bahasa biasa, bukan paragraf hukum yang dilewati orang.
Pembeli berhak tahu bahwa strategi bawaan belum terbukti menguntungkan
dan belum tervalidasi dengan uang sungguhan.

Menaruh ini di depan mengurangi pembeli yang salah paham, dan itu
melindungi kedua pihak. Layar yang menyembunyikannya akan tetap ketahuan
— cuma nanti, saat orang sudah rugi.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from . import bybit_check, keystore
from .pilihan_akun import PilihanAkun
from .theme import BIRU, KUNING, MERAH, TEKS_REDUP


class _PekerjaValidasi(QThread):
    """Validasi di thread terpisah supaya UI tidak membeku."""

    selesai = Signal(object)

    def __init__(self, key: str, secret: str, jenis: str = "demo"):
        super().__init__()
        self._key, self._secret, self._jenis = key, secret, jenis

    def run(self) -> None:
        try:
            self.selesai.emit(bybit_check.validate(
                self._key, self._secret, demo=self._jenis == "demo", indonesia=self._jenis == "indonesia"))
        except Exception as e:
            h = bybit_check.HasilValidasi(pesan=f"Kesalahan tak terduga: {e}")
            self.selesai.emit(h)


def _kartu() -> QFrame:
    f = QFrame()
    f.setObjectName("kartu")
    return f


class OnboardingWizard(QWidget):
    selesai = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("LJA Trading Bot — Pemasangan")
        self.resize(720, 640)
        self._pekerja: _PekerjaValidasi | None = None

        self.tumpuk = QStackedWidget()
        self.tumpuk.addWidget(self._halaman_risiko())
        self.tumpuk.addWidget(self._halaman_kunci())

        tata = QVBoxLayout(self)
        tata.setContentsMargins(28, 28, 28, 28)
        tata.addWidget(self.tumpuk)

    # ── halaman 1: risiko ────────────────────────────────────────────
    def _halaman_risiko(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(16)

        judul = QLabel("Sebelum Anda mulai")
        judul.setObjectName("judul")
        v.addWidget(judul)

        kartu = _kartu()
        kv = QVBoxLayout(kartu)
        kv.setContentsMargins(20, 20, 20, 20)
        kv.setSpacing(12)

        isi = QLabel(
            "<p style='line-height:1.6'>"
            "<b>Perangkat lunak ini memperdagangkan uang sungguhan dan bisa "
            "menyebabkan kerugian, termasuk kerugian total.</b></p>"

            "<p style='line-height:1.6'>Yang perlu Anda ketahui sebelum "
            "memakainya:</p>"

            "<ul style='line-height:1.7'>"
            "<li><b>Strategi bawaan belum terbukti menguntungkan.</b> "
            "Perlakukan sebagai contoh; uji dan sesuaikan sendiri.</li>"

            "<li><b>Belum tervalidasi dengan uang sungguhan.</b> Mode simulasi "
            "tidak mencerminkan seluruh kondisi pasar nyata.</li>"

            "<li><b>Hasil bergantung pada pasar dan setelan.</b> Aturan yang "
            "sama bisa memberi hasil sangat berbeda, termasuk kerugian.</li>"
            "</ul>"

            "<p style='line-height:1.6'>Gunakan hanya dana yang Anda siap "
            "kehilangan sepenuhnya. Ini bukan nasihat keuangan.</p>"
        )
        isi.setWordWrap(True)
        isi.setTextFormat(Qt.RichText)
        kv.addWidget(isi)
        v.addWidget(kartu)

        self.cek_paham = QCheckBox(
            "Saya sudah membaca dan memahami hal di atas, dan saya hanya akan "
            "menggunakan dana yang siap saya kehilangan."
        )
        self.cek_paham.setStyleSheet("padding:8px;")
        self.cek_paham.stateChanged.connect(
            lambda: self.btn_lanjut.setEnabled(self.cek_paham.isChecked())
        )
        v.addWidget(self.cek_paham)

        self.btn_lanjut = QPushButton("Lanjutkan")
        self.btn_lanjut.setObjectName("utama")
        self.btn_lanjut.setEnabled(False)
        self.btn_lanjut.clicked.connect(lambda: self.tumpuk.setCurrentIndex(1))
        v.addWidget(self.btn_lanjut)
        v.addStretch()
        return w

    # ── halaman 2: kunci API ─────────────────────────────────────────
    def _halaman_kunci(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(14)

        judul = QLabel("Hubungkan akun Bybit Anda")
        judul.setObjectName("judul")
        v.addWidget(judul)

        panduan = QLabel(
            "Di Bybit: <b>Profil → API → Buat Kunci Baru</b>.<br>"
            f"<span style='color:{KUNING}'><b>Centang 'Trade' saja. "
            "JANGAN centang 'Withdraw'.</b></span><br>"
            f"<span style='color:{TEKS_REDUP}'>Kunci dengan izin penarikan akan "
            "ditolak — bot tidak membutuhkannya, dan kalau kunci itu bocor "
            "saldo Anda bisa dikuras.</span>"
        )
        panduan.setWordWrap(True)
        panduan.setTextFormat(Qt.RichText)
        v.addWidget(panduan)

        kartu = _kartu()
        kv = QVBoxLayout(kartu)
        kv.setContentsMargins(20, 20, 20, 20)
        kv.setSpacing(10)

        # 10 Nov 2026: kunci akun demo Bybit dibuat di Demo Trading dan hanya berlaku di server demo.
        self.akun = PilihanAkun()
        kv.addWidget(self.akun)

        kv.addWidget(QLabel("API Key"))
        self.inp_key = QLineEdit()
        self.inp_key.setPlaceholderText("mis. xxxxxxxxxxxxxxxxxx")
        kv.addWidget(self.inp_key)

        kv.addWidget(QLabel("API Secret"))
        self.inp_secret = QLineEdit()
        self.inp_secret.setEchoMode(QLineEdit.Password)
        self.inp_secret.setPlaceholderText("disembunyikan")
        kv.addWidget(self.inp_secret)

        catatan = QLabel(
            f"<span style='color:{TEKS_REDUP}'>Kunci disimpan di Windows "
            "Credential Manager, terenkripsi oleh sistem operasi. Kunci tidak "
            "pernah ditulis ke file teks biasa dan tidak pernah dikirim ke "
            "mana pun selain Bybit.</span>"
        )
        catatan.setWordWrap(True)
        catatan.setTextFormat(Qt.RichText)
        kv.addWidget(catatan)
        v.addWidget(kartu)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setTextFormat(Qt.RichText)
        v.addWidget(self.lbl_status)

        baris = QHBoxLayout()
        btn_kembali = QPushButton("Kembali")
        btn_kembali.clicked.connect(lambda: self.tumpuk.setCurrentIndex(0))
        baris.addWidget(btn_kembali)
        baris.addStretch()
        self.btn_uji = QPushButton("Uji && Simpan")
        self.btn_uji.setObjectName("utama")
        self.btn_uji.clicked.connect(self._uji)
        baris.addWidget(self.btn_uji)
        v.addLayout(baris)
        v.addStretch()
        return w

    # ── validasi ─────────────────────────────────────────────────────
    def _uji(self) -> None:
        key = self.inp_key.text().strip()
        secret = self.inp_secret.text().strip()
        if not key or not secret:
            self._pesan("Isi API key dan secret terlebih dahulu.", MERAH)
            return
        self._jenis_uji = self.akun.jenis()      # pilihan dikunci selama pemeriksaan
        self.akun.setEnabled(False)
        self.btn_uji.setEnabled(False)
        self._pesan("Menghubungi Bybit dan memeriksa izin kunci…", BIRU)

        self._pekerja = _PekerjaValidasi(key, secret, self._jenis_uji)
        self._pekerja.selesai.connect(self._hasil)
        self._pekerja.start()

    def _hasil(self, h) -> None:
        self.akun.setEnabled(True)
        self.btn_uji.setEnabled(True)

        # Hanya `aman_disimpan` yang membuka jalan — bukan `ok` saja.
        # Kunci yang valid TAPI punya izin withdraw tetap ditolak.
        if not h.aman_disimpan:
            self._pesan(h.pesan.replace("\n", "<br>"), MERAH)
            return

        try:
            keystore.simpan_kredensial(
                self.inp_key.text().strip(), self.inp_secret.text().strip(),
                self._jenis_uji,
            )
        except keystore.KeystoreError as e:
            self._pesan(str(e), MERAH)
            return

        if self._jenis_uji in keystore.JENIS_UANG_ASLI:
            try:                                   # kunci asli baru = persetujuan uang sungguhan diminta ulang
                from .botctl import BotController
                BotController.__new__(BotController).cabut_uang_asli()
            except Exception:
                pass

        # Bersihkan dari widget supaya tidak tertinggal di memori UI.
        self.inp_secret.clear()
        saldo = (f" Saldo terbaca: {h.saldo_usdt:,.2f} USDT."
                 if h.saldo_usdt is not None else "")
        self._pesan(
            f"<b>Tersimpan.</b> {h.pesan}{saldo}<br>"
            "Bot akan mulai dalam <b>mode simulasi</b>.", "#3fb950"
        )
        self.selesai.emit()

    def _pesan(self, teks: str, warna: str) -> None:
        self.lbl_status.setText(f"<span style='color:{warna}'>{teks}</span>")
