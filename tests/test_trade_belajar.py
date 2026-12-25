import time

from core.brain import trade_belajar as tb


def _env(monkeypatch, tmp_path):
    monkeypatch.setattr(tb, "BERKAS", tmp_path / "b.jsonl")
    monkeypatch.setenv("BELAJAR_MODE", "on")
    monkeypatch.setenv("TRADING_MODE", "paper")
    for k, v in {"BELAJAR_JEDA_JAM": "4", "BELAJAR_MAX_HARI": "3", "BELAJAR_MIN_JURY": "45", "BELAJAR_JEDA_RUGI_PCT": "-2.5"}.items():
        monkeypatch.setenv(k, v)


def test_jeda_kuota_dan_mode(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    now = time.time()
    assert tb.boleh(now, entry_terakhir=now - 3600)[0] is False             # entry 1 jam lalu
    assert tb.boleh(now, entry_terakhir=now - 5 * 3600)[0] is True
    for i in range(3):
        tb.catat({"ts": now - 60 * i, "jenis": "entry", "pair": f"P{i}/USDT"})
    assert tb.boleh(now, entry_terakhir=0)[1] == "kuota harian habis"
    monkeypatch.setenv("TRADING_MODE", "live")
    assert tb.boleh(now, entry_terakhir=0)[0] is False                     # hanya paper


def test_jeda_bila_hasil_buruk(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    now = time.time()
    for i in range(10):
        tb.catat({"ts": now - 3 * 86400 * 0 - i, "jenis": "hasil", "pnl_pct": -3.0})
    ok, why = tb.boleh(now, entry_terakhir=0)
    assert not ok and "jeda 3 hari" in why


def test_pilih_hanya_yang_lolos_pagar_dan_tidak_melawan_skenario(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    cand = [{"pair": "A/USDT", "skenario": "SHORT_LANJUT"},                  # long tapi skenario short -> dilewati
            {"pair": "B/USDT", "skenario": "TIDAK_JELAS"},
            {"pair": "C/USDT", "skenario": "LONG_PANTUL"},
            {"pair": "D/USDT", "skenario": "LONG_LANJUT"}]
    jury = {"A/USDT": 90, "B/USDT": 60, "C/USDT": 58, "D/USDT": 95}
    biaya = {"A/USDT": {"lolos": True}, "B/USDT": {"lolos": True}, "C/USDT": {"lolos": True}, "D/USDT": {"lolos": True}}
    s = tb.pilih(cand, jury, biaya, veto={"D/USDT": {}}, blok={}, keuangan={}, sudah=set())
    assert s["pair"] == "C/USDT"                                           # 58 + 5 (searah) > 60 tanpa bonus? 63 > 60
    assert tb.pilih(cand, {"B/USDT": 40}, biaya, veto={}, blok={}, keuangan={}, sudah=set()) is None   # juri < 45


def test_entry_terakhir_dari_umur_posisi():
    t = tb.entry_terakhir_ts(posisi=[{"hold_min": 30}])
    assert abs(t - (time.time() - 1800)) < 5


def test_audit_memakai_ambang_juri_trade_belajar(monkeypatch):
    from core.brain import orchestrator_v2 as o2
    monkeypatch.setenv("BELAJAR_MIN_JURY", "35")
    d = {"entries": [{"pair": "A/USDT", "confidence": 0.7, "belajar": True}, {"pair": "B/USDT", "confidence": 0.7}]}
    out, dibuang = o2.audit_deterministik(d, cover={"A/USDT", "B/USDT"}, veto={}, blok_risk={}, jury={"A/USDT": 36, "B/USDT": 36},
                                          open_pairs=set(), n_open=0, entry_diizinkan=True)
    assert [e["pair"] for e in out["entries"]] == ["A/USDT"] and dibuang[0]["pair"] == "B/USDT"


def test_veto_keuangan_advisory_tidak_memblokir(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    cand = [{"pair": "A/USDT", "skenario": "TIDAK_JELAS"}]
    kw = dict(veto={}, blok={}, keuangan={"A/USDT": {"veto": ["direktur_keuangan"]}}, sudah=set())
    monkeypatch.setenv("COST_FINANCE_MODE", "advisory")
    assert tb.pilih(cand, {"A/USDT": 50}, {"A/USDT": {"lolos": True}}, **kw)["pair"] == "A/USDT"
    monkeypatch.setenv("COST_FINANCE_MODE", "enforce")
    assert tb.pilih(cand, {"A/USDT": 50}, {"A/USDT": {"lolos": True}}, **kw) is None


def test_trading_kontinu_jaga_posisi_minimum(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    monkeypatch.setenv("BELAJAR_MIN_AKTIF", "3")
    monkeypatch.setenv("BELAJAR_MAKS_AKTIF", "6")
    now = time.time()
    assert tb.boleh(now, entry_terakhir=now - 60, n_aktif=1)[0] is True       # posisi < 3: boleh walau baru saja entry
    assert tb.boleh(now, entry_terakhir=now - 60, n_aktif=3)[0] is False      # cukup posisi: jeda berlaku
    assert tb.boleh(now, entry_terakhir=0, n_aktif=6)[0] is False             # batas atas


def test_pola_pemenang_hanya_setup_terbukti_menang(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    from core.brain import bukti_setup as bs
    data = {"skenario|short|SHORT_BALIK": {"n": 42, "rata": 0.72, "menang": 0.52, "skor": 0.53},
            "skenario|short|SHORT_LANJUT": {"n": 197, "rata": -1.87, "menang": 0.4, "skor": -1.74}}
    monkeypatch.setattr(bs, "hitung", lambda hari=7.0: data)
    cand = [{"pair": "A/USDT", "arah": "short", "skenario": "SHORT_LANJUT"}, {"pair": "B/USDT", "arah": "short", "skenario": "SHORT_BALIK"}]
    biaya = {"A/USDT": {"lolos": True}, "B/USDT": {"lolos": True}}
    r = tb.pilih_pola_pemenang(cand, {"A/USDT": 90, "B/USDT": 30}, biaya, {}, {}, {}, set(), n_aktif=2)
    assert r and r[0]["pair"] == "B/USDT"                                   # juri A lebih tinggi, tapi setup A terbukti kalah
    assert tb.pilih_pola_pemenang(cand, {"B/USDT": 30}, biaya, {}, {}, {}, {"B/USDT"}, n_aktif=2) is None
    monkeypatch.setenv("POLA_MAKS_AKTIF", "3")
    assert tb.pilih_pola_pemenang(cand, {"B/USDT": 30}, biaya, {}, {}, {}, set(), n_aktif=3) is None


def test_skenario_terburuk_relatif(monkeypatch):
    from core.brain import bukti_setup as bs
    from core.brain import trade_belajar as tb
    d = {"skenario|long|LONG_LANJUT": {"n": 100, "n_efektif": 50, "rata": -2.7}, "skenario|short|SHORT_LANJUT": {"n": 100, "n_efektif": 50, "rata": -2.5},
         "skenario|long|LONG_PANTUL": {"n": 30, "n_efektif": 12, "rata": -3.6}, "skenario|short|SHORT_BALIK": {"n": 40, "n_efektif": 20, "rata": -0.3}}
    monkeypatch.setattr(bs, "hitung", lambda hari=7.0: d)
    assert tb._skenario_terburuk("long", "LONG_PANTUL") is True       # tertinggal > 0,5 poin dari rata-rata tertimbang
    assert tb._skenario_terburuk("short", "SHORT_BALIK") is False
    assert tb._skenario_terburuk("long", "LONG_LANJUT") is False      # mendekati rata-rata: tetap boleh belajar
    assert tb._skenario_terburuk("long", "TAK_ADA") is False
