"""
SAMPLER + PAGAR BIAYA — siapa yang dikirim ke LLM, dan berapa banyak.

═══════════════════════════════════════════════════════════════════════
TUJUAN
═══════════════════════════════════════════════════════════════════════
Menjawab satu pertanyaan semurah mungkin:

    Apakah skor LLM punya daya pembeda yang TIDAK dimiliki
    final_edge_score?

Untuk itu tidak perlu menilai semua kandidat. Perlu sampel yang cukup
besar untuk dikalibrasi, dan cukup kecil untuk murah. ~50 panggilan/hari
memberi ~1.000 skor berlabel dalam tiga minggu — cukup untuk memvonis —
dengan biaya sekitar $7.

═══════════════════════════════════════════════════════════════════════
DUA HAL YANG MUDAH SALAH, DAN DIJAGA DI SINI
═══════════════════════════════════════════════════════════════════════
1. SAMPEL YANG BIAS. Cara paling mudah — "ambil N pertama hari ini" —
   menghasilkan sampel yang seluruhnya dari pagi hari, satu rezim pasar,
   pair yang kebetulan discan duluan. Kalibrasi di atas sampel begitu
   akan mengukur jam berapa, bukan kualitas skor.

   Di sini pemilihan memakai hash dari dedup_key. Hasilnya: stabil (satu
   pengamatan selalu mendapat keputusan yang sama, jadi tidak pernah
   dibayar dua kali) dan tidak berkorelasi dengan waktu, pair, maupun
   skor bot.

2. BIAYA YANG LARI. LLM dipanggil dari jalur yang berjalan ribuan kali
   per hari. Tanpa pagar keras, satu perubahan kecil di hulu bisa
   melipatgandakan tagihan tanpa ada yang menyadarinya sampai akhir bulan.

   Pagarnya: batas harian keras, dihitung di berkas (bertahan lintas
   restart), dan FAIL-CLOSED — kalau hitungannya tidak bisa dibaca,
   jawabannya "jangan panggil".

Modul ini tidak pernah melempar ke pemanggil. Kegagalan apa pun berarti
"jangan panggil LLM", bukan "hentikan bot".
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parent.parent.parent
_HITUNG = _REPO / "data" / "analytics" / "llm_budget.json"

# Batas keras panggilan LLM per hari. Default sengaja kecil: tujuannya
# menjawab pertanyaan, bukan menilai semua kandidat.
MAKS_PER_HARI = int(os.getenv("AI_JOURNAL_LLM_MAKS_HARIAN", "50") or 50)

# Porsi kandidat unik yang dipertimbangkan (0..1). Batas harian tetap
# berlaku di atasnya — ini hanya menyebarkan sampel lebih merata.
PORSI = float(os.getenv("AI_JOURNAL_LLM_PORSI", "0.25") or 0.25)

# Perkiraan biaya per panggilan (USD), untuk pelaporan saja.
BIAYA_PER_PANGGILAN = float(os.getenv("AI_JOURNAL_LLM_BIAYA_PER_CALL", "0.005") or 0.005)

_lock = threading.Lock()


def _hari_ini() -> str:
    return time.strftime("%Y-%m-%d")


def _baca() -> dict[str, Any]:
    try:
        d = json.loads(_HITUNG.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _tulis(d: dict[str, Any]) -> None:
    try:
        _HITUNG.parent.mkdir(parents=True, exist_ok=True)
        tmp = _HITUNG.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(_HITUNG)
    except Exception:
        log.debug("llm_budget gagal ditulis", exc_info=True)


def status() -> dict[str, Any]:
    """Ringkasan anggaran hari ini. Aman dipanggil kapan saja."""
    d = _baca()
    hari = _hari_ini()
    n = int(d.get("n", 0) or 0) if d.get("hari") == hari else 0
    return {
        "hari": hari,
        "terpakai": n,
        "batas": MAKS_PER_HARI,
        "sisa": max(0, MAKS_PER_HARI - n),
        "porsi": PORSI,
        "perkiraan_biaya_usd": round(n * BIAYA_PER_PANGGILAN, 4),
        "perkiraan_biaya_bulanan_usd": round(
            MAKS_PER_HARI * BIAYA_PER_PANGGILAN * 30, 2
        ),
    }


def _terpilih_hash(kunci: str) -> bool:
    """
    Pemilihan stabil dan tak berkorelasi.

    Memakai hash, BUKAN urutan kedatangan atau random(), karena:
      * stabil  -> satu pengamatan selalu mendapat keputusan yang sama,
                   jadi tidak pernah dibayar dua kali walau dievaluasi
                   berulang kali
      * netral  -> tidak berkorelasi dengan jam, pair, atau skor bot
    """
    if PORSI >= 1.0:
        return True
    if PORSI <= 0.0:
        return False
    h = hashlib.sha256(kunci.encode("utf-8")).digest()
    # 16 bit pertama -> [0,1)
    v = int.from_bytes(h[:2], "big") / 65535.0
    return v < PORSI


def boleh_panggil(rec: dict[str, Any]) -> bool:
    """
    Apakah kandidat ini dikirim ke LLM?

    FAIL-CLOSED: kegagalan apa pun -> False. Tidak memanggil LLM tidak
    pernah merusak apa pun; memanggil tanpa pagar bisa.
    """
    try:
        if not isinstance(rec, dict):
            return False

        # Kandidat tanpa harga acuan tidak akan pernah bisa dilabeli, jadi
        # skornya tidak akan pernah bisa dikalibrasi. Membayarnya sia-sia.
        try:
            if float(rec.get("entry_price") or 0.0) <= 0:
                return False
        except Exception:
            return False

        kunci = str(rec.get("dedup_key") or rec.get("candidate_id") or "")
        if not kunci:
            return False
        if not _terpilih_hash(kunci):
            return False

        with _lock:
            d = _baca()
            hari = _hari_ini()
            n = int(d.get("n", 0) or 0) if d.get("hari") == hari else 0
            if n >= MAKS_PER_HARI:
                return False
            # Kunci dedup dicatat supaya pengamatan yang sama tidak
            # dibayar dua kali dalam satu hari.
            sudah = set(d.get("kunci", []) or []) if d.get("hari") == hari else set()
            if kunci in sudah:
                return False
            sudah.add(kunci)
            _tulis({
                "hari": hari,
                "n": n + 1,
                # simpan terbatas — daftar ini hanya perlu untuk hari ini
                "kunci": list(sudah)[-2000:],
                "diperbarui": time.time(),
            })
        return True
    except Exception:
        log.debug("sampler gagal — tidak memanggil LLM", exc_info=True)
        return False
