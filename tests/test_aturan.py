"""Aturan belajar: bahasa kondisi aman, penerapan (veto/catatan/gaya/tinjau), uji statistik, tambang, putusan, pantau, usulan Ketua."""
import random
import time

import pytest

from core.brain import aturan_belajar as ab


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(ab, "BERKAS", tmp_path / "a.json")
    monkeypatch.setattr(ab, "BUKU", tmp_path / "b.jsonl")
    monkeypatch.setattr(ab, "KLAIM", tmp_path / "klaim")
    monkeypatch.setenv("ATURAN_MODE", "on")


def test_validasi_menolak_hal_berbahaya():
    F = ab.FITUR_KANDIDAT
    assert ab.validasi_kondisi({"f": "rsi", "op": ">", "v": 70}, F) is None
    assert ab.validasi_kondisi({"f": "__import__('os')", "op": ">", "v": 1}, F) is not None        # fitur di luar daftar
    assert ab.validasi_kondisi({"f": "rsi", "op": "eval", "v": 1}, F) is not None
    assert ab.validasi_kondisi({"f": "rsi", "op": ">", "v": "os.system('x')"}, F) is not None       # nilai teks untuk fitur angka
    assert ab.validasi_kondisi({"f": "setup", "op": "==", "v": "SHORT_BREAKDOWN"}, F) is None
    assert ab.validasi_kondisi({"all": [{"f": "rsi", "op": ">", "v": 1}] * 6}, F) is not None        # terlalu banyak
    assert ab.validasi_kondisi({"all": [{"all": [{"all": [{"all": [{"f": "rsi", "op": ">", "v": 1}]}]}]}]}, F) is not None   # terlalu dalam
    assert ab.validasi_kondisi({"f": "pnl_pct", "op": "<", "v": -2}, F) is not None                  # fitur posisi bukan fitur kandidat


def test_cocok_dan_fitur_kosong():
    k = {"all": [{"f": "rsi", "op": ">", "v": 70}, {"not": {"f": "gaya", "op": "==", "v": "SWING_PANJANG"}}]}
    assert ab.cocok(k, {"rsi": 75, "gaya": "INTRADAY"}) is True
    assert ab.cocok(k, {"rsi": 75, "gaya": "SWING_PANJANG"}) is False
    assert ab.cocok({"f": "adx4", "op": ">", "v": 20}, {"rsi": 50}) is False                          # fitur tidak ada -> aturan tidak berlaku
    assert ab.cocok({"f": "setup", "op": "in", "v": ["A", "B"]}, {"setup": "B"}) is True


def _aktifkan(aksi, kondisi, **kw):
    ab.ajukan([{"aksi": aksi, "kondisi": kondisi, "alasan": "uji", **kw}])
    d = ab._baca()
    d["aturan"][-1]["status"] = "aktif"
    ab._simpan(d)


def test_veto_aktif_membuang_kandidat_dan_uji_hanya_mencatat():
    cand = [{"pair": "A/USDT", "rsi": 80, "vol_ratio": 1.0}, {"pair": "B/USDT", "rsi": 40, "vol_ratio": 1.0}]
    ab.ajukan([{"aksi": "VETO_ENTRY", "kondisi": {"f": "rsi", "op": ">", "v": 75}, "alasan": "jenuh beli"}])        # status 'uji'
    lolos, dibuang, _ = ab.terapkan_kandidat(cand, {})
    assert len(lolos) == 2 and dibuang == []                                                                   # uji: tidak membuang
    d = ab._baca(); d["aturan"][0]["status"] = "aktif"; ab._simpan(d)
    lolos, dibuang, _ = ab.terapkan_kandidat(cand, {})
    assert [s["pair"] for s in lolos] == ["B/USDT"] and dibuang[0]["pair"] == "A/USDT" and "aturan #1" in dibuang[0]["alasan"]


def test_catatan_gaya_dan_tinjau_posisi():
    _aktifkan("CATATAN", {"f": "arah", "op": "==", "v": "short"}, )
    _aktifkan("GAYA", {"f": "setup", "op": "==", "v": "SHORT_EXHAUSTION"}, gaya="INTRADAY")
    _aktifkan("TINJAU", {"all": [{"f": "pnl_pct", "op": "<", "v": 0}, {"f": "hold_min", "op": ">", "v": 120}]})
    biaya = {"S/USDT": {"gaya": "SWING_PANJANG"}}
    lolos, _, cat = ab.terapkan_kandidat([{"pair": "S/USDT", "arah": "short", "setup": "SHORT_EXHAUSTION"}], biaya)
    assert lolos and cat["S/USDT"] and biaya["S/USDT"]["gaya"] == "INTRADAY"
    assert ab.posisi_tinjau({"pair": "X", "pnl_pct": -1.0, "hold_min": 200})[0] is True
    assert ab.posisi_tinjau({"pair": "X", "pnl_pct": 1.0, "hold_min": 200})[0] is False
    from core.brain import v2_tier as vt
    assert vt.python_sehat({"pair": "X", "pnl_pct": -0.5, "hold_min": 200, "current_price": 100, "stop_loss": 92})[0] is False


