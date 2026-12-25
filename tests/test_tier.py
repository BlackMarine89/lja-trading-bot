"""Keputusan berjenjang (v2_tier): klasifikasi posisi/entry, kapan Ketua dilewati, dan mode shadow tidak mengubah alur."""
import importlib

import pytest


@pytest.fixture()
def vt(monkeypatch, tmp_path):
    monkeypatch.setenv("TIER_SHADOW_LOG", str(tmp_path / "tier.jsonl"))
    for f in ("ENTRY", "HOLD", "EXIT"):
        monkeypatch.setenv(f"TIER_{f}_MODE", "shadow")
    import core.brain.v2_tier as m
    return importlib.reload(m)


def pos(pair="A/USDT", pnl=0.5, cur=105.0, sl=100.0, ret=0.0, pqs=0.65, st="HEALTHY_HOLD"):
    return {"pair": pair, "pnl_pct": pnl, "current_price": cur, "stop_loss": sl, "retrace_from_peak": ret, "pqs": pqs, "pqs_state": st}


@pytest.fixture(autouse=True)
def _tinjau_bersih(vt):
    vt._TINJAU.clear()
    yield


def test_python_sehat_dan_tidak(vt):
    assert not vt.python_sehat(pos())[0]                           # belum pernah ditinjau LLM -> panel dulu
    vt.catat_tinjauan([pos()])
    assert vt.python_sehat(pos())[0]
    assert not vt.python_sehat(pos(pnl=-1.5))[0]                    # rugi melewati batas sehat
    assert not vt.python_sehat(pos(cur=101.0))[0]                   # dekat SL
    assert not vt.python_sehat(pos(ret=55))[0]                      # turun jauh dari puncak
    assert not vt.python_sehat(pos(pnl=-3.5))[0]


def test_klasifikasi_posisi(vt):
    ps = [pos("A/USDT", pnl=-0.5), pos("B/USDT", pnl=-1.4), pos("C/USDT", pnl=-1.6), pos("D/USDT", pnl=-1.8), pos("E/USDT", pnl=0.4)]
    vt.catat_tinjauan(ps)
    pra = vt.klasifikasi_python(ps)
    assert pra["E/USDT"]["tier"] == "python_sehat" and pra["A/USDT"]["tier"] == "python_sehat"
    panel = {"B/USDT": {"hint": ["m1: HOLD tesis_valid=True (ok)"], "invalid": [], "near_sl": []},
             "C/USDT": {"hint": ["m1: EXIT tesis_valid=False (rusak)"], "invalid": ["tesis batal"], "near_sl": []},
             "D/USDT": {"hint": ["m1: HOLD tesis_valid=True (ok)"], "invalid": ["ragu"], "near_sl": []}}
    tp = vt.klasifikasi_posisi(ps, pra, panel)
    assert tp["E/USDT"]["tier"] == "python_sehat"
    assert tp["B/USDT"]["tier"] == "tim_hold"                       # panel sepakat HOLD
    assert tp["C/USDT"]["tier"] == "tim_exit"                       # tesis batal + analis EXIT + rugi
    assert tp["D/USDT"]["tier"] == "ketua"                          # tim tidak sepakat


def test_dekat_sl_atau_rugi_besar_ke_ketua(vt):
    p = pos("X/USDT", pnl=-1.2)
    tp = vt.klasifikasi_posisi([p], vt.klasifikasi_python([p]), {"X/USDT": {"hint": ["m: HOLD tesis_valid=True"], "invalid": [], "near_sl": ["dekat"]}})
    assert tp["X/USDT"]["tier"] == "ketua"


def _panel(veto=(), blok=(), jury=None, analis=None, biaya=None, fin=None):
    cand = [{"pair": p} for p in (jury or {})]
    return {"cand": cand, "veto": {p: {} for p in veto}, "blok_risk": {p: ["x"] for p in blok}, "jury": jury or {},
            "trace": {"analis": analis or {p: 0.6 for p in (jury or {})}, "biaya": biaya or {}, "keuangan": fin or {}}}


def test_klasifikasi_entry(vt):
    pn = _panel(veto=["V/USDT"], blok=["B/USDT"], jury={"V/USDT": 90, "B/USDT": 90, "L/USDT": 40, "G/USDT": 80, "H/USDT": 78, "I/USDT": 70, "C/USDT": 85},
                biaya={"C/USDT": {"lolos": False, "alasan": "sl_terlalu_lebar"}})
    ent = vt.klasifikasi_entry(pn, pn["cand"])
    assert ent["V/USDT"]["tier"] == "tim_skip" and ent["B/USDT"]["tier"] == "tim_skip"
    assert ent["L/USDT"]["tier"] == "tim_skip"                      # skor di bawah ambang
    assert ent["C/USDT"]["tier"] == "tim_skip" and "biaya" in ent["C/USDT"]["alasan"]
    assert ent["G/USDT"]["tier"] == "ketua" and ent["H/USDT"]["tier"] == "ketua"
    assert ent["I/USDT"]["tier"] == "tim_skip"                      # lolos tetapi di luar 2 teratas


def test_shadow_tidak_melewati_ketua(vt):
    ps = [pos()]
    vt.catat_tinjauan(ps)
    tp = vt.klasifikasi_posisi(ps, vt.klasifikasi_python(ps), {})
    butuh, _ = vt.perlu_ketua(ps, tp, [], {}, 0)
    assert butuh                                                    # hold masih shadow -> alur lama


