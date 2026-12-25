from core.brain import orchestrator_v2 as o2, trade_serupa as ts


def test_validasi_klaim_membuang_entry_berangka_karangan():
    prompt = "- AAA/USDT RSI=31.5 ADX=24.2 net_rr=1.43\n- BBB/USDT RSI=55.0 ADX=18.1"
    k = {"analysis": "AAA RSI 31.5", "entries": [
        {"pair": "AAA/USDT", "reason": "RSI 31.5, ADX 24.2 mendukung"},
        {"pair": "BBB/USDT", "reason": "RSI 72.4 jenuh, ADX 41.3 kuat"}], "exits": []}
    r = o2._validasi_klaim(k, prompt)
    assert [e["pair"] for e in k["entries"]] == ["AAA/USDT"] and r["entry_dibuang"][0]["pair"] == "BBB/USDT"
    assert r["halusinasi_pct"] == 40


def test_trade_serupa_arah_sama_dan_terdekat():
    sampel = [
        {"pair": "X/USDT", "ts": 1, "arah": "short", "hasil": 1.2, "nyata": False, "rsi": 72, "adx1": 30, "vol1": 0.8, "rsi_slope": -4, "change_24h": 5, "atr_pct": 3, "skenario": "SHORT_BALIK"},
        {"pair": "Y/USDT", "ts": 2, "arah": "short", "hasil": -2.0, "nyata": False, "rsi": 30, "adx1": 40, "vol1": 2.0, "rsi_slope": 3, "change_24h": -8, "atr_pct": 5, "skenario": "SHORT_LANJUT"},
        {"pair": "Z/USDT", "ts": 3, "arah": "long", "hasil": 3.0, "nyata": False, "rsi": 71, "adx1": 30, "vol1": 0.8, "rsi_slope": -4, "change_24h": 5, "atr_pct": 3, "skenario": "SHORT_BALIK"}]
    s = {"pair": "A/USDT", "arah": "short", "rsi": 70, "change_24h": 4, "atr_pct": 3, "skenario": "SHORT_BALIK", "skenario_fitur": {"adx": 28, "vol": 0.9, "rsi_slope": -3}}
    hasil = ts.cari(s, 3, sampel)
    assert hasil[0][1]["pair"] == "X/USDT" and all(b["arah"] == "short" for _, b in hasil)
