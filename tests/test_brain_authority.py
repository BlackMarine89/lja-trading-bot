"""
Lapisan otak: kontrak, pagar, router — 25 Sep 2026.

YANG DIJAGA TES INI
════════════════════════════════════════════════════════════════════════
Hermes diberi wewenang PENUH: entry, exit, ukuran posisi. Artinya sebuah
LLM kini menentukan berapa banyak uang dipertaruhkan tiap trade.

LLM salah dengan cara yang tidak bisa diprediksi: angka ngawur, field
hilang, format berubah, pair halusinasi. Tes ini memastikan tidak satu
pun dari itu bisa berubah jadi order.

Kegagalan sizing yang dijaga di sini: posisi rugi yang lebih besar dari
posisi menang bisa membuat total uang negatif.
"""

from __future__ import annotations

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.brain import contract as C  # noqa: E402
from core.brain import guardrails as G  # noqa: E402
from core.brain import router as R  # noqa: E402


def _rec(**kw):
    d = {
        "action": "enter",
        "pair": "ZRO/USDT",
        "candidate_id": "abc123",
        "confidence": 0.7,
        "decided_at": time.time(),
        "stop_pct": 0.03,
        "target_pct": 0.06,
    }
    d.update(kw)
    return d


# ══ KONTRAK ═════════════════════════════════════════════════════════
def test_keputusan_lengkap_diterima():
    k = C.parse(_rec())
    assert k.aksi == "enter" and k.pair == "ZRO/USDT"
    assert k.rr == pytest.approx(2.0)


@pytest.mark.parametrize("hilang", [
    "action", "pair", "candidate_id", "confidence", "decided_at",
    "stop_pct", "target_pct",
])
def test_field_hilang_ditolak(hilang):
    """Field hilang = TIDAK ADA keputusan, bukan keputusan default."""
    r = _rec()
    r.pop(hilang)
    with pytest.raises(C.Tolak):
        C.parse(r)


@pytest.mark.parametrize("nilai", [float("nan"), float("inf"), -float("inf")])
def test_nan_dan_inf_ditolak(nilai):
    """NaN lolos perbandingan numerik biasa — harus ditolak eksplisit."""
    with pytest.raises(C.Tolak):
        C.parse(_rec(stop_pct=nilai))


@pytest.mark.parametrize("stop", [0.0, -0.05, 0.5, 100.0])
def test_stop_di_luar_akal_ditolak(stop):
    with pytest.raises(C.Tolak):
        C.parse(_rec(stop_pct=stop))


def test_rr_kurang_dari_satu_ditolak():
    """
    target <= stop berarti harus menang >50% sekadar untuk impas.
    Struktur yang membuat Hermes bertahan justru R:R 1,81:1.
    """
    with pytest.raises(C.Tolak, match="R:R"):
        C.parse(_rec(target_pct=0.02, stop_pct=0.03))


def test_keputusan_basi_ditolak():
    with pytest.raises(C.Tolak, match="basi"):
        C.parse(_rec(decided_at=time.time() - 5000))


def test_keputusan_dari_masa_depan_ditolak():
    """Jam VPS rusak -> umur keputusan tidak bisa dipercaya."""
    with pytest.raises(C.Tolak, match="masa depan"):
        C.parse(_rec(decided_at=time.time() + 600))


def test_pair_halusinasi_ditolak():
    with pytest.raises(C.Tolak):
        C.parse(_rec(pair="BUKANPAIR"))


def test_tanpa_candidate_id_ditolak():
    """Tanpa id, satu keputusan bisa dieksekusi berkali-kali tiap siklus."""
    with pytest.raises(C.Tolak, match="candidate_id"):
        C.parse(_rec(candidate_id=""))


def test_skip_tidak_butuh_angka():
    k = C.parse({"action": "skip", "pair": "A/USDT", "candidate_id": "x",
                 "confidence": 0.5, "decided_at": time.time()})
    assert k.aksi == "skip"


def test_parse_banyak_menghitung_penolakan(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "_TOLAK_PATH", str(tmp_path / "tolak.jsonl"))
    sah, tolak = C.parse_banyak([_rec(), _rec(stop_pct=99), {"rusak": True}])
    assert len(sah) == 1 and tolak == 2


def test_penolakan_dicatat_dengan_alasan(tmp_path, monkeypatch):
    """
    Pelajaran gerbang stochastic: ia menolak 43x/24 jam tanpa jejak, dan
    sempat terbaca sebagai 'kandidat tidak pernah sampai'.
    """
    p = tmp_path / "tolak.jsonl"
    monkeypatch.setattr(C, "_TOLAK_PATH", str(p))
    C.parse_banyak([_rec(stop_pct=99)])
    isi = p.read_text(encoding="utf-8")
    assert "stop_pct" in isi


# ══ PAGAR ═══════════════════════════════════════════════════════════
def _periksa(**kw):
    d = dict(pair="ZRO/USDT", size_pct_usulan=0.09, ekuitas=10000.0,
             eksposur_terpakai=0.0, jumlah_posisi=0, pair_sudah_dipegang=False)
    d.update(kw)
    return G.periksa_entry(**d)


def test_usulan_wajar_lolos():
    p = _periksa()
    assert p.boleh and p.size_pct == pytest.approx(0.09)


