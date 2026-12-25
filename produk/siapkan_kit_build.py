#!/usr/bin/env python3
"""
Kumpulkan semua yang dibutuhkan untuk membangun installer, jadi satu folder.

    python3 produk/siapkan_kit_build.py

Hasil: folder `KIT_BUILD_WINDOWS/` + berkas .zip. Salin ke komputer
Windows, buka, klik `BUILD.bat`.

KENAPA PERLU DIKUMPULKAN, BUKAN SALIN SEMUA
════════════════════════════════════════════════════════════════════════
Folder repo ini berisi hal yang TIDAK BOLEH ikut ke komputer lain:

    data/      430 MB riwayat trading pribadi — kalau ikut, pengguna
               membuka aplikasi dan melihat transaksi ORANG LAIN
               sebagai miliknya
    .env       kunci API pribadi, 553 baris
    logs/      jejak operasional
    laporan/   audit internal
    .git/      seluruh sejarah perubahan

Menyalin folder repo apa adanya ke komputer teman = membagikan semuanya.
Skrip ini menyalin hanya yang dibutuhkan untuk MEMBANGUN, lalu
memverifikasi tidak ada yang bocor.
"""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

AKAR = Path(__file__).resolve().parents[1]
KIT = AKAR / "KIT_BUILD_WINDOWS"

# ── yang IKUT ────────────────────────────────────────────────────────
# Diturunkan dari daftar DATA di build_windows.py, yang sendirinya
# diturunkan dari AST main.py. Jangan tulis dari ingatan.
BERKAS = [
    "main.py", "config.py", "data.py", "execution.py", "strategy.py",
    "grid_strategy.py", "capital_tracker.py", "pair_affinity_engine.py", "experiment_config.py",
    "exchange_executor.py", "bybit_executor.py", "binance_executor.py",
    "requirements.txt",
]
FOLDER = ["config", "core", "dashboard", "ml", "ui", "produk", "strategies", "utils"]

# ── yang HARAM ikut, diperiksa ulang setelah penyalinan ──────────────
TERLARANG = ["data", ".env", "logs", ".run", "laporan", "_hermes_tests", ".git"]

ABAIKAN = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".DS_Store", "*.bak_*",
    "KIT_BUILD_WINDOWS", "build", "dist",
)


def _bersihkan_jejak_uji() -> list[str]:
    """
    Buang sisa yang lahir dari MENGUJI kit itu sendiri.

    Menjalankan `main.py` atau pytest dari dalam kit membuat `data/`,
    `logs/`, dan `__pycache__` di sana. Isinya tidak berbahaya — ia lahir
    di mesin ini, bukan dari data pribadi — tapi ikut membengkakkan
    paket dan membuat pengguna mewarisi state yang bukan miliknya.

    Dipanggil SEBELUM zip dibuat, supaya urutan "salin -> uji -> zip"
    tidak pernah menghasilkan paket kotor.
    """
    dibuang = []
    for nama in ("data", "logs", ".run", "build", "dist"):
        p = KIT / nama
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
            dibuang.append(nama + "/")
    for p in list(KIT.rglob("__pycache__")):
        shutil.rmtree(p, ignore_errors=True)
    for pola in ("*.pyc", "*.pyo"):
        for p in list(KIT.rglob(pola)):
            p.unlink(missing_ok=True)
    return dibuang


def _bersihkan() -> None:
    if KIT.exists():
        shutil.rmtree(KIT)
    KIT.mkdir(parents=True)


def _salin() -> int:
    n = 0
    for f in BERKAS:
        src = AKAR / f
        if src.is_file():
            shutil.copy2(src, KIT / f)
            n += 1
        else:
            print(f"  ! tidak ada: {f}")
    for d in FOLDER:
        src = AKAR / d
        if src.is_dir():
            shutil.copytree(src, KIT / d, ignore=ABAIKAN)
            n += 1
        else:
            print(f"  ! tidak ada: {d}/")
    return n


