"""
Pembanding bayangan — rule engine tetap berpikir, tidak lagi bertindak.

KENAPA TIDAK DIHAPUS SAJA
════════════════════════════════════════════════════════════════════════
Menghapus rule engine dari jalur entry akan membuat kode lebih bersih,
dan menghilangkan satu-satunya cara menjawab pertanyaan yang pasti muncul
dua minggu lagi: "apakah Hermes benar-benar lebih baik, atau pasarnya
saja yang sedang bagus?"

Tanpa pembanding, satu-satunya jawaban adalah membandingkan periode
berbeda — dan itu perbandingan yang sudah terbukti menyesatkan di proyek
ini: aturan yang sama memberi -7,2% dan +164,9% di dua paruh waktu
berbeda.

Bayangan menyelesaikan itu: KEDUA otak menghadapi pasar yang SAMA, pada
detik yang SAMA. Selisihnya bersih dari pengaruh regime.

YANG DICATAT
────────────────────────────────────────────────────────────────────────
Untuk tiap kandidat yang dievaluasi: apa yang akan diputuskan rule
engine, dan apa yang diputuskan Hermes. Tidak ada eksekusi, tidak ada
posisi, tidak ada uang — hanya catatan.

BIAYANYA HARUS MENDEKATI NOL
────────────────────────────────────────────────────────────────────────
Ini berjalan di jalur entry yang panas. Kalau ia lambat, ia memperlambat
keputusan sungguhan. Maka: tulis saja, jangan hitung apa pun di sini, dan
jangan pernah melempar exception ke pemanggil.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PATH = os.path.join(_REPO, "data", "analytics", "brain_shadow.jsonl")


def catat(
    *,
    pair: str,
    candidate_id: str = "",
    rule_akan: str = "",
    rule_skor: float | None = None,
    rule_alasan: str = "",
    hermes_aksi: str = "",
    hermes_confidence: float | None = None,
    hermes_size_pct: float | None = None,
    yang_terjadi: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    """
    Catat satu perbandingan. Tidak pernah melempar.

    `yang_terjadi` adalah tindakan NYATA yang diambil bot — supaya nanti
    bisa dibedakan "Hermes mau masuk tapi pagar menolak" dari "Hermes
    memang tidak mau masuk". Tanpa field itu, pagar akan terlihat seperti
    keputusan Hermes.
    """
    try:
        rec = {
            "ts": round(time.time(), 3),
            "pair": pair,
            "candidate_id": candidate_id,
            "rule_akan": rule_akan,              # "enter" | "skip" | ""
            "rule_skor": rule_skor,
            "rule_alasan": rule_alasan[:120] if rule_alasan else "",
            "hermes_aksi": hermes_aksi,
            "hermes_confidence": hermes_confidence,
            "hermes_size_pct": hermes_size_pct,
            "yang_terjadi": yang_terjadi,        # "entered" | "blocked:..." | "none"
        }
        if extra:
            for k, v in extra.items():
                rec.setdefault(k, v)
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        with open(_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        log.debug("[SHADOW] gagal mencatat", exc_info=True)


def ringkas(batas: int = 5000) -> dict[str, Any]:
    """
    Ringkasan kesepakatan antara dua otak.

    Ini BUKAN ukuran siapa yang lebih untung — hanya seberapa sering
    keduanya sepakat. Untuk untung/rugi, bandingkan hasil trade nyata.
    """
    try:
        if not os.path.isfile(_PATH):
            return {"baris": 0}
        rows = []
        with open(_PATH, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
        rows = rows[-batas:]
        if not rows:
            return {"baris": 0}

        keduanya = [r for r in rows if r.get("rule_akan") and r.get("hermes_aksi")]
        sepakat = sum(
            1 for r in keduanya
            if (r["rule_akan"] == "enter") == (r["hermes_aksi"] == "enter")
        )
        hanya_h = sum(
            1 for r in keduanya
            if r["hermes_aksi"] == "enter" and r["rule_akan"] != "enter"
        )
        hanya_r = sum(
            1 for r in keduanya
            if r["rule_akan"] == "enter" and r["hermes_aksi"] != "enter"
        )
        diblokir = sum(1 for r in rows if str(r.get("yang_terjadi", "")).startswith("blocked"))
        return {
            "baris": len(rows),
            "bisa_dibandingkan": len(keduanya),
            "sepakat": sepakat,
            "sepakat_pct": round(sepakat / len(keduanya) * 100, 1) if keduanya else None,
            "hanya_hermes_masuk": hanya_h,
            "hanya_rule_masuk": hanya_r,
            "diblokir_pagar": diblokir,
            "catatan": (
                "Sepakat tinggi berarti Hermes tidak menambah apa pun di atas "
                "rule engine. Sepakat rendah berarti keduanya melihat pasar "
                "secara berbeda — itu baru menarik, dan harus diuji lewat "
                "hasil trade, bukan lewat angka ini."
            ),
        }
    except Exception:
        return {"baris": 0, "error": True}
