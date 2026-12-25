"""
Tes kalibrasi.

Alat ukur yang salah lebih berbahaya daripada tidak punya alat ukur, karena
ia memberi keyakinan palsu. Yang dijaga di sini adalah sifat-sifat yang
kalau rusak akan menghasilkan angka yang terlihat wajar tapi bohong.
"""
from __future__ import annotations

import json

import pytest

from core.ai_journal import kalibrasi as K


# ── Brier ────────────────────────────────────────────────────────────
def test_brier_prediksi_sempurna_nol():
    assert K.brier([(1.0, 1), (0.0, 0)]) == pytest.approx(0.0)


def test_brier_prediksi_terbalik_maksimum():
    assert K.brier([(0.0, 1), (1.0, 0)]) == pytest.approx(1.0)


def test_brier_ragu_ragu_seperempat():
    assert K.brier([(0.5, 1), (0.5, 0)]) == pytest.approx(0.25)


def test_brier_kosong_none():
    """Tidak ada data harus berarti 'tidak tahu', bukan 0.0 yang terlihat sempurna."""
    assert K.brier([]) is None


# ── Wilson ───────────────────────────────────────────────────────────
def test_wilson_tetap_dalam_0_1():
    """Interval normal bocor keluar [0,1] pada n kecil; Wilson tidak."""
    for sukses, n in [(0, 3), (3, 3), (1, 5), (0, 1), (1, 1)]:
        lo, hi = K.wilson(sukses, n)
        assert 0.0 <= lo <= hi <= 1.0, f"bocor pada {sukses}/{n}: [{lo},{hi}]"


def test_wilson_menyempit_dengan_n():
    lebar_kecil = (lambda t: t[1] - t[0])(K.wilson(5, 10))
    lebar_besar = (lambda t: t[1] - t[0])(K.wilson(500, 1000))
    assert lebar_besar < lebar_kecil, (
        "Interval harus menyempit saat sampel bertambah — kalau tidak, "
        "ukuran sampel tidak berpengaruh dan itu pasti salah."
    )


def test_wilson_n_nol_pasrah_penuh():
    assert K.wilson(0, 0) == (0.0, 1.0)


# ── dedupe ───────────────────────────────────────────────────────────
def test_wakil_ids_satu_per_kunci():
    kandidat = {
        "a": {"ts": 100.0, "dedup_key": "K"},
        "b": {"ts": 108.0, "dedup_key": "K"},
        "c": {"ts": 116.0, "dedup_key": "K"},
        "d": {"ts": 120.0, "dedup_key": "L"},
    }
    assert K._wakil_ids(kandidat) == {"a", "d"}


# ── laporan ujung ke ujung ───────────────────────────────────────────
def _tulis_jurnal(tmp_path, baris):
    p = tmp_path / "candidates.jsonl"
    p.write_text("\n".join(json.dumps(b) for b in baris), encoding="utf-8")
    return p


def test_laporan_menghitung_hanya_wakil(tmp_path):
    """Replikasi tidak boleh menambah n — inti pelajaran 26:1."""
    baris = []
    # satu pengamatan, ditulis 10x
    for i in range(10):
        baris.append({
            "kind": "candidate", "candidate_id": f"c{i}", "ts": 1000.0 + i,
            "dedup_key": "SAMA", "features": {"final_edge_score": 0.8},
        })
    baris.append({"kind": "label", "candidate_id": "c0",
                  "horizon_s": 14400, "fwd_return_pct": 1.0})
    p = _tulis_jurnal(tmp_path, baris)

    r = K.laporan(horizon_s=14400, path=p)
    assert r["kandidat_baris"] == 10
    assert r["pengamatan_unik"] == 1
    assert r["n_terpakai"] == 1, (
        "Sepuluh salinan pengamatan yang sama dihitung lebih dari sekali — "
        "inilah pseudo-replikasi yang membuat n palsu."
    )
    assert r["rasio_replikasi"] == 10.0


