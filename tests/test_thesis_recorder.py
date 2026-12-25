"""
Perekam tesis harus MEREKAM, bukan MEMUTUSKAN — 22 Sep 2026.

Tes ini menjaga tiga janji yang pernah dilanggar di repo ini:

 1. NOL PENGARUH ke keputusan entry. Gerbang stochastic dipasang tanpa
    pengukuran dan membungkam bot 29 jam. Perekam ini tidak boleh punya
    kemampuan itu sama sekali — bukan "dikonfigurasi supaya tidak",
    melainkan tidak punya jalur kode untuk menolak.

 2. None != 0.0. Orderbook gagal diambil harus menghasilkan None. Kalau
    ditulis 0.0, analisis nanti akan membaca "imbalance nol" (tekanan
    jual total) padahal artinya "tidak tahu". Ini persis kesalahan yang
    membuat tiga field melaporkan 0.0 palsu bulan lalu.

 3. TIDAK PERNAH melempar exception. Ia dipanggil di jalur entry panas;
    kalau ia meledak, bot berhenti masuk posisi.
"""

from __future__ import annotations

import importlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def rec(tmp_path, monkeypatch):
    from core.analysis import thesis_recorder as tr

    importlib.reload(tr)
    monkeypatch.setattr(tr, "_LOG_PATH", str(tmp_path / "feat.jsonl"))
    return tr


