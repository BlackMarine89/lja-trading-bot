"""
Sampler + pagar biaya LLM.

Ini satu-satunya komponen di sistem ini yang bisa MENGELUARKAN UANG tanpa
ada yang menyadarinya sampai tagihan datang. Ia dipanggil dari jalur yang
berjalan ribuan kali per hari, jadi pagarnya harus ketat dan fail-closed.

Dua hal yang dijaga:
  1. BIAYA — batas harian keras, bertahan lintas restart, dan kegagalan
     apa pun berarti "jangan panggil"
  2. SAMPEL TAK BIAS — kalau pemilihannya berkorelasi dengan jam, pair,
     atau skor bot, kalibrasi di atasnya mengukur hal yang salah dan
     seluruh eksperimennya sia-sia
"""
from __future__ import annotations

import json

import pytest

from core.ai_journal import sampler as S


@pytest.fixture(autouse=True)
def berkas(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_HITUNG", tmp_path / "llm_budget.json")
    monkeypatch.setattr(S, "MAKS_PER_HARI", 5)
    monkeypatch.setattr(S, "PORSI", 1.0)
    return tmp_path / "llm_budget.json"


def _rec(kunci, harga=100.0):
    return {"candidate_id": kunci, "dedup_key": kunci, "entry_price": harga}


# ── 1. pagar biaya ───────────────────────────────────────────────────
def test_batas_harian_ditegakkan():
    ok = [S.boleh_panggil(_rec(f"k{i}")) for i in range(8)]
    assert sum(ok) == 5, f"terpanggil {sum(ok)}x, batasnya 5"


def test_batas_bertahan_lintas_restart(berkas):
    for i in range(5):
        S.boleh_panggil(_rec(f"k{i}"))
    # "restart": modul dibaca ulang dari berkas yang sama
    assert S.boleh_panggil(_rec("baru")) is False, (
        "Batas harian tidak bertahan lintas restart — bot yang restart "
        "beberapa kali sehari akan membayar berkali-kali lipat."
    )
    assert berkas.exists()


def test_pengamatan_sama_tidak_dibayar_dua_kali():
    assert S.boleh_panggil(_rec("sama")) is True
    assert S.boleh_panggil(_rec("sama")) is False, (
        "dedup_key yang sama dipanggil dua kali — itu membayar untuk "
        "pertanyaan yang sudah dijawab."
    )


def test_tanpa_harga_acuan_tidak_dipanggil():
    """Kandidat tanpa harga tidak bisa dilabeli, jadi skornya tak terpakai."""
    assert S.boleh_panggil(_rec("x", harga=0)) is False
    assert S.boleh_panggil({"dedup_key": "y"}) is False


def test_rekaman_rusak_tidak_dipanggil():
    for buruk in (None, "teks", 123, {}, {"entry_price": 100}):
        assert S.boleh_panggil(buruk) is False


def test_gagal_baca_berkas_berarti_tidak_memanggil(monkeypatch):
    """FAIL-CLOSED: tidak tahu anggarannya = jangan belanja."""
    def _meledak(*_a, **_k):
        raise OSError("disk penuh")
    monkeypatch.setattr(S, "_baca", _meledak)
    assert S.boleh_panggil(_rec("z")) is False


# ── 2. sampel tak bias ───────────────────────────────────────────────
def test_pemilihan_stabil(monkeypatch):
    """Kunci yang sama harus selalu mendapat keputusan yang sama."""
    monkeypatch.setattr(S, "PORSI", 0.5)
    a = S._terpilih_hash("BTC/USDT|long|TREND|BULL|0.700|12345")
    for _ in range(20):
        assert S._terpilih_hash("BTC/USDT|long|TREND|BULL|0.700|12345") == a


def test_porsi_kira_kira_terpenuhi(monkeypatch):
    monkeypatch.setattr(S, "PORSI", 0.25)
    n = sum(S._terpilih_hash(f"pair{i}|long|X|Y|0.5|{i}") for i in range(4000))
    assert 0.20 < n / 4000 < 0.30, f"porsi nyata {n/4000:.3f}, target 0.25"


def test_pemilihan_tidak_berkorelasi_dengan_waktu(monkeypatch):
    """
    Cara termudah yang SALAH: 'ambil N pertama hari ini'. Sampelnya jadi
    seluruhnya dari pagi, satu rezim pasar. Kalibrasi di atasnya mengukur
    jam berapa, bukan kualitas skor.
    """
    monkeypatch.setattr(S, "PORSI", 0.3)
    awal = sum(S._terpilih_hash(f"BTC/USDT|long|T|B|0.5|{i}") for i in range(500))
    akhir = sum(S._terpilih_hash(f"BTC/USDT|long|T|B|0.5|{i}")
                for i in range(9500, 10000))
    assert abs(awal - akhir) < 60, (
        f"ember waktu awal {awal} vs akhir {akhir} — pemilihan berkorelasi "
        f"dengan waktu."
    )


def test_pemilihan_tidak_berkorelasi_dengan_skor(monkeypatch):
    """Kalau sampel condong ke skor tinggi, kalibrasinya bias di ember itu."""
    monkeypatch.setattr(S, "PORSI", 0.3)
    rendah = sum(S._terpilih_hash(f"P{i}|long|T|B|0.200|1") for i in range(500))
    tinggi = sum(S._terpilih_hash(f"P{i}|long|T|B|0.900|1") for i in range(500))
    assert abs(rendah - tinggi) < 60, (
        f"skor rendah {rendah} vs tinggi {tinggi} — pemilihan berkorelasi "
        f"dengan skor bot."
    )


def test_porsi_nol_mematikan_semuanya(monkeypatch):
    monkeypatch.setattr(S, "PORSI", 0.0)
    assert not any(S._terpilih_hash(f"k{i}") for i in range(200))


# ── 3. pelaporan ─────────────────────────────────────────────────────
def test_status_melaporkan_sisa_dan_perkiraan_biaya():
    S.boleh_panggil(_rec("a"))
    st = S.status()
    assert st["terpakai"] == 1
    assert st["sisa"] == 4
    assert st["perkiraan_biaya_bulanan_usd"] > 0
