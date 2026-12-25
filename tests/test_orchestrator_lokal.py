import asyncio
import importlib


def _o2(monkeypatch, on):
    monkeypatch.setenv("ORCH_V2_VPS", "0")                       # tes jalur lokal tidak boleh menyentuh VPS sungguhan
    monkeypatch.setenv("ORCH_V2_LOKAL", "1" if on else "0")
    return importlib.import_module("core.brain.orchestrator_v2")


def test_mode_lokal_mengalihkan_cloud_ke_lokal(monkeypatch):
    o2 = _o2(monkeypatch, True)
    dipanggil = {}

    async def palsu(session, model, prompt, system, timeout):
        dipanggil["m"] = (model, timeout)
        return {"model": model, "ok": True, "response": "{}", "latency_ms": 1}

    monkeypatch.setattr(o2, "_call_lokal_penuh", palsu)
    r = asyncio.run(o2._call_cloud(None, None, "glm-5.2", "p", "s", 40))
    assert r["ok"] and dipanggil["m"][0] == "glm-5.2"


def test_stage_lokal_memangkas_panel(monkeypatch):
    o2 = _o2(monkeypatch, True)
    dipanggil = []

    async def palsu(session, model, prompt, system, timeout):
        dipanggil.append(model)
        return {"model": model, "ok": True, "response": "{}", "latency_ms": 1}

    monkeypatch.setattr(o2, "_call_lokal_penuh", palsu)
    res = asyncio.run(o2._stage_calls(None, None, o2.ANALIS_PASAR, lambda m: "p", "s", 60, quorum=5, grace=40, stage=None))
    assert len(res) == 2 and len(dipanggil) == 2
    res = asyncio.run(o2._stage_calls(None, None, o2.PANEL_POSISI_ANALIS, lambda m: "p", "s", 40, quorum=1, grace=15, stage="panel_posisi"))
    assert len(res) == 1


def test_mode_cloud_tidak_berubah(monkeypatch):
    o2 = _o2(monkeypatch, False)
    assert not o2._lokal()


class _Resp:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return {"message": {"content": "{}"}}


class _Sess:
    def __init__(self, status):
        self.status = status
        self.n = 0

    def post(self, *a, **k):
        self.n += 1
        return _Resp(self.status)


def test_auto_429_beralih_ke_lokal_dan_menahan_cloud(monkeypatch):
    o2 = _o2(monkeypatch, False)
    monkeypatch.setenv("ORCH_V2_LOKAL", "auto")
    monkeypatch.setattr(o2, "_CLOUD_MATI", {})
    monkeypatch.setattr(o2, "OLLAMA_API_KEY", "x")
    lokal = []

    async def palsu(session, model, prompt, system, timeout):
        lokal.append(model)
        return {"model": model, "ok": True, "response": "{}", "via": "lokal", "latency_ms": 1}

    monkeypatch.setattr(o2, "_call_lokal_penuh", palsu)
    sess = _Sess(429)
    sem = asyncio.Semaphore(2)
    r = asyncio.run(o2._call_cloud(sess, sem, "glm-5.2", "p", "s", 40))
    assert r["via"] == "lokal" and o2._lokal()
    n = sess.n
    asyncio.run(o2._call_cloud(sess, sem, "glm-5.3", "p", "s", 40))     # cloud sedang ditahan: tidak menyentuh cloud lagi
    assert sess.n == n and lokal == ["glm-5.2", "glm-5.3"]


def test_auto_cloud_normal_tetap_cloud(monkeypatch):
    o2 = _o2(monkeypatch, False)
    monkeypatch.setenv("ORCH_V2_LOKAL", "auto")
    monkeypatch.setattr(o2, "_CLOUD_MATI", {})
    monkeypatch.setattr(o2, "OLLAMA_API_KEY", "x")
    sess = _Sess(200)
    r = asyncio.run(o2._call_cloud(sess, asyncio.Semaphore(2), "glm-5.2", "p", "s", 40))
    assert r["ok"] and not o2._lokal() and sess.n == 1


