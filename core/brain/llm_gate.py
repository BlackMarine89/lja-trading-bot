"""Gerbang antrean untuk model LLM lokal (satu model, satu GPU).

Jalur HOLD (tinjau posisi, mendesak) didahulukan atas jalur ENTRY (pipeline panjang): tiap panggilan lokal masuk satu per satu, dan
bila ada panggilan hold yang menunggu, panggilan entry berikutnya menunggu giliran. Panggilan entry yang SEDANG berjalan tidak
dipotong (maks satu panggilan). Tidak berpengaruh pada panggilan cloud. Matikan dengan ORCH_V2_GATE=0.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time

_cond = threading.Condition()
_busy = False
_hold_menunggu = 0
_entry_menunggu = 0
_stat = {"hold_tunggu_s": 0.0, "entry_tunggu_s": 0.0, "n_hold": 0, "n_entry": 0}


def aktif() -> bool:
    return os.environ.get("ORCH_V2_GATE", "1").strip().lower() not in ("0", "false", "off", "no")


def prioritas() -> str:
    try:
        from core.brain import v2_live as _live
        return "hold" if _live._jalur_var.get() == "hold" else "entry"
    except Exception:                                                  # noqa: BLE001
        return "entry"


def _ambil(prio: str, maks_tunggu: float) -> bool:
    """prio: 'hold' (didahulukan) > 'entry' > 'rendah' (bayangan/tugas ringan: hanya jalan bila tak ada hold/entry yang menunggu)."""
    global _busy, _hold_menunggu, _entry_menunggu
    t0 = time.time()
    with _cond:
        if prio == "hold":
            _hold_menunggu += 1
        elif prio == "entry":
            _entry_menunggu += 1
        try:
            while _busy or (prio != "hold" and _hold_menunggu > 0) or (prio == "rendah" and _entry_menunggu > 0):
                sisa = maks_tunggu - (time.time() - t0)
                if sisa <= 0:
                    return False
                _cond.wait(timeout=min(1.0, sisa))
            _busy = True
        finally:
            if prio == "hold":
                _hold_menunggu -= 1
            elif prio == "entry":
                _entry_menunggu -= 1
    w = time.time() - t0
    _stat["hold_tunggu_s" if prio == "hold" else "entry_tunggu_s"] += w
    _stat["n_hold" if prio == "hold" else "n_entry"] += 1
    return True


def _lepas() -> None:
    global _busy
    with _cond:
        _busy = False
        _cond.notify_all()


@contextlib.contextmanager
def giliran(prio: str | None = None, maks_tunggu: float = 600.0):
    """Konteks sinkron (utas): `with giliran(): panggil_model()`. Bila gerbang mati/terlalu lama menunggu, lanjut tanpa antre."""
    if not aktif():
        yield
        return
    ok = _ambil(prio or prioritas(), maks_tunggu)
    try:
        yield
    finally:
        if ok:
            _lepas()


@contextlib.asynccontextmanager
async def giliran_async(prio: str | None = None, maks_tunggu: float = 600.0):
    """Konteks async: menunggu di utas pelaksana agar event loop tidak terblokir."""
    if not aktif():
        yield
        return
    p = prio or prioritas()
    ok = await asyncio.get_running_loop().run_in_executor(None, _ambil, p, maks_tunggu)
    try:
        yield
    finally:
        if ok:
            _lepas()


def statistik() -> dict:
    return dict(_stat)


_MEM = {"t": 0.0, "ok": True}


def memori_aman(maks_swap_mb: float | None = None, min_bebas_pct: float | None = None) -> bool:
    """Apakah Mac cukup lega untuk beban LLM lokal TAMBAHAN (bayangan/tugas ringan)? Swap terpakai & persentase memori bebas, di-cache 60 dtk.
    Gagal membaca -> dianggap aman. Batas: LOKAL_MAKS_SWAP_MB (bawaan 2700), LOKAL_MIN_BEBAS_PCT (bawaan 15)."""
    now = time.time()
    if now - _MEM["t"] < 60:
        return _MEM["ok"]
    import re as _re
    import subprocess
    ok = True
    try:
        maks = float(maks_swap_mb if maks_swap_mb is not None else os.environ.get("LOKAL_MAKS_SWAP_MB", "2700") or 2700)
        minb = float(min_bebas_pct if min_bebas_pct is not None else os.environ.get("LOKAL_MIN_BEBAS_PCT", "15") or 15)
        sw = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=3).stdout
        m = _re.search(r"used = ([\d.]+)M", sw)
        if m and float(m.group(1)) > maks:
            ok = False
        mp = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=5).stdout
        m2 = _re.search(r"free percentage: (\d+)%", mp)
        if m2 and float(m2.group(1)) < minb:
            ok = False
    except Exception:                                                  # noqa: BLE001
        ok = True
    _MEM["t"], _MEM["ok"] = now, ok
    return ok