def test_aturan_tidak_bisa_membuat_entry_atau_aksi_lain():
    assert ab.ajukan([{"aksi": "BUKA_POSISI", "kondisi": {"f": "rsi", "op": ">", "v": 1}}]) == []
    assert ab.ajukan([{"aksi": "VETO_ENTRY", "kondisi": {"f": "os", "op": ">", "v": 1}}]) == []
    assert ab.ajukan([{"aksi": "GAYA", "kondisi": {"f": "rsi", "op": ">", "v": 1}, "gaya": "SCALPING"}]) == []


def _sampel(n=120, seed=1):
    random.seed(seed)
    S = []
    for i in range(n):
        rsi = random.uniform(30, 85)
        net = (-4.0 if rsi > 70 else 0.5) + random.uniform(-1.5, 1.5)               # RSI tinggi merugi: pola sengaja
        S.append({"pair": f"P{i}", "net": net, "net_rr": 2.0, "gaya": "INTRADAY", "arah": "long",
                  "fitur": {"rsi": rsi, "vol_ratio": random.uniform(0.5, 2), "gaya": "INTRADAY", "arah": "long", "net_rr": 2.0}})
    return S


def test_uji_dan_tambang_menemukan_pola_nyata_bukan_noise():
    S = _sampel()
    u = ab.uji({"f": "rsi", "op": ">", "v": 70}, "VETO_ENTRY", S)
    assert u["ok"] and u["ci90"][1] < 0 and u["rata_cocok"] < u["rata_sisa"]
    assert ab.uji({"f": "vol_ratio", "op": ">", "v": 1.5}, "VETO_ENTRY", S)["ok"] is False               # fitur noise tidak terbukti
    t = ab.tambang(S)
    assert t and t[0]["kondisi"]["f"] == "rsi"
    assert ab.tambang(S[:30]) == []                                                                         # sampel < 60: tidak menambang


def test_putusan_aktif_bila_bukti_kuat_dan_ditolak_bila_lemah(monkeypatch):
    S = _sampel()
    monkeypatch.setattr(ab, "sampel_bayangan", lambda hari=21.0: S)
    ab.ajukan([{"aksi": "VETO_ENTRY", "kondisi": {"f": "rsi", "op": ">", "v": 70}, "alasan": "jenuh beli"}])
    ab.ajukan([{"aksi": "VETO_ENTRY", "kondisi": {"f": "vol_ratio", "op": ">", "v": 1.5}, "alasan": "noise"}])
    now = time.time() + ab.UJI_MIN_S + 10
    assert ab.putuskan(now) == [1]                                                                         # satu per hari; yang kuat dulu
    st = {a["id"]: a["status"] for a in ab._baca()["aturan"]}
    assert st[1] == "aktif" and st[2] in ("uji", "ditolak")
    assert ab.putuskan(now + 60) == []                                                                     # laju 1/hari


def test_pantau_menonaktifkan_veto_yang_kini_salah(monkeypatch):
    _aktifkan("VETO_ENTRY", {"f": "rsi", "op": ">", "v": 70})
    S = _sampel()
    for d in S:                                                                                            # pasar berubah: RSI tinggi kini untung
        if d["fitur"]["rsi"] > 70:
            d["net"] = 3.0
    monkeypatch.setattr(ab, "sampel_bayangan", lambda hari=21.0: S)
    assert ab.pantau() == [(1, "nonaktif")]


def test_kunci_review_menahan_turun_uji_tetapi_tidak_bila_veto_untung(monkeypatch):
    _aktifkan("VETO_ENTRY", {"f": "rsi", "op": ">", "v": 70})
    d = ab._baca()
    d["aturan"][0]["kunci_sampai"] = time.time() + 3600
    ab._simpan(d)
    S = _sampel()
    monkeypatch.setattr(ab, "sampel_bayangan", lambda hari=21.0: S)
    monkeypatch.setattr(ab, "uji", lambda k, a, sampel=None: {"n_cocok": 50, "rata_cocok": -1.0, "ok": False, "alasan": "tidak stabil"})
    assert ab.pantau() == [] and ab._baca()["aturan"][0]["status"] == "aktif"
    monkeypatch.setattr(ab, "uji", lambda k, a, sampel=None: {"n_cocok": 50, "rata_cocok": 2.0, "ok": False, "alasan": "untung"})
    assert ab.pantau() == [(1, "nonaktif")]


def test_tinjau_ketua_menulis_aturan_valid_dan_menolak_berbahaya(monkeypatch):
    S = _sampel()
    monkeypatch.setattr(ab, "sampel_bayangan", lambda hari=21.0: S)
    tanya = lambda d, s, t=70, **kw: [{"ok": True, "json": {"penilaian": "x", "aturan": [
        {"aksi": "CATATAN", "kondisi": {"f": "vol_ratio", "op": ">", "v": 1.8}, "alasan": "volume sangat tinggi: waspada"},
        {"aksi": "VETO_ENTRY", "kondisi": {"f": "exec", "op": ">", "v": 1}, "alasan": "jahat"}]}}]
    ids = ab.tinjau_ketua(tanya)
    ak = ab._baca()["aturan"]
    assert any(a["sumber"] == "ketua" and a["aksi"] == "CATATAN" for a in ak) and not any(a["kondisi"].get("f") == "exec" for a in ak)
    assert "POLA TERTAMBANG" in ab.blok_untuk_ketua(S) and ids


