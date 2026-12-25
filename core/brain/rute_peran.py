"""Rute per peran: model TERBAIK tiap sumber API dipakai lebih dulu, tersebar antar anggota, cadangan lintas sumber (1 Nov 2026).

Pemilik: "model yang paling prime dijalankan dulu bersamaan dari masing-masing api, baru kemudian model backup, untuk meringankan
token dari masing-masing sumber". Dulu semua peran memakai urutan cadangan yang sama (Ollama/VPS -> NVIDIA -> Gemini -> MiMo -> lokal),
sehingga beban menumpuk di satu sumber dan begitu sumber itu kena batas, semua peran jatuh bersamaan.

Sekarang tiap anggota tim (orchestrator_v2._stage_calls / _call_pemeriksa) diberi RANTAI sumber sendiri; anggota-anggota satu divisi
memulai dari sumber yang BERBEDA dan dipanggil paralel seperti biasa. Sumber yang sedang penuh (batas per menit / jeda 429 di modul
masing-masing) dilewati seketika, tanpa menunggu galat. Bila seluruh rantai gagal -> jalur lama (yang berakhir di model lokal),
jadi model lokal tetap cadangan TERAKHIR.

Sumber dalam rantai:  nvidia:<id model NIM>   mimo:<id model>   gemini (kumpulan rotasi kuota gratis)
Format RUTE_PERAN (opsional, menimpa bawaan per divisi):
  "analis_pasar=nvidia:nvidia/nemotron-3-ultra-550b-a55b>mimo:mimo-v2.6-pro>gemini|mimo:mimo-v2.6-pro>gemini;panel_posisi/gemma4:31b=..."
  divisi=rantai|rantai|...  -> anggota ke-i memakai rantai ke-(i mod n);  divisi/nama_model=rantai -> khusus satu anggota.
RUTE_MODE=off mematikan (kembali ke jalur lama sepenuhnya). Ingatan/data bot tidak disentuh — hanya jalur panggilan LLM.
"""
from __future__ import annotations

import itertools
import logging
import os
import time

log = logging.getLogger("rute_peran")

_N_ULTRA = "nvidia:nvidia/nemotron-3-ultra-550b-a55b"
_N_MINI = "nvidia:minimaxai/minimax-m3.1-flash"
_N_LIGHT = "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b"
_M_PRO = "mimo:mimo-v2.6-pro"
_M_FLASH = "mimo:mimo-v2.6-flash"
_G = "gemini"

# Divisi berat-nalar mulai dari model besar (NVIDIA ultra / MiMo pro); divisi sering & cepat (panel posisi ±350 siklus/hari) mulai dari
# model flash; tiap anggota mulai dari sumber berbeda supaya beban tersebar.
BAWAAN: dict[str, list[list[str]]] = {
    "analis_pasar":   [[_N_ULTRA, _M_PRO, _G], [_M_PRO, _N_ULTRA, _G], [_G, _M_FLASH, _N_MINI]],
    "analis_konteks": [[_G, _M_FLASH, _N_MINI], [_M_FLASH, _G, _N_MINI]],
    "penantang":      [[_M_PRO, _N_MINI, _G], [_N_MINI, _M_PRO, _G]],
    "risk_reviewer":  [[_M_PRO, _N_MINI, _G], [_N_MINI, _M_FLASH, _G]],
    "juri":           [[_M_PRO, _N_ULTRA, _G]],
    "keuangan":       [[_M_FLASH, _N_MINI, _G], [_N_MINI, _M_FLASH, _G], [_G, _M_FLASH, _N_MINI]],
    "panel_posisi":   [[_M_FLASH, _N_MINI, _G], [_N_MINI, _G, _M_FLASH], [_G, _M_FLASH, _N_MINI]],
    "auditor":        [[_N_LIGHT, _M_FLASH, _G], [_M_FLASH, _N_LIGHT, _G]],
}
_CACHE: dict = {"env": None, "peta": None}
_GILIRAN: dict[str, itertools.count] = {}                         # anggota yang dipanggil sendirian: rantai bergiliran per divisi


