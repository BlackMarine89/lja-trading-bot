"""Pencuplik CPU ringan untuk menelusuri CPU tinggi (aktif hanya bila CPU_PROFILE=1).

Tiap `interval` detik mengambil tumpukan semua utas, membuang utas yang jelas MENUNGGU (sleep/wait/select/recv/queue.get...),
lalu menghitung frame proyek terdalam dari sisanya. Setelah `durasi` detik menulis laporan ke logs/cpu_profile.txt dan berhenti.
"""
from __future__ import annotations

import collections
import linecache
import os
import sys
import threading
import time

_BLOK_FILE = ("threading.py", "queue.py", "selectors.py", "socket.py", "ssl.py", "base_events.py", "thread.py", "subprocess.py", "connection.py")
_BLOK_TEKS = ("sleep(", ".wait(", ".get(", "select(", "recv(", ".acquire(", "join(", "serve_forever", "accept(", "readline(", "poll(")


def _menunggu(fr) -> bool:
    f = fr.f_code.co_filename
    if os.path.basename(f) in _BLOK_FILE:
        return True
    ln = (linecache.getline(f, fr.f_lineno) or "").strip()
    return any(t in ln for t in _BLOK_TEKS)


def _proyek(fr, root: str):
    best = None
    while fr is not None:
        f = fr.f_code.co_filename
        if f.startswith(root) and "/.venv/" not in f:
            best = (os.path.relpath(f, root), fr.f_lineno, fr.f_code.co_name)
            break
        fr = fr.f_back
    return best


def _jalankan(root: str, durasi: float, interval: float, out: str) -> None:
    hit = collections.Counter()
    leaf = collections.Counter()
    n = aktif = 0
    t_end = time.time() + durasi
    me = threading.get_ident()
    while time.time() < t_end:
        for tid, fr in sys._current_frames().items():
            if tid == me:
                continue
            n += 1
            if _menunggu(fr):
                continue
            aktif += 1
            p = _proyek(fr, root)
            hit[p] += 1
            leaf[(os.path.basename(fr.f_code.co_filename), fr.f_code.co_name)] += 1
        time.sleep(interval)
    try:
        with open(out, "w", encoding="utf-8") as f:
            f.write(f"cuplikan utas={n} aktif(tidak menunggu)={aktif} durasi={durasi:.0f}s interval={interval}s\n\n== frame proyek teratas\n")
            for k, v in hit.most_common(30):
                f.write(f"{v:6d}  {k}\n")
            f.write("\n== leaf teratas\n")
            for k, v in leaf.most_common(20):
                f.write(f"{v:6d}  {k}\n")
    except Exception:                                                  # noqa: BLE001
        pass


def mulai() -> None:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:                                                               # dipanggil sangat awal, sebelum config memuat .env
        from dotenv import dotenv_values
        v = dotenv_values(os.path.join(root, ".env"))
        for k in ("CPU_PROFILE", "CPU_PROFILE_S", "CPU_PROFILE_INTERVAL_S"):
            if k in v and k not in os.environ:
                os.environ[k] = str(v[k])
    except Exception:                                                  # noqa: BLE001
        pass
    if os.environ.get("CPU_PROFILE", "0") != "1":
        return
    out = os.path.join(root, "logs", "cpu_profile.txt")
    threading.Thread(target=_jalankan, args=(root, float(os.environ.get("CPU_PROFILE_S", "150")), float(os.environ.get("CPU_PROFILE_INTERVAL_S", "0.1")), out),
                     name="cpu-profiler", daemon=True).start()
