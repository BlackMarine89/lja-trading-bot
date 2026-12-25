"""
Pembaca log non-blocking untuk stdout proses bot.

MASALAH YANG DISELESAIKAN
════════════════════════════════════════════════════════════════════════
`botctl.baca_log()` memakai `self.proc.stdout.readline()`. Pada pipe,
`readline()` MEMBLOKIR saat tidak ada data. Karena ia dipanggil dari
`MainWindow._segarkan()` yang berjalan di main thread Qt, maka:

  * bot menjalani warm-up 2 menit tanpa mencetak apa pun
  * readline() menunggu data yang tidak datang
  * MAIN THREAD QT BEKU
  * Windows menandai aplikasi "Not Responding"

Di Linux cacat ini nyaris tak terlihat karena perilaku buffer pipe
berbeda dan console headless tidak punya event loop untuk dibekukan.
Di Windows ia muncul setiap kali bot berjalan normal — warm-up adalah
keadaan NORMAL, bukan kesalahan.

CARA KERJA
══════════════════════════════════════════════════════════════════════
Thread latar membaca stdout anak dan menaruh barisnya ke deque
thread-safe. GUI hanya mengambil apa yang sudah ada — operasi O(1)
yang tidak pernah menunggu.

Ini pola standar untuk memantau subprocess dari aplikasi ber-GUI.
"""

from __future__ import annotations

import subprocess
import threading
from collections import deque


class PembacaLog:
    """
    Pembaca stdout non-blocking.

    Pakai:
        p = PembacaLog(proc)
        p.mulai()
        ...
        for baris in p.ambil():        # tidak pernah memblokir
            tampilkan(baris)
        p.hentikan()
    """

    def __init__(self, proc: subprocess.Popen, maks_baris: int = 5000):
        self.proc = proc
        self._buf: deque[str] = deque(maxlen=maks_baris)
        self._kunci = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._selesai = False
        self._galat: str | None = None

    # ── siklus hidup ────────────────────────────────────────────────
    def mulai(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._baca_terus, name="pembaca-log-bot", daemon=True
        )
        self._thread.start()

    def hentikan(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        self._thread = None

    # ── thread latar ────────────────────────────────────────────────
    def _baca_terus(self) -> None:
        aliran = getattr(self.proc, "stdout", None)
        if aliran is None:
            self._selesai = True
            return
        try:
            # iterasi atas file object berhenti sendiri saat EOF.
            # Ini TIDAK memblokir thread Qt — ia jalan di thread ini.
            for baris in aliran:
                if self._stop.is_set():
                    break
                teks = baris.rstrip("\r\n")
                with self._kunci:
                    self._buf.append(teks)
        except (ValueError, OSError) as e:
            # ValueError: "I/O operation on closed file" saat proses
            # dimatikan. Itu normal saat shutdown, bukan kegagalan.
            self._galat = f"{type(e).__name__}: {e}"
        finally:
            self._selesai = True

    # ── jembatan ke GUI ─────────────────────────────────────────────
    def ambil(self, maks: int = 200) -> list[str]:
        """
        Ambil baris yang tersedia. SELALU kembali seketika.

        Tidak pernah memblokir, tidak pernah melempar exception.
        """
        keluar: list[str] = []
        with self._kunci:
            while self._buf and len(keluar) < maks:
                keluar.append(self._buf.popleft())
        return keluar

    def ada_isi(self) -> bool:
        with self._kunci:
            return bool(self._buf)

    def jumlah_tersisa(self) -> int:
        with self._kunci:
            return len(self._buf)

    @property
    def selesai(self) -> bool:
        """True kalau stream sudah EOF (proses anak kemungkinan mati)."""
        return self._selesai

    @property
    def galat(self) -> str | None:
        return self._galat


__all__ = ["PembacaLog"]