def _baris(tr) -> list[dict]:
    if not os.path.isfile(tr._LOG_PATH):
        return []
    with open(tr._LOG_PATH, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


# ── 1. tidak memutuskan apa pun ──────────────────────────────────────
def test_tidak_ada_fungsi_gerbang(rec):
    """
    Perekam tidak boleh mengekspor apa pun yang bisa dipakai menolak
    entry. Kalau suatu hari seseorang menambahkannya, tes ini gagal dan
    memaksa diskusi 'sudah diukur belum?'.
    """
    terlarang = {"should_allow_entry", "allow", "gate", "veto", "block"}
    ada = terlarang & set(dir(rec))
    assert not ada, f"perekam mendapat kemampuan menolak: {ada}"


def test_record_selalu_mengembalikan_dict(rec, monkeypatch):
    monkeypatch.setattr(rec, "collect", lambda p, **k: {"ob_imbalance": 1.5})
    out = rec.record("BTC/USDT")
    assert isinstance(out, dict)


# ── 2. None bukan 0.0 ────────────────────────────────────────────────
def test_orderbook_gagal_menulis_None_bukan_nol(rec, monkeypatch):
    def _meledak(pair, depth=10):
        raise RuntimeError("bursa timeout")

    monkeypatch.setitem(
        sys.modules, "core.analysis.orderbook_analyzer",
        type(sys)("core.analysis.orderbook_analyzer"),
    )
    sys.modules["core.analysis.orderbook_analyzer"].get_orderbook_metrics = _meledak

    feat = rec.collect("BTC/USDT")
    assert feat["ob_imbalance"] is None, "gagal fetch ditulis sebagai angka palsu"
    assert feat["ob_valid"] is False


def test_orderbook_invalid_tidak_dicatat_sebagai_data(rec, monkeypatch):
    class _M:
        valid = False
        imbalance_ratio = 1.0          # nilai default kelas — BUKAN pengukuran

    mod = type(sys)("core.analysis.orderbook_analyzer")
    mod.get_orderbook_metrics = lambda pair, depth=10: _M()
    monkeypatch.setitem(sys.modules, "core.analysis.orderbook_analyzer", mod)

    feat = rec.collect("BTC/USDT")
    assert feat["ob_imbalance"] is None, "default kelas 1.0 bocor jadi 'pengukuran'"


def test_nan_jadi_None(rec):
    assert rec._num(float("nan")) is None
    assert rec._num(None) is None
    assert rec._num("bukan angka") is None
    assert rec._num("1.5") == 1.5


# ── 3. tidak pernah melempar ─────────────────────────────────────────
def test_record_tidak_melempar_walau_semuanya_rusak(rec, monkeypatch):
    monkeypatch.setattr(rec, "_LOG_PATH", "/jalur/yang/tidak/mungkin/ada/x.jsonl")
    monkeypatch.setattr(rec, "collect", lambda p, **k: (_ for _ in ()).throw(OSError()))
    rec.record("BTC/USDT")        # tidak boleh melempar


def test_collect_tidak_melempar_saat_modul_hilang(rec, monkeypatch):
    monkeypatch.setitem(sys.modules, "core.analysis.orderbook_analyzer", None)
    feat = rec.collect("BTC/USDT")
    assert feat["ob_valid"] is False


# ── isi rekaman ──────────────────────────────────────────────────────
def test_menulis_field_yang_dibutuhkan_untuk_join(rec, monkeypatch):
    class _M:
        valid = True
        imbalance_ratio = 1.87
        spread_pct = 0.02
        total_bid_volume = 1000.0
        total_ask_volume = 534.0
        sell_wall_present = False
        buy_support_present = True

    mod = type(sys)("core.analysis.orderbook_analyzer")
    mod.get_orderbook_metrics = lambda pair, depth=10: _M()
    monkeypatch.setitem(sys.modules, "core.analysis.orderbook_analyzer", mod)
    monkeypatch.setitem(sys.modules, "core.analysis.thesis_gate", None)

    rec.record("SOL/USDT", candidate_id="abc123")
    b = _baris(rec)
    assert len(b) == 1
    r = b[0]
    # tanpa ts + pair, rekaman ini mustahil dijodohkan ke hasil trade
    assert r["pair"] == "SOL/USDT"
    assert isinstance(r["ts"], (int, float)) and r["ts"] > 0
    assert r["candidate_id"] == "abc123"
    assert r["ob_imbalance"] == pytest.approx(1.87)
    assert r["ob_valid"] is True


def test_mati_lewat_config_tidak_menulis(rec, monkeypatch):
    import config

    monkeypatch.setattr(config, "THESIS_RECORDER_ENABLED", False, raising=False)
    rec.record("BTC/USDT")
    assert _baris(rec) == []


def test_snapshot_aman_saat_belum_ada_data(rec):
    s = rec.snapshot()
    assert s["rows"] == 0


# ── cache & dedupe: n palsu adalah bahaya nyata ──────────────────────
def _pasang_ob(monkeypatch, ratio=1.4):
    hitungan = {"n": 0}

    class _M:
        valid = True
        imbalance_ratio = ratio
        spread_pct = 0.02
        total_bid_volume = 100.0
        total_ask_volume = 71.0
        sell_wall_present = False
        buy_support_present = False

    def _get(pair, depth=10):
        hitungan["n"] += 1
        return _M()

    mod = type(sys)("core.analysis.orderbook_analyzer")
    mod.get_orderbook_metrics = _get
    monkeypatch.setitem(sys.modules, "core.analysis.orderbook_analyzer", mod)
    monkeypatch.setitem(sys.modules, "core.analysis.thesis_gate", None)
    return hitungan


def test_evaluasi_berulang_pair_sama_hanya_satu_baris(rec, monkeypatch):
    """
    91,3% evaluasi adalah pair yang sama dalam <60 detik. Kalau semuanya
    ditulis, dataset akan melaporkan n besar yang isinya sedikit
    pengamatan — p-value jadi meyakinkan tanpa alasan.
    """
    _pasang_ob(monkeypatch)
    for _ in range(20):
        rec.record("BTC/USDT")
    assert len(_baris(rec)) == 1, "duplikat dalam TTL ikut tertulis -> n palsu"


def test_cache_tidak_menembak_bursa_berulang(rec, monkeypatch):
    """Cache melindungi jalur entry panas dari ~795 REST call/jam."""
    hit = _pasang_ob(monkeypatch)
    for _ in range(20):
        rec.record("BTC/USDT")
    assert hit["n"] == 1, f"orderbook difetch {hit['n']}x untuk 20 evaluasi"


def test_pair_berbeda_tetap_direkam_masing_masing(rec, monkeypatch):
    _pasang_ob(monkeypatch)
    for p in ("BTC/USDT", "SOL/USDT", "APT/USDT"):
        rec.record(p)
    assert len({r["pair"] for r in _baris(rec)}) == 3


def test_setelah_ttl_lewat_diamati_lagi(rec, monkeypatch):
    """Ini pengamatan BARU dan memang harus dicatat."""
    _pasang_ob(monkeypatch)
    rec.record("BTC/USDT")
    monkeypatch.setattr(rec, "_TTL_S", 0.0)
    rec.record("BTC/USDT")
    assert len(_baris(rec)) == 2


def test_cache_tetap_mengembalikan_fitur_ke_pemanggil(rec, monkeypatch):
    """Tidak menulis baris != tidak memberi data."""
    _pasang_ob(monkeypatch, ratio=1.4)
    rec.record("BTC/USDT")
    kedua = rec.record("BTC/USDT")
    assert kedua.get("ob_imbalance") == pytest.approx(1.4)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