def test_master_v1_pakai_ollama_lokal_saat_cloud_ditahan(monkeypatch):
    o2 = _o2(monkeypatch, False)
    o1 = importlib.import_module("core.brain.orchestrator")
    monkeypatch.setenv("ORCH_V2_LOKAL", "auto")
    monkeypatch.setattr(o2, "_CLOUD_MATI", {"t": 1e15})
    monkeypatch.setattr(o1, "OLLAMA_CLOUD_KEY", "x")
    dipanggil = []
    monkeypatch.setattr(o1, "_call_llm", lambda *a, **k: dipanggil.append("cloud") or None)
    monkeypatch.setattr(o1, "_call_ollama_lokal", lambda p, s="", timeout=None: '{"entries":[],"exits":[],"holds":[],"analysis":"ok"}')
    r = o1._call_with_fallback("p", "s", primary="glm-5.2")
    assert r and "analysis" in r and dipanggil == []


def test_blok_peluang_memuat_data_pasar_dan_instruksi(monkeypatch):
    o2 = _o2(monkeypatch, False)
    cand = [{"pair": "PYTH/USDT", "change_24h": -1.2, "rsi": 38, "vol_ratio": 1.6}, {"pair": "BCH/USDT", "change_24h": -3.0, "rsi": 27, "vol_ratio": 0.8}]
    t = o2._blok_peluang(cand, {"PYTH/USDT": 70, "BCH/USDT": 20}, [], {})
    assert "PERBURUAN PELUANG" in t and "PYTH/USDT 70" in t and "BCH/USDT 20" not in t and "PEMANTAUAN" in t
    assert o2._blok_peluang([], {}, [], {}) == ""


def test_fakta_dan_akhiran_stage(monkeypatch):
    o2 = _o2(monkeypatch, True)
    monkeypatch.setattr(o2, "_teknikal", lambda p: "EMA strong downtrend 4H DOWN, MACD bullish reversing down, ADX bearish 60")
    f = o2._fakta_pair({"pair": "X/USDT", "rsi": 25, "vol_ratio": 0.5, "change_24h": -6}, {})
    assert len(f["batal"]) >= 4 and not any("jenuh jual" in d for d in f["dukung"])      # RSI rendah BUKAN pendukung (skenario yang menentukan)
    o2._FAKTA.set({"X/USDT": f})
    assert "DILARANG memberi 0.5" in o2._akhiran_stage("penantang") and "RUBRIK JURI" in o2._akhiran_stage("juri")
    assert o2._akhiran_stage("analis_pasar") == ""


def test_blok_peluang_tanpa_posisi_melarang_boilerplate(monkeypatch):
    o2 = _o2(monkeypatch, False)
    t = o2._blok_peluang([{"pair": "A/USDT", "change_24h": 1, "rsi": 40, "vol_ratio": 1.0}], {"A/USDT": 60}, [], {}, [])
    assert "TIDAK ada posisi terbuka" in t and "pemantauan" in t


def test_buang_stabil_membuang_aset_terpatok(monkeypatch):
    o2 = _o2(monkeypatch, False)
    sl = [{"pair": "ABC/USDT", "price": 0.999, "atr_pct": 0.2}, {"pair": "PYTH/USDT", "price": 0.0845, "atr_pct": 3.0},
          {"pair": "XYZ/USDT", "price": 1.0, "atr_pct": 3.0}]
    keep, drop = o2._buang_stabil(sl)
    assert drop == ["ABC/USDT"] and [s["pair"] for s in keep] == ["PYTH/USDT", "XYZ/USDT"]