def _verifikasi_tidak_bocor() -> list[str]:
    """
    Periksa ulang setelah menyalin.

    Daftar-ikut dan daftar-larang ditulis manusia; keduanya bisa salah.
    Pemeriksaan ini melihat HASILNYA, bukan niatnya — kalau data pribadi
    lolos, ia ketahuan di sini, bukan di komputer teman.
    """
    bocor = []
    for t in TERLARANG:
        p = KIT / t
        if p.exists():
            bocor.append(f"{t} ({'folder' if p.is_dir() else 'berkas'})")
    # berkas WAJIB untuk kantor 3D (modul ES + Three.js lokal); hilang = dashboard jatuh ke 2D di komputer pengguna
    for wajib in ("dashboard/static/office3d.js", "dashboard/static/three/three.module.min.js", "dashboard/static/three/three.core.min.js"):
        if not (KIT / wajib).is_file():
            bocor.append(f"HILANG: {wajib}")
    srv = KIT / "dashboard" / "server.py"
    if srv.is_file() and '".js"' not in srv.read_text(encoding="utf-8", errors="ignore"):
        bocor.append("dashboard/server.py belum memetakan .js ke JavaScript (kantor 3D gagal dimuat)")
    # sapuan menyeluruh: .env di mana pun
    for p in KIT.rglob(".env*"):
        bocor.append(str(p.relative_to(KIT)))
    for p in KIT.rglob("*.jsonl"):
        if p.stat().st_size > 1_000_000:
            bocor.append(f"{p.relative_to(KIT)} (data besar)")
    return bocor


def _tulis_bat() -> None:
    (KIT / "BUILD.bat").write_text(
        "@echo off\r\n"
        "REM Bangun installer Windows. Klik dua kali berkas ini.\r\n"
        "setlocal\r\n"
        "cd /d \"%~dp0\"\r\n"
        "echo ================================================\r\n"
        "echo   Membangun LJA Trading Bot Installer\r\n"
        "echo ================================================\r\n"
        "echo.\r\n"
        "where python >nul 2>nul\r\n"
        "if errorlevel 1 (\r\n"
        "  echo [X] Python tidak ditemukan.\r\n"
        "  echo     Pasang Python 3.11 dari python.org,\r\n"
        "  echo     CENTANG \"Add Python to PATH\" saat memasang.\r\n"
        "  pause & exit /b 1\r\n"
        ")\r\n"
        "echo [1/4] Memasang dependensi...\r\n"
        "python -m pip install -q -r requirements.txt || goto :gagal\r\n"
        "python -m pip install -q -r produk\\requirements-gui.txt || goto :gagal\r\n"
        "echo [2/4] Memeriksa kelengkapan modul...\r\n"
        "python produk\\build_windows.py --periksa || goto :gagal\r\n"
        "echo [3/4] Membangun aplikasi (5-10 menit)...\r\n"
        "python produk\\build_windows.py || goto :gagal\r\n"
        "echo [4/4] Membangun installer...\r\n"
        "where iscc >nul 2>nul\r\n"
        "if errorlevel 1 (\r\n"
        "  echo.\r\n"
        "  echo [!] Inno Setup belum terpasang - installer dilewati.\r\n"
        "  echo     Aplikasi tetap jadi di: dist\\LJATradingBot\\\r\n"
        "  echo     Untuk membuat setup.exe, pasang Inno Setup 6:\r\n"
        "  echo     https://jrsoftware.org/isdl.php\r\n"
        "  pause & exit /b 0\r\n"
        ")\r\n"
        "iscc produk\\installer\\jarvis.iss || goto :gagal\r\n"
        "echo.\r\n"
        "echo ================================================\r\n"
        "echo   SELESAI\r\n"
        "echo   Installer: dist\\installer\\\r\n"
        "echo ================================================\r\n"
        "echo.\r\n"
        "echo JANGAN LEWATI: jalankan dist\\LJATradingBot\\LJATradingBot.exe\r\n"
        "echo klik \"Mulai Bot\", dan pastikan tab Log terisi dalam 30 detik.\r\n"
        "pause & exit /b 0\r\n"
        ":gagal\r\n"
        "echo.\r\n"
        "echo [X] GAGAL. Salin seluruh pesan di atas saat melapor.\r\n"
        "pause & exit /b 1\r\n",
        encoding="utf-8",
    )


