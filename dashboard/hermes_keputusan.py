"""
Jalur TULIS keputusan Hermes — dari VPS ke bot.

═══════════════════════════════════════════════════════════════════════
KENAPA MODUL INI ADA
═══════════════════════════════════════════════════════════════════════
Sampai 28 Sep 2026, /api/hermes/* hanya menerima GET (kecuali /hypothesis
yang mengusulkan ATURAN, bukan perintah trading). Artinya Hermes di VPS
bisa membaca segalanya tapi tidak bisa memutuskan apa pun: satu-satunya
penulis keputusan adalah skrip deterministik di Mac.

Pemilik mengharapkan Hermes mengelola entry, hold, dan exit. Tanpa jalur
ini, harapan itu mustahil — bukan tertunda, melainkan tidak punya jalan.

═══════════════════════════════════════════════════════════════════════
YANG **TIDAK** DILONGGARKAN OLEH MODUL INI
═══════════════════════════════════════════════════════════════════════
Ini permukaan dengan hak tertinggi di seluruh sistem: sesuatu di luar
mesin ini bisa membuka dan menutup posisi. Jadi ia BERDIRI DI ATAS
pengaman yang sudah ada, bukan di sampingnya:

  1. Gerbang asal (dashboard/server.py)  — permintaan luar ditolak kecuali
     diizinkan eksplisit; mode paper tetap localhost-only apa pun isi .env
  2. token_ok()                          — perbandingan waktu-tetap,
     fail-closed (token kosong = permukaan MATI)
  3. rate_ok()                           — batas laju per menit
  4. core/brain/contract.parse()         — SETIAP keputusan divalidasi:
     field wajib, NaN/inf, basi, R:R <= 1, pair cacat, candidate_id kosong
  5. core/brain/guardrails               — dipakai saat keputusan DIBACA di
     gerbang entry: size dijepit, eksposur/posisi/rugi harian menolak

Modul ini TIDAK memutuskan apa pun dan TIDAK melewati satu pun lapisan di
atas. Ia hanya menaruh usulan ke antrean yang sama yang dipakai otak lokal,
sehingga seluruh mesin validasi yang sudah teruji tetap berlaku.

Penolakan dicatat lewat contract.catat_tolak() — sama seperti keputusan
lokal — supaya sumber masalah selalu bisa dibedakan: salah di sisi Hermes
(kontrak) atau kena batas bot (pagar).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parent.parent
_DECISIONS = _REPO / "data" / "experiments" / "hermes_brain_decisions.jsonl"
_DETAK = _REPO / "data" / "experiments" / "hermes_brain_heartbeat.json"

# Satu kiriman tidak boleh memuat lebih dari ini. Bukan soal performa —
# kiriman raksasa adalah tanda sisi pengirim sedang kacau, dan menelannya
# bulat-bulat akan membanjiri antrean keputusan.
MAKS_PER_KIRIMAN = int(os.getenv("HERMES_MAKS_KEPUTUSAN_PER_KIRIMAN", "20") or 20)

AKSI_SAH = ("enter", "exit", "skip")


def _detak(info: dict[str, Any]) -> None:
    """Kiriman yang sah = tanda Hermes hidup, sama seperti otak lokal."""
    try:
        _DETAK.parent.mkdir(parents=True, exist_ok=True)
        d = {"ts": time.time(),
             "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
             "sumber": "vps"}
        d.update(info or {})
        tmp = _DETAK.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(_DETAK)
    except Exception:
        pass


def submit(payload: Any) -> dict[str, Any]:
    """
    Terima keputusan dari Hermes VPS.

    Bentuk yang diterima:
        {"keputusan": [ {...}, {...} ]}     atau satu objek langsung.

    Kembalikan ringkasan: berapa diterima, berapa ditolak, dan ALASAN tiap
    penolakan. Alasan dikembalikan apa adanya supaya sisi Hermes bisa
    memperbaiki dirinya sendiri — itu bagian dari umpan balik belajarnya.
    """
    if isinstance(payload, dict) and "keputusan" in payload:
        rows = payload.get("keputusan")
    else:
        rows = payload
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return {"ok": False, "error": "payload harus list atau {'keputusan': [...]}"}
    if not rows:
        return {"ok": True, "diterima": 0, "ditolak": 0, "alasan": [],
                "catatan": "kiriman kosong — tidak ada yang ditulis"}
    if len(rows) > MAKS_PER_KIRIMAN:
        return {"ok": False,
                "error": f"terlalu banyak: {len(rows)} > {MAKS_PER_KIRIMAN}"}

    try:
        from core.brain import contract
    except Exception as exc:
        return {"ok": False, "error": f"kontrak tak bisa dimuat: {type(exc).__name__}"}

    sekarang = time.time()
    sah: list[dict] = []
    alasan: list[dict] = []

    for i, rec in enumerate(rows):
        if not isinstance(rec, dict):
            alasan.append({"indeks": i, "alasan": "bukan objek JSON"})
            continue
        rec = dict(rec)
        rec.setdefault("decided_at", sekarang)
        aksi = str(rec.get("action") or "").strip().lower()
        if aksi not in AKSI_SAH:
            a = f"action tidak dikenal: {aksi!r} (harus salah satu dari {AKSI_SAH})"
            alasan.append({"indeks": i, "pair": rec.get("pair"), "alasan": a})
            try:
                contract.catat_tolak(rec, a)
            except Exception:
                pass
            continue

        # 'skip' dan 'exit' tidak melalui parse() — parse() dirancang untuk
        # keputusan MASUK (butuh stop/target/RR). Menjalankannya pada exit
        # akan menolak perintah yang sah. Keduanya tetap divalidasi minimal.
        if aksi in ("exit", "skip"):
            pair = str(rec.get("pair") or "").strip()
            cid = str(rec.get("candidate_id") or "").strip()
            if not pair or "/" not in pair or pair.count("/") != 1 or pair.startswith("/") or pair.endswith("/"):
                a = "pair kosong atau cacat"
            elif not cid:
                a = "candidate_id kosong — anti-duplikat mustahil"
            else:
                sah.append(rec)
                continue
            alasan.append({"indeks": i, "pair": pair, "alasan": a})
            try:
                contract.catat_tolak(rec, a)
            except Exception:
                pass
            continue

        # action == "enter" -> validasi penuh oleh kontrak yang sudah ada.
        try:
            contract.parse(rec, sekarang=sekarang)
            sah.append(rec)
        except Exception as exc:
            a = str(exc) or type(exc).__name__
            alasan.append({"indeks": i, "pair": rec.get("pair"), "alasan": a})
            try:
                contract.catat_tolak(rec, a)
            except Exception:
                pass

    ditulis = 0
    if sah:
        try:
            _DECISIONS.parent.mkdir(parents=True, exist_ok=True)
            with _DECISIONS.open("a", encoding="utf-8") as fh:
                for rec in sah:
                    rec.setdefault("sumber", "vps")
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    ditulis += 1
        except Exception as exc:
            return {"ok": False, "error": f"gagal menulis: {type(exc).__name__}",
                    "divalidasi": len(sah)}

    _detak({"enter": sum(1 for r in sah if r.get("action") == "enter"),
            "exit": sum(1 for r in sah if r.get("action") == "exit"),
            "ditolak": len(alasan)})

    return {
        "ok": True,
        "diterima": ditulis,
        "ditolak": len(alasan),
        "alasan": alasan,
        "catatan": (
            "Diterima = lolos kontrak dan masuk antrean. Itu BELUM berarti "
            "dieksekusi: pagar (eksposur, posisi, rugi harian, R:R) menilai "
            "lagi saat keputusan dibaca di gerbang entry. Cek "
            "/api/hermes/status_otak untuk hasil akhirnya."
        ),
    }
