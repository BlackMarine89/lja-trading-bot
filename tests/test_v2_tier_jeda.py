import time

from core.brain import v2_tier as vt


def test_jeda_tanya_ulang_ketua(monkeypatch):
    monkeypatch.setattr(vt, "_KETUA_HOLD", {})
    pos = [{"pair": "SOL/USDT", "pnl_pct": -3.2}]
    panel = {"SOL/USDT": {"hint": ["x: HOLD tesis_valid"], "invalid": [], "near_sl": []}}
    assert vt.klasifikasi_posisi(pos, {}, panel)["SOL/USDT"]["tier"] == "ketua"        # rugi >= 3%: Ketua
    vt.catat_hold_ketua("SOL/USDT", -3.2)
    t = vt.klasifikasi_posisi(pos, {}, panel)["SOL/USDT"]
    assert t["tier"] == "tim_hold" and "Ketua memutuskan HOLD" in t["alasan"]          # baru diputuskan: tidak ditanya ulang
    pos2 = [{"pair": "SOL/USDT", "pnl_pct": -4.4}]
    assert vt.klasifikasi_posisi(pos2, {}, panel)["SOL/USDT"]["tier"] == "ketua"       # memburuk >= 1 poin: tanya lagi
    vt._KETUA_HOLD["SOL/USDT"] = (time.time() - 16 * 60, -3.2)
    assert vt.klasifikasi_posisi(pos, {}, panel)["SOL/USDT"]["tier"] == "ketua"        # lewat 15 menit: tanya lagi
