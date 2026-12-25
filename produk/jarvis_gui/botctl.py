"""
Pengendali proses bot + gerbang mode paper.

GERBANG PAPER — KENAPA ADA DAN APA YANG SEBENARNYA IA LAKUKAN
════════════════════════════════════════════════════════════════════════
Pembeli tidak boleh menyalakan mode live sebelum menjalankan paper
minimal `MIN_JAM_PAPER` jam berjalan nyata, DAN menutup minimal
`MIN_TRADE_PAPER` trade.

Dua syarat, bukan satu, karena masing-masing menutup celah yang lain:
waktu saja bisa dilewati dengan membiarkan bot menganggur; jumlah trade
saja bisa terkumpul dalam satu jam di pasar ramai dan tidak mewakili
apa pun.

YANG JUJUR HARUS DIKATAKAN TENTANG GERBANG INI
────────────────────────────────────────────────────────────────────────
Ini BUKAN pengaman anti-rugi, dan bukan tanda bot sudah tervalidasi.
Ia hanya memastikan pembeli pernah MELIHAT bot bekerja sebelum
mempertaruhkan uang. Orang yang bertekad melewatinya tetap bisa — ini
perangkat lunak yang berjalan di komputer mereka.

Yang ia cegah adalah hal yang paling sering terjadi: orang memasang bot,
langsung menyalakan live, rugi di hari pertama karena tidak paham
perilakunya, lalu menyalahkan penjual. Itu saja, dan itu sudah berharga.

STATUS STRATEGI
────────────────────────────────────────────────────────────────────────
Strategi bawaan belum terbukti menguntungkan dan belum tervalidasi dengan
uang sungguhan. Gerbang ini tidak mengubah hal itu.
"""

from __future__ import annotations

import os
import json
import logging
import os
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# ===== ANTI_DOBEL (Hermes, 7 Okt 2026) =====
# Alasan: klik "Mulai Bot" menjalankan .exe --jalankan-bot, yang tampil di
# taskbar sebagai ikon KEDUA (ikon sama dengan GUI). User yang mengkliknya
# membuka GUI baru -> klik Mulai lagi -> bot ketiga, dan seterusnya.
# Banyak mesin bot = rebutan posisi & file state.
def _hitung_instance_bot() -> int:
    """
    Hitung berapa proses MESIN BOT (--jalankan-bot) yang aktif.

    [FIX v2, 7 Okt 2026] Versinya sendiri & kesalahan yang diperbaiki:
     - v1 memakai `wmic`. Di Windows 11 modern wmic sudah DIHAPUS ->
       selalu FileNotFoundError -> jatuh ke fallback.
     - fallback v1 memakai `tasklist` yang TIDAK bisa melihat CommandLine,
       jadi ia menghitung SEMUA LJATradingBot.exe -- termasuk GUI pemanggil
       sendiri. Hasilnya selalu >=1 dan tombol "Mulai Bot" SELALU ditolak.
     - v2 memakai PowerShell Get-CimInstance (tersedia di semua Windows
       yang didukung) yang bisa membaca CommandLine, dan hanya menghitung
       proses yang benar-benar punya bendera --jalankan-bot.
    """
    if os.name != "nt":
        return 0
    try:
        import subprocess as _sp
        ps = ("(Get-CimInstance Win32_Process -Filter \"Name='LJATradingBot.exe'\" "
              "-ErrorAction SilentlyContinue | "
              "Where-Object { $_.CommandLine -like '*--jalankan-bot*' } | "
              "Measure-Object).Count")
        out = _sp.run(
            ["powershell", "-NoProfile", "-NoLogo", "-Command", ps],
            capture_output=True, text=True, timeout=15,
        ).stdout or ""
        for token in out.split():
            t = token.strip()
            if t.lstrip("-").isdigit():
                return int(t)
        return 0
    except Exception:
        # Fail-OPEN: kalau tidak bisa memeriksa, izinkan start.
        # Lebih baik ada kemungkinan dobel daripada tombol yang mustahil ditekan.
        return 0


def ada_bot_lain() -> bool:
    """True kalau sudah ada proses bot berjalan SELAIN yang kita pantau."""
    n = _hitung_instance_bot()
    return n > 0
# ===== AKHIR ANTI_DOBEL =====

# _hermes_patch_Q: direktori repo (penanda proses milik bot)
_REPO_DIR = Path(__file__).resolve().parents[2]


