"""
Panel Otak — memantau Hermes sebagai pengambil keputusan.

EMPAT PERTANYAAN YANG HARUS DIJAWAB SEKALI PANDANG
════════════════════════════════════════════════════════════════════════
 1. Siapa yang sedang memutuskan, dan apakah otaknya hidup?
 2. Kalau bot jarang masuk posisi — kenapa?
 3. Apa bedanya keputusan Hermes dengan rule engine?
 4. Hasilnya bagaimana?

Panel lama menjawab pertanyaan yang berbeda: seberapa bagus skor sinyal,
bagaimana ML menilai, sektor mana yang kuat. Semua itu menjelaskan proses
yang SUDAH TIDAK MEMUTUSKAN. Membiarkannya bukan sekadar berantakan — ia
menyesatkan, karena pembaca akan mengira angka itu menjelaskan kenapa
sebuah trade terjadi.

PRINSIP TAMPILAN
────────────────────────────────────────────────────────────────────────
 * Tidak tahu -> None, ditampilkan "—". Jangan pernah 0 palsu.
 * Profit factor tanpa kerugian -> None, bukan tak hingga.
 * Setiap angka yang bisa disalahpahami membawa `catatan`-nya sendiri.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _p(*parts: str) -> str:
    return os.path.join(_REPO, *parts)


_MAKS_EKOR_BYTE = 4 * 1024 * 1024


def _baca_jsonl(path: str, ekor: int = 500) -> list[dict]:
    """
    Baca `ekor` baris TERAKHIR tanpa membaca seluruh file.

    Versi lama menelan file utuh lalu membuang semuanya kecuali ekornya. Itu
    O(ukuran file) setiap kali panel dibuka, dan brain_rejects.jsonl tumbuh
    tanpa batas — panel Otak jadi >45 detik dan menyandera seluruh dashboard
    (endpoint lain ikut melambat karena thread-nya rebutan). Sekarang kita
    seek ke akhir file dan hanya membaca potongan terakhirnya.
    """
    try:
        if not os.path.isfile(path):
            return []
        ukuran = os.path.getsize(path)
        with open(path, "rb") as fh:
            if ukuran > _MAKS_EKOR_BYTE:
                fh.seek(ukuran - _MAKS_EKOR_BYTE)
                fh.readline()  # buang baris pertama yang kemungkinan terpotong
            potongan = fh.read()
        rows: list[dict] = []
        for line in potongan.decode("utf-8", "replace").splitlines()[-ekor:]:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
        return rows
    except Exception:
        return []


def _wewenang() -> dict[str, Any]:
    """Siapa yang memutuskan, dan apakah otaknya hidup."""
    try:
        from core.brain import guardrails as G
        from core.brain import router as R

        st = R.status()
        st["pagar"] = G.ringkas_batas()
        st["pagar"]["maks_stop_pct"] = G.maks_stop_pct()
        st["pagar"]["min_rr"] = G.min_rr()
        st["catatan"] = (
            "wewenang='hermes' berarti Hermes yang memutuskan. "
            "'rule' berarti keputusan Hermes dicatat sebagai bayangan "
            "tapi TIDAK dieksekusi."
        )
        return st
    except Exception as e:                                # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _penolakan() -> dict[str, Any]:
    """
    Kenapa keputusan Hermes tidak jadi posisi.

    Ini panel yang paling sering dibutuhkan saat bot tiba-tiba diam.
    Pelajaran gerbang stochastic: ia menolak 43 kandidat/24 jam tanpa
    jejak, dan sempat terbaca sebagai "kandidat tidak pernah sampai".
    """
    kontrak = _baca_jsonl(_p("data", "analytics", "brain_rejects.jsonl"), 800)
    pagar = _baca_jsonl(_p("data", "analytics", "brain_guardrails.jsonl"), 800)

    cutoff = time.time() - 24 * 3600
    k24 = [r for r in kontrak if float(r.get("ts") or 0) >= cutoff]
    p24 = [r for r in pagar if float(r.get("ts") or 0) >= cutoff]

    return {
        "kontrak_24j": len(k24),
        "kontrak_alasan": dict(
            Counter(str(r.get("alasan", "?"))[:70] for r in k24).most_common(8)
        ),
        "pagar_24j": len(p24),
        "pagar_jenis": dict(Counter(str(r.get("jenis", "?")) for r in p24).most_common()),
        "pagar_alasan": dict(
            Counter(str(r.get("alasan", "?"))[:70] for r in p24
                    if r.get("jenis") == "tolak").most_common(6)
        ),
        "catatan": (
            "Penolakan KONTRAK berasal dari sisi Hermes (format/isi keputusan). "
            "Penolakan PAGAR berasal dari batas bot (eksposur, posisi, R:R). "
            "Bedakan keduanya sebelum menyimpulkan siapa yang bermasalah."
        ),
    }


def _bayangan() -> dict[str, Any]:
    """Seberapa sering Hermes dan rule engine sependapat."""
    try:
        from core.brain import shadow

        return shadow.ringkas()
    except Exception as e:                                # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _hasil() -> dict[str, Any]:
    """Hasil dari keputusan Hermes sendiri."""
    try:
        from dashboard.hermes_api import _hasil_saya

        d = _hasil_saya(limit=20)
        d.pop("terakhir", None)          # panel butuh ringkasan, bukan daftar
        return d
    except Exception as e:                                # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _aliran() -> dict[str, Any]:
    """Keputusan masuk -> berapa yang jadi posisi."""
    try:
        from core.brain import source as S

        d = S.ringkas()
        d["catatan"] = (
            "Selisih besar antara 'usulan_masuk_berlaku' dan posisi nyata "
            "bukan otomatis masalah — pagar diversifikasi (1 posisi/pair) "
            "memang membuang banyak usulan berulang."
        )
        return d
    except Exception as e:                                # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


_CACHE: dict[str, Any] = {"ts": 0.0, "payload": None}
_CACHE_TTL_S = 15.0


def build_brain_authority_panel() -> dict[str, Any]:
    """Payload untuk section 'otak' (di-cache pendek — lihat _baca_jsonl)."""
    now = time.time()
    if _CACHE["payload"] is not None and (now - _CACHE["ts"]) < _CACHE_TTL_S:
        return dict(_CACHE["payload"])
    payload = _susun_panel()
    _CACHE["ts"] = now
    _CACHE["payload"] = payload
    return dict(payload)


def _susun_panel() -> dict[str, Any]:
    return {
        "wewenang": _wewenang(),
        "aliran_keputusan": _aliran(),
        "penolakan": _penolakan(),
        "bayangan": _bayangan(),
        "hasil_hermes": _hasil(),
        "dibuat": int(time.time()),
    }
