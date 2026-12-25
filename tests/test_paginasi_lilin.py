"""
Paginasi lilin + penjaga n minimum.

DUA KELAS KEGAGALAN DIAM YANG DIJAGA DI SINI
══════════════════════════════════════════════════════════════════════
1. fetch_klines_range memulangkan maksimum 200 lilin dan MEMOTONG sisanya
   tanpa error. Pemotongan itu muncul di hilir bukan sebagai kegagalan,
   melainkan sebagai kandidat yang "tidak punya harga" — 1.134 dari 1.174
   wakil hilang begitu saja dan terlihat seperti data yang memang tak ada.

2. Alat kalibrasi yang memberi angka skill pada n=6. Angkanya terlihat
   soal ini lebih berbahaya daripada tidak ada alat ukur.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from core.ai_journal import kalibrasi as K

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "label_path_kandidat.py"
_spec = importlib.util.spec_from_file_location("label_path_kandidat", _SRC)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)          # type: ignore[union-attr]


def _fetch_palsu(batas=200):
    """Tiruan fetch_klines_range: maksimum `batas` lilin per panggilan."""
    panggilan = []

    def fetch(pair, awal, akhir, *, interval="15"):
        panggilan.append((awal, akhir))
        langkah = int(interval) * 60
        out = []
        t = awal - (awal % langkah) + langkah
        while t <= akhir and len(out) < batas:
            out.append({"ts": t, "high": 101.0, "low": 99.0,
                        "open": 100.0, "close": 100.0})
            t += langkah
        return out

    fetch.panggilan = panggilan          # type: ignore[attr-defined]
    return fetch


def test_paginasi_melampaui_batas_200():
    """Rentang 100 jam pada lilin 15m = 400 lilin: satu panggilan tak cukup."""
    fetch = _fetch_palsu(batas=200)
    awal, akhir = 0.0, 100 * 3600.0
    lilin = lp.ambil_lilin(fetch, "BTC/USDT", awal, akhir, jeda=0)

    assert len(fetch.panggilan) > 1, (
        "Hanya satu panggilan dilakukan — paginasi tidak jalan, dan "
        "rentang panjang akan terpotong diam-diam."
    )
    assert len(lilin) > 200, (
        f"Hanya {len(lilin)} lilin didapat. Pemotongan di 200 adalah "
        f"persis bug yang membuat 1.134 wakil tak terjangkau."
    )


def test_paginasi_tidak_duplikat():
    fetch = _fetch_palsu(batas=200)
    lilin = lp.ambil_lilin(fetch, "BTC/USDT", 0.0, 100 * 3600.0, jeda=0)
    ts = [c["ts"] for c in lilin]
    assert len(ts) == len(set(ts)), "Lilin duplikat di sambungan halaman."


def test_paginasi_terurut():
    fetch = _fetch_palsu(batas=200)
    lilin = lp.ambil_lilin(fetch, "BTC/USDT", 0.0, 100 * 3600.0, jeda=0)
    ts = [c["ts"] for c in lilin]
    assert ts == sorted(ts)


def test_paginasi_berhenti_saat_kosong():
    def fetch_kosong(pair, awal, akhir, *, interval="15"):
        return []
    assert lp.ambil_lilin(fetch_kosong, "X/USDT", 0.0, 1e6, jeda=0) == []


def test_paginasi_tidak_berputar_selamanya():
    """Sumber yang tidak pernah maju harus dihentikan, bukan membekukan proses."""
    def fetch_macet(pair, awal, akhir, *, interval="15"):
        return [{"ts": 0.0, "high": 1.0, "low": 1.0, "open": 1.0, "close": 1.0}]
    lilin = lp.ambil_lilin(fetch_macet, "X/USDT", 0.0, 1e9, jeda=0)
    assert len(lilin) == 1


def test_paginasi_hormati_maks_halaman():
    fetch = _fetch_palsu(batas=200)
    lp.ambil_lilin(fetch, "X/USDT", 0.0, 1e9, maks_halaman=3, jeda=0)
    assert len(fetch.panggilan) <= 3


# ── penjaga n ────────────────────────────────────────────────────────
def _jurnal(tmp_path, n):
    import json
    baris = []
    for i in range(n):
        baris.append({"kind": "candidate", "candidate_id": f"c{i}",
                      "ts": 1000.0 + i * 1000, "dedup_key": f"K{i}",
                      "features": {"final_edge_score": 0.7}})
        baris.append({"kind": "label", "candidate_id": f"c{i}",
                      "horizon_s": 14400,
                      "fwd_return_pct": 1.0 if i % 2 else -1.0})
    p = tmp_path / "c.jsonl"
    p.write_text("\n".join(json.dumps(b) for b in baris), encoding="utf-8")
    return p


def test_n_kecil_ditandai_belum_layak(tmp_path):
    r = K.laporan(horizon_s=14400, path=_jurnal(tmp_path, 6))
    assert r["n_terpakai"] == 6
    assert r["cukup_untuk_menyimpulkan"] is False
    assert "peringatan_n" in r
    assert "BUKAN vonis" in r["peringatan_n"], (
        "Peringatan harus menyatakan tegas bahwa ini bukan vonis — "
        "kalau tidak, angka skill akan tetap dibaca sebagai kesimpulan."
    )


def test_n_cukup_tidak_diberi_peringatan(tmp_path):
    r = K.laporan(horizon_s=14400, path=_jurnal(tmp_path, K.MIN_N_KESIMPULAN + 10))
    assert r["cukup_untuk_menyimpulkan"] is True
    assert "peringatan_n" not in r
