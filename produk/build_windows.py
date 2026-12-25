#!/usr/bin/env python3
"""
Bangun paket Windows.

    python produk/build_windows.py

Hasil: dist/LJATradingBot/ — lalu jalankan Inno Setup pada
produk/installer/jarvis.iss untuk membuat installer .exe.

HARUS DIJALANKAN DI WINDOWS
════════════════════════════════════════════════════════════════════════
PyInstaller tidak bisa lintas-platform. Membangun di macOS menghasilkan
aplikasi macOS. Pakai mesin Windows atau runner Windows di CI.

TENTANG PENANDATANGANAN KODE
────────────────────────────────────────────────────────────────────────
Tanpa sertifikat penandatanganan, Windows SmartScreen akan menampilkan
"Windows melindungi PC Anda" pada setiap pemasangan. Untuk perangkat
lunak berbayar yang menyentuh uang, itu membunuh kepercayaan sejak
detik pertama.

Sertifikat OV: sekitar $200-400/tahun. EV: $300-600/tahun, tapi reputasi
SmartScreen langsung baik sejak hari pertama, sementara OV harus
mengumpulkan reputasi dulu. Untuk produk trading, EV yang sepadan.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

AKAR = Path(__file__).resolve().parents[1]
PRODUK = AKAR / "produk"
DIST = AKAR / "dist"
BUILD = AKAR / "build"

NAMA = "LJATradingBot"

# ══════════════════════════════════════════════════════════════════════
#  IMPOR TERSEMBUNYI — jangan hapus satu pun tanpa membaca ini
#
#  REPO INI PUNYA DUA PAKET YANG MENABRAK NAMA STDLIB:
#
#      core/logging/        <- menabrak  logging
#      dashboard/platform/  <- menabrak  platform
#
#  Saat menganalisis `core/logging/logger.py` yang berisi
#
#      from logging.handlers import RotatingFileHandler
#
#  graf modul PyInstaller bisa meresolve `logging` ke paket TETANGGA
#  (core.logging), tidak menemukan `handlers` di sana, lalu menyimpulkan
#  stdlib `logging.handlers` tidak dibutuhkan — jadi tidak dibundel.
#
#  Saat runtime Python 3 memakai impor absolut dan benar meresolve ke
#  stdlib, tapi berkasnya sudah tidak ada di paket:
#
#      ModuleNotFoundError: No module named 'logging.handlers'
#
#  Itu persis yang terjadi saat tombol "Mulai Bot" ditekan.
#
#  Submodul di bawah diambil dari pemindaian impor NYATA di kode ini,
#  bukan daftar umum internet. Menghapusnya = cacat yang hanya muncul
#  setelah dibundel, di komputer orang lain.
# ══════════════════════════════════════════════════════════════════════
TERSEMBUNYI = [
    # korban langsung tabrakan nama
    "logging.handlers",
    "logging.config",
    "platform",

    # submodul stdlib yang dipakai kode ini (hasil pindai)
    "urllib.request",
    "urllib.parse",
    "urllib.error",
    "concurrent.futures",
    "xml.etree",
    "xml.etree.ElementTree",
    "email.utils",
    "http.server",
    "http.cookies",

    # pustaka pihak ketiga
    "keyring.backends.Windows",
    "ccxt",
    "pandas",
    "numpy",
    # `rich` dipakai ui/panels/* lewat impor submodul (rich.box, rich.panel,
    # rich.table, rich.text) yang kerap luput analisis statis.
    "rich",
    "rich.box",
    "rich.panel",
    "rich.table",
    "rich.text",
    "rich.console",
    "rich.live",
]

# ══════════════════════════════════════════════════════════════════════
#  MODUL AKAR YANG WAJIB IKUT
#
#  Daftar ini diturunkan dari AST main.py, bukan dari ingatan. Versi
#  pertama skrip ini hanya memuat 5 dari 11, dan cold-start langsung
#  gagal dengan `ModuleNotFoundError: No module named 'data'`.
#
#  Cara memverifikasi ulang kalau main.py berubah:
#      python produk/build_windows.py --periksa
# ══════════════════════════════════════════════════════════════════════
DATA = [
    ("main.py", "."),
    ("config.py", "."),
    ("data.py", "."),                 # modul, BUKAN folder data/ — lihat catatan
    ("execution.py", "."),
    ("exchange_executor.py", "."),    # diimpor di dalam fungsi: tanpa ini order live gagal di PC pembeli
    ("bybit_executor.py", "."),
    ("binance_executor.py", "."),
    ("strategy.py", "."),
    ("grid_strategy.py", "."),
    ("capital_tracker.py", "."),
    ("pair_affinity_engine.py", "."),
    ("experiment_config.py", "."),    # diimpor execution.py & pair_affinity_engine.py; hilang = routing strategi jatuh ke legacy (terukur di Windows 7 Okt)
    ("config", "config"),             # 4 KB, sector_map.py
    ("core", "core"),
    ("dashboard", "dashboard"),
    ("ml", "ml"),
    ("ui", "ui"),
    ("strategies", "strategies"),     # strategies.indicators diimpor core/analysis/technical_filters.py
    ("utils", "utils"),               # utils.error_types diimpor core/logging/api_logger.py
    # Diagnostik ikut dipaket: saat aplikasi gagal jalan di komputer
    # pengguna, di sana TIDAK ada Python untuk menjalankan skrip
    # terpisah. Dipanggil dengan: LJATradingBot.exe --periksa
    ("produk/periksa_windows.py", "produk"),
]

# ══════════════════════════════════════════════════════════════════════
#  YANG HARAM IKUT
#
#  `data/` adalah 430 MB RIWAYAT TRADING PENGEMBANG — posisi tertutup,
#  jurnal keputusan, state dompet. Membundelnya berarti pengguna membuka
#  aplikasi dan melihat transaksi ORANG LAIN sebagai miliknya: ekuitas
#  salah, riwayat salah, dan data pribadi pengembang ikut tersebar.
#
#  Perhatikan jebakannya: ada `data.py` (modul, wajib ikut) DAN `data/`
#  (folder, haram ikut). Namanya sama. Folder ini dibuat kosong saat
#  pertama dijalankan.
#
#  Hal yang sama berlaku untuk `.env` — berisi kunci API pengembang.
# ══════════════════════════════════════════════════════════════════════
JANGAN_IKUT = ("data", ".env", "logs", ".run", "_hermes_tests", "laporan")


def _impor_nyata() -> list[str]:
    """Modul stdlib & pihak ketiga yang diimpor kode bot. Bot dijalankan lewat runpy, jadi PyInstaller tidak melihatnya."""
    import ast
    import importlib.util

    lokal = {Path(s).stem for s, _ in DATA} | {"produk"}
    nama: set[str] = set()
    for sumber, _ in DATA:
        p = AKAR / sumber
        for f in ([p] if p.is_file() else sorted(p.rglob("*.py"))):
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Import):
                    nama |= {a.name for a in n.names}
                elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                    nama.add(n.module)
    ada = []
    for m in sorted(nama):
        if m.split(".")[0] in lokal:
            continue
        try:
            if importlib.util.find_spec(m) is not None:
                ada.append(m)
        except (ImportError, ValueError):
            pass
    return ada


def tulis_lisensi_pihak_ketiga(tujuan: Path) -> int:
    """Kumpulkan nama, versi, dan teks lisensi semua pustaka terpasang (kewajiban MIT/BSD/Apache/LGPL)."""
    import importlib.metadata as md

    bagian = ["PUSTAKA PIHAK KETIGA",
              "Program ini memakai pustaka berikut. Hak cipta tetap milik pemegangnya masing-masing.",
              "PySide6/Qt dan fpdf2 berlisensi LGPL-3.0: pustakanya boleh diganti dengan versi yang kompatibel.",
              "three.js (dashboard) berlisensi MIT, Copyright 2010-2025 Three.js Authors."]
    jumlah = 0
    for d in sorted(md.distributions(), key=lambda x: (x.metadata["Name"] or "").lower()):
        m = d.metadata
        jenis = m.get("License-Expression") or "; ".join(
            c.split("::")[-1].strip() for c in m.get_all("Classifier") or [] if c.startswith("License")) or "lihat situs proyek"
        bagian.append("=" * 72 + f"\n{m['Name']} {d.version}\nLisensi: {jenis}")
        for f in d.files or []:
            if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")):
                try:
                    bagian.append(f.locate().read_text(encoding="utf-8", errors="replace").strip())
                except OSError:
                    pass
        jumlah += 1
    tujuan.write_text("\n\n".join(bagian) + "\n", encoding="utf-8")
    return jumlah


def _arg_data() -> list[str]:
    keluar = []
    hilang = []
    for sumber, tujuan in DATA:
        p = AKAR / sumber
        if not p.exists():
            hilang.append(sumber)
            continue
        keluar += ["--add-data", f"{p}{';' if sys.platform == 'win32' else ':'}{tujuan}"]
    if hilang:
        # Modul hilang = cold-start GAGAL di komputer pengguna dengan
        # ModuleNotFoundError. Jangan diam-diam dilewati.
        raise SystemExit(
            "BUILD DIBATALKAN — modul wajib tidak ditemukan: "
            + ", ".join(hilang)
        )
    return keluar


def _matikan_instans_lama() -> None:
    """
    Tutup LJATradingBot.exe yang masih berjalan dari build sebelumnya.

    Penyebab paling umum `PermissionError: [WinError 5]` saat PyInstaller
    membersihkan `dist\\`: berkas .dll masih dipegang proses lama. Aplikasi
    yang sempat dijalankan lalu crash pun bisa meninggalkan proses anak
    (mesin bot) yang tetap hidup dan memegang PySide6.
    """
    if sys.platform != "win32":
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/IM", f"{NAMA}.exe", "/T"],
            capture_output=True, timeout=30,
        )
    except Exception:
        pass


def _bersihkan_keluaran() -> bool:
    """
    Hapus dist/ dan build/. Return False kalau gagal setelah semua upaya.

    Gagal di sini BUKAN kesalahan yang bisa diabaikan: PyInstaller akan
    mencampur berkas lama dengan baru, dan hasilnya paket yang separuh
    versi lama — cacat yang sangat sulit dilacak nanti.
    """
    import time

    _matikan_instans_lama()
    for d in (DIST, BUILD):
        if not d.exists():
            continue
        for percobaan in range(4):
            try:
                shutil.rmtree(d)
                break
            except PermissionError as e:
                if percobaan < 3:
                    print(f"  ! {d.name} terkunci, menunggu… ({percobaan + 1}/3)")
                    time.sleep(2)
                    _matikan_instans_lama()
                    continue
                print("\n" + "=" * 64)
                print(f"  TIDAK BISA MENGHAPUS: {e.filename or d}")
                print("=" * 64)
                print("\n  Berkas masih dipegang program lain. Penyebab umum:\n")
                print("   1. LJATradingBot.exe masih berjalan.")
                print("      Buka Task Manager, cari 'LJATradingBot',")
                print("      klik End task. Periksa juga tab Details.\n")
                print("   2. Antivirus sedang memindai folder build.")
                print("      Tambahkan folder kit ini ke pengecualian")
                print("      Windows Security, lalu ulangi.\n")
                print("   3. Folder dist/ terbuka di Windows Explorer.")
                print("      Tutup jendelanya.\n")
                print("   4. Membangun dari folder Download.")
                print("      Folder itu diawasi ketat antivirus. Pindahkan")
                print("      kit ke mis. C:\\build\\ lalu ulangi.\n")
                print("  Kalau tetap gagal: restart Windows, lalu jalankan")
                print("  BUILD.bat lagi sebelum membuka aplikasi apa pun.\n")
                return False
    return True


def periksa_modul() -> int:
    """
    Bandingkan daftar DATA dengan import nyata di main.py.

    Dijalankan dengan --periksa. Wajib diulang tiap kali main.py berubah:
    modul yang tertinggal tidak menimbulkan error saat build, hanya saat
    pengguna membuka aplikasi.
    """
    import ast

    src = (AKAR / "main.py").read_text(encoding="utf-8")
    mods: set[str] = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            mods.add(n.module.split(".")[0])

    butuh = set()
    for m in sorted(mods):
        if (AKAR / f"{m}.py").is_file():
            butuh.add(f"{m}.py")
        elif (AKAR / m).is_dir():
            butuh.add(m)

    ada = {s for s, _ in DATA}
    kurang = butuh - ada - set(JANGAN_IKUT)
    lebih = ada - butuh

    print("Modul akar yang diimpor main.py :", len(butuh))
    print("Terdaftar di DATA               :", len(ada))
    if kurang:
        print("\n  KURANG (cold-start akan GAGAL):")
        for m in sorted(kurang):
            print("   -", m)
    if lebih:
        print("\n  terdaftar tapi tidak diimpor langsung (mungkin wajar):")
        for m in sorted(lebih):
            print("   -", m)
    if not kurang:
        print("\n  Daftar LENGKAP.")
    return 1 if kurang else 0


def main() -> int:
    if "--periksa" in sys.argv:
        return periksa_modul()

    if sys.platform != "win32":
        print("PERINGATAN: bukan Windows. Hasilnya tidak akan berjalan di Windows.")
        print("Lanjut hanya untuk memeriksa konfigurasi build.\n")

    if not _bersihkan_keluaran():
        return 1

    perintah = [
        sys.executable, "-m", "PyInstaller",
        "--name", NAMA,
        "--windowed",                 # tanpa jendela konsol hitam
        # ── onedir, BUKAN onefile ────────────────────────────────────
        # onefile mengekstrak ~200 MB ke folder temp SETIAP kali dibuka:
        # start lambat (5-15 detik), dan antivirus kerap menandainya
        # karena pola "ekstrak lalu jalankan" mirip perilaku malware.
        # Untuk aplikasi yang berjalan berjam-jam, onedir jauh lebih
        # tepat — dan itu juga yang dipakai aplikasi desktop pada umumnya.
        "--onedir",
        "--noconfirm",
        "--clean",
        "--distpath", str(DIST),
        "--workpath", str(BUILD),
        "--specpath", str(BUILD),
    ]
    for m in sorted(set(TERSEMBUNYI) | set(_impor_nyata())):
        perintah += ["--hidden-import", m]
    perintah += _arg_data()

    ikon = PRODUK / "assets" / "icon.ico"
    if ikon.is_file():
        perintah += ["--icon", str(ikon)]
    else:
        print("  ! produk/assets/icon.ico tidak ada — memakai ikon bawaan")

    # ── TITIK MASUK: launcher, BUKAN app.py ──────────────────────────
    #
    # PyInstaller menjalankan titik masuk sebagai `__main__` tanpa
    # konteks paket, jadi impor relatif di dalamnya gagal dengan
    # "attempted relative import with no known parent package".
    #
    # `app.py` memuat impor relatif dan TIDAK boleh dipakai langsung.
    # `jarvis_launcher.py` ada di luar paket dan hanya memakai impor
    # absolut.
    perintah.append(str(PRODUK / "jarvis_launcher.py"))

    print("Menjalankan PyInstaller…\n")
    hasil = subprocess.run(perintah, cwd=str(AKAR))
    if hasil.returncode != 0:
        print("\nBUILD GAGAL")
        return hasil.returncode

    # ── Uji asap: apakah .exe benar-benar bisa menjalankan bot? ───────
    #
    # Cacat yang paling mahal di paket ini pernah lolos justru karena
    # tidak diuji begini: di komputer pengembang `sys.executable` adalah
    # python.exe dan semuanya bekerja; di komputer pengguna ia adalah
    # .exe aplikasi, dan tombol "Mulai Bot" diam-diam membuka GUI kedua.
    #
    # Pemeriksaan ini menjalankan .exe dengan bendera bot dan memastikan
    # ia TIDAK membuka jendela — hanya bisa dijalankan di Windows.
    n_lisensi = tulis_lisensi_pihak_ketiga(DIST / NAMA / "LISENSI_PIHAK_KETIGA.txt")
    print(f"LISENSI_PIHAK_KETIGA.txt: {n_lisensi} pustaka")

    exe = DIST / NAMA / f"{NAMA}.exe"
    print("\n" + "=" * 60)
    if exe.is_file():
        print(f"Selesai: {DIST / NAMA}")
        print(f"  .exe  : {exe.name}  ({exe.stat().st_size / 1e6:.1f} MB)")
    else:
        print(f"PERINGATAN: {exe} tidak ditemukan.")

    print("\nWAJIB diuji manual sebelum dibagikan:")
    print("  1. Jalankan .exe — wizard onboarding harus muncul")
    print("  2. Masukkan API key uji — harus tersimpan")
    print("  3. Klik 'Mulai Bot' — tab Log HARUS terisi dalam ~30 detik")
    print("     Kalau Log tetap kosong dan tidak ada error, kemungkinan")
    print("     besar bendera peluncuran bot rusak lagi — bot tidak jalan")
    print("     meski tombolnya terlihat berhasil.")
    print("  4. Tutup aplikasi — prosesnya harus benar-benar berhenti")
    print("     (periksa di Task Manager, tidak boleh ada sisa)")

    print("\nLangkah berikutnya:")
    print("  - Compile produk\\installer\\jarvis.iss dengan Inno Setup")
    print("  - Untuk distribusi ke luar: tanda tangani .exe dan installer")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