def test_enforce_hold_melewati_ketua(vt, monkeypatch):
    monkeypatch.setenv("TIER_HOLD_MODE", "enforce")
    ps = [pos("A/USDT"), pos("B/USDT", pnl=-1.4)]
    vt.catat_tinjauan(ps)
    pra = vt.klasifikasi_python(ps)
    tp = vt.klasifikasi_posisi(ps, pra, {"B/USDT": {"hint": ["m: HOLD tesis_valid=True (ok)"], "invalid": [], "near_sl": []}})
    butuh, _ = vt.perlu_ketua(ps, tp, [], {}, 0)
    assert not butuh
    k = vt.keputusan_tim(ps, tp, {}, "enforce", "shadow")
    assert [h["pair"] for h in k["holds"]] == ["A/USDT", "B/USDT"] and not k["exits"] and not k["entries"]
    assert k["holds"][0]["reason"].startswith("[Python]") and k["holds"][1]["reason"].startswith("[Tim]")


def test_exit_tim_hanya_bila_enforce(vt, monkeypatch):
    ps = [pos("C/USDT", pnl=-1.6)]
    tp = vt.klasifikasi_posisi(ps, vt.klasifikasi_python(ps), {"C/USDT": {"hint": ["m: EXIT tesis_valid=False"], "invalid": ["batal"], "near_sl": []}})
    assert tp["C/USDT"]["tier"] == "tim_exit"
    assert vt.keputusan_tim(ps, tp, {}, "enforce", "shadow")["exits"] == []
    monkeypatch.setenv("TIER_EXIT_MODE", "enforce"); monkeypatch.setenv("TIER_HOLD_MODE", "enforce")
    k = vt.keputusan_tim(ps, tp, {}, "enforce", "enforce")
    assert [x["pair"] for x in k["exits"]] == ["C/USDT"]
    assert not vt.perlu_ketua(ps, tp, [], {}, 0)[0]


def test_enforce_entry_hanya_teratas_ke_ketua(vt, monkeypatch):
    monkeypatch.setenv("TIER_ENTRY_MODE", "enforce")
    pn = _panel(jury={"G/USDT": 80, "L/USDT": 40})
    ent = vt.klasifikasi_entry(pn, pn["cand"])
    butuh, cand_ke = vt.perlu_ketua([], {}, pn["cand"], ent, 2)
    assert butuh and [s["pair"] for s in cand_ke] == ["G/USDT"]
    pn2 = _panel(jury={"L/USDT": 40})
    ent2 = vt.klasifikasi_entry(pn2, pn2["cand"])
    assert not vt.perlu_ketua([], {}, pn2["cand"], ent2, 1)[0]      # tidak ada yang layak -> tim SKIP, Ketua tidak dipanggil


def test_catat_dan_divergensi(vt, tmp_path):
    ent = {"A/USDT": {"tier": "tim_skip", "alasan": "skor rendah"}}
    tp = {"B/USDT": {"tier": "tim_hold", "alasan": "sepakat"}}
    vt.catat("r1", "entry", tp, ent, {"entries": [{"pair": "A/USDT"}], "exits": [{"pair": "B/USDT"}], "holds": []}, "Ketua")
    import json
    row = json.loads((tmp_path / "tier.jsonl").read_text().splitlines()[0])
    assert len(row["divergensi"]) == 2 and row["oleh"] == "Ketua"


def test_memori_aman_dan_ringan(monkeypatch):
    monkeypatch.setenv("ORCH_V2_LUCKY", "off")                          # uji jalur Mac; Lucky nyata tidak boleh ikut campur
    import core.brain.llm_gate as g
    g._MEM["t"] = 0.0
    class R:  # noqa: D401
        def __init__(self, out): self.stdout = out
    def fake_run(cmd, **k):
        return R("vm.swapusage: total = 3072.00M  used = 2900.00M  free = 172.00M" if cmd[0] == "sysctl" else "System-wide memory free percentage: 60%")
    monkeypatch.setattr("subprocess.run", fake_run)
    assert g.memori_aman() is False                                    # swap melewati batas -> beban lokal tambahan ditahan
    g._MEM["t"] = 0.0
    assert g.memori_aman(maks_swap_mb=3000) is True
    import core.brain.v2_office as vo
    monkeypatch.setenv("LOKAL_TUGAS_RINGAN", "off")
    assert vo.lokal_ringan_aktif() is False
    monkeypatch.setenv("LOKAL_TUGAS_RINGAN", "on")
    g._MEM.update(t=__import__("time").time(), ok=True)
    assert vo.lokal_ringan_aktif() is True
    g._MEM.update(t=__import__("time").time(), ok=False)
    assert vo.lokal_ringan_aktif() is False
    g._MEM["t"] = 0.0


def test_tesis_memburuk_memicu_llm(vt):
    p0 = pos(pnl=0.8, pqs=0.70)
    vt.catat_tinjauan([p0])
    assert vt.python_sehat(pos(pnl=0.7, pqs=0.68))[0]                  # sehat: tidak perlu LLM, hold boleh lama
    assert not vt.python_sehat(pos(pnl=0.7, pqs=0.55))[0]              # PQS turun >0,10 sejak tinjauan terakhir
    assert not vt.python_sehat(pos(pnl=-0.5, pqs=0.69))[0]             # PnL turun >1% sejak tinjauan terakhir
    assert not vt.python_sehat(pos(pnl=0.7, pqs=0.45, st="WEAKENING"))[0]
    ok, why = vt.python_sehat(pos(pnl=0.7, pqs=0.30, st="LOW_QUALITY"))
    assert not ok and "tesis melemah" in why


def test_tinjauan_berkala(vt):
    vt.catat_tinjauan([pos()], now=1000.0)
    assert vt.python_sehat(pos(), now=1000.0 + 60 * 60)[0]             # 60 mnt: masih boleh
    ok, why = vt.python_sehat(pos(), now=1000.0 + 100 * 60)            # >90 mnt: tinjauan berkala
    assert not ok and "berkala" in why
