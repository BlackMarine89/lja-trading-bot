import importlib
import json


def _vp(tmp_path, monkeypatch):
    monkeypatch.setenv("V2_PANTAU_PATH", str(tmp_path / "p.json"))
    monkeypatch.setenv("V2_PANTAU_HASIL_PATH", str(tmp_path / "h.jsonl"))
    import core.brain.v2_pantau as vp
    return importlib.reload(vp)


def test_parse_dan_terpenuhi(tmp_path, monkeypatch):
    vp = _vp(tmp_path, monkeypatch)
    k = vp.parse_kondisi("RSI>45 dan vol>1.3x, harga<0.09")
    assert [(q["k"], q["op"], q["v"]) for q in k] == [("rsi", ">", 45.0), ("vol_ratio", ">", 1.3), ("price", "<", 0.09)]
    assert vp.terpenuhi(k, {"rsi": 50, "vol_ratio": 1.5, "price": 0.08}) is True
    assert vp.terpenuhi(k, {"rsi": 40, "vol_ratio": 1.5, "price": 0.08}) is False
    assert vp.terpenuhi(k, {"rsi": 50}) is None and vp.terpenuhi([], {"rsi": 50}) is None


def test_siklus_catat_picu_dan_hasil(tmp_path, monkeypatch):
    vp = _vp(tmp_path, monkeypatch)
    cand = [{"pair": "PYTH/USDT", "price": 0.0840, "rsi": 40, "vol_ratio": 1.0}]
    assert vp.catat([{"pair": "PYTH/USDT", "pemicu": "RSI>45 dan vol_ratio>=1.3"}], cand, now=1000) == 1
    assert vp.catat([{"pair": "PYTH/USDT", "pemicu": "x"}], cand, now=1001) == 0           # tidak digandakan
    vp.perbarui(cand, now=1500)                                                            # belum terpenuhi
    assert "dipantau" in vp.blok_prompt(cand, now=1500)
    cand2 = [{"pair": "PYTH/USDT", "price": 0.0850, "rsi": 47, "vol_ratio": 1.5}]
    vp.perbarui(cand2, now=2000)
    assert "TERPICU" in vp.blok_prompt(cand2, now=2000)
    cand3 = [{"pair": "PYTH/USDT", "price": 0.0870, "rsi": 55, "vol_ratio": 1.2}]
    vp.perbarui(cand3, now=2000 + 2 * 3600 + 5)
    hasil = [json.loads(x) for x in (tmp_path / "h.jsonl").read_text().splitlines()]
    assert hasil[0]["hasil"] == "terpicu" and hasil[0]["benar"] is True
    assert "BENAR" in vp.blok_prompt([], now=9999)


def test_kedaluwarsa_tanpa_picu(tmp_path, monkeypatch):
    vp = _vp(tmp_path, monkeypatch)
    cand = [{"pair": "A/USDT", "price": 1.0, "rsi": 30, "vol_ratio": 1.0}]
    vp.catat([{"pair": "A/USDT", "pemicu": "RSI>60"}], cand, now=0)
    vp.perbarui([{"pair": "A/USDT", "price": 0.97, "rsi": 31, "vol_ratio": 1.0}], now=6 * 3600 + 1)
    r = json.loads((tmp_path / "h.jsonl").read_text().splitlines()[0])
    assert r["hasil"] == "tidak_terpicu" and r["benar"] is True and r["ret_sejak_catat_pct"] == -3.0