# _hermes_patch_Q (8 Okt 2026): matikan SEMUA proses bot, termasuk yang LEPAS INDUK.
# MASALAH: DETACHED_PROCESS membuat anak lepas; stop() hanya mematikan mesin,
# sehingga dashboard + QtWebEngineProcess menumpuk tiap restart (harus kill manual).
def _matikan_proses_bot(ambil_dashboard: bool = True) -> list:
    # 25 Okt 2026 (Pemilik: "restart berhasil dan dashboard hilang"): QtWebEngineProcess milik jendela GUI INI (anak os.getpid())
    # dan proses GUI ini sendiri TIDAK dimatikan — dulu tombol Restart/Hentikan ikut membunuh dashboard di dalam aplikasi.
    # Sisa lepas induk (GUI sudah ditutup) tetap dibersihkan.
    """Matikan LJATradingBot.exe, QtWebEngineProcess.exe, dan dashboard python.

    HANYA menyentuh proses milik bot ini (path repo dipakai sebagai penanda),
    supaya tidak menubruk python/editor lain milik user.

    Return: daftar PID yang berhasil dimatikan.
    """
    import subprocess as _sp
    mati = []

    # 1. anak dulu: QtWebEngineProcess (dibedakan lewat path _internal)
    skrip1 = r"""
$repo = 'REPO_GANTI'
Get-CimInstance Win32_Process -EA SilentlyContinue | Where-Object {
    $_.Name -eq 'QtWebEngineProcess.exe' -and $_.CommandLine -like ('*' + $repo + '*') -and $_.ParentProcessId -ne PID_GUI
} | ForEach-Object {
    Write-Output $_.ProcessId
}
""".replace("REPO_GANTI", r"REPO_ASLI")

    # 2. LJATradingBot.exe (GUI + mesin)
    skrip2 = r"""
$repo = 'REPO_ASLI'
Get-CimInstance Win32_Process -EA SilentlyContinue | Where-Object {
    $_.Name -eq 'LJATradingBot.exe' -and $_.CommandLine -like ('*' + $repo + '*') -and $_.ProcessId -ne PID_GUI
} | ForEach-Object {
    Write-Output $_.ProcessId
}
"""

    # 3. dashboard python (hanya yang menjalankan dashboard\server.py)
    skrip3 = r"""
$repo = 'REPO_ASLI'
Get-CimInstance Win32_Process -EA SilentlyContinue | Where-Object {
    $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -like '*dashboard\server.py*'
} | ForEach-Object {
    Write-Output $_.ProcessId
}
"""

    for skrip in (skrip1, skrip2):
        try:
            out = _sp.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                 skrip.replace("REPO_ASLI", str(_REPO_DIR)).replace("PID_GUI", str(os.getpid()))],
                capture_output=True, text=True, timeout=25).stdout or ""
        except Exception:
            out = ""
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.isdigit():
                try:
                    _sp.run(["taskkill", "/F", "/T", "/PID", ln],
                            capture_output=True, timeout=15)
                    mati.append(int(ln))
                except Exception:
                    pass

    if ambil_dashboard:
        try:
            out = _sp.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                 skrip3.replace("REPO_ASLI", str(_REPO_DIR))],
                capture_output=True, text=True, timeout=25).stdout or ""
        except Exception:
            out = ""
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.isdigit():
                try:
                    _sp.run(["taskkill", "/F", "/T", "/PID", ln],
                            capture_output=True, timeout=15)
                    mati.append(int(ln))
                except Exception:
                    pass

    return mati


def _ada_proses_bot() -> int:
    """Hitung proses bot yang masih hidup (untuk verifikasi)."""
    import subprocess as _sp
    skrip = r"""
$repo = 'REPO_ASLI'
@(Get-CimInstance Win32_Process -EA SilentlyContinue | Where-Object {
    ($_.Name -eq 'LJATradingBot.exe' -and $_.CommandLine -like ('*' + $repo + '*'))
    -or ($_.Name -eq 'QtWebEngineProcess.exe' -and $_.CommandLine -like ('*' + $repo + '*') -and $_.ParentProcessId -ne PID_GUI)
    -or ($_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -like '*dashboard\server.py*')
}).Count
"""
    try:
        out = _sp.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             skrip.replace("REPO_ASLI", str(_REPO_DIR)).replace("PID_GUI", str(os.getpid()))],
            capture_output=True, text=True, timeout=25).stdout or ""
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.isdigit():
                return int(ln)
    except Exception:
        pass
    return -1


