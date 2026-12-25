"""
Penjaga encoding untuk Windows.

KENAPA MODUL INI ADA
════════════════════════════════════════════════════════════════════════
Di Linux/macOS, stdout proses selalu UTF-8. Di Windows, stdout default
memakai codepage sistem (cp1252 untuk Windows ber-bahasa Inggris/Eropa,
cp850/cp437 untuk sebagian mesin Indonesia) yang TIDAK memuat karakter
kotak Unicode seperti:
    ═ ═ ─ █ ✅ ╔ ╚ ╠ ▶ ●
Kode bot memakai karakter itu di 900+ baris print() dan log. Akibatnya
setiap print() yang memuatnya melempar:

    UnicodeEncodeError: 'charmap' codec can't encode characters

dan proses bot MATI di detik pertama, walau tombol "Mulai Bot"
tampak berhasil. Gejala paling menyesatkan: tidak ada jendela error,
hanya log yang mendadak kosong.

Cacat ini tidak pernah terlihat di komputer pengembang (Linux) dan
baru muncul setelah dibundel ke Windows — persis jenis cacat yang
paling mahal.

CARA PAKAI
══════════════════════════════════════════════════════════════════════
Panggil `pasang()` di titik masuk paling awal, SEBELUM modul lain
diimpor dan sebelum print() pertama:

    from produk.jarvis_gui.encoding_guard import pasang
    pasang()

Aman dipanggil berkali-kali (idempoten) dan aman di Linux/macOS
(no-op).
"""

from __future__ import annotations

import os
import sys

# Di-set lewat env var supaya juga diwarisi ke proses anak (subprocess)
# yang dijalankan botctl.py.
_UTF8_ENV = {
    "PYTHONUTF8": "1",
    "PYTHONIOENCODING": "utf-8",
}


def pasang(verbose: bool = False) -> bool:
    """
    Paksa I/O teks proses ini memakai UTF-8.

    Return True kalau ada perubahan dilakukan, False kalau sudah aman.
    Tidak pernah melempar exception — penjaga encoding yang mengganggu
    startup lebih buruk daripada masalah yang ia cegah.
    """
    diubah = False

    # ── 1. Env var: ini yang menyelamatkan proses ANAK ──────────────
    # botctl.py memakai os.environ.copy() saat menjalankan bot, jadi
    # nilai ini otomatis terbawa. PYTHONUTF8 dibaca Python anak saat
    # start — tapi hanya jika process-level ini juga mengaturnya lebih
    # dulu, atau warisan env dari proses induk sudah memuatnya.
    for k, v in _UTF8_ENV.items():
        if os.environ.get(k) != v:
            os.environ[k] = v
            diubah = True

    # ── 2. Alirkan ulang stdout/stderr proses INI ───────────────────
    # PyInstaller --windowed bisa membuat sys.stdout = None. Jangan
    # dipaksa; kalau None, tidak ada yang perlu diperbaiki.
    for nama in ("stdout", "stderr"):
        aliran = getattr(sys, nama, None)
        if aliran is None:
            continue
        # Python 3.7+: TextIOWrapper punya reconfigure()
        reconfigure = getattr(aliran, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
            diubah = True
        except Exception:
            # Aliran yang tidak bisa dikonfigurasi (mis. sudah ditutup,
            # atau di-redirect ke objek non-teks). Abaikan.
            pass

    if verbose:
        enc_out = getattr(sys.stdout, "encoding", None) or "—"
        enc_err = getattr(sys.stderr, "encoding", None) or "—"
        print(f"[ENCODING_GUARD] stdout={enc_out} stderr={enc_err}")

    return diubah


def aman(teks: object) -> str:
    """
    Ubah objek apa pun jadi string yang PASTI bisa dicetak.

    Dipakai sebagai jaring pengaman terakhir untuk print() yang memuat
    karakter Unicode tapi berjalan di aliran yang tidak bisa diubah
    (mis. saat UI menangkap stdout lewat pipe dengan encoding salah).

        print(aman(f"\\n{'═'*50}\\n"))

    Karakter yang tidak bisa di-encode diganti '?' — lebih baik tanda
    tanya daripada bot mati.
    """
    s = str(teks)
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        s.encode(enc)
        return s
    except (UnicodeEncodeError, LookupError):
        return s.encode(enc, errors="replace").decode(enc, errors="replace")


__all__ = ["pasang", "aman"]
