"""Satu status rekonsiliasi bot <-> Bybit (20 Okt 2026, rekomendasi sinkronisasi no. 2).

Logika sinkron tersebar (penyelaras riwayat, ledger, adopsi short, angka penutupan, pemantau posisi/saldo, audit harian); masing-masing kini
MELAPOR ke satu berkas data/live/rekonsiliasi_status.json lewat catat(). ringkasan() memberi satu jawaban: semua cocok / ada selisih /
baru diperbaiki / gagal — dibaca dashboard (/api/rekonsiliasi). Komponen yang lama tidak melapor ditandai 'basi'.
Status: ok | diperbaiki (bot menyesuaikan catatannya ke Bybit) | selisih (perlu dilihat) | gagal (pemeriksaan tidak jalan).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

BERKAS = Path(__file__).resolve().parents[2] / "data" / "live" / "rekonsiliasi_status.json"
_KUNCI = threading.Lock()
# komponen -> batas basi (detik) — melebihi ini berarti pemeriksaannya berhenti melapor
KOMPONEN = {"riwayat": 600, "ledger": 600, "posisi_short": 600, "posisi": 900, "saldo": 900, "trade_tanpa_catatan": 1800,
            "angka_penutupan": None, "audit_harian": 30 * 3600, "aliran_modal": 1800}
LABEL = {"riwayat": "Riwayat trade = angka Bybit", "ledger": "Buku besar live", "posisi_short": "Posisi short (perpetual)",
         "posisi": "Posisi bot = bursa", "saldo": "Saldo bot = bursa", "trade_tanpa_catatan": "Trade Bybit tanpa catatan bot",
         "angka_penutupan": "Angka penutupan terakhir", "audit_harian": "Audit harian", "aliran_modal": "Setoran/penarikan dipisah dari PnL"}


def _baca() -> dict:
    try:
        return json.loads(BERKAS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def catat(komponen: str, status: str, detail: str = "") -> None:
    """Dipanggil tiap pemeriksaan. Status 'diperbaiki'/'selisih' juga disimpan sebagai kejadian terakhir (tidak tertimpa 'ok' berikutnya)."""
    try:
        with _KUNCI:
            d = _baca()
            k = d.setdefault(komponen, {})
            now = time.time()
            k.update(status=status, detail=str(detail)[:300], ts=now)
            if status in ("diperbaiki", "selisih", "gagal"):
                k["kejadian_terakhir"] = {"status": status, "detail": str(detail)[:300], "ts": now}
                k["jumlah_kejadian"] = int(k.get("jumlah_kejadian", 0)) + 1
            BERKAS.parent.mkdir(parents=True, exist_ok=True)
            tmp = BERKAS.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, BERKAS)
    except Exception:                                                  # noqa: BLE001
        pass


def ringkasan() -> dict:
    d, now = _baca(), time.time()
    baris, buruk = [], []
    for k, basi in KOMPONEN.items():
        x = d.get(k) or {}
        st = x.get("status") or "belum"
        if x and basi and now - float(x.get("ts") or 0) > basi:
            st = "basi"
        baris.append({"komponen": k, "label": LABEL.get(k, k), "status": st, "detail": x.get("detail", ""),
                      "umur_dtk": round(now - float(x.get("ts") or now)), "kejadian_terakhir": x.get("kejadian_terakhir"),
                      "jumlah_kejadian": x.get("jumlah_kejadian", 0)})
        if st in ("selisih", "gagal", "basi"):
            buruk.append(k)
    status = "selisih" if any(d.get(k, {}).get("status") == "selisih" for k in buruk) else ("perlu_dicek" if buruk else "cocok")
    return {"status": status, "masalah": buruk, "komponen": baris, "diperbarui": now}
