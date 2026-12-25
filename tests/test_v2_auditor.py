"""Auditor V2: hanya menyampaikan catatan (tidak memveto); pemeriksa Python + tinjauan keputusan sebelumnya."""
import time

from core.brain import v2_auditor as va


def _cand():
    return [{"pair": "A/USDT", "rsi": 24.0}, {"pair": "B/USDT", "rsi": 33.0}, {"pair": "C/USDT", "rsi": 36.0}]


def _tek():
    return {"A/USDT": "EMA:DOWN | ADX:28.0(STRONG,BEARISH)", "B/USDT": "ADX:41.5(VERY_STRONG)", "C/USDT": "ADX:30.0"}


def _jalan(keputusan, analisis_lalu=(), riwayat=None, positions=(), jury=None, analis=None):
    return va.periksa_siklus(keputusan=keputusan, cand=_cand(), teknikal=_tek(), jury=jury or {}, analis=analis or {},
                             veto={}, positions=list(positions), analisis_lalu=list(analisis_lalu),
                             riwayat_fn=riwayat or (lambda p, n: []), ts=1000.0)


def test_angka_dikutip_tidak_cocok_dan_yang_cocok_tidak_ditandai():
    ok = _jalan({"entries": [], "analysis": "Semua RSI 24-36 dan ADX 28-41 dalam downtrend."})
    assert not [n for n in ok if n["jenis"] == "angka_tidak_cocok"]
    salah = _jalan({"entries": [], "analysis": "RSI 12 sangat ekstrem dan ADX 80."})
    j = {n["catatan"] for n in salah if n["jenis"] == "angka_tidak_cocok"}
    assert len(j) == 2


def test_pengulangan_alasan_berturut_turut():
    a = "Semua kandidat STRONG_DOWNTREND dengan RSI oversold, falling knife, makro bearish, tidak ada konfirmasi reversal"
    n = _jalan({"entries": [], "analysis": a}, analisis_lalu=[a + " lagi", a, "sesuatu yang lain sama sekali berbeda"])
    assert any(x["jenis"] == "pengulangan" for x in n)
    n2 = _jalan({"entries": [], "analysis": a}, analisis_lalu=["isi lain total tentang sentimen berita regulasi"])
    assert not any(x["jenis"] == "pengulangan" for x in n2)


def test_skor_tinggi_ditolak_tanpa_dibahas_dan_berubah_tanpa_alasan():
    n = _jalan({"entries": [], "analysis": "Semua ditolak karena tren."}, jury={"A/USDT": 70.0}, analis={"A/USDT": 0.7})
    assert any(x["jenis"] == "skor_tinggi_ditolak" and x["pair"] == "A/USDT" for x in n)
    k = {"entries": [{"pair": "B/USDT", "confidence": 0.7, "reason": "Konfirmasi kuat"}], "analysis": "x"}
    n = _jalan(k, riwayat=lambda p, c: [{"aksi": "SKIP"}])
    assert any(x["jenis"] == "berubah_tanpa_alasan" for x in n)
    k["entries"][0]["reason"] = "Ada pembalikan baru sejak siklus lalu: MACD naik"
    assert not any(x["jenis"] == "berubah_tanpa_alasan" for x in _jalan(k, riwayat=lambda p, c: [{"aksi": "SKIP"}]))


def test_hold_dekat_stop_dan_keyakinan_tak_sejalan():
    pos = [{"pair": "P/USDT", "current_price": 100.0, "stop_loss": 99.0}]
    n = _jalan({"holds": [{"pair": "P/USDT", "reason": "tesis valid"}], "analysis": ""}, positions=pos)
    assert any(x["jenis"] == "hold_berisiko" for x in n)
    n = _jalan({"entries": [{"pair": "A/USDT", "confidence": 0.85, "reason": "kuat"}], "analysis": ""},
               jury={"A/USDT": 52.0}, analis={"A/USDT": 0.6})
    assert any(x["jenis"] == "keyakinan_tak_sejalan" for x in n)


def test_simpan_dedup_blok_prompt_dan_tidak_mengikat(tmp_path, monkeypatch):
    from core.brain import v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    now = time.time()
    notes = [{"jenis": "pengulangan", "tingkat": "perhatian", "kunci": "k1", "catatan": "alasan berulang"},
             {"jenis": "ringkasan_llm", "tingkat": "info", "sumber": "llm", "catatan": "ringkas lokal"}]
    assert va.simpan("r1", now, "entry", notes) == 2
    assert va.simpan("r1", now, "entry", notes[:1]) == 0           # kunci sama tidak ganda
    b = va.blok_prompt()
    assert "TIDAK MENGIKAT" in b and "alasan berulang" in b and "model lokal lemah" in b
    assert "tidak mengikat" not in b.lower().split("catatan auditor")[0]


def test_audit_menulis_catatan_dan_kritik_llm_gagal_tidak_mengganggu(tmp_path, monkeypatch):
    from core.brain import v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    panel = {"cand": _cand(), "veto": {}, "trace": {"jury": {}, "analis": {}}}
    out = va.audit(run_id="r", ts=time.time(), jalur="hold", keputusan={"entries": [], "analysis": "RSI 5 aneh"}, panel=panel,
                   positions=[], analisis_lalu=[], teknikal=_tek(), riwayat_fn=lambda p, n: [],
                   kritik_fn=lambda prompt: (_ for _ in ()).throw(RuntimeError("llm mati")))
    assert any(x["jenis"] == "angka_tidak_cocok" for x in out)
