"""
Jalur tulis keputusan Hermes (VPS -> bot).

Ini permukaan dengan hak TERTINGGI di seluruh sistem: sesuatu di luar mesin
ini bisa membuka dan menutup posisi. Tes di sini menjaga bahwa ia berdiri
DI ATAS pengaman yang sudah ada, bukan menggantikannya.

Yang paling penting dijaga: keputusan cacat HARUS ditolak dan TIDAK boleh
sampai ke berkas antrean. Kalau penyaringnya bocor, kegagalan di sisi
Hermes berubah jadi posisi nyata.
"""
from __future__ import annotations

import json
import time

import pytest

from dashboard import hermes_keputusan as K


@pytest.fixture(autouse=True)
def berkas(tmp_path, monkeypatch):
    dec = tmp_path / "keputusan.jsonl"
    det = tmp_path / "detak.json"
    monkeypatch.setattr(K, "_DECISIONS", dec)
    monkeypatch.setattr(K, "_DETAK", det)
    return dec, det


def _baris(dec):
    if not dec.exists():
        return []
    return [json.loads(x) for x in dec.read_text(encoding="utf-8").splitlines() if x.strip()]


def _enter(**over):
    d = {
        "candidate_id": "vps-1", "pair": "BTC/USDT", "action": "enter",
        "confidence": 0.7, "stop_pct": 0.03, "target_pct": 0.09,
        "decided_at": time.time(),
    }
    d.update(over)
    return d


def _exit(**over):
    d = {"candidate_id": "vps-x1", "pair": "BTC/USDT", "action": "exit",
         "confidence": 0.6, "reason": "makro memburuk", "decided_at": time.time()}
    d.update(over)
    return d


# ── yang HARUS diterima ──────────────────────────────────────────────
def test_exit_sah_diterima(berkas):
    dec, _ = berkas
    r = K.submit({"keputusan": [_exit()]})
    assert r["ok"] and r["diterima"] == 1 and r["ditolak"] == 0
    assert _baris(dec)[0]["action"] == "exit"


def test_sumber_ditandai_vps(berkas):
    """Harus bisa dibedakan dari keputusan otak lokal saat audit."""
    dec, _ = berkas
    K.submit(_exit())
    assert _baris(dec)[0]["sumber"] == "vps"


def test_objek_tunggal_diterima(berkas):
    dec, _ = berkas
    assert K.submit(_exit())["diterima"] == 1
    assert len(_baris(dec)) == 1


def test_detak_diperbarui(berkas):
    """Kiriman sah = tanda Hermes hidup, sama seperti otak lokal."""
    _, det = berkas
    K.submit(_exit())
    assert det.exists()
    assert json.loads(det.read_text(encoding="utf-8"))["sumber"] == "vps"


# ── yang HARUS ditolak ───────────────────────────────────────────────
def test_aksi_tak_dikenal_ditolak(berkas):
    dec, _ = berkas
    r = K.submit(_exit(action="jual_semua"))
    assert r["diterima"] == 0 and r["ditolak"] == 1
    assert _baris(dec) == []


def test_candidate_id_kosong_ditolak(berkas):
    """Tanpa ID, anti-duplikat mustahil — satu exit bisa jalan berulang."""
    dec, _ = berkas
    r = K.submit(_exit(candidate_id=""))
    assert r["ditolak"] == 1 and _baris(dec) == []
    assert "candidate_id" in r["alasan"][0]["alasan"]


def test_pair_cacat_ditolak(berkas):
    dec, _ = berkas
    for p in ("", "BTC", "///"):
        assert K.submit(_exit(pair=p))["ditolak"] == 1
    assert _baris(dec) == []


def test_enter_rr_buruk_ditolak_kontrak(berkas):
    """target <= stop berarti R:R <= 1 — kontrak harus menolaknya."""
    dec, _ = berkas
    r = K.submit(_enter(stop_pct=0.09, target_pct=0.03))
    assert r["diterima"] == 0 and _baris(dec) == []


def test_enter_basi_ditolak(berkas):
    dec, _ = berkas
    r = K.submit(_enter(decided_at=time.time() - 999999))
    assert r["diterima"] == 0 and _baris(dec) == []


def test_bukan_objek_ditolak(berkas):
    dec, _ = berkas
    r = K.submit({"keputusan": ["bukan objek", 123, None]})
    assert r["diterima"] == 0 and r["ditolak"] == 3
    assert _baris(dec) == []


def test_kiriman_raksasa_ditolak_utuh(berkas):
    """Kiriman berlebih = sisi pengirim kacau. Jangan telan sebagian."""
    dec, _ = berkas
    r = K.submit({"keputusan": [_exit(candidate_id=f"x{i}")
                                for i in range(K.MAKS_PER_KIRIMAN + 1)]})
    assert r["ok"] is False
    assert _baris(dec) == []


def test_payload_bentuk_salah_ditolak(berkas):
    dec, _ = berkas
    assert K.submit("halo")["ok"] is False
    assert K.submit(123)["ok"] is False
    assert _baris(dec) == []


def test_kosong_aman(berkas):
    dec, _ = berkas
    r = K.submit({"keputusan": []})
    assert r["ok"] and r["diterima"] == 0
    assert _baris(dec) == []


# ── campuran: yang sah lolos, yang cacat tidak ikut ──────────────────
def test_campuran_hanya_yang_sah_ditulis(berkas):
    dec, _ = berkas
    r = K.submit({"keputusan": [
        _exit(candidate_id="ok1"),
        _exit(candidate_id=""),            # cacat
        _exit(candidate_id="ok2", pair="ETH/USDT"),
    ]})
    assert r["diterima"] == 2 and r["ditolak"] == 1
    ids = [b["candidate_id"] for b in _baris(dec)]
    assert ids == ["ok1", "ok2"]


def test_alasan_dikembalikan_untuk_umpan_balik(berkas):
    """Hermes harus tahu KENAPA ditolak supaya bisa memperbaiki diri."""
    r = K.submit(_exit(candidate_id=""))
    assert r["alasan"] and r["alasan"][0]["alasan"]


def test_diterima_bukan_berarti_dieksekusi(berkas):
    """Pagar menilai lagi di gerbang entry — jangan sampai disalahpahami."""
    r = K.submit(_exit())
    assert "BELUM berarti dieksekusi" in r["catatan"]
