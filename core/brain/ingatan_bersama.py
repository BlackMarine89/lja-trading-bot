"""Ingatan bersama Mac + PC Lucky ("blend brain", 29 Okt 2026, pilihan Pemilik: "ingatan bersama").

Kedua bot tetap memutuskan sendiri (kunci & LLM masing-masing), tetapi PENGALAMAN digabung: sampel kandidat bayangan, label exit nyata,
dan hasil trade belajar milik bot lain ikut dihitung oleh bukti setup, skor kualitas, aturan belajar dan pergantian arah.
Tidak ada kunci API, prompt, atau jawaban LLM yang dipertukarkan — hanya data hasil (angka & fitur).

Salinan data bot lain ditaruh scripts/sinkron_ingatan.sh (dari Mac, tiap 30 mnt) di data/brain/peer/<nama>/:
  gate_bayangan.jsonl  bayangan_exit_nyata.jsonl  trade_belajar.jsonl
Duplikat (kandidat yang sama dinilai kedua bot: pair + bucket 2 jam + arah sama) dihitung SEKALI. INGATAN_BERSAMA=off mematikan.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
PEER = Path(os.environ.get("INGATAN_BERSAMA_DIR", str(_REPO / "data" / "brain" / "peer")))


def aktif() -> bool:
    return os.environ.get("INGATAN_BERSAMA", "on").strip().lower() != "off"


def baris(nama: str) -> list[dict]:
    """Semua baris JSON berkas `nama` dari tiap bot lain; tiap baris diberi 'sumber' = nama folder bot itu."""
    out: list[dict] = []
    if not aktif() or not PEER.is_dir():
        return out
    for d in sorted(PEER.iterdir()):
        p = d / nama
        if not p.is_file():
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    try:
                        x = json.loads(ln)
                    except ValueError:
                        continue
                    if isinstance(x, dict):
                        x["sumber"] = d.name
                        out.append(x)
        except OSError:
            continue
    return out


def kunci(d: dict) -> str:
    return f"{d.get('pair')}|{d.get('bucket')}|{d.get('arah') or (d.get('fitur') or {}).get('arah') or ''}"


def gabung(milik: list[dict], lain: list[dict], kunci_fn=kunci) -> list[dict]:
    """milik + lain tanpa duplikat (milik sendiri didahulukan)."""
    ada = {kunci_fn(x) for x in milik}
    return milik + [x for x in lain if kunci_fn(x) not in ada]


def status() -> dict:
    s = {"aktif": aktif(), "peer": {}}
    if PEER.is_dir():
        for d in sorted(PEER.iterdir()):
            if d.is_dir():
                s["peer"][d.name] = {f.name: {"baris": sum(1 for _ in open(f, encoding="utf-8", errors="replace")), "ubah": f.stat().st_mtime}
                                     for f in d.glob("*.jsonl")}
    return s


_SINKRON: dict = {"proc": None}


def sinkron_latar() -> bool:
    """Jalankan scripts/sinkron_ingatan.sh di latar (opsi b Pemilik 29 Okt 2026: bot sendiri yang menyinkronkan tiap siklus belajar 30 mnt).
    Hanya di mesin yang punya skripnya & bukan Windows (PC menerima salinan dari Mac). Tidak menunggu, tidak dobel. INGATAN_SINKRON=off mematikan."""
    import subprocess
    skrip = _REPO / "scripts" / "sinkron_ingatan.sh"
    if (os.name == "nt" or not aktif() or not skrip.is_file()
            or os.environ.get("INGATAN_SINKRON", "on").strip().lower() == "off"):
        return False
    p = _SINKRON.get("proc")
    if p is not None and p.poll() is None:                         # putaran sebelumnya belum selesai (jaringan lambat)
        return False
    try:
        log = open(_REPO / "logs" / "sinkron_ingatan.out", "a")
        _SINKRON["proc"] = subprocess.Popen(["/bin/bash", str(skrip)], cwd=str(_REPO), stdout=log, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False
