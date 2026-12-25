"""
Titik masuk aplikasi.

Alur: ada kredensial? -> jendela utama. Belum? -> wizard onboarding.
"""

from __future__ import annotations

# ── PENJAGA ENCODING WINDOWS ────────────────────────────────────
# Wajib paling awal: modul bot mencetak karakter kotak Unicode (═ ─ █)
# yang tidak ada di codepage Windows default. Tanpa ini, bot mati
# dengan UnicodeEncodeError di detik pertama, tanpa pesan di UI.
try:
    from .encoding_guard import pasang as _pasang_encoding
except ImportError:
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    from encoding_guard import pasang as _pasang_encoding  # type: ignore

_pasang_encoding()

import logging
import os
import sys
from pathlib import Path


def _bobot_data(akar: Path) -> int:
    """Ukuran data trading (byte) - untuk MEMILIH folder terbaik.

    0 = tidak ada data. Dipakai membandingkan ROOT (1,4 GB) vs _internal
    (kecil). Folder dengan data TERBESAR adalah sumber kebenaran.
    """
    total = 0
    try:
        for rel in ("data/trades.jsonl",
                    "data/live/closed_positions.json",
                    "data/live/trade_ledger.jsonl",
                    "data/paper_positions.json",
                    "data/equity_curve.csv"):
            f = akar / rel
            if f.is_file():
                total += f.stat().st_size
    except Exception:
        pass
    return total


def _punya_data_nyata(akar: Path) -> bool:
    """True kalau folder ini punya data trading NYATA (bukan folder kosong)."""
    return _bobot_data(akar) > 50_000


def _repo_dir() -> str:
    """Cari folder bot — UTAMAKAN folder yang punya data trading NYATA.

    _hermes_patch_repodir (9 Okt 2026):
    Sebelumnya sys._MEIPASS (folder _internal) dikembalikan lebih dulu,
    sehingga GUI membaca data KOSONG -> ekuitas & riwayat beda dengan
    dashboard web yang membaca data/ dari folder induk.

    Sekarang urutannya:
      1. JARVIS_REPO_DIR (env - eksplisit)
      2. Folder INDUK yang punya data nyata (naik maks 4 tingkat dari exe)
      3. sys._MEIPASS (bundel) - fallback seperti semula
      4. parents[2] (dijalankan dari sumber)

    Untuk pengguna baru (belum punya data), langkah 2 gagal dan jatuh ke
    3 seperti perilaku lama - jadi paket tetap aman dibagikan.
    """
    # 1. env eksplisit menang
    _env = os.getenv("JARVIS_REPO_DIR")
    if _env and (Path(_env) / "main.py").is_file():
        return _env

    # 1b. (19 Okt 2026, Pemilik: bot hanya lewat .exe) .exe hasil build di <repo>\dist\<nama>\ -> SELALU pakai <repo> (kode sumber
    #     terbaru + data yang sama dengan dashboard). Dulu dipilih folder berdata terbesar: setelah reset ekuitas data repo kosong,
    #     .exe jatuh ke _internal (kode bundel lama 18 Okt, tanpa perbaikan LIT) dan menulis data di folder terpisah.
    try:
        _exe_dir = Path(sys.executable).resolve().parent
        _repo_atas = _exe_dir.parent.parent
        if _exe_dir.parent.name.lower() == "dist" and (_repo_atas / "main.py").is_file():
            return str(_repo_atas)
    except Exception:
        pass

    # 2. kumpulkan SEMUA kandidat yang punya main.py, pilih data TERBESAR
    _kandidat: list[Path] = []
    try:
        _kandidat.append(Path(sys.executable).resolve().parent)
    except Exception:
        pass
    try:
        _kandidat.append(Path(__file__).resolve().parents[2])
    except Exception:
        pass
    _bundel = getattr(sys, "_MEIPASS", None)
    if _bundel:
        try:
            _kandidat.append(Path(_bundel))
        except Exception:
            pass

    _calon: list[Path] = []
    for _dasar in list(_kandidat):
        _naik = _dasar
        for _ in range(4):
            if (_naik / "main.py").is_file() and _naik not in _calon:
                _calon.append(_naik)
            _naik = _naik.parent

    _terbaik: Path | None = None
    _bobot_terbaik = 0
    for _c in _calon:
        _b = _bobot_data(_c)
        if _b > _bobot_terbaik:
            _bobot_terbaik, _terbaik = _b, _c
    if _terbaik is not None and _bobot_terbaik > 50_000:
        return str(_terbaik)

    # 3. bundel PyInstaller (perilaku lama)
    bundel = getattr(sys, "_MEIPASS", None)
    if bundel and (Path(bundel) / "main.py").is_file():
        return str(bundel)

    # 4. dari sumber
    return str(Path(__file__).resolve().parents[2])


BENDERA_BOT = "--jalankan-bot"
BENDERA_DASHBOARD = "--jalankan-dashboard"


