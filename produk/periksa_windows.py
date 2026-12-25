#!/usr/bin/env python3
"""
Pemeriksa kesiapan — jalankan INI dulu di Windows, sebelum GUI.

    python produk\\periksa_windows.py

KENAPA ADA
════════════════════════════════════════════════════════════════════════
Kalau aplikasi gagal jalan di komputer orang lain, pesan errornya
biasanya muncul sebagai jendela Qt yang langsung tertutup, atau sebagai
traceback yang tidak berarti apa-apa bagi penguji.

Skrip ini memeriksa satu per satu hal yang bisa salah, dan mencetak
penyebab beserta cara memperbaikinya. Penguji cukup mengirim keluaran
skrip ini, bukan menebak-nebak.

Diverifikasi pada cold-start nyata — daftar di bawah bukan tebakan:
`import data as d` di main.py gagal karena `data.py` sempat tidak masuk
daftar bundel, dan itu hanya ketahuan dengan menjalankan seperti ini.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

OK = "  [OK]  "
GAGAL = "  [X]   "
PERINGATAN = "  [!]   "

_masalah: list[str] = []


def _akar() -> Path:
    bundel = getattr(sys, "_MEIPASS", None)
    if bundel and (Path(bundel) / "main.py").is_file():
        return Path(bundel)
    return Path(__file__).resolve().parents[1]


def bagian(judul: str) -> None:
    print(f"\n{judul}\n" + "-" * 64)


def cek(nama: str, kondisi: bool, perbaikan: str = "") -> bool:
    if kondisi:
        print(OK + nama)
        return True
    print(GAGAL + nama)
    if perbaikan:
        print(f"          -> {perbaikan}")
        _masalah.append(f"{nama} — {perbaikan}")
    else:
        _masalah.append(nama)
    return False


def main() -> int:
    akar = _akar()
    print("=" * 64)
    print("  PEMERIKSA KESIAPAN — LJA Trading Bot")
    print("=" * 64)
    print(f"  Sistem  : {sys.platform}")
    print(f"  Python  : {sys.version.split()[0]}")
    print(f"  Folder  : {akar}")

    # ── 1. Python ────────────────────────────────────────────────────
    bagian("1. Python")
    cek(
        f"Versi Python 3.10+ (terpasang {sys.version_info.major}.{sys.version_info.minor})",
        sys.version_info >= (3, 10),
        "Pasang Python 3.11 dari python.org, centang 'Add to PATH'.",
    )
    if sys.platform != "win32":
        print(PERINGATAN + "Bukan Windows — beberapa pemeriksaan dilewati.")

    # ── 2. Pustaka ───────────────────────────────────────────────────
    bagian("2. Pustaka yang dibutuhkan")
    for modul, paket, catatan in [
        ("PySide6", "PySide6", "antarmuka"),
        ("keyring", "keyring", "penyimpanan kunci API"),
        ("ccxt", "ccxt", "koneksi Bybit"),
        ("pandas", "pandas", "pengolahan data"),
        ("numpy", "numpy", "perhitungan"),
    ]:
        try:
            importlib.import_module(modul)
            print(OK + f"{modul} ({catatan})")
        except ImportError:
            cek(f"{modul} ({catatan})", False, f"pip install {paket}")

    # ── 3. Modul bot ─────────────────────────────────────────────────
    bagian("3. Modul bot")
    wajib = [
        "main.py", "config.py", "data.py", "execution.py", "strategy.py",
        "grid_strategy.py", "capital_tracker.py", "pair_affinity_engine.py",
    ]
    for f in wajib:
        cek(f, (akar / f).is_file(), f"{f} hilang dari paket — build tidak lengkap.")
    for d in ["core", "dashboard", "ml", "ui", "config"]:
        cek(f"{d}/", (akar / d).is_dir(), f"folder {d} hilang dari paket.")

    # Jebakan yang sudah pernah terjadi: data.py (modul) vs data/ (folder).
    if (akar / "data").is_dir() and not (akar / "data.py").is_file():
        cek("data.py ada (bukan hanya folder data/)", False,
            "Paket memuat folder data/ tapi bukan modul data.py. "
            "main.py akan gagal dengan ModuleNotFoundError.")

    # ── 4. Impor sungguhan ───────────────────────────────────────────
    bagian("4. Uji impor (yang paling sering gagal)")
    sys.path.insert(0, str(akar))
    os.environ.setdefault("TRADING_MODE", "paper")
    try:
        import config as _cfg
        print(OK + f"config — mode: {getattr(_cfg, 'TRADING_MODE', '?')}")
    except Exception as e:
        cek("import config", False, f"{type(e).__name__}: {str(e)[:120]}")

    try:
        importlib.import_module("data")
        print(OK + "data")
    except Exception as e:
        cek("import data", False, f"{type(e).__name__}: {str(e)[:120]}")

    # ── 5. Izin tulis ────────────────────────────────────────────────
    bagian("5. Izin tulis")
    appdata = Path(os.getenv("APPDATA") or Path.home() / ".config") / "LJATradingBot"
    try:
        appdata.mkdir(parents=True, exist_ok=True)
        uji = appdata / ".uji_tulis"
        uji.write_text("ok", encoding="utf-8")
        uji.unlink()
        print(OK + f"Folder data pengguna: {appdata}")
    except Exception as e:
        cek("Folder data pengguna bisa ditulis", False,
            f"{e}. Jalankan aplikasi sebagai pengguna biasa, bukan dari folder sistem.")

    try:
        d = akar / "data"
        d.mkdir(parents=True, exist_ok=True)
        (d / ".uji_tulis").write_text("ok", encoding="utf-8")
        (d / ".uji_tulis").unlink()
        print(OK + f"Folder kerja bot: {d}")
    except Exception as e:
        cek("Folder kerja bot bisa ditulis", False,
            f"{e}. Pasang ke folder pengguna, bukan Program Files.")

    # ── 6. Credential Manager ────────────────────────────────────────
    bagian("6. Penyimpanan kunci")
    try:
        import keyring
        backend = type(keyring.get_keyring()).__name__
        aman = "Windows" in backend or "Keyring" in backend
        if sys.platform == "win32":
            cek(f"Backend: {backend}", aman,
                "Backend tidak aman terdeteksi. pip install keyrings.alt --uninstall, "
                "lalu pastikan keyring versi terbaru.")
        else:
            print(PERINGATAN + f"Backend: {backend} (bukan Windows — abaikan)")
    except Exception as e:
        cek("keyring berfungsi", False, str(e)[:120])

    # ── 7. Jaringan ──────────────────────────────────────────────────
    bagian("7. Koneksi ke Bybit")
    try:
        from jarvis_gui import keystore
        server = "api.bybit.id" if keystore.jenis_aktif() == "indonesia" else "api.bybit.com"
    except Exception:
        server = "api.bybit.com"
    try:
        import urllib.request
        with urllib.request.urlopen(f"https://{server}/v5/market/time", timeout=10) as r:
            cek(f"{server} terjangkau", r.status == 200,
                "Periksa firewall atau pembatasan jaringan.")
    except Exception as e:
        cek(f"{server} terjangkau", False,
            f"{type(e).__name__}. Bybit membatasi sebagian negara — "
            f"pastikan memakai layanan yang resmi untuk wilayah Anda.")

    # ── 8. Impor mendalam ────────────────────────────────────────────
    bagian("8. Impor mendalam modul bot")
    print("  Mengimpor SEMUA modul bot untuk menemukan yang belum dibundel.")
    print("  (butuh ~30 detik)\n")

    hilang: dict[str, str] = {}
    diperiksa = 0
    for sub in ("core", "ml", "ui", "dashboard"):
        basis = Path(akar) / sub
        if not basis.is_dir():
            continue
        for py in sorted(basis.rglob("*.py")):
            if "__pycache__" in py.parts or py.name.startswith("_test"):
                continue
            rel = py.relative_to(akar).with_suffix("")
            nama = ".".join(rel.parts)
            if nama.endswith(".__init__"):
                nama = nama[: -len(".__init__")]
            diperiksa += 1
            try:
                importlib.import_module(nama)
            except ModuleNotFoundError as e:
                # Inilah yang dicari: modul yang TIDAK ikut dibundel.
                if e.name and e.name not in hilang:
                    hilang[e.name] = nama
            except Exception:
                # Kesalahan lain (config, jaringan, dsb) bukan urusan di sini.
                pass

    print(f"  Modul diperiksa: {diperiksa}")
    if hilang:
        print(f"\n  {len(hilang)} MODUL TIDAK IKUT DIBUNDEL:\n")
        for mod, pemakai in sorted(hilang.items()):
            print(f"    {mod:<34} dibutuhkan oleh {pemakai}")
            _masalah.append(f"modul hilang: {mod} (dipakai {pemakai})")
        print("\n  Tambahkan SEMUA nama di kolom kiri ke daftar TERSEMBUNYI")
        print("  di produk/build_windows.py, lalu bangun ulang.")
        print("\n  Melaporkan semuanya sekaligus memang disengaja: memperbaiki")
        print("  satu per satu berarti satu rebuild penuh untuk tiap modul.")
    else:
        print(OK + "Semua modul bot bisa diimpor")

    # ── ringkasan ────────────────────────────────────────────────────
    print("\n" + "=" * 64)
    if not _masalah:
        print("  SIAP. Semua pemeriksaan lolos.")
        print("  Jalankan: python -m produk.jarvis_gui.app")
        print("=" * 64)
        return 0

    print(f"  {len(_masalah)} MASALAH DITEMUKAN:")
    for i, m in enumerate(_masalah, 1):
        print(f"   {i}. {m}")
    print("\n  Kirim seluruh keluaran ini ke pengembang.")
    print("=" * 64)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