def _cari_python() -> str | None:
    """
    [PATCH G] Cari interpreter Python NYATA untuk menjalankan dashboard.

    KENAPA: saat dibundel PyInstaller, sys.executable menunjuk ke
    LJATradingBot.exe. Menjalankan `LJATradingBot.exe dashboard/server.py`
    TIDAK menjalankan skrip itu sebagai Python -- dashboard tidak pernah
    hidup, dan user harus menjalankannya manual.

    Urutan pencarian:
      1. .venv/Scripts/python.exe atau venv/Scripts/python.exe di repo
      2. python.exe di PATH
      3. launcher `py` (Windows Python Launcher)
    Fail-safe: kalau tidak ada, kembalikan None (pemanggil pakai sys.executable).
    """
    import shutil as _sh
    import sys as _sys
    repo = None
    try:
        repo = str(Path(__file__).resolve().parents[2])
    except Exception:
        try:
            repo = os.getcwd()
        except Exception:
            repo = None

    kandidat: list[str] = []
    if repo:
        for sub in (".venv", "venv", "env"):
            kandidat.append(os.path.join(repo, sub, "Scripts", "python.exe"))
            kandidat.append(os.path.join(repo, sub, "bin", "python3"))
    for nama in ("python.exe", "python3", "python"):
        w = _sh.which(nama)
        if w:
            kandidat.append(w)

    for k in kandidat:
        try:
            if k and os.path.isfile(k):
                # jangan pakai .exe aplikasi sendiri sebagai "python"
                if os.path.basename(k).lower() == "ljatradingbot.exe":
                    continue
                return k
        except Exception:
            continue

    # launcher `py` (tanpa path lengkap -> Popen akan resolve lewat PATH)
    if _sh.which("py"):
        return "py"
    return None


def _port_sudah_dipakai(port: int = 8600) -> bool:
    """
    [ANTI_DASH_DOBEL] True kalau ada yang sudah LISTEN di port itu.

    Alasan: GUI selalu menjalankan dashboard baru setiap kali Start.
    Kalau dashboard dari sesi sebelumnya masih hidup (mis. dijalankan
    manual dengan python.exe), proses baru gagal bind tapi tetap hidup,
    sehingga ikon di taskbar bertambah tanpa memberi fungsi apa pun.
    """
    import socket as _sock
    s = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass




MIN_JAM_PAPER = 72.0
MIN_TRADE_PAPER = 30

_STATE_DIR = Path(os.getenv("APPDATA") or Path.home() / ".config") / "LJATradingBot"
_GATE_PATH = _STATE_DIR / "paper_gate.json"


@dataclass
class StatusGerbang:
    jam_paper: float = 0.0
    trade_paper: int = 0
    live_terbuka: bool = False
    uji: bool = False

    @property
    def jam_kurang(self) -> float:
        return max(0.0, MIN_JAM_PAPER - self.jam_paper)

    @property
    def trade_kurang(self) -> int:
        return max(0, MIN_TRADE_PAPER - self.trade_paper)

    @property
    def syarat_terpenuhi(self) -> bool:
        if self.uji:
            return True
        return self.jam_kurang <= 0 and self.trade_kurang <= 0

    def alasan(self) -> str:
        if self.uji:
            return "MODE UJI AKTIF — gerbang paper dilewati. Jangan dipakai pengguna sungguhan."
        if self.syarat_terpenuhi:
            return "Syarat mode paper terpenuhi."
        bagian = []
        if self.jam_kurang > 0:
            bagian.append(f"{self.jam_kurang:.0f} jam lagi")
        if self.trade_kurang > 0:
            bagian.append(f"{self.trade_kurang} trade lagi")
        return "Mode live terkunci — butuh " + " dan ".join(bagian) + " di mode paper."


# Batas bawaan untuk pembeli (tanpa .env). Lebih ketat daripada bawaan config.py; bisa ditimpa lewat environment.
SETELAN_AMAN = {
    "MAX_OPEN_POSITIONS": "5",
    "MAX_DAILY_DRAWDOWN_PCT": "0.03",
    "MAX_FLOATING_DAILY_DRAWDOWN_PCT": "0.05",
    "EXCHANGE_SLTP_ENABLED": "1",             # stop loss juga dipasang di Bybit
    "EXCHANGE_SLTP_ARM_ON_SHUTDOWN": "1",     # tetap terpasang saat bot dimatikan
    "ENABLE_SHADOW": "0",
}


