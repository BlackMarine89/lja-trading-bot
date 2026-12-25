"""Porsi per posisi dipilih Ketua; Python hanya memberi pagar: batas pakai modal 90%, 8 slot, min/maks porsi, rugi per trade."""
from types import SimpleNamespace as NS

from core.brain import portfolio_sizer as ps


def _pos(n, pct, eq=10000.0):
    return [NS(entry_price=10.0, qty=eq * pct / 10.0) for _ in range(n)]


POL = {"cap": 0.90, "min": 0.03, "max": 0.20, "risk": 0.02, "max_pos": 8}


def test_normalisasi_menerima_pecahan_dan_persen():
    assert ps.normalisasi(0.12) == 0.12 and ps.normalisasi(12) == 0.12 and ps.normalisasi("15") == 0.15
    assert ps.normalisasi(None) is None and ps.normalisasi(0) is None and ps.normalisasi("x") is None


def test_tidak_entry_bila_slot_penuh_atau_modal_90_persen_walau_posisi_kurang_dari_8():
    assert ps.tentukan(0.1, 0.05, 10000, _pos(8, 0.09), POL)["ok"] is False                       # 8 posisi
    r = ps.tentukan(0.1, 0.05, 10000, _pos(5, 0.18), POL)                                           # 5 posisi tapi 90% terpakai
    assert r["ok"] is False and "90" in r["alasan"] and r["status"]["n_open"] == 5
    assert ps.tentukan(0.1, 0.05, 10000, _pos(4, 0.12), POL)["ok"] is True                         # 48% terpakai, masih longgar


def test_ketua_boleh_memilih_porsi_berbeda_dan_dijepit_pagar():
    base = _pos(2, 0.10)
    assert abs(ps.tentukan(0.18, 0.08, 10000, base, POL)["size"] - 0.18) < 1e-9                    # porsi besar dipakai apa adanya
    assert abs(ps.tentukan(0.05, 0.08, 10000, base, POL)["size"] - 0.05) < 1e-9                    # porsi kecil juga
    assert ps.tentukan(0.60, 0.05, 10000, base, POL)["size"] == 0.20                                # dijepit maks 20%
    assert ps.tentukan(0.01, 0.05, 10000, base, POL)["size"] == 0.03                                # dijepit min 3%


def test_batas_rugi_per_trade_memotong_porsi_saat_stop_lebar():
    r = ps.tentukan(0.20, 0.128, 10000, _pos(1, 0.10), POL)                                         # SL 12.8% -> maks 2%/12.8% = 15.6%
    assert abs(r["size"] - 0.02 / 0.128) < 1e-9 and "rugi per trade" in r["alasan"]
    assert ps.tentukan(0.20, 0.05, 10000, _pos(1, 0.10), POL)["size"] == 0.20                       # SL 5% -> 40% diizinkan, tetap 20%


def test_porsi_dipotong_sisa_kapasitas_dan_ditolak_bila_sisa_di_bawah_minimum():
    r = ps.tentukan(0.20, 0.05, 10000, _pos(4, 0.19), POL)                                          # terpakai 76% -> sisa 14%
    assert abs(r["size"] - 0.14) < 1e-9 and "sisa kapasitas" in r["alasan"]
    r2 = ps.tentukan(0.10, 0.05, 10000, _pos(4, 0.2175), POL)                                       # terpakai 87% -> sisa 3% (pas minimum)
    assert r2["ok"] is True and abs(r2["size"] - 0.03) < 1e-9
    r3 = ps.tentukan(0.10, 0.05, 10000, _pos(4, 0.2225), POL)                                       # 89% -> sisa 1% < minimum
    assert r3["ok"] is False


def test_tanpa_size_dari_ketua_bagi_rata_sisa_kapasitas():
    r = ps.tentukan(None, 0.05, 10000, _pos(5, 0.09), POL)                                          # terpakai 45%, sisa 45%, 3 slot -> 15%
    assert abs(r["size"] - 0.15) < 1e-9 and "bagi rata" in r["alasan"]


def test_blok_prompt_memuat_kapasitas_dan_menolak_saat_penuh(monkeypatch):
    t = ps.blok_prompt(10000, _pos(3, 0.10))
    assert "KAPASITAS MODAL" in t and "size_pct" in t and "30%" in t and "5 dari 8" in t
    assert "TIDAK ADA ENTRY BARU" in ps.blok_prompt(10000, _pos(8, 0.09))
    monkeypatch.setenv("PORTFOLIO_USAGE_CAP", "0.5")
    assert ps.kebijakan()["cap"] == 0.5