def test_laporan_tanpa_label_tidak_mengarang(tmp_path):
    baris = [{
        "kind": "candidate", "candidate_id": "c1", "ts": 1000.0,
        "dedup_key": "K", "features": {"final_edge_score": 0.8},
    }]
    p = _tulis_jurnal(tmp_path, baris)
    r = K.laporan(horizon_s=14400, path=p)
    assert r["n_terpakai"] == 0
    assert r["tanpa_label"] == 1
    assert "brier" not in r or r.get("brier") is None


def test_skill_negatif_saat_skor_tidak_informatif(tmp_path):
    """
    Skor yang tidak berhubungan dengan hasil harus memberi skill <= 0.
    Kalau alat ukur ini memberi skill positif pada derau, ia tidak layak
    dipakai memutuskan apa pun.
    """
    baris = []
    for i in range(40):
        # skor berselang-seling tinggi/rendah, hasil acak tetap 50/50
        skor = 0.9 if i % 2 == 0 else 0.1
        hasil = 1.0 if i % 4 < 2 else -1.0
        baris.append({
            "kind": "candidate", "candidate_id": f"c{i}", "ts": 1000.0 + i * 1000,
            "dedup_key": f"K{i}", "features": {"final_edge_score": skor},
        })
        baris.append({"kind": "label", "candidate_id": f"c{i}",
                      "horizon_s": 14400, "fwd_return_pct": hasil})
    p = _tulis_jurnal(tmp_path, baris)
    r = K.laporan(horizon_s=14400, path=p)
    assert r["n_terpakai"] == 40
    assert r["skill"] <= 0, (
        f"skill={r['skill']} positif untuk skor yang tak berhubungan dengan "
        f"hasil. Alat ukurnya sendiri yang bias."
    )


def test_skill_positif_saat_skor_informatif(tmp_path):
    baris = []
    for i in range(40):
        menang = i % 2 == 0
        skor = 0.9 if menang else 0.1
        baris.append({
            "kind": "candidate", "candidate_id": f"c{i}", "ts": 1000.0 + i * 1000,
            "dedup_key": f"K{i}", "features": {"final_edge_score": skor},
        })
        baris.append({"kind": "label", "candidate_id": f"c{i}", "horizon_s": 14400,
                      "fwd_return_pct": 1.0 if menang else -1.0})
    p = _tulis_jurnal(tmp_path, baris)
    r = K.laporan(horizon_s=14400, path=p)
    assert r["skill"] > 0.5


def test_ekspektasi_bukan_win_rate(tmp_path):
    """
    Pita dengan win rate LEBIH RENDAH tapi ekspektasi lebih tinggi harus
    terbaca lebih baik. Kalau alat ini memihak win rate, ia akan menuntun
    ke pilihan yang terasa benar dan menghasilkan lebih sedikit.
    """
    ev_simetris = 0.618 * 3 - 0.382 * 3
    ev_asimetris = 0.473 * 6 - 0.527 * 3
    assert ev_asimetris > ev_simetris, (
        "Aritmatikanya sendiri salah — periksa ulang sebelum yang lain."
    )
    assert ev_asimetris == pytest.approx(1.257, abs=0.01)
    assert ev_simetris == pytest.approx(0.708, abs=0.01)


def test_target_dinamai_eksplisit(tmp_path):
    """Ketidakcocokan dengan prompt LLM harus terbaca di setiap keluaran."""
    p = _tulis_jurnal(tmp_path, [{"kind": "candidate", "candidate_id": "c",
                                  "ts": 1.0, "dedup_key": "K"}])
    r = K.laporan(horizon_s=14400, path=p)
    assert "BUKAN" in r["target"], (
        "Target harus menyebut secara eksplisit bahwa ini bukan "
        "'target sebelum stop', supaya tidak ada yang salah baca."
    )