def test_blok_prompt_hanya_aturan_aktif():
    assert ab.blok_prompt() == ""
    _aktifkan("VETO_ENTRY", {"f": "rsi", "op": ">", "v": 70})
    assert "ATURAN YANG TELAH DIPELAJARI" in ab.blok_prompt()


def test_veto_tanpa_syarat_arah_tidak_menimpa_short():
    from core.brain import aturan_belajar as ab
    a = {"aksi": "VETO_ENTRY", "kondisi": {"all": [{"f": "rsi", "op": ">", "v": 75}]}}
    assert ab.berlaku_untuk(a, {"arah": "long", "rsi": 80}) and not ab.berlaku_untuk(a, {"arah": "short", "rsi": 80})
    b = {"aksi": "VETO_ENTRY", "kondisi": {"all": [{"f": "arah", "op": "==", "v": "short"}, {"f": "rsi", "op": "<", "v": 30}]}}
    assert ab.berlaku_untuk(b, {"arah": "short", "rsi": 20})


def test_veto_satu_arah_penuh_ditolak_dan_diturunkan(monkeypatch):
    from core.brain import aturan_belajar as ab
    assert ab.terlalu_umum({"f": "arah", "op": "==", "v": "long"})
    assert not ab.terlalu_umum({"all": [{"f": "arah", "op": "==", "v": "long"}, {"f": "rsi", "op": ">", "v": 75}]})
    assert not ab.terlalu_umum({"f": "gaya", "op": "==", "v": "SWING_PENDEK"})
    d = {"aturan": [{"id": 3, "aksi": "VETO_ENTRY", "status": "aktif", "kondisi": {"f": "arah", "op": "==", "v": "long"}, "aktif_sejak": 0},
                    {"id": 9, "aksi": "VETO_ENTRY", "status": "aktif", "kondisi": {"f": "rsi", "op": ">", "v": 70}, "aktif_sejak": 0}], "versi": 1}
    monkeypatch.setattr(ab, "_baca", lambda: d)
    monkeypatch.setattr(ab, "_simpan", lambda x: None)
    monkeypatch.setattr(ab, "buku", lambda *a, **k: None)
    monkeypatch.setattr(ab, "uji", lambda k, aksi, S=None: {"ok": False, "n_cocok": 40, "rata_cocok": -0.5, "alasan": "bukti tidak cukup"})
    out = dict(ab.pantau(sekarang=1000.0))
    assert out == {3: "nonaktif", 9: "uji"}
    assert d["aturan"][0]["status"] == "nonaktif" and d["aturan"][1]["status"] == "uji"


def test_uji_veto_searah_tidak_terganggu_arah_lain():
    """Veto short dibandingkan dengan short lain saja: long yang rugi besar tidak boleh membuat veto short tampak 'tidak lebih buruk'."""
    from core.brain import aturan_belajar as ab
    rnd = random.Random(3)
    S = []
    for i in range(400):
        arah = "long" if i % 3 else "short"
        chg = rnd.choice([-5.0, 0.0, 4.0])
        if arah == "short":
            net = (-3.0 if chg <= -3 else 0.6) + rnd.gauss(0, 0.8)
        else:
            net = -4.0 + rnd.gauss(0, 0.8)
        S.append({"ts": i, "arah": arah, "net": net, "fitur": {"arah": arah, "change_24h": chg}})
    k = {"all": [{"f": "arah", "op": "==", "v": "short"}, {"f": "change_24h", "op": "<=", "v": -3}]}
    u = ab.uji(k, "VETO_ENTRY", S)
    assert u["ok"] is True and u["n_sisa"] < 200          # sisa hanya short


def test_veto_dilewati_saat_pergantian_arah(monkeypatch):
    from core.brain import pergantian_arah as pa
    _aktifkan("VETO_ENTRY", {"f": "rsi", "op": ">", "v": 75})
    d = ab._baca()
    d["aturan"][-1]["kecuali_pergantian"] = "long"
    ab._simpan(d)
    kand = [{"pair": "A/USDT", "rsi": 80, "vol_ratio": 1.0}]

    monkeypatch.setattr(pa, "status", lambda *a, **k: {"arah": "long"})
    lolos, dibuang, _ = ab.terapkan_kandidat(kand, {})
    assert [x["pair"] for x in lolos] == ["A/USDT"] and not dibuang
    assert "VETO_ENTRY" not in ab.blok_prompt()

    monkeypatch.setattr(pa, "status", lambda *a, **k: {"arah": None})
    lolos, dibuang, _ = ab.terapkan_kandidat(kand, {})
    assert not lolos and dibuang
    assert "VETO_ENTRY" in ab.blok_prompt()