class BotController:
    """Menyalakan, mematikan, dan memantau proses bot."""

    def __init__(self, repo_dir: str | Path):
        self.repo = Path(repo_dir)
        self.proc: subprocess.Popen | None = None
        # Pembaca log non-blocking: readline() langsung di main
        # thread Qt membekukan GUI selama bot diam (mis. warm-up).
        self._pembaca = None
        self._kode_keluar: int | None = None
        _STATE_DIR.mkdir(parents=True, exist_ok=True)

    # ── gerbang ──────────────────────────────────────────────────────
    def _muat_gerbang(self) -> dict:
        try:
            if _GATE_PATH.is_file():
                d = json.loads(_GATE_PATH.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    return d
        except Exception:
            log.debug("gagal membaca gerbang paper", exc_info=True)
        return {}

    def _simpan_gerbang(self, d: dict) -> None:
        try:
            tmp = _GATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
            tmp.replace(_GATE_PATH)
        except Exception:
            log.debug("gagal menulis gerbang paper", exc_info=True)

    def catat_waktu_jalan(self, detik: float) -> None:
        """
        Akumulasi jam berjalan PAPER. Dipanggil berkala oleh UI.

        Hanya menerima penambahan kecil dan positif. Lompatan besar ditolak
        supaya jam tidak bisa dikumpulkan dengan memutar jam sistem.
        """
        if detik <= 0 or detik > 3600:
            return
        d = self._muat_gerbang()
        d["detik_paper"] = float(d.get("detik_paper") or 0) + float(detik)
        self._simpan_gerbang(d)

    @staticmethod
    def mode_uji() -> bool:
        """
        Lewati gerbang paper — HANYA untuk uji internal.

        Diaktifkan dengan variabel lingkungan:

            set JARVIS_MODE_UJI=saya-paham-ini-melewati-pengaman

        Nilainya sengaja panjang dan eksplisit supaya tidak mungkin aktif
        karena salah ketik atau tercentang tanpa sadar.

        KENAPA ADA: saat menguji di komputer lain, menunggu 72 jam untuk
        memverifikasi jalur live itu tidak masuk akal. Tapi jalur itu
        tetap harus bisa diuji SEBELUM ada pengguna sungguhan.

        Saat aktif, UI menampilkan banner merah permanen. Pengaman yang
        dilewati diam-diam adalah pengaman yang suatu hari lupa
        dikembalikan.
        """
        return os.getenv("JARVIS_MODE_UJI", "").strip() == (
            "saya-paham-ini-melewati-pengaman"
        )

    def status_gerbang(self) -> StatusGerbang:
        d = self._muat_gerbang()
        jam = float(d.get("detik_paper") or 0) / 3600.0
        return StatusGerbang(
            jam_paper=jam,
            trade_paper=self._hitung_trade_paper(),
            live_terbuka=bool(d.get("live_terbuka")),
            uji=self.mode_uji(),
        )

    def _hitung_trade_paper(self) -> int:
        try:
            p = self.repo / "data" / "live" / "closed_positions.json"
            if not p.is_file():
                return 0
            d = json.loads(p.read_text(encoding="utf-8"))
            return len((d or {}).get("closed_positions") or [])
        except Exception:
            return 0

    # 10 Nov 2026: uang sungguhan butuh persetujuan tersendiri, terpisah dari gerbang paper dan dari akun demo.
    def uang_asli_disetujui(self) -> bool:
        return bool(self._muat_gerbang().get("uang_asli_disetujui"))

    def setujui_uang_asli(self) -> None:
        d = self._muat_gerbang()
        d["uang_asli_disetujui"] = time.time()
        self._simpan_gerbang(d)

    def cabut_uang_asli(self) -> None:
        d = self._muat_gerbang()
        d.pop("uang_asli_disetujui", None)
        self._simpan_gerbang(d)

    def buka_live(self) -> tuple[bool, str]:
        """Buka kunci mode live. Return (berhasil, pesan)."""
        st = self.status_gerbang()
        if not st.syarat_terpenuhi:
            return False, st.alasan()
        d = self._muat_gerbang()
        d["live_terbuka"] = True
        d["dibuka_pada"] = time.time()
        self._simpan_gerbang(d)
        return True, "Mode live terbuka. Mulailah dengan modal yang siap Anda kehilangan."

    # ── sesi live terakhir ───────────────────────────────────────────
    def tandai_sesi(self, mode: str) -> None:
        p = _STATE_DIR / "sesi.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"mode": mode}), encoding="utf-8")
        tmp.replace(p)

    def sesi_terakhir_live(self) -> bool:
        """True bila bot terakhir dijalankan live. Hanya untuk mengingatkan; tidak pernah menyalakan live sendiri."""
        try:
            return json.loads((_STATE_DIR / "sesi.json").read_text(encoding="utf-8")).get("mode") == "live"
        except Exception:
            return False

    # ── modal simulasi ───────────────────────────────────────────────
    def modal_simulasi(self) -> float | None:
        """Modal awal simulasi pilihan pengguna; None = bawaan bot (300 USDT)."""
        try:
            v = float(json.loads((_STATE_DIR / "modal_simulasi.json").read_text(encoding="utf-8"))["usdt"])
            return v if v > 0 and v != float("inf") else None
        except Exception:
            return None

    def simpan_modal_simulasi(self, usdt: float) -> None:
        p = _STATE_DIR / "modal_simulasi.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"usdt": float(usdt)}), encoding="utf-8")
        tmp.replace(p)

    def simulasi_sudah_dimulai(self) -> bool:
        """Dompet simulasi sudah ada -> bot memulihkan saldonya dan mengabaikan modal awal baru."""
        return (self.repo / "data" / "paper_wallet_state.json").is_file()

    # ── tutup posisi manual ──────────────────────────────────────────
    def minta_tutup(self, pair: str) -> tuple[bool, str]:
        """Titip perintah tutup lewat data/owner_close.json, yang dibaca main.py tiap siklus."""
        if not self.berjalan():
            return False, ("Bot tidak berjalan dari jendela ini, jadi perintah tidak akan dibaca. "
                           "Untuk posisi live, tutup langsung di Bybit.")
        p = self.repo / "data" / "owner_close.json"
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            daftar: list = []
            if p.is_file():
                lama = json.loads(p.read_text(encoding="utf-8"))
                daftar = [str(x) for x in lama] if isinstance(lama, list) else []
            if pair not in daftar:
                daftar.append(pair)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(daftar), encoding="utf-8")
            tmp.replace(p)
        except Exception as e:                                       # noqa: BLE001
            return False, f"Tidak bisa mengirim perintah: {e}"
        return True, (f"Permintaan menutup {pair} dikirim. Bot memprosesnya pada siklus berikutnya. "
                      "Pastikan posisinya hilang dari tab Posisi Terbuka; bila tidak, tutup langsung di Bybit.")

    # ── proses ───────────────────────────────────────────────────────
    def berjalan(self) -> bool:
        """
        Apakah bot benar-benar hidup.

        Perbaikan: versi lama hanya melihat `self.proc.poll()`. Kalau
        proses anak mati setelah start, GUI tidak tahu sampai ada
        panggilan berikutnya — dan tombolnya tetap menampilkan status
        "berjalan" untuk bot yang sudah mati.
        """
        if self.proc is None:
            return False
        kode = self.proc.poll()
        if kode is not None:
            # Proses sudah berakhir. Simpan kodenya sekali saja supaya
            # UI bisa melaporkan sebab berhentinya.
            if self._kode_keluar is None:
                self._kode_keluar = kode
                log.warning("[BOTCTL] proses bot berakhir dengan kode %s", kode)
            return False
        return True

    @property
    def kode_keluar(self) -> int | None:
        """Exit code proses bot terakhir, None kalau belum pernah berakhir."""
        return self._kode_keluar

    def pesan_berhenti(self) -> str | None:
        """
        Penjelasan ramah untuk berhentinya bot, atau None kalau normal.

        Bot yang mati sendiri tanpa diminta adalah kejadian yang HARUS
        terlihat. Diam-diam dalam hal ini berarti pembeli percaya bot
        bekerja padahal tidak.
        """
        if self.proc is None or self._kode_keluar is None:
            return None
        if self._kode_keluar == 0:
            return "Bot berhenti (selesai normal)."
        if self._kode_keluar < 0:
            return (
                f"Bot dihentikan oleh sistem (sinyal {-self._kode_keluar}). "
                "Ini biasanya karena proses ditutup paksa atau kehabisan memori."
            )
        return (
            f"Bot BERHENTI SENDIRI dengan kode keluar {self._kode_keluar}. "
            "Periksa tab Log untuk baris terakhirnya — kemungkinan ada modul "
            "yang gagal saat start."
        )

    def start(self, mode: str = "paper") -> tuple[bool, str]:
        """
        Jalankan bot. `mode` = "paper" | "live".

        Kredensial disuntikkan sebagai env var dan tidak pernah ditulis
        ke disk. Lihat keystore.py.
        """
        if self.berjalan():
            return False, "Bot sudah berjalan."
        # [ANTI_DOBEL] Cek proses bot lain di OS (bukan hanya self.proc).
        # Kasusnya: GUI dibuka dua kali -> masing-masing punya self.proc=None,
        # lalu dua-duanya spawn bot. Hasilnya dua mesin bot rebutan posisi.
        try:
            if ada_bot_lain():
                return False, (
                    "Sudah ada proses bot LJATradingBot yang berjalan di komputer ini.\n"
                    "Tutup dulu yang itu (Task Manager -> LJATradingBot.exe) sebelum "
                    "menjalankan yang baru, supaya tidak ada dua bot rebutan posisi."
                )
        except Exception:
            pass

        mode = (mode or "paper").strip().lower()
        if mode == "live":
            st = self.status_gerbang()
            if not st.live_terbuka:
                return False, st.alasan()

        from . import ai_setelan, keystore

        try:
            env_kunci = keystore.env_untuk_bot()
            env_ai = ai_setelan.env_untuk_bot()
        except keystore.KeystoreError as e:
            return False, str(e)

        env = os.environ.copy()
        env.update(env_kunci)
        env.update(env_ai)
        env["TRADING_MODE"] = mode
        env["EXCHANGE"] = "bybit"      # bawaan config.py adalah binance; aplikasi ini hanya memakai kunci Bybit
        for nama, nilai in SETELAN_AMAN.items():
            env.setdefault(nama, nilai)
        modal = self.modal_simulasi()
        if mode == "paper" and modal:
            env["PAPER_STARTING_BALANCE_QUOTE"] = str(modal)
        # Uang sungguhan hanya bila akun asli dipilih di aplikasi, mode live, DAN pengguna menyetujui uang asli.
        # Selain itu LIVE_UANG_ASLI dipaksa 0 (menimpa .env), sehingga main.py menolak live tanpa akun demo.
        uang_asli = mode == "live" and env_kunci.get("BYBIT_DEMO") == "0"
        if uang_asli and not self.uang_asli_disetujui():
            env_kunci.clear()
            return False, ("Akun ASLI dipilih. Setujui pemakaian uang sungguhan dulu "
                           "(tombol Buka Mode Live), atau ganti ke akun demo di Pengaturan → Ganti API Key.")
        if env_kunci.get("BYBIT_DEMO") in ("0", "1"):
            env["LIVE_UANG_ASLI"] = "1" if uang_asli else "0"
        env["PYTHONUNBUFFERED"] = "1"
        # Windows: stdout default cp1252 tidak bisa mencetak karakter
        # kotak Unicode yang dipakai bot. Paksa UTF-8 di proses anak.
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # Jangan wariskan .env pengembang kalau produk dipasang berdampingan.
        env.pop("BYBIT_API_KEY_LABEL", None)

        main_py = self.repo / "main.py"
        if not main_py.is_file():
            return False, f"main.py tidak ditemukan di {self.repo}"

        # ── Perintah peluncuran berbeda antara paket dan sumber ──────────
        #
        # DIBUNDEL (PyInstaller): `sys.executable` adalah
        # LJATradingBot.exe. Memanggilnya dengan "main.py" hanya akan
        # membuka GUI kedua — argumennya diabaikan. Maka dipakai bendera
        # yang dikenali app.py, yang lalu berbelok ke mesin bot.
        #
        # DARI SUMBER: `sys.executable` adalah python.exe, jadi main.py
        # dijalankan langsung seperti biasa.
        #
        # Cacat ini tidak terlihat di komputer pengembang — di sana kedua
        # jalur sama-sama berhasil. Ia hanya muncul di komputer pengguna,
        # sebagai bot yang "berjalan" tapi tidak pernah bertransaksi.
        dibundel = bool(getattr(sys, "frozen", False))
        if dibundel:
            from .app import BENDERA_BOT

            perintah = [sys.executable, BENDERA_BOT]
        else:
            perintah = [sys.executable, str(main_py)]

        try:
            kwargs: dict = {
                "cwd": str(self.repo),
                "env": env,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "bufsize": 1,
                # Tanpa encoding eksplisit, induk membaca stdout anak
                # dengan codepage Windows dan log tampil rusak.
                "encoding": "utf-8",
                "errors": "replace",
            }
            if os.name == "nt":
                # DETACH: bot tetap jalan walau .exe ditutup
                CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                DETACHED_PROCESS = 0x00000008
                kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS
                kwargs["stdin"] = subprocess.DEVNULL
                # [FIX_GUI_LOG] Hermes, 7 Okt 2026.
                # SEBELUM: stdout/stderr = DEVNULL di sini MENIMPA
                # subprocess.PIPE yang di-set di baris ~306 di atas.
                # Akibat: bot dibungkam -> PembacaLog menerima 0 baris ->
                # tab Log hanya berisi 1 pesan dari GUI sendiri.
                # Alasan "DETACH supaya bot tetap jalan" tetap terpenuhi lewat
                # creationflags (DETACHED_PROCESS), tidak butuh DEVNULL.
                # PembacaLog sudah membaca di thread terpisah, jadi PIPE
                # TIDAK akan memblokir GUI saat warm-up.
                kwargs["stdout"] = subprocess.PIPE
                kwargs["stderr"] = subprocess.STDOUT
            self.proc = subprocess.Popen(perintah, **kwargs)
        except Exception as e:
            return False, f"Gagal menjalankan bot: {e}"

        # ── Auto-start dashboard server ────────────────────────────────
        try:
            dashboard_py = self.repo / "dashboard" / "server.py"
            # [ANTI_DASH_DOBEL] Jangan spawn kalau port 8600 sudah dipakai.
            if dashboard_py.is_file() and _port_sudah_dipakai(8600):
                log.info("[BOTCTL] dashboard sudah berjalan di :8600, tidak dijalankan ulang")
                dashboard_py = None
            if dashboard_py is not None and dashboard_py.is_file():
                # [PATCH G] Jalankan dashboard dengan PYTHON, bukan .exe aplikasi.
                # Sebelumnya: sys.executable (= LJATradingBot.exe saat dibundel)
                # -> `LJATradingBot.exe dashboard/server.py` TIDAK menjalankan
                # skrip itu; dashboard tidak pernah hidup otomatis.
                _py_dash = _cari_python()
                if _py_dash is None:
                    log.warning(
                        "[BOTCTL] interpreter Python tidak ditemukan; "
                        "dashboard tidak bisa dijalankan otomatis. "
                        "Jalankan manual: python dashboard/server.py"
                    )
                dash_env = os.environ.copy()
                dash_env.update({k: env[k] for k in ("BYBIT_WILAYAH", "BYBIT_DEMO") if k in env})   # data pasar dari server yang sama
                dash_env["PYTHONUTF8"] = "1"
                dash_env["PYTHONIOENCODING"] = "utf-8"
                if os.name == "nt":
                    CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    DETACHED_PROCESS = 0x00000008
                    if getattr(sys, "frozen", False):
                        # PC pembeli tidak punya Python: pakai .exe yang sama dengan bendera dashboard.
                        from .app import BENDERA_DASHBOARD

                        _cmd_dash = [sys.executable, BENDERA_DASHBOARD]
                    else:
                        _cmd_dash = [(_py_dash or sys.executable)]
                        if os.path.basename(str(_cmd_dash[0])).lower() == "py":
                            _cmd_dash.append("-3")
                        _cmd_dash.append(str(dashboard_py))
                    log.info("[BOTCTL] menjalankan dashboard: %s", " ".join(_cmd_dash[:2]))
                    self._dash_proc = subprocess.Popen(
                        _cmd_dash,
                        cwd=str(self.repo),
                        env=dash_env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
                    )
                else:
                    self._dash_proc = subprocess.Popen(
                        [sys.executable, str(dashboard_py)],
                        cwd=str(self.repo),
                        env=dash_env,
                    )
                log.info("[BOTCTL] Dashboard server started PID=%s", self._dash_proc.pid)
        except Exception:
            log.warning("[BOTCTL] Dashboard auto-start gagal", exc_info=True)

        self._kode_keluar = None
        # Baca stdout di thread terpisah. Tanpa ini, GUI menunggu data
        # yang tidak datang selama bot warm-up dan Windows menandainya
        # "Not Responding".
        try:
            from .log_reader import PembacaLog

            self._pembaca = PembacaLog(self.proc)
            self._pembaca.mulai()
        except Exception:
            log.warning("[BOTCTL] pembaca log gagal dimulai", exc_info=True)
            self._pembaca = None

        # env_kunci dilepas dari jangkauan; salinannya sudah pindah ke proses anak.
        env_kunci.clear()
        return True, f"Bot berjalan dalam mode {mode.upper()}."

    def stop(self, timeout: float = 20.0) -> tuple[bool, str]:
        """
        Hentikan bot dengan sopan supaya sempat menyimpan posisi.
        CATATAN: dengan DETACHED_PROCESS, bot tetap jalan walau .exe ditutup.
        stop() hanya dipanggil kalau user benar-benar mau menghentikan bot.

        terminate() dulu, kill() hanya kalau membandel — mematikan paksa
        di tengah penulisan snapshot bisa merusak catatan posisi.
        """
        if not self.berjalan():
            self._bersihkan_pembaca()
            self.proc = None
            return True, "Bot memang tidak berjalan."
        # Graceful: write stop signal, tunggu bot simpan state
        try:
            import json as _json, time as _t
            _sf = os.path.join(os.getcwd(), "data", "live", "stop_signal.json")
            os.makedirs(os.path.dirname(_sf), exist_ok=True)
            with open(_sf, "w") as _f:
                _json.dump({"signal": "stop", "ts": _t.time()}, _f)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        except Exception:
            pass
        # Fallback: terminate kalau signal tidak bekerja
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
                    return True, "Bot dihentikan paksa setelah tidak merespons."
        except Exception as e:
            return False, f"Gagal menghentikan bot: {e}"
        finally:
            self._bersihkan_pembaca()
            self.proc = None
        # _hermes_patch_Q (8 Okt 2026): bersihkan SEMUA proses (dashboard +
        # QtWebEngineProcess + sisa lepas induk). Sebelumnya hanya mesin yang mati,
        # sehingga dashboard menumpuk tiap restart dan harus kill manual.
        try:
            _mati = _matikan_proses_bot()
            if _mati:
                log.info("[BOTCTL] [patch_Q] dibersihkan juga: %s", _mati)
            import time as _tq
            _tq.sleep(1.5)
            _sisa = _ada_proses_bot()
            if _sisa == 0:
                log.info("[BOTCTL] [patch_Q] verifikasi: 0 proses bot tersisa")
            elif _sisa > 0:
                log.warning("[BOTCTL] [patch_Q] masih ada %s proses bot", _sisa)
                _matikan_proses_bot()   # satu percobaan lagi
        except Exception:
            log.debug("[BOTCTL] [patch_Q] pembersihan tambahan gagal", exc_info=True)
        # 1 Nov 2026 (Pemilik: "tombol restart merestart bot dan dashboard bersamaan"): tunggu port 8600 benar-benar lepas,
        # supaya start() berikutnya menjalankan dashboard BARU (bukan menganggap dashboard lama masih ada).
        try:
            import time as _tp
            for _ in range(12):
                if not _port_sudah_dipakai(8600):
                    break
                _tp.sleep(0.5)
            else:
                log.warning("[BOTCTL] port 8600 masih dipakai setelah bot dihentikan (dashboard lama tidak mati?)")
        except Exception:
            pass

        return True, "Bot dihentikan."

    def _bersihkan_pembaca(self) -> None:
        """Hentikan thread pembaca log. Aman dipanggil berkali-kali."""
        p = self._pembaca
        self._pembaca = None
        if p is not None:
            try:
                p.hentikan()
            except Exception:
                log.debug("[BOTCTL] pembaca log gagal dihentikan", exc_info=True)

    def baca_log(self) -> list[str]:
        """
        Ambil baris log yang tersedia, SUDAH diredaksi.

        Redaksi wajib: pembeli akan mengirim screenshot saat minta bantuan.
        """
        from . import keystore

        # Pembaca latar ada -> ambil dari buffernya. Ini TIDAK PERNAH
        # memblokir, jadi GUI tetap responsif walau bot belum mencetak
        # apa pun (mis. selama warm-up 2 menit).
        if self._pembaca is not None:
            try:
                return [keystore.redaksi(b) for b in self._pembaca.ambil(200)]
            except Exception:
                return []

        # Cadangan untuk jalur lama (tanpa pembaca latar).
        if not self.berjalan() or not self.proc or not self.proc.stdout:
            return []

        keluar: list[str] = []
        try:
            for _ in range(200):
                baris = self.proc.stdout.readline()
                if not baris:
                    break
                keluar.append(keystore.redaksi(baris.rstrip()))
        except Exception:
            pass
        return keluar
