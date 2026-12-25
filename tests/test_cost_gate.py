import importlib

import pandas as pd


def _mod(monkeypatch, tmp_path, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.setenv("COST_PROFILE_ENABLED", "1")
    for k, v in {"COST_MIN_NET_RR": "2.0", "COST_HARD_SL_MIN_PCT": "4.0", "COST_HARD_SL_MAX_PCT": "8.0", "COST_TAX_SELL_PCT": "1.0",
                 "COST_FEE_TAKER_PCT": "0.10", "COST_SLIPPAGE_PCT": "0.05"}.items():
        if k not in env:
            monkeypatch.setenv(k, v)                      # .env nyata (mis. net RR 1,5) tidak boleh memengaruhi uji
    monkeypatch.setenv("COST_PROFILE_TAGS_PATH", str(tmp_path / "tags.json"))
    from core.risk import cost_profile as cp
    cp = importlib.reload(cp)
    from core.risk import cost_gate as cg
    return cp, importlib.reload(cg)


def test_cost_R_sesuai_dokumen(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    assert abs(cp.roundtrip_cost_pct() - 1.30) < 1e-9
    assert abs(cp.cost_R(4.0) - 0.325) < 1e-9 and abs(cp.cost_R(2.0) - 0.65) < 1e-9


def _df(highs, close=100.0, rng=2.0):
    return pd.DataFrame({"high": highs, "low": [h - rng for h in highs], "close": [close] * len(highs), "open": [close] * len(highs)})


def _tenang():
    return _df([100.2 - i * 0.001 for i in range(30)], rng=0.4)           # ATR ~0,4% -> target ATR ~1,2% << biaya


def test_sl_dilebarkan_ke_minimum(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    r = cg.hitung("A/USDT", 100.0, 2.5, _df([101, 102, 103, 120, 103, 102, 101, 100, 99, 98, 97, 96]))
    assert r["sl_pct"] == 4.0 and r["sl_rencana_pct"] == 2.5


def test_net_rr_ambang(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    # SL 4%, cost_R 0.325: gross 2.975 -> net_rr 2.0 persis; 2.9 -> <2 ; 3.2 -> >2
    def rr(gross):
        return (gross - 0.325) / 1.325
    assert rr(2.9) < 2.0 <= rr(3.1)
    # lewat swing high: 100 -> resistance 112 = target 12% (gross 3.0, net_rr 2.02) lolos; 111 (net 1.86) ditolak
    h = lambda top: [100, 101, 102, 103, 105, top, 105, 103, 101, 100, 99, 98, 97, 96]
    assert cg.hitung("A/USDT", 100.0, 4.0, _df(h(112)))["lolos"] is True
    assert cg.hitung("A/USDT", 100.0, 4.0, _df(h(111)))["lolos"] is False


def test_sl_terlalu_lebar_ditolak(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    assert cg.hitung("A/USDT", 100.0, 13.0, None)["alasan"] == "sl_terlalu_lebar"      # di atas batas tolak 12%: terlalu volatil


def test_sl_antara_8_dan_12_dijepit_bukan_ditolak(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    r = cg.hitung("A/USDT", 100.0, 9.6, None)
    assert r["sl_status"] == "dijepit" and r["sl_pct"] == 8.0 and r["sl_rencana_pct"] == 9.6
    assert r["alasan"] == "target_tidak_tersedia"                                      # lolos tahap SL; berikutnya ditentukan target/net_rr
    assert cp.jepit_sl(9.6) == (8.0, "dijepit") and cp.jepit_sl(5.0) == (5.0, "ok") and cp.jepit_sl(2.0) == (4.0, "dilebarkan") and cp.jepit_sl(13.86)[1] == "tolak"


def test_target_atr_bila_tak_ada_resistance(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    r = cg.hitung("A/USDT", 100.0, 4.0, _tenang())
    assert r["target_source"] == "atr" and r["lolos"] is False


def test_mode_shadow_tidak_menolak_dan_enforce_menolak(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path, COST_GATE_MODE="shadow")
    monkeypatch.setattr(cg, "_SHADOW_PATH", str(tmp_path / "log.jsonl"))
    kand = [{"pair": "A/USDT", "price": 100.0}]
    ambil = lambda p: _tenang()                                       # target ATR kecil -> net_rr rendah
    lolos, info = cg.saring(kand, lambda s: 4.0, ambil)
    assert lolos == kand and info["A/USDT"]["lolos"] is False
    monkeypatch.setenv("COST_GATE_MODE", "enforce")
    lolos, _ = cg.saring(kand, lambda s: 4.0, ambil)
    assert lolos == []
    monkeypatch.setenv("COST_GATE_MODE", "off")
    assert cg.saring(kand, lambda s: 4.0, ambil) == (kand, {})


def test_pajak_hanya_posisi_bertanda_dan_tetap_dikenakan_saat_rugi(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)

    class P:
        pair, opened_at, pnl = "A/USDT", 1000.0, -5.0
    assert cp.pajak_jual(P(), 1000.0) == 0.0                      # posisi lama (tak bertanda): tanpa pajak
    cp.tandai_entry("A/USDT", now=990.0)
    assert abs(cp.pajak_jual(P(), 1000.0) - 10.0) < 1e-9          # 1% dari nilai jual, walau rugi
    class Q:
        pair, opened_at, pnl = "B/USDT", 1000.0, 3.0
    assert cp.pajak_jual(Q(), 1000.0) == 0.0
    monkeypatch.setenv("COST_PROFILE_ENABLED", "0")
    assert cp.pajak_jual(P(), 1000.0) == 0.0


def test_ambang_net_rr_khusus_short(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path, COST_MIN_NET_RR="1.3", COST_MIN_NET_RR_SHORT="1.0")
    assert cg.min_net_rr("long") == 1.3 and cg.min_net_rr("short") == 1.0
    monkeypatch.delenv("COST_MIN_NET_RR_SHORT")
    assert cg.min_net_rr("short") == 1.3                    # tanpa setelan khusus: sama dengan long


def test_eksplorasi_ambang_short(monkeypatch):
    from core.risk import eksplorasi as ex
    monkeypatch.setenv("COST_EXPLORE_NET_RR_MIN", "0.9")
    monkeypatch.setenv("COST_EXPLORE_NET_RR_MIN_SHORT", "0.7")
    assert ex.net_rr_min("long") == 0.9 and ex.net_rr_min("short") == 0.7


def test_kalibrasi_sl_dan_target_mengikuti_atr4h_dan_horizon(monkeypatch, tmp_path):
    cp, cg = _mod(monkeypatch, tmp_path)
    monkeypatch.delenv("COST_SL_ATR4_MODE", raising=False)
    assert abs(cg.sl_atr_gaya(3.0, "INTRADAY") - 3.6) < 1e-9 and abs(cg.sl_atr_gaya(3.0, "SWING_PANJANG") - 6.0) < 1e-9
    assert cg.sl_atr_gaya(None, "INTRADAY") is None
    assert abs(cg.target_maks_gaya(3.0, "INTRADAY") - 3.0 * 2 ** 0.5) < 1e-6          # intraday 8 jam -> 1,41 x ATR4H
    assert cg.target_maks_gaya(3.0, "SWING_PANJANG") > cg.target_maks_gaya(3.0, "SWING_PENDEK") > cg.target_maks_gaya(3.0, "INTRADAY")
    monkeypatch.setenv("COST_SL_ATR4_MODE", "off")
    assert cg.sl_atr_gaya(3.0, "INTRADAY") is None and cg.target_maks_gaya(3.0, "INTRADAY") is None


def test_info_terakhir_dari_log_saat_cache_kosong(monkeypatch, tmp_path):
    import json, time
    cp, cg = _mod(monkeypatch, tmp_path)
    log_p = tmp_path / "log.jsonl"
    log_p.write_text(json.dumps({"pair": "Z/USDT", "lolos": True, "sl_pct": 4.5, "target_pct": 5.3, "ts": time.time()}) + "\n")
    monkeypatch.setattr(cg, "_SHADOW_PATH", str(log_p))
    cg._LAST.clear()
    d = cg.info_terakhir("Z/USDT")
    assert d and d["sl_pct"] == 4.5 and cg.info_terakhir("Y/USDT") is None