def _jalankan_bot_di_proses_ini() -> int:
    """
    Jalankan mesin bot, bukan GUI.

    KENAPA INI ADA — CACAT YANG NYARIS LOLOS
    ════════════════════════════════════════════════════════════════════
    Di dalam paket PyInstaller, `sys.executable` menunjuk ke
    LJATradingBot.exe, BUKAN python.exe. Versi pertama botctl memanggil

        subprocess.Popen([sys.executable, "main.py"])

    yang di komputer pengembang (ada Python) menjalankan bot dengan benar,
    tapi di komputer pengguna akan membuka SALINAN GUI KEDUA dan tidak
    pernah menjalankan bot sama sekali. Argumen "main.py" diabaikan
    diam-diam karena app.py tidak pernah membacanya.

    Gejalanya paling menyesatkan: tombol "Mulai Bot" tampak berhasil,
    tidak ada pesan error, tapi tidak ada satu pun transaksi selamanya.

    Perbaikannya: .exe yang sama dipanggil dengan bendera ini, dan di sini
    ia berbelok ke mesin bot alih-alih membuka jendela.
    """
    akar = _repo_dir()
    if akar not in sys.path:
        sys.path.insert(0, akar)
    os.chdir(akar)

    import runpy

    runpy.run_path(os.path.join(akar, "main.py"), run_name="__main__")
    return 0


def _jalankan_dashboard_di_proses_ini() -> int:
    """Jalankan server dashboard dari .exe yang sama (PC pembeli tidak punya Python)."""
    akar = _repo_dir()
    if akar not in sys.path:
        sys.path.insert(0, akar)
    os.chdir(akar)

    import runpy

    skrip = os.path.join(akar, "dashboard", "server.py")
    sys.argv = [skrip]
    runpy.run_path(skrip, run_name="__main__")
    return 0


def _diagnostik() -> int:
    """
    Pemeriksa kesiapan dari dalam .exe terpasang.

    Ada di sini karena saat aplikasi gagal jalan di komputer orang lain,
    pengguna TIDAK punya Python untuk menjalankan skrip pemeriksa
    terpisah. Diagnostik harus ikut di dalam paket, atau ia tidak ada
    saat paling dibutuhkan.
    """
    akar = _repo_dir()
    if akar not in sys.path:
        sys.path.insert(0, akar)
    try:
        sys.path.insert(0, os.path.join(akar, "produk"))
        from periksa_windows import main as periksa   # type: ignore

        return periksa()
    except Exception as e:
        print(f"Diagnostik gagal dimuat: {type(e).__name__}: {e}")
        print(f"Folder aplikasi: {akar}")
        print(f"Dibundel       : {bool(getattr(sys, 'frozen', False))}")
        return 1


def main() -> int:
    # Dispatch HARUS sebelum apa pun yang menyentuh Qt — proses bot tidak
    # boleh menyeret dependensi GUI, dan diagnostik harus tetap bisa
    # dijalankan justru ketika Qt-lah yang bermasalah.
    if BENDERA_BOT in sys.argv:
        # [ANTI_DOBEL] fail-fast: jangan jalan kalau sudah ada mesin bot lain.
        # Tanpa ini, dua .exe --jalankan-bot bisa hidup bersamaan.
        try:
            import subprocess as _asp
            # [FIX v2] wmic sudah DIHAPUS di Windows 11 -> pakai PowerShell
            # Get-CimInstance yang bisa membaca CommandLine di semua Windows.
            # 27 Okt 2026: versi lama mengirim -Filter \"Name=...\" (garis miring ikut terkirim) -> hitungan SELALU 0 -> penjaga ini tidak
            # pernah menolak; terbukti dua mesin bot berjalan bersamaan (52736 dari luar GUI + 48104 dari GUI). Uji di PC: lama 0, baru 2.
            _ps = (
                "@(Get-CimInstance Win32_Process -Filter \"Name='LJATradingBot.exe'\" -ErrorAction SilentlyContinue | "
                "Where-Object { $_.CommandLine -like '*--jalankan-bot*' }).Count"
            )
            _out = _asp.run(["powershell", "-NoProfile", "-NoLogo", "-Command", _ps],
                            capture_output=True, text=True, timeout=15).stdout or ""
            _n = 0
            for _tok in _out.split():
                if _tok.strip().lstrip("-").isdigit():
                    _n = int(_tok.strip())
                    break
            # _n menghitung termasuk proses INI sendiri, jadi >1 berarti ada lain
            if _n > 1:
                print("[ANTI_DOBEL] Sudah ada mesin bot lain berjalan. Proses ini keluar.")
                return 0
        except Exception:
            pass
        except Exception:
            pass
        return _jalankan_bot_di_proses_ini()
    if BENDERA_DASHBOARD in sys.argv:
        return _jalankan_dashboard_di_proses_ini()
    if "--periksa" in sys.argv:
        return _diagnostik()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    from PySide6.QtWidgets import QApplication

    from . import keystore
    from .main_window import MainWindow
    from .onboarding import OnboardingWizard
    from .theme import QSS

    app = QApplication(sys.argv)
    app.setApplicationName("LJA Trading Bot")
    app.setStyleSheet(QSS)

    repo = _repo_dir()
    jendela: dict = {}

    def buka_utama() -> None:
        w = MainWindow(repo)
        jendela["utama"] = w
        w.show()
        wz = jendela.pop("wizard", None)
        if wz is not None:
            wz.close()

    if keystore.ada_kredensial():
        buka_utama()
    else:
        wz = OnboardingWizard()
        jendela["wizard"] = wz
        wz.selesai.connect(buka_utama)
        wz.show()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