def _tulis_baca_ini() -> None:
    (KIT / "BACA_INI_DULU.txt").write_text(
        "KIT BUILD INSTALLER — LJA Trading Bot\r\n"
        "=" * 55 + "\r\n\r\n"
        "Folder ini berisi semua yang dibutuhkan untuk membuat\r\n"
        "installer Windows. Jalankan DI KOMPUTER WINDOWS.\r\n\r\n"
        "PENTING SEBELUM MULAI\r\n"
        "---------------------\r\n"
        "JANGAN membangun dari folder Download atau Desktop.\r\n"
        "Folder itu diawasi ketat antivirus, dan build akan gagal\r\n"
        "dengan \"PermissionError: Access is denied\".\r\n\r\n"
        "Pindahkan folder ini ke mis.  C:\\build\\  lebih dulu.\r\n\r\n"
        "LANGKAH\r\n"
        "-------\r\n"
        "1. Pasang Python 3.11 dari python.org\r\n"
        "   CENTANG \"Add Python to PATH\" saat memasang.\r\n\r\n"
        "2. Pasang Inno Setup 6\r\n"
        "   https://jrsoftware.org/isdl.php\r\n\r\n"
        "3. Klik dua kali BUILD.bat\r\n"
        "   Butuh 5-10 menit.\r\n\r\n"
        "   Kalau muncul \"Access is denied\": tutup LJATradingBot.exe\r\n"
        "   lewat Task Manager, lalu ulangi. Build sudah mencoba\r\n"
        "   menutupnya sendiri, tapi antivirus kadang menahan berkas.\r\n\r\n"
        "HASIL\r\n"
        "-----\r\n"
        "  dist\\installer\\LJATradingBot-Setup-0.1.0.exe\r\n\r\n"
        "Itulah berkas yang diberikan ke pengguna. Mereka TIDAK\r\n"
        "perlu Python — Python ikut di dalam paket.\r\n\r\n"
        "WAJIB DIUJI SEBELUM DIBAGIKAN\r\n"
        "-----------------------------\r\n"
        "Jalankan dist\\LJATradingBot\\LJATradingBot.exe,\r\n"
        "klik \"Mulai Bot\", lalu buka tab Log.\r\n\r\n"
        "Log HARUS terisi dalam ~30 detik. Kalau tetap kosong\r\n"
        "tanpa pesan error, bot tidak berjalan meski tombolnya\r\n"
        "terlihat berhasil.\r\n\r\n"
        "DOKUMEN LAIN\r\n"
        "------------\r\n"
        "  produk\\BUILD_INSTALLER.md   detail teknis build\r\n"
        "  produk\\PANDUAN_PENGGUNA.md  untuk pengguna akhir\r\n"
        "  produk\\UJI_DI_WINDOWS.md    catatan pengujian\r\n\r\n"
        "TIDAK TERMASUK DALAM KIT INI\r\n"
        "----------------------------\r\n"
        "Riwayat trading, kunci API, log, dan laporan internal\r\n"
        "pengembang sengaja TIDAK disertakan.\r\n",
        encoding="utf-8",
    )


def _zip() -> Path:
    z = AKAR / "KIT_BUILD_WINDOWS.zip"
    if z.exists():
        z.unlink()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as f:
        for p in KIT.rglob("*"):
            if p.is_file():
                f.write(p, p.relative_to(KIT.parent))
    return z


def main() -> int:
    print("Menyiapkan kit build…\n")
    _bersihkan()
    n = _salin()
    _tulis_bat()
    _tulis_baca_ini()

    print(f"\n  {n} item disalin")

    jejak = _bersihkan_jejak_uji()
    if jejak:
        print(f"  Jejak uji dibersihkan: {', '.join(jejak)}")

    bocor = _verifikasi_tidak_bocor()
    if bocor:
        print("\n  BOCOR — data pribadi ikut tersalin:")
        for b in bocor:
            print("   -", b)
        print("\n  Kit TIDAK dibuat. Perbaiki daftar lalu ulangi.")
        shutil.rmtree(KIT, ignore_errors=True)
        return 1
    print("  Pemeriksaan kebocoran: BERSIH")

    besar = sum(p.stat().st_size for p in KIT.rglob("*") if p.is_file())
    z = _zip()
    print(f"\n  Folder : {KIT}  ({besar / 1e6:.1f} MB)")
    print(f"  Zip    : {z}  ({z.stat().st_size / 1e6:.1f} MB)")
    print("\n  Salin ke komputer Windows, lalu klik BUILD.bat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
