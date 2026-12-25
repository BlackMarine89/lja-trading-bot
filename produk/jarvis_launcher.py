#!/usr/bin/env python3
"""
Titik masuk aplikasi untuk PyInstaller.

KENAPA BERKAS INI ADA — DAN KENAPA ISINYA HARUS SEPENDEK INI
════════════════════════════════════════════════════════════════════════
PyInstaller menjalankan skrip titik-masuk sebagai `__main__`, TANPA
konteks paket. Artinya setiap impor relatif (`from . import keystore`)
di dalam berkas itu akan gagal:

    ImportError: attempted relative import with no known parent package

Sebelumnya `jarvis_gui/app.py` dipakai langsung sebagai titik masuk, dan
ia memang memuat impor relatif. Cacat ini TIDAK PERNAH muncul di
komputer pengembang karena di sana aplikasi selalu dijalankan dengan

    python -m produk.jarvis_gui.app

yang justru MEMBERI konteks paket. Ia baru muncul di komputer pengguna,
setelah dibundel — persis jenis cacat yang paling mahal: tak terlihat
sampai sudah di tangan orang lain.

Maka: berkas ini berada DI LUAR paket `jarvis_gui`, dan hanya melakukan
impor absolut. Karena ia satu folder dengan `jarvis_gui/`, Python
menemukan paketnya lewat sys.path secara wajar.

JANGAN tambahkan logika apa pun di sini. Semakin pendek berkas ini,
semakin kecil peluang cacat kelas ini terulang.
"""

from __future__ import annotations

import os
import sys


def _siapkan_path() -> None:
    """
    Pastikan folder induk (berisi paket jarvis_gui) ada di sys.path.

    Saat dibundel, PyInstaller meletakkan sumber di sys._MEIPASS.
    Saat dari sumber, ia folder berkas ini sendiri.
    """
    kandidat = [
        getattr(sys, "_MEIPASS", None),
        os.path.dirname(os.path.abspath(__file__)),
    ]
    for k in kandidat:
        if not k:
            continue
        # jarvis_gui bisa berada di k/ atau di k/produk/
        for sub in (k, os.path.join(k, "produk")):
            if os.path.isdir(os.path.join(sub, "jarvis_gui")) and sub not in sys.path:
                sys.path.insert(0, sub)


_siapkan_path()

from jarvis_gui.app import main  # noqa: E402  (harus setelah sys.path disiapkan)

if __name__ == "__main__":
    raise SystemExit(main())