@pytest.mark.parametrize("usulan", [0.5, 0.95, 1.0])
def test_usulan_terlalu_besar_DIJEPIT_bukan_ditolak(usulan):
    """
    Menolak membuat bot diam; menjepit membuatnya bekerja dalam batas
    DAN meninggalkan jejak kalau Hermes sering mengusulkan hal ekstrem.
    """
    p = _periksa(size_pct_usulan=usulan)
    assert p.boleh
    assert p.size_pct <= G.maks_size_pct()
    assert p.dijepit


def test_size_tidak_pernah_melebihi_langit_langit_mutlak(monkeypatch):
    """Typo di .env (0.9 alih-alih 0.09) tidak boleh membuka pagar."""
    monkeypatch.setattr("config.BRAIN_MAX_SIZE_PCT", 0.90, raising=False)
    assert G.maks_size_pct() <= G._MAKS_MUTLAK["size_pct"]
    assert _periksa(size_pct_usulan=0.90).size_pct <= G._MAKS_MUTLAK["size_pct"]


def test_tanpa_usulan_pakai_maksimum():
    p = _periksa(size_pct_usulan=None)
    assert p.boleh and p.size_pct == pytest.approx(G.maks_size_pct())


def test_eksposur_penuh_menolak_bukan_menjepit():
    """Batas KERAS: menjepit di sini berarti tetap membuka saat harus berhenti."""
    p = _periksa(eksposur_terpakai=9000.0)
    assert not p.boleh and "eksposur" in p.alasan


def test_sisa_eksposur_menjepit_ukuran():
    p = _periksa(eksposur_terpakai=8800.0, size_pct_usulan=0.09)
    assert p.boleh
    assert p.size_pct * 10000.0 <= 200.0 + 1e-6


def test_posisi_penuh_ditolak():
    assert not _periksa(jumlah_posisi=G.maks_posisi()).boleh


def test_pair_sudah_dipegang_ditolak():
    """Diversifikasi: 91% keputusan Hermes adalah pengulangan pair."""
    assert not _periksa(pair_sudah_dipegang=True).boleh


def test_rugi_harian_menghentikan_entry():
    p = _periksa(rugi_hari_ini=-600.0)     # 6% dari 10.000, batas 5%
    assert not p.boleh and "rugi harian" in p.alasan


def test_notional_terlalu_kecil_ditolak():
    assert not _periksa(ekuitas=50.0, size_pct_usulan=0.001).boleh


def test_ekuitas_nol_ditolak():
    assert not _periksa(ekuitas=0.0).boleh


# ══ ROUTER ══════════════════════════════════════════════════════════
def test_default_wewenang_adalah_rule(monkeypatch):
    """Perpindahan wewenang harus tindakan sadar, bukan efek deploy."""
    monkeypatch.delattr("config.BRAIN_AUTHORITY", raising=False)
    assert R.wewenang() == "rule"


@pytest.mark.parametrize("nilai,harap", [
    ("hermes", "hermes"), ("rule", "rule"), ("off", "off"),
    ("HERMES", "hermes"), ("ngawur", "rule"), ("", "rule"),
])
def test_nilai_wewenang_tidak_dikenal_jatuh_ke_rule(monkeypatch, nilai, harap):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", nilai, raising=False)
    assert R.wewenang() == harap


def test_otak_diam_menghentikan_entry(monkeypatch, tmp_path):
    f = tmp_path / "d.jsonl"
    f.write_text("{}", encoding="utf-8")
    os.utime(f, (time.time() - 7200, time.time() - 7200))
    monkeypatch.setattr(R, "_DECISIONS", str(f))
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)

    boleh, alasan = R.boleh_buka_posisi()
    assert not boleh and "diam" in alasan


def test_berkas_keputusan_hilang_fail_closed(monkeypatch):
    monkeypatch.setattr(R, "_DECISIONS", "/jalur/tidak/ada.jsonl")
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    assert not R.boleh_buka_posisi()[0]


def test_gagal_memeriksa_kesehatan_juga_fail_closed(monkeypatch):
    """Kalau kita tidak TAHU otaknya hidup, jangan masuk."""
    def _meledak(_):
        raise OSError("disk mati")

    monkeypatch.setattr(R.os.path, "isfile", lambda _p: True)
    monkeypatch.setattr(R.os.path, "getmtime", _meledak)
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    assert not R.boleh_buka_posisi()[0]


def test_otak_segar_mengizinkan_entry(monkeypatch, tmp_path):
    f = tmp_path / "d.jsonl"
    f.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(R, "_DECISIONS", str(f))
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    assert R.boleh_buka_posisi()[0]


def test_exit_SELALU_dikelola_apa_pun_keadaannya(monkeypatch):
    """
    Posisi terbuka punya uang di dalamnya. Meninggalkannya tanpa stop
    karena otaknya diam jauh lebih mahal daripada kehilangan peluang masuk.
    """
    for w in ("rule", "hermes", "off"):
        monkeypatch.setattr("config.BRAIN_AUTHORITY", w, raising=False)
        assert R.boleh_kelola_exit() is True

    monkeypatch.setattr(R, "_DECISIONS", "/jalur/tidak/ada.jsonl")
    assert R.boleh_kelola_exit() is True


def test_mode_off_menghentikan_entry(monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "off", raising=False)
    assert not R.boleh_buka_posisi()[0]


def test_alasan_selalu_diisi(monkeypatch):
    """Penolakan tidak boleh pernah senyap."""
    for w in ("rule", "hermes", "off"):
        monkeypatch.setattr("config.BRAIN_AUTHORITY", w, raising=False)
        assert R.boleh_buka_posisi()[1].strip()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
