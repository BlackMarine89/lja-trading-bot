"""Entry eksplorasi: lolos tipis di net RR dengan batas kuota, SL tetap wajib lolos, tutup otomatis bila rugi."""
import time

import pandas as pd
import pytest

from core.risk import eksplorasi as ex


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "BERKAS", tmp_path / "e.jsonl")
    monkeypatch.setenv("COST_EXPLORE_MODE", "on")
    monkeypatch.setenv("TRADING_MODE", "paper")
    for k, v in {"COST_MIN_NET_RR": "1.5", "COST_HARD_SL_MIN_PCT": "4.0", "COST_HARD_SL_MAX_PCT": "8.0", "COST_EXPLORE_NET_RR_MIN": "1.2",
                 "COST_SL_MIN_ATR4_RATIO": "0", "COST_EXPLORE_SIZE_MULT": "0.3", "COST_FEE_TAKER_PCT": "0.10", "COST_SLIPPAGE_PCT": "0.05", "COST_TAX_SELL_PCT": "1.0", "COST_EXPLORE_MAX_HARI": "2", "COST_EXPLORE_MAX_AKTIF": "2"}.items():
        monkeypatch.setenv(k, v)                          # .env nyata (mis. ukuran 0,4, kuota 4) tidak boleh memengaruhi uji
    for k in ("COST_MIN_NET_RR_SHORT", "COST_EXPLORE_NET_RR_MIN_SHORT"):
        monkeypatch.delenv(k, raising=False)


def _df(top):
    h = [100, 101, 102, 103, 105, top, 105, 103, 101, 100, 99, 98, 97, 96]
    return pd.DataFrame({"high": h, "low": [x - 2 for x in h], "close": [100.0] * len(h), "open": [100.0] * len(h)})


def _gate(monkeypatch, tmp_path):
    import importlib
    monkeypatch.setenv("COST_PROFILE_ENABLED", "1")
    monkeypatch.setenv("COST_PROFILE_TAGS_PATH", str(tmp_path / "t.json"))
    from core.risk import cost_profile as cp
    importlib.reload(cp)
    from core.risk import cost_gate as cg
    return importlib.reload(cg)


def test_gagal_tipis_menjadi_eksplorasi_dan_gagal_jauh_tetap_ditolak(monkeypatch, tmp_path):
    cg = _gate(monkeypatch, tmp_path)
    # SL 4%, biaya 1,3%: net_rr 1,5 butuh target ~ 2,3R... resistance 110 => target 10%: gross 2.5, net_rr ~ 1,65 (lolos biasa)
    r_biasa = cg.hitung("A/USDT", 100.0, 4.0, _df(110))
    assert r_biasa["lolos"] and not r_biasa["eksplorasi"]
    r_tipis = cg.hitung("A/USDT", 100.0, 4.0, _df(108.5))                  # target 8,5%: net_rr ~1,28 (di bawah 1,5, di atas 1,2)
    assert 1.2 <= r_tipis["net_rr"] < 1.5 and r_tipis["lolos"] and r_tipis["eksplorasi"] and r_tipis["alasan"] == "eksplorasi"
    r_jauh = cg.hitung("A/USDT", 100.0, 4.0, _df(105.5))                   # net_rr rendah sekali -> tetap ditolak
    assert r_jauh["lolos"] is False and r_jauh["eksplorasi"] is False
    monkeypatch.setenv("COST_EXPLORE_MODE", "off")
    assert cg.hitung("A/USDT", 100.0, 4.0, _df(108.5))["lolos"] is False


def test_sl_terlalu_lebar_tidak_bisa_dieksplorasi(monkeypatch, tmp_path):
    cg = _gate(monkeypatch, tmp_path)
    r = cg.hitung("A/USDT", 100.0, 13.0, _df(120))
    assert r["lolos"] is False and r["alasan"] == "sl_terlalu_lebar"


def test_kuota_harian_dan_posisi_aktif():
    assert ex.boleh()[0] is True
    ex.catat_entry("A/USDT", "long", 1.3)
    ex.catat_entry("B/USDT", "long", 1.3)
    ok, why = ex.boleh()
    assert ok is False and "kuota" in why
    assert ex.boleh(sekarang=time.time() + 2 * 86400)[0] is True            # kuota harian bergulir
    assert ex.boleh(sekarang=time.time() + 2 * 86400, n_aktif=2) == (False, "posisi eksplorasi aktif penuh")


def test_ditutup_otomatis_bila_hasil_rugi_dan_mati_di_mode_live(monkeypatch):
    class P:
        eksplorasi = True; pair = "A/USDT"; pnl = -10.0; pnl_pct = -3.0
    for _ in range(6):
        ex.catat_hasil_eksplor(P())
    ok, why = ex.boleh(sekarang=time.time() + 3 * 86400)
    assert ok is False and "ditutup 7 hari" in why
    assert ex.boleh(sekarang=time.time() + 9 * 86400)[0] is True            # setelah 7 hari dicoba lagi
    monkeypatch.setenv("TRADING_MODE", "live")
    assert ex.aktif() is False


def test_ukuran_kecil_dan_ringkas():
    assert ex.ukuran_mult() == 0.3
    assert ex.ringkas()["aktif"] is True