def aktif() -> bool:
    return os.environ.get("RUTE_MODE", "on").strip().lower() != "off"


def _peta() -> tuple[dict, dict]:
    """(per_divisi, per_anggota) dari BAWAAN + RUTE_PERAN."""
    env = os.environ.get("RUTE_PERAN", "").strip()
    if _CACHE["env"] == env and _CACHE["peta"] is not None:
        return _CACHE["peta"]
    divisi = {k: [list(r) for r in v] for k, v in BAWAAN.items()}
    anggota: dict[str, list[str]] = {}
    for bagian in [b for b in env.split(";") if "=" in b]:
        kunci, _, nilai = bagian.partition("=")
        rantai = [[s.strip() for s in r.split(">") if s.strip()] for r in nilai.split("|") if r.strip()]
        if not rantai:
            continue
        kunci = kunci.strip()
        if "/" in kunci:
            anggota[kunci] = rantai[0]
        else:
            divisi[kunci] = rantai
    _CACHE.update(env=env, peta=(divisi, anggota))
    return divisi, anggota


def rantai(stage: str | None, nama: str, indeks: int | None = None) -> list[str]:
    """Rantai sumber untuk satu anggota; [] bila divisi tidak diatur (pakai jalur lama)."""
    if not aktif() or not stage:
        return []
    divisi, anggota = _peta()
    if f"{stage}/{nama}" in anggota:
        return anggota[f"{stage}/{nama}"]
    daftar = divisi.get(stage) or []
    if not daftar:
        return []
    i = indeks if indeks is not None else next(_GILIRAN.setdefault(stage, itertools.count()))
    return daftar[i % len(daftar)]


async def panggil(session, stage: str | None, nama: str, prompt: str, system: str, timeout: float,
                  indeks: int | None = None, valid=None) -> dict | None:
    """Coba rantai sumber anggota ini; hasil pertama yang berisi (dan lolos `valid` bila diberikan) dikembalikan.
    None bila rantai kosong / semua sumber penuh atau gagal -> pemanggil memakai jalur lama."""
    r_ = rantai(stage, nama, indeks)
    for sumber in r_:
        jenis, _, mid = sumber.partition(":")
        t0 = time.time()
        teks, mesin = "", mid
        try:
            if jenis == "nvidia":
                from core.brain import nvidia_nim as _nv
                if not _nv.aktif():
                    continue
                teks, mesin = await _nv.panggil_async(session, prompt, system, min(max(timeout, 20), 90), model_id=mid)
            elif jenis == "mimo":
                from core.brain import mimo as _mm
                if not _mm.aktif():
                    continue
                teks = await _mm.panggil_async(prompt, system, min(max(timeout, 20), 90), mid)
            elif jenis == "gemini":
                from core.brain import gemini_cadangan as _gem
                if not _gem.aktif():
                    continue
                teks, mesin = await _gem.panggil_async(session, prompt, system, "tim", min(max(timeout, 20), 60))
            else:
                continue
        except Exception:                                          # noqa: BLE001
            log.debug("[RUTE] %s/%s via %s gagal", stage, nama, sumber, exc_info=True)
            continue
        if not teks:
            continue
        hasil = {"model": nama, "ok": True, "response": teks, "via": f"{jenis}:{mesin or mid or jenis}", "error": "",
                 "latency_ms": int((time.time() - t0) * 1000), "rute": True}
        if valid is not None:
            try:
                if not valid(hasil):
                    log.info("[RUTE] %s/%s via %s: bukan struktur yang diharapkan -> sumber berikutnya", stage, nama, sumber)
                    continue
            except Exception:                                      # noqa: BLE001
                continue
        return hasil
    if r_:
        log.info("[RUTE] %s/%s: semua sumber rantai penuh/gagal -> jalur lama", stage, nama)
    return None
