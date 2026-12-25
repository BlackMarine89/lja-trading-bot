from core.brain import arah_pasar as ap


def _md(naik, turun, chg=3.0):
    return [{"change_24h": chg, "rsi": 60} for _ in range(naik)] + [{"change_24h": -chg, "rsi": 40} for _ in range(turun)]


def test_condong_short_saat_breadth_turun_dan_btc_bearish():
    r = ap.nilai(ap.breadth(_md(15, 55)), "bearish")
    assert r["condong"] == "SHORT" and r["skor"] < -0.3


def test_condong_long_saat_breadth_naik_dan_btc_bullish():
    r = ap.nilai(ap.breadth(_md(55, 15)), "bullish")
    assert r["condong"] == "LONG"


def test_sinyal_campur_netral_dan_searah():
    r = ap.nilai(ap.breadth(_md(35, 35)), "neutral")
    assert r["condong"] == "NETRAL" and ap.searah("short", r) == 0
    s = {"condong": "SHORT"}
    assert ap.searah("short", s) == 1 and ap.searah("long", s) == -1 and ap.searah("long", None) == 0


def test_hitung_menyimpan_dan_terakhir(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "BERKAS", tmp_path / "a.json")
    monkeypatch.setattr(ap, "bias_btc", lambda ambil=None: "bearish")
    monkeypatch.setenv("PERGANTIAN_MODE", "off")
    r = ap.hitung(_md(10, 50))
    assert ap.terakhir()["condong"] == r["condong"] == "SHORT" and "KECENDERUNGAN PASAR" in r["teks"]


def test_btc_bearish_tetapi_mayoritas_pair_naik_netral():
    """27 Okt 2026: BTC bearish sendirian tidak boleh membuat condong SHORT bila >= 50% pair naik."""
    r = ap.nilai({"n": 57, "naik_pct": 54.4, "median_24h": 0.06}, "bearish")
    assert r["skor"] <= -0.3 and r["condong"] == "NETRAL"


def test_pergantian_arah_menggantikan_label(tmp_path, monkeypatch):
    import json, time
    from core.brain import pergantian_arah as pa
    f = tmp_path / "b.jsonl"
    now = time.time()
    rows = [{"ts": now - 3600, "arah": "long", "gross": 1.0} for _ in range(45)] + [{"ts": now - 3600, "arah": "short", "gross": -1.0} for _ in range(20)]
    f.write_text("\n".join(json.dumps(r) for r in rows))
    monkeypatch.setattr(pa, "BERKAS", f)
    monkeypatch.setattr(pa, "_biaya", lambda: 0.2)
    monkeypatch.setitem(pa._CACHE, "d", None)
    monkeypatch.setattr(ap, "BERKAS", tmp_path / "a.json")
    monkeypatch.setattr(ap, "bias_btc", lambda ambil=None: "bearish")
    r = ap.hitung(_md(10, 50))
    assert r["condong"] == "LONG" and r["condong_asal"] == "SHORT" and "PERGANTIAN ARAH" in r["teks"]
    assert pa.poin_juri("long") > 0 and pa.poin_juri("short") == 0


def test_tanpa_pergantian_bila_sampel_kecil(tmp_path, monkeypatch):
    import json, time
    from core.brain import pergantian_arah as pa
    f = tmp_path / "b.jsonl"
    f.write_text("\n".join(json.dumps({"ts": time.time() - 60, "arah": "long", "gross": 2.0}) for _ in range(10)))
    monkeypatch.setattr(pa, "BERKAS", f)
    monkeypatch.setitem(pa._CACHE, "d", None)
    assert pa.status(paksa=True)["arah"] is None
