"""
Jendela utama — pengganti native untuk dashboard HTML.

YANG DITAMPILKAN, DAN YANG SENGAJA TIDAK
════════════════════════════════════════════════════════════════════════
Dashboard pengembang punya 24 panel karena dipakai membedah bot. Produk
untuk pembeli hanya menampilkan yang bisa mereka pakai mengambil
keputusan: kondisi, uang, posisi, riwayat, log.

Panel diagnostik (hermes brain, shadow lane, hypothesis mill, gate
experiment) sengaja tidak dibawa. Bukan untuk menyembunyikan — tapi
karena angka yang tidak bisa ditindaklanjuti hanya menciptakan ilusi
pemahaman, dan pembeli akan menafsirkannya salah.

ATURAN TAMPILAN
────────────────────────────────────────────────────────────────────────
 * Data tidak ada -> "—", tidak pernah "0,00".
 * Profit factor tanpa kerugian -> "—", bukan "∞". Menampilkan tak
   hingga memberi kesan sistem sempurna; artinya cuma "belum pernah
   rugi", dan itu sementara.
 * Banner mode selalu terlihat. Pembeli tidak boleh sampai salah kira
   sedang simulasi padahal live, atau sebaliknya.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    _HAS_WEBENGINE = True
except ImportError:
    _HAS_WEBENGINE = False

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    # QWebEngineView imported separately below
    QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMenuBar,
    QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from .botctl import MIN_JAM_PAPER, MIN_TRADE_PAPER, BotController
from .datafeed import DataFeed, fmt
from .theme import BIRU, HIJAU, KUNING, MERAH, TEKS_REDUP, warna_pnl

INTERVAL_MS = 3000


class KartuAngka(QFrame):
    def __init__(self, judul: str):
        super().__init__()
        self.setObjectName("kartu")
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(4)
        lbl = QLabel(judul)
        lbl.setObjectName("subjudul")
        v.addWidget(lbl)
        self.nilai = QLabel("—")
        self.nilai.setObjectName("angka")
        v.addWidget(self.nilai)

    def set(self, teks: str, warna: str | None = None) -> None:
        self.nilai.setText(teks)
        self.nilai.setStyleSheet(f"color:{warna};" if warna else "")


class MainWindow(QWidget):
    def __init__(self, repo_dir: str):
        super().__init__()
        self.setWindowTitle("LJA Trading Bot")
        self.resize(1180, 780)

        # _hermes_patch_gui1 (9 Okt 2026): _segarkan_brain() memakai self._repo
        # tapi atribut itu TIDAK PERNAH di-set -> AttributeError tiap 3 detik
        # -> ditelan 'except: pass' -> 5 tab (Brain/Memory/Exit/Perf/Risk)
        # menampilkan placeholder selamanya.
        self._repo = str(repo_dir)
        self.ctl = BotController(repo_dir)
        self.feed = DataFeed(repo_dir)
        self.mode = "paper"
        try:                                                           # 21 Okt 2026: live sudah dibuka & .env TRADING_MODE=live -> mulai dalam mode live
            from .datafeed import baca_env
            if self.ctl.status_gerbang().live_terbuka and baca_env(Path(repo_dir)).get("TRADING_MODE", "").lower() == "live":
                self.mode = "live"
        except Exception:
            pass
        self._detik_terakhir = None
        # Untuk mendeteksi bot yang mati sendiri setelah ditekan Mulai.
        self._sudah_lapor_mati = False

        akar = QVBoxLayout(self)
        akar.setContentsMargins(0, 0, 0, 0)
        akar.setSpacing(0)
        akar.addWidget(self._menu())

        isi = QWidget()
        akar.addWidget(isi, 1)
        akar = QVBoxLayout(isi)
        akar.setContentsMargins(20, 14, 20, 20)
        akar.setSpacing(14)
        akar.addWidget(self._bilah_atas())
        akar.addWidget(self._banner_mode())
        akar.addLayout(self._kartu())
        akar.addWidget(self._tab(), 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._segarkan)
        self.timer.start(INTERVAL_MS)
        self._segarkan()

    # ── menu ─────────────────────────────────────────────────────────
    def _menu(self) -> QMenuBar:
        """
        Bilah menu.

        Yang paling penting di sini: **Ganti API Key**. Tanpa itu,
        pengguna yang salah ketik satu karakter harus uninstall — dan
        kunci Bybit juga kedaluwarsa (umumnya 90 hari), jadi tanpa jalur
        ini SETIAP pengguna pasti buntu, cepat atau lambat.
        """
        bar = QMenuBar()

        m_berkas = bar.addMenu("&Berkas")
        a_folder = m_berkas.addAction("Buka folder data…")
        a_folder.triggered.connect(self._buka_folder_data)
        m_berkas.addSeparator()
        a_keluar = m_berkas.addAction("Keluar")
        a_keluar.triggered.connect(self.close)

        m_set = bar.addMenu("&Pengaturan")
        a_api = m_set.addAction("Ganti API Key…")
        a_api.triggered.connect(self._dialog_api)
        a_cap = m_set.addAction("Modal Simulasi…")
        a_cap.triggered.connect(self._dialog_capital)
        a_ai = m_set.addAction("Pengaturan AI…")
        a_ai.triggered.connect(self._dialog_ai)

        m_bantuan = bar.addMenu("Ban&tuan")
        a_diag = m_bantuan.addAction("Jalankan diagnostik…")
        a_diag.triggered.connect(self._diagnostik)
        m_bantuan.addSeparator()
        a_tentang = m_bantuan.addAction("Tentang")
        a_tentang.triggered.connect(self._tentang)
        return bar

    def _dialog_api(self) -> None:
        from .dialog_api import DialogApi

        d = DialogApi(self, bot_berjalan=self.ctl.berjalan())
        d.berubah.connect(self._segarkan)
        d.exec()

    def _dialog_ai(self) -> None:
        from .dialog_ai import DialogAI

        DialogAI(self, bot_berjalan=self.ctl.berjalan()).exec()

    def _dialog_capital(self) -> None:
        from .dialog_capital import DialogCapital

        d = DialogCapital(self, ctl=self.ctl)
        d.berubah.connect(self._segarkan)
        d.exec()

    def _buka_folder_data(self) -> None:
        import subprocess

        folder = self.feed.repo / "data"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(folder))       # noqa: S606
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as e:
            QMessageBox.information(self, "Folder data", f"{folder}\n\n({e})")

    def _diagnostik(self) -> None:
        import subprocess

        try:
            hasil = subprocess.run(
                [sys.executable, "--periksa"] if getattr(sys, "frozen", False)
                else [sys.executable, str(self.feed.repo / "produk" / "periksa_windows.py")],
                capture_output=True, text=True, timeout=120,
            )
            keluaran = (hasil.stdout or "") + (hasil.stderr or "")
        except Exception as e:
            keluaran = f"Diagnostik gagal dijalankan: {e}"

        kotak = QMessageBox(self)
        kotak.setWindowTitle("Diagnostik")
        kotak.setText("Hasil pemeriksaan kesiapan:")
        kotak.setDetailedText(keluaran or "(tidak ada keluaran)")
        kotak.exec()

    def _tutup_posisi(self, pair: str) -> None:
        """Minta bot menutup satu posisi; bot yang mengeksekusi karena posisi hidup di memorinya."""
        if QMessageBox.question(
            self, "Tutup posisi",
            f"Tutup posisi <b>{pair}</b> sekarang pada harga pasar?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        ok, pesan = self.ctl.minta_tutup(pair)
        (QMessageBox.information if ok else QMessageBox.warning)(self, "Tutup posisi", pesan)

    def _tentang(self) -> None:
        QMessageBox.about(
            self, "Tentang",
            "<b>LJA Trading Bot</b><br><br>"
            "Perangkat lunak perdagangan otomatis.<br><br>"
            "<span style='color:#d29922'>Perdagangan berisiko dan dapat "
            "menyebabkan kerugian hingga seluruh modal. Belum ada strategi "
            "yang terbukti menguntungkan secara statistik, dan perangkat "
            "lunak ini belum tervalidasi dengan uang sungguhan.<br><br>"
            "Bukan nasihat keuangan.</span>"
        )

    # ── bagian atas ──────────────────────────────────────────────────
    def _logo_pixmap(self):
        """Muat logo bila tersedia; kembalikan QPixmap atau None."""
        from PySide6.QtGui import QPixmap

        kandidat = [
            self.feed.repo / "produk" / "assets" / "logo_256.png",
            self.feed.repo / "produk" / "assets" / "logo.png",
            Path(getattr(sys, "_MEIPASS", ".")) / "produk" / "assets" / "logo_256.png",
        ]
        for p in kandidat:
            if p.exists():
                pm = QPixmap(str(p))
                if not pm.isNull():
                    return pm.scaledToHeight(40, Qt.SmoothTransformation)
        return None

    def _bilah_atas(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)

        judul = QLabel("LJA Trading Bot")
        judul.setObjectName("judul")
        h.addWidget(judul)

        self.lbl_kondisi = QLabel("—")
        self.lbl_kondisi.setObjectName("subjudul")
        h.addWidget(self.lbl_kondisi)
        h.addStretch()

        self.btn_mulai = QPushButton("Mulai Bot")
        self.btn_mulai.setObjectName("utama")
        self.btn_mulai.clicked.connect(self._mulai)
        h.addWidget(self.btn_mulai)

        self.btn_henti = QPushButton("Hentikan")
        self.btn_henti.setObjectName("bahaya")
        self.btn_henti.clicked.connect(self._henti)
        self.btn_henti.setEnabled(False)
        h.addWidget(self.btn_henti)

        # 24 Okt 2026 (Pemilik): tombol Restart + status berhasil/gagal (tanpa membekukan jendela)
        self.btn_restart = QPushButton("Restart Bot")
        self.btn_restart.setToolTip("Hentikan bot dengan aman lalu nyalakan lagi dengan mode yang sama; "
                                    "berhasil bila heartbeat baru dan pemulihan posisi selesai")
        self.btn_restart.clicked.connect(self._restart)
        h.addWidget(self.btn_restart)
        self.lbl_restart = QLabel("")
        self.lbl_restart.setObjectName("subjudul")
        self.lbl_restart.setTextFormat(Qt.RichText)
        h.addWidget(self.lbl_restart)
        return w

    def _banner_mode(self) -> QWidget:
        self.banner = QFrame()
        self.banner.setObjectName("kartu")
        h = QHBoxLayout(self.banner)
        h.setContentsMargins(16, 10, 16, 10)

        self.lbl_mode = QLabel()
        self.lbl_mode.setWordWrap(True)
        self.lbl_mode.setTextFormat(Qt.RichText)
        h.addWidget(self.lbl_mode, 1)

        self.btn_live = QPushButton("Buka Mode Live")
        self.btn_live.clicked.connect(self._buka_live)
        h.addWidget(self.btn_live)
        return self.banner

    def _kartu(self) -> QGridLayout:
        g = QGridLayout()
        g.setSpacing(12)
        self.k_ekuitas = KartuAngka("Ekuitas")
        self.k_pnl = KartuAngka("Laba / Rugi")
        self.k_wr = KartuAngka("Tingkat menang")
        self.k_pf = KartuAngka("Profit factor")
        self.k_posisi = KartuAngka("Posisi terbuka")
        for i, k in enumerate(
            (self.k_ekuitas, self.k_pnl, self.k_wr, self.k_pf, self.k_posisi)
        ):
            g.addWidget(k, 0, i)
        return g

    def _tab(self) -> QTabWidget:
        tab = QTabWidget()

        self.tbl_posisi = QTableWidget(0, 7)
        self.tbl_posisi.setHorizontalHeaderLabels(
            ["Pair", "Jumlah", "Harga masuk", "Stop loss", "Take profit",
             "Umur", "Aksi"]
        )
        self._rapikan(self.tbl_posisi)
        # Dashboard web view tab
        if _HAS_WEBENGINE:
            self.web_dashboard = QWebEngineView()
            self.web_dashboard.setUrl(QUrl("http://localhost:8600/"))
            tab.addTab(self.web_dashboard, "📊 Dashboard")

        tab.addTab(self.tbl_posisi, "Posisi Terbuka")

        self.tbl_trade = QTableWidget(0, 5)
        self.tbl_trade.setHorizontalHeaderLabels(
            ["Waktu", "Pair", "Laba/Rugi", "Persen", "Alasan keluar"]
        )
        self._rapikan(self.tbl_trade)
        tab.addTab(self.tbl_trade, "Riwayat Transaksi")

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        tab.addTab(self.log, "Log")

        # Brain tab
        self.brain_log = QPlainTextEdit()
        self.brain_log.setReadOnly(True)
        self.brain_log.setMaximumBlockCount(2000)
        self.brain_log.setPlainText("⏳ Brain data akan muncul setelah bot mulai trading...")
        tab.addTab(self.brain_log, "🧠 Brain")

        # Memory tab
        self.memory_log = QPlainTextEdit()
        self.memory_log.setReadOnly(True)
        self.memory_log.setMaximumBlockCount(2000)
        self.memory_log.setPlainText("⏳ Memory data akan muncul setelah bot menutup posisi...")
        tab.addTab(self.memory_log, "📖 Memory")

        # Exit Analytics tab
        self.tbl_exit = QTableWidget(0, 6)
        self.tbl_exit.setHorizontalHeaderLabels(
            ["Pair", "Alasan", "PnL%", "Peak%", "Hold", "Waktu"]
        )
        self._rapikan(self.tbl_exit)
        self.tbl_exit.setRowCount(1)
        self.tbl_exit.setItem(0, 0, QTableWidgetItem("Belum ada data"))
        self.tbl_exit.setItem(0, 1, QTableWidgetItem("Bot belum trading"))
        tab.addTab(self.tbl_exit, "📊 Exit Analytics")

        # Performance tab
        self.perf_log = QPlainTextEdit()
        self.perf_log.setReadOnly(True)
        self.perf_log.setMaximumBlockCount(2000)
        self.perf_log.setPlainText("⏳ Performance data akan muncul setelah ada trade...")
        tab.addTab(self.perf_log, "📈 Performance")

        # Risk tab
        self.risk_log = QPlainTextEdit()
        self.risk_log.setReadOnly(True)
        self.risk_log.setMaximumBlockCount(2000)
        self.risk_log.setPlainText("⏳ Risk data akan muncul setelah bot berjalan...")
        tab.addTab(self.risk_log, "🛡️ Risk")

        return tab

    @staticmethod
    def _rapikan(t: QTableWidget) -> None:
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setSelectionBehavior(QTableWidget.SelectRows)
        t.setAlternatingRowColors(False)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)

    # ── aksi ─────────────────────────────────────────────────────────
    def _mulai(self) -> None:
        from . import ai_setelan

        if not ai_setelan.baca()["pilihan"]:          # pertama kali: pengguna memilih sendiri tanpa AI atau dengan AI
            self._dialog_ai()
            if not ai_setelan.baca()["pilihan"]:
                return
        if self.mode == "live" and not self._konfirmasi_uang_asli():
            return
        if self.mode == "paper" and self.ctl.sesi_terakhir_live():
            kotak = QMessageBox(self)
            kotak.setIcon(QMessageBox.Warning)
            kotak.setWindowTitle("Terakhir memakai mode live")
            kotak.setText("Bot terakhir dijalankan dalam mode LIVE. Dalam mode simulasi, posisi live yang masih "
                          "terbuka di Bybit TIDAK dikelola bot.\n\nMode mana yang ingin dijalankan?")
            b_live = kotak.addButton("Lanjutkan live", QMessageBox.AcceptRole)
            b_sim = kotak.addButton("Simulasi saja", QMessageBox.DestructiveRole)
            kotak.setDefaultButton(kotak.addButton("Batal", QMessageBox.RejectRole))
            kotak.exec()
            if kotak.clickedButton() is b_live:
                self._buka_live()
                if self.mode != "live":
                    return
            elif kotak.clickedButton() is not b_sim:
                return
        ok, pesan = self.ctl.start(self.mode)
        if not ok:
            QMessageBox.warning(self, "Tidak bisa memulai", pesan)
            return
        self.ctl.tandai_sesi(self.mode)
        self.log.appendPlainText(f"[GUI] Pengambil keputusan: {ai_setelan.nama_pilihan()}")
        self._detik_terakhir = None
        self._sudah_lapor_mati = False
        self.log.appendPlainText(f"[GUI] {pesan}")
        self._perbarui_tombol()

    # ── restart bertahap (24 Okt 2026) ──────────────────────────────
    _RESTART_BATAS_S = 180

    def _restart(self) -> None:
        import threading
        import time

        if getattr(self, "_rs", None) and self._rs.get("fase") not in ("selesai", "gagal"):
            return
        if not self.ctl.berjalan():
            try:
                from .botctl import ada_bot_lain
                if ada_bot_lain():
                    self._rs_tampil("gagal", "bot dijalankan dari jendela/proses lain — tutup lewat Task Manager dulu")
                    return
            except Exception:
                pass
        if QMessageBox.question(
            self, "Restart bot",
            "Restart bot sekarang? Bot dihentikan dengan aman (posisi tetap di bursa) lalu dinyalakan lagi "
            f"dalam mode {self.mode.upper()}.",
        ) != QMessageBox.Yes:
            return
        self._rs = {"fase": "menghentikan", "t0": time.time(), "pesan": ""}
        self.btn_restart.setEnabled(False)
        self._rs_tampil("proses", "1/3 menghentikan bot…")
        self.log.appendPlainText("[GUI] Restart: menghentikan bot…")

        def _stop():
            try:
                ok, pesan = self.ctl.stop()
            except Exception as e:                                   # noqa: BLE001
                ok, pesan = False, f"gagal menghentikan: {e}"
            self._rs.update(fase="berhenti" if ok else "gagal", pesan=pesan)
        threading.Thread(target=_stop, name="restart_stop", daemon=True).start()
        self._rs_timer = QTimer(self)
        self._rs_timer.timeout.connect(self._restart_cek)
        self._rs_timer.start(1500)

    def _muat_ulang_dashboard(self, tunda_ms: int = 0) -> None:
        """Muat ulang tab Dashboard (server dashboard dijalankan ulang bersama bot)."""
        w = getattr(self, "web_dashboard", None)
        if w is not None:
            QTimer.singleShot(int(tunda_ms), w.reload)

    def _rs_tampil(self, jenis: str, teks: str) -> None:
        warna = {"proses": KUNING, "berhasil": HIJAU, "gagal": MERAH}.get(jenis, TEKS_REDUP)
        tanda = {"proses": "⏳", "berhasil": "✓", "gagal": "✗"}.get(jenis, "")
        self.lbl_restart.setText(f"<span style='color:{warna}'>{tanda} {teks}</span>")

    def _restart_cek(self) -> None:
        import json
        import time

        rs = self._rs
        umur = time.time() - rs["t0"]
        try:
            if rs["fase"] == "gagal":
                raise RuntimeError(rs.get("pesan") or "gagal")
            if rs["fase"] == "berhenti":
                self.log.appendPlainText(f"[GUI] Restart: {rs.get('pesan')}")
                time.sleep(2)                                         # beri waktu kunci runtime dilepas
                ok, pesan = self.ctl.start(self.mode)
                if not ok:
                    raise RuntimeError(pesan)
                self.ctl.tandai_sesi(self.mode)
                rs.update(fase="memulihkan", t_start=time.time())
                self._detik_terakhir = None
                self._sudah_lapor_mati = False
                self.log.appendPlainText(f"[GUI] Restart: {pesan}")
                self._muat_ulang_dashboard(6000)                      # 1 Nov 2026: dashboard ikut di-restart -> muat ulang tampilannya
                self._rs_tampil("proses", "2/3 bot & dashboard dinyalakan, menunggu pemulihan posisi…")
                self._perbarui_tombol()
                return
            if rs["fase"] == "memulihkan":
                if self.ctl.kode_keluar is not None and not self.ctl.berjalan():
                    raise RuntimeError(self.ctl.pesan_berhenti() or f"bot berhenti (kode {self.ctl.kode_keluar})")
                hb_baru, pulih = False, False
                try:
                    hb = json.loads((self.feed.repo / "data" / "live" / "heartbeat.json").read_text(encoding="utf-8"))
                    hb_baru = float(hb.get("updated_at") or 0) > rs["t_start"]
                except Exception:
                    pass
                try:
                    p = self.feed.repo / "logs" / "trading_bot.log"
                    with open(p, "rb") as f:
                        f.seek(max(0, p.stat().st_size - 400_000))
                        ekor = f.read().decode("utf-8", errors="replace")
                    jam = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rs["t_start"]))
                    pulih = any(ln[:19] >= jam and "[RECOVERY] Complete" in ln for ln in ekor.splitlines())
                except Exception:
                    pass
                self._rs_tampil("proses", f"3/3 memeriksa: heartbeat {'✓' if hb_baru else '…'} · pemulihan {'✓' if pulih else '…'} ({int(umur)} dtk)")
                if hb_baru and pulih:
                    rs["fase"] = "selesai"
                    self._rs_timer.stop()
                    self.btn_restart.setEnabled(True)
                    self._muat_ulang_dashboard(0)
                    self._rs_tampil("berhasil", f"Restart berhasil {time.strftime('%H:%M')} ({int(umur)} dtk) — bot & dashboard")
                    self.log.appendPlainText("[GUI] Restart berhasil: heartbeat baru & pemulihan posisi selesai.")
                    return
            if umur > self._RESTART_BATAS_S:
                raise RuntimeError(f"melewati {self._RESTART_BATAS_S} dtk tanpa tanda bot pulih — periksa tab Log")
        except Exception as e:                                       # noqa: BLE001
            rs["fase"] = "gagal"
            self._rs_timer.stop()
            self.btn_restart.setEnabled(True)
            self._rs_tampil("gagal", f"Restart gagal: {str(e)[:120]}")
            self.log.appendPlainText(f"[GUI] Restart GAGAL: {e}")
            self._perbarui_tombol()

    def _henti(self) -> None:
        if QMessageBox.question(
            self, "Hentikan bot",
            "Hentikan bot? Posisi yang terbuka akan tetap terbuka di bursa "
            "dan tidak lagi dikelola sampai bot dijalankan kembali.",
        ) != QMessageBox.Yes:
            return
        ok, pesan = self.ctl.stop()
        self.log.appendPlainText(f"[GUI] {pesan}")
        self._perbarui_tombol()

    def _konfirmasi_uang_asli(self) -> bool:
        """Akun asli: pengguna harus mengetik frasa persis sebelum bot memakai uang sungguhan. Akun demo tidak perlu."""
        from .datafeed import akun_demo
        if akun_demo(self.feed.repo) or self.ctl.uang_asli_disetujui():
            return True
        from PySide6.QtWidgets import QInputDialog
        teks, ok = QInputDialog.getText(
            self, "Konfirmasi uang sungguhan",
            "Akun yang dipilih adalah akun ASLI. Bot akan membuka posisi dengan uang sungguhan.\n\n"
            "Ketik  UANG ASLI  untuk menyetujui:")
        if ok and teks.strip().upper() == "UANG ASLI":
            self.ctl.setujui_uang_asli()
            return True
        QMessageBox.information(self, "Uang sungguhan", "Tidak disetujui. Bot tetap tidak memakai uang sungguhan.")
        return False

    def _buka_live(self) -> None:
        st = self.ctl.status_gerbang()
        if not st.syarat_terpenuhi:
            QMessageBox.information(self, "Mode live masih terkunci", st.alasan())
            return
        if QMessageBox.warning(
            self, "Beralih ke uang sungguhan",
            "Mulai sekarang bot akan memperdagangkan UANG SUNGGUHAN di akun "
            "Bybit Anda.\n\n"
            "Perlu diingat: bot ini belum tervalidasi dengan uang sungguhan, "
            "dan belum ada edge yang terbukti secara statistik.\n\n"
            "Gunakan hanya dana yang siap Anda kehilangan sepenuhnya.\n\n"
            "Lanjutkan?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        ok, pesan = self.ctl.buka_live()
        if ok and not self._konfirmasi_uang_asli():
            return
        if ok:
            self.mode = "live"
        if ok and self.ctl.berjalan():
            pesan += "\n\nBot masih berjalan dalam mode simulasi. Klik Restart Bot untuk memakai mode live."
        QMessageBox.information(self, "Mode live", pesan)
        self._segarkan()

    def _perbarui_tombol(self) -> None:
        from . import keystore

        jalan = self.ctl.berjalan()
        # Tanpa kunci, "Mulai Bot" hanya akan gagal. Lebih jujur
        # menonaktifkannya dan menyebutkan alasannya di tooltip daripada
        # membiarkan pengguna menekan tombol yang pasti gagal.
        try:
            punya_kunci = keystore.ada_kredensial()
            pesan_kunci = (
                "" if punya_kunci
                else "Belum ada API key. Menu Pengaturan → Ganti API Key."
            )
        except Exception as e:
            # Percobaan membaca Credential Manager bisa gagal (dipanggil
            # dari proses latar, kebijakan sistem, atau Windows tanpa
            # credential store). Kegagalan membaca TIDAK boleh mematikan
            # tombol: botctl.start() sendiri yang akan melaporkan alasan
            # sebenarnya, dengan pesan yang jauh lebih berguna.
            punya_kunci = True
            pesan_kunci = f"Peringatan: gagal membaca kredensial ({e})."

        self.btn_mulai.setEnabled(not jalan)
        self.btn_mulai.setToolTip(pesan_kunci)
        self.btn_henti.setEnabled(jalan)

    # ── penyegaran berkala ───────────────────────────────────────────
    def _segarkan(self) -> None:
        import time

        # Akumulasi jam paper hanya saat bot BENAR-BENAR berjalan.
        sekarang = time.time()
        if self.ctl.berjalan() and self.mode == "paper":
            if self._detik_terakhir is not None:
                self.ctl.catat_waktu_jalan(sekarang - self._detik_terakhir)
            self._detik_terakhir = sekarang
        else:
            self._detik_terakhir = None

        snap = self.feed.snapshot()
        r = snap.ringkasan

        if r.berjalan:
            self.lbl_kondisi.setText(
                f"<span style='color:{HIJAU}'>● Berjalan</span> · siklus {r.cycle}"
            )
        else:
            self.lbl_kondisi.setText(
                f"<span style='color:{TEKS_REDUP}'>● Berhenti</span>"
            )
        self.lbl_kondisi.setTextFormat(Qt.RichText)

        self.k_ekuitas.set(fmt(r.ekuitas, " USDT"))
        if r.pnl_bersih is None:
            self.k_pnl.set("—")
        else:
            pct = f" ({r.pnl_pct:+.2f}%)" if r.pnl_pct is not None else ""
            self.k_pnl.set(f"{r.pnl_bersih:+,.2f}{pct}", warna_pnl(r.pnl_bersih))
        self.k_wr.set(fmt(r.win_rate, "%", 1))
        # PF None saat belum ada kerugian — lihat catatan modul.
        self.k_pf.set(fmt(r.profit_factor, "", 2))
        self.k_posisi.set(str(r.posisi_terbuka))

        self._pantau_kematian_bot()
        self._banner()
        self._isi_posisi(snap.posisi)
        try:
            self._segarkan_brain()
        except Exception as _sb_e:
            # _hermes_patch_gui1: JANGAN telan diam-diam. Tampilkan supaya
            # kerusakan kelihatan, bukan jadi placeholder yang menipu.
            try:
                _msg = f"Error segarkan_brain: {type(_sb_e).__name__}: {str(_sb_e)[:150]}"
                for _w in ("brain_log", "memory_log", "perf_log", "risk_log"):
                    _wg = getattr(self, _w, None)
                    if _wg is not None:
                        _wg.setPlainText(_msg)
            except Exception:
                pass
        self._isi_trade(snap.trade)
        for baris in self.ctl.baca_log():
            self.log.appendPlainText(baris)
        self._perbarui_tombol()

    def _segarkan_brain(self) -> None:
        """Update Brain, Memory, Exit Analytics, Performance, Risk tabs."""
        import json
        from pathlib import Path

        # Resolve repo dir — PyInstaller may change cwd
        repo = Path(self._repo)
        if not (repo / "data").exists():
            # Try common locations
            for candidate in [Path("."), Path(os.path.dirname(__file__)).parent.parent,
                              Path(os.environ.get("APPDATA", "")) / "LJATradingBot"]:
                if (candidate / "data").exists():
                    repo = candidate
                    break
            else:
                # Last resort: walk up from current dir
                cur = Path(os.getcwd())
                for _ in range(5):
                    if (cur / "data").exists():
                        repo = cur
                        break
                    cur = cur.parent

        # Brain tab
        try:
            brain_lines = []
            brain_lines.append("=== BOT STATUS ===")
            # Orchestrator status
            hb_path = repo / "data" / "live" / "heartbeat.json"
            if hb_path.exists():
                hb = json.loads(hb_path.read_text(encoding="utf-8"))
                brain_lines.append(f"Cycle: {hb.get('cycle', '?')}")
                brain_lines.append(f"Health: {'OK' if hb.get('health_ok') else 'ERROR'}")
                brain_lines.append(f"Positions: {hb.get('open_positions', 0)}")
                brain_lines.append(f"Equity: ${hb.get('equity_quote', 0):,.2f}")
                brain_lines.append("")
            # Decisions
            dec_path = repo / "data" / "brain" / "memory_decisions.jsonl"
            if dec_path.exists():
                lines = dec_path.read_text(encoding="utf-8").strip().splitlines()
                brain_lines.append(f"Decisions: {len(lines)}")
                if lines:
                    last = json.loads(lines[-1])
                    brain_lines.append(f"Last: {last.get('pair', '?')} {last.get('action', '?')}")
            # Lessons
            les_path = repo / "data" / "brain" / "lessons.json"
            if les_path.exists():
                data = json.loads(les_path.read_text(encoding="utf-8"))
                lessons = data.get("lessons", [])
                brain_lines.append(f"Lessons: {len(lessons)}")
                for l in lessons[-3:]:
                    brain_lines.append(f"  - {l.get('lesson', '')[:80]}")
            if brain_lines:
                self.brain_log.setPlainText("\n".join(brain_lines))
            else:
                self.brain_log.setPlainText("Bot belum berjalan atau data belum tersedia.")
        except Exception as e:
            self.brain_log.setPlainText("Error loading brain data: %s" % str(e)[:100])

        # Memory tab
        try:
            mem_lines = []
            scores_path = repo / "data" / "brain" / "memory_scores.json"
            if scores_path.exists():
                scores = json.loads(scores_path.read_text(encoding="utf-8"))
                mem_lines.append(f"Pair scores: {len(scores)}")
                for pair, s in sorted(scores.items(), key=lambda x: x[1].get("total_pnl_pct", 0), reverse=True)[:10]:
                    trades = s.get("trades", 0)
                    wr = s.get("wins", 0) / trades * 100 if trades > 0 else 0
                    pnl = s.get("total_pnl_pct", 0)
                    mem_lines.append(f"  {pair}: {trades}t WR{wr:.0f}% PnL{pnl:+.2f}%")
            # Exit review queue
            erq_path = repo / "data" / "brain" / "exit_review_queue.json"
            if erq_path.exists():
                erq = json.loads(erq_path.read_text(encoding="utf-8"))
                items = erq if isinstance(erq, list) else erq.get("items", [])
                mem_lines.append(f"Exit queue: {len(items)}")
            # Trade analytics
            ta_path = repo / "data" / "brain" / "trade_analytics.json"
            if ta_path.exists():
                ta = json.loads(ta_path.read_text(encoding="utf-8"))
                mem_lines.append(f"Analytics: {len(ta)} entries")
            if mem_lines:
                self.memory_log.setPlainText("\n".join(mem_lines))
            else:
                self.memory_log.setPlainText("Belum ada data memory. Akan terisi setelah bot trading dan belajar.")
        except Exception as e:
            self.memory_log.setPlainText("Error loading memory data: %s" % str(e)[:100])

        # Exit Analytics tab
        try:
            trades_path = repo / "data" / "trades.jsonl"
            if trades_path.exists():
                lines = trades_path.read_text(encoding="utf-8").strip().splitlines()
                trades = [json.loads(l) for l in lines[-20:]]
                self.tbl_exit.setRowCount(len(trades))
                for i, t in enumerate(trades):
                    pnl = float(t.get("pnl_pct", 0) or 0)
                    peak = float(t.get("max_profit_pct", 0) or 0)
                    hold = float(t.get("hold_minutes", 0) or 0)
                    self.tbl_exit.setItem(i, 0, QTableWidgetItem(str(t.get("pair", ""))))
                    self.tbl_exit.setItem(i, 1, QTableWidgetItem(str(t.get("exit_reason", ""))[:20]))
                    self.tbl_exit.setItem(i, 2, QTableWidgetItem(f"{pnl:+.2f}%"))
                    self.tbl_exit.setItem(i, 3, QTableWidgetItem(f"{peak:+.2f}%"))
                    self.tbl_exit.setItem(i, 4, QTableWidgetItem(f"{hold:.0f}m"))
                    self.tbl_exit.setItem(i, 5, QTableWidgetItem(str(t.get("closed_at_str", ""))[:16]))
        except Exception:
            pass

        # Performance tab
        try:
            perf_lines = []
            trades_path = repo / "data" / "trades.jsonl"
            if trades_path.exists():
                lines = trades_path.read_text(encoding="utf-8").strip().splitlines()
                trades = [json.loads(l) for l in lines if l.strip()]
                wins = sum(1 for t in trades if float(t.get("pnl_pct", 0) or 0) > 0)
                total = len(trades)
                total_pnl = sum(float(t.get("pnl_pct", 0) or 0) for t in trades)
                perf_lines.append(f"Total trades: {total}")
                perf_lines.append(f"Win rate: {wins/total*100:.1f}%" if total > 0 else "Win rate: —")
                perf_lines.append(f"Total PnL: {total_pnl:+.2f}%")
                perf_lines.append(f"Avg PnL: {total_pnl/total:+.2f}%" if total > 0 else "Avg PnL: —")
                perf_lines.append("")
                # Per exit reason
                reasons = {}
                for t in trades:
                    r = str(t.get("exit_reason", "unknown"))
                    pnl = float(t.get("pnl_pct", 0) or 0)
                    if r not in reasons:
                        reasons[r] = {"count": 0, "pnl": 0}
                    reasons[r]["count"] += 1
                    reasons[r]["pnl"] += pnl
                perf_lines.append("Per exit reason:")
                for r, s in sorted(reasons.items(), key=lambda x: x[1]["pnl"], reverse=True):
                    perf_lines.append(f"  {r}: {s['count']}t PnL{s['pnl']:+.2f}%")
            if perf_lines:
                self.perf_log.setPlainText("\n".join(perf_lines))
            else:
                self.perf_log.setPlainText("Belum ada trade. Data performance akan muncul setelah bot trading.")
        except Exception as e:
            self.perf_log.setPlainText("Error loading performance data: %s" % str(e)[:100])

        # Risk tab
        try:
            risk_lines = []
            hb_path = repo / "data" / "live" / "heartbeat.json"
            if hb_path.exists():
                hb = json.loads(hb_path.read_text(encoding="utf-8"))
                risk_lines.append(f"Equity: ${hb.get('equity_quote', 0):,.2f}")
            # Risk state
            rs_path = repo / "data" / "risk_state.json"
            if rs_path.exists():
                rs = json.loads(rs_path.read_text(encoding="utf-8"))
                risk_lines.append(f"Consec losses: {rs.get('consecutive_losses', 0)}")
                risk_lines.append(f"Cooldown: {rs.get('cooldown_until', 0)}")
            # Config
            env_path = repo / ".env"
            if env_path.exists():
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    if any(k in line for k in ["MAX_DRAWDOWN", "DAILY_LOSS", "MAX_POSITION", "MAX_OPEN", "MIN_HOLD", "ENTRY_RATE"]):
                        risk_lines.append(line)
            if risk_lines:
                self.risk_log.setPlainText("\n".join(risk_lines))
            else:
                self.risk_log.setPlainText("Risk data belum tersedia.")
        except Exception as e:
            self.risk_log.setPlainText("Error loading risk data: %s" % str(e)[:100])

    def _pantau_kematian_bot(self) -> None:
        """
        Laporkan bot yang berhenti sendiri.

        KENAPA INI PENTING
        ─────────────────────────────────────────────────────────────
        Cacat paling berbahaya di produk ini: bot mati setelah start,
        GUI tetap menampilkan "Berjalan", dan pembeli menunggu transaksi
        yang tidak akan pernah datang. Diam dalam hal ini jauh lebih
        merugikan daripada pesan merah yang jelas.

        Bot yang berhenti karena ditekan "Hentikan" TIDAK dilaporkan —
        sudah jelas dan disengaja.
        """
        pesan = self.ctl.pesan_berhenti()
        if pesan is None or self._sudah_lapor_mati:
            return
        self._sudah_lapor_mati = True
        self.log.appendPlainText(f"[GUI] {pesan}")

        if not self.ctl.berjalan():
            QMessageBox.critical(self, "Bot berhenti", pesan)

    def _banner(self) -> None:
        st = self.ctl.status_gerbang()

        # Pengaman yang dilewati diam-diam adalah pengaman yang suatu hari
        # lupa dikembalikan. Banner ini sengaja tidak bisa ditutup.
        if st.uji:
            self.lbl_mode.setText(
                f"<b style='color:{MERAH}'>⚠ MODE UJI — GERBANG PAPER DILEWATI</b>"
                f"<br><span style='color:{TEKS_REDUP}'>Hapus variabel "
                f"JARVIS_MODE_UJI sebelum aplikasi ini dipakai siapa pun "
                f"selain penguji.</span>"
            )
            self.btn_live.setVisible(True)
            self.btn_live.setEnabled(True)
            return

        if (self.mode == "live" or self.feed.mode_live()) and st.live_terbuka:
            # 21 Okt 2026: BYBIT_DEMO=1 -> akun DEMO Bybit (dana demo), bukan uang sungguhan
            from .datafeed import akun_demo
            if akun_demo(self.feed.repo):
                self.lbl_mode.setText(
                    f"<b style='color:{KUNING}'>MODE LIVE — AKUN DEMO BYBIT</b> "
                    f"<span style='color:{TEKS_REDUP}'>(dana demo, bukan uang sungguhan)</span>"
                )
            else:
                self.lbl_mode.setText(
                    f"<b style='color:{MERAH}'>MODE LIVE — UANG SUNGGUHAN</b>"
                )
            self.btn_live.setVisible(False)
            return

        self.btn_live.setVisible(True)
        self.btn_live.setEnabled(st.syarat_terpenuhi)
        if st.syarat_terpenuhi:
            self.lbl_mode.setText(
                f"<b style='color:{KUNING}'>MODE SIMULASI</b> — "
                f"tanpa uang sungguhan. Syarat sudah terpenuhi "
                f"({st.jam_paper:.0f} jam, {st.trade_paper} transaksi)."
            )
        else:
            self.lbl_mode.setText(
                f"<b style='color:{KUNING}'>MODE SIMULASI</b> — tanpa uang "
                f"sungguhan.<br><span style='color:{TEKS_REDUP}'>"
                f"Kemajuan: {st.jam_paper:.0f}/{MIN_JAM_PAPER:.0f} jam · "
                f"{st.trade_paper}/{MIN_TRADE_PAPER} transaksi. {st.alasan()}"
                f"</span>"
            )

    def _isi_posisi(self, posisi) -> None:
        self.tbl_posisi.setRowCount(len(posisi))
        for i, p in enumerate(posisi):
            nilai = [
                p.pair, fmt(p.qty, "", 4), fmt(p.entry, "", 6),
                fmt(p.stop_loss, "", 6), fmt(p.take_profit, "", 6),
                fmt(p.umur_jam, " jam", 1),
            ]
            for j, v in enumerate(nilai):
                self.tbl_posisi.setItem(i, j, QTableWidgetItem(v))

            # Tombol Tutup per posisi
            tombol = QPushButton("Tutup")
            tombol.setObjectName("bahaya")
            tombol.setToolTip(f"Tutup posisi {p.pair} pada harga pasar")
            tombol.clicked.connect(
                lambda _=False, _p=p.pair: self._tutup_posisi(_p)
            )
            wadah = QWidget()
            lay = QHBoxLayout(wadah)
            lay.setContentsMargins(2, 2, 2, 2)
            lay.addWidget(tombol)
            self.tbl_posisi.setCellWidget(i, 6, wadah)

    def _isi_trade(self, trade) -> None:
        import datetime as dt

        self.tbl_trade.setRowCount(len(trade))
        for i, t in enumerate(trade):
            waktu = (dt.datetime.fromtimestamp(t.waktu).strftime("%d/%m %H:%M")
                     if t.waktu else "—")
            self.tbl_trade.setItem(i, 0, QTableWidgetItem(waktu))
            self.tbl_trade.setItem(i, 1, QTableWidgetItem(t.pair))

            it = QTableWidgetItem(
                f"{t.pnl_quote:+,.2f}" if t.pnl_quote is not None else "—"
            )
            it.setForeground(Qt.GlobalColor.gray)
            self.tbl_trade.setItem(i, 2, it)
            self.tbl_trade.setItem(
                i, 3,
                QTableWidgetItem(f"{t.pnl_pct:+.3f}%" if t.pnl_pct is not None else "—"),
            )
            self.tbl_trade.setItem(i, 4, QTableWidgetItem(t.exit_reason or "—"))

    def closeEvent(self, e) -> None:
        # _hermes_patch_R (8 Okt 2026): beri pilihan MATIKAN SEMUA saat tutup GUI.
        # Sebelumnya hanya e.accept() -> bot + dashboard + QtWebEngineProcess
        # tetap hidup dan menumpuk; user harus kill manual di Task Manager.
        if self.ctl.berjalan():
            box = QMessageBox(self)
            box.setWindowTitle("Tutup aplikasi")
            box.setIcon(QMessageBox.Question)
            box.setText("Bot sedang berjalan.")
            box.setInformativeText(
                "Pilih:\n"
                "  YA     = matikan bot + dashboard (bersih, tanpa sisa)\n"
                "  TIDAK  = biarkan jalan di background\n"
                "  BATAL  = jangan tutup"
            )
            ya = box.addButton("Matikan semua + keluar", QMessageBox.YesRole)
            tidak = box.addButton("Biarkan jalan", QMessageBox.NoRole)
            batal = box.addButton("Batal", QMessageBox.RejectRole)
            box.setDefaultButton(ya)
            box.exec_()
            klik = box.clickedButton()
            if klik is batal:
                e.ignore()
                return
            if klik is ya:
                # matikan bot + dashboard + sisa proses lepas
                try:
                    self.ctl.stop()
                except Exception:
                    pass
                try:
                    from .botctl import _matikan_proses_bot
                    _matikan_proses_bot()
                except Exception:
                    pass

        # SELALU sapu sisa proses lepas (QtWebEngineProcess dll) supaya tidak
        # ada yang nyangkut di Task Manager walau user memilih "biarkan jalan".
        try:
            from .botctl import _matikan_proses_bot as _mpb
            from .botctl import _ada_proses_bot as _apb
            import time as _tr
            # hanya QtWebEngine yang dibersihkan, bot/dashboard dibiarkan
            import subprocess as _spr
            from pathlib import Path as _Ptr
            _repo = _Ptr(__file__).resolve().parents[2]
            _skrip = (
                "Get-CimInstance Win32_Process -EA SilentlyContinue | Where-Object { "
                "$_.Name -eq 'QtWebEngineProcess.exe' -and "
                "$_.CommandLine -like '*" + str(_repo).replace("'", "''") + "*' } "
                "| ForEach-Object { $_.ProcessId }"
            )
            _out = _spr.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _skrip],
                capture_output=True, text=True, timeout=20).stdout or ""
            for _ln in _out.splitlines():
                _ln = _ln.strip()
                if _ln.isdigit():
                    _spr.run(["taskkill", "/F", "/PID", _ln], capture_output=True, timeout=10)
        except Exception:
            pass

        e.accept()