def test_auto_429_memakai_vps_bila_siap(monkeypatch):
    o2 = _o2(monkeypatch, False)
    monkeypatch.setenv("ORCH_V2_LOKAL", "auto"); monkeypatch.setenv("ORCH_V2_VPS", "1")
    monkeypatch.setenv("VPS_LLM_URL", "http://vps.invalid/v1"); monkeypatch.setenv("VPS_LLM_API_KEY", "x")
    monkeypatch.setattr(o2, "_CLOUD_MATI", {}); monkeypatch.setattr(o2, "_VPS_MATI", {}); monkeypatch.setattr(o2, "OLLAMA_API_KEY", "x")
    dipanggil = []

    async def vps(session, model, prompt, system, timeout):
        dipanggil.append(("vps", model))
        return {"model": model, "ok": True, "response": "{}", "via": "vps:x", "latency_ms": 1}

    async def lokal(session, model, prompt, system, timeout):
        dipanggil.append(("lokal", model))
        return {"model": model, "ok": True, "response": "{}", "via": "lokal", "latency_ms": 1}

    monkeypatch.setattr(o2, "_call_vps", vps); monkeypatch.setattr(o2, "_call_lokal_penuh", lokal)
    sess = _Sess(429)
    r = asyncio.run(o2._call_cloud(sess, asyncio.Semaphore(2), "glm-5.2", "p", "s", 40))
    assert r["via"] == "vps:x" and o2._vps_aktif() and not o2._lokal()          # panel penuh (tidak dipangkas) saat VPS aktif
    asyncio.run(o2._call_cloud(sess, asyncio.Semaphore(2), "glm-5.3", "p", "s", 40))
    assert dipanggil == [("vps", "glm-5.2"), ("vps", "glm-5.3")]
    o2._vps_mati("tes")                                                          # VPS jatuh -> kembali ke lokal
    assert not o2._vps_aktif() and o2._lokal()


def test_peta_vps_mencakup_ketua_dan_semua_hasilnya_cbcn(monkeypatch):
    o2 = _o2(monkeypatch, False)
    assert o2._VPS_MAP["glm-5.2"] == "cbcn/glm-5.2" and all(v.startswith("cbcn/") for v in o2._VPS_MAP.values())


def test_blok_disiplin_rugi(monkeypatch):
    o2 = _o2(monkeypatch, False)
    pos = [{"pair": "FIL/USDT", "pnl_pct": -2.9, "hold_min": 70, "current_price": 1.04, "stop_loss": 1.0},
           {"pair": "OK/USDT", "pnl_pct": -0.5, "hold_min": 20}]
    t = o2._blok_disiplin_rugi(pos)
    assert "FIL/USDT LONG" in t and "OK/USDT" not in t and "BUKTI BERANGKA SEARAH POSISI" in t and "untuk SHORT" in t
    # ambang bukti max(2,5%, 50% jarak SL): short SL 4% rugi -2,1% belum wajib bukti
    assert o2._blok_disiplin_rugi([{"pair": "AAVE/USDT", "direction": "short", "pnl_pct": -2.1, "current_price": 154.4, "entry_price": 151.1, "stop_loss": 157.1}]) == ""
    ts = o2._blok_disiplin_rugi([{"pair": "AAVE/USDT", "direction": "short", "pnl_pct": -2.7, "current_price": 155.2, "entry_price": 151.1, "stop_loss": 157.1}])
    assert "AAVE/USDT SHORT" in ts
    assert o2._blok_disiplin_rugi([{"pair": "A/USDT", "pnl_pct": 1.0}]) == "" and o2._blok_disiplin_rugi(None) == ""


def test_fakta_pair_sadar_arah(monkeypatch):
    o2 = _o2(monkeypatch, False)
    monkeypatch.setattr(o2, "_teknikal", lambda pair: "EMA downtrend, ADX bearish, MACD bearish")
    s_short = o2._fakta_pair({"pair": "X/USDT", "arah": "short", "change_24h": -2.0, "vol_ratio": 1.4}, {})
    s_long = o2._fakta_pair({"pair": "X/USDT", "change_24h": -2.0, "vol_ratio": 1.4}, {})
    # tren turun = pendukung untuk SHORT, alasan batal untuk LONG
    assert "EMA/tren turun" in s_short["dukung"] and "EMA/tren turun" not in s_short["batal"]
    assert "EMA/tren turun" in s_long["batal"] and "EMA/tren turun" not in s_long["dukung"]
    assert any("searah" in x for x in s_short["dukung"]) and not any("searah" in x for x in s_long["dukung"])
