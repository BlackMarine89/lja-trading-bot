import random

from core.brain import v2_kartu_skor as ks


def _data(n=500):
    rnd = random.Random(3)
    runs, labels = [], {}
    for i in range(n):
        ts = 1_700_000_000.0 + i * 900
        pair = f"P{i % 7}/USDT"
        y = rnd.gauss(0, 1.0)
        runs.append({"ts": ts, "per_model": [{"stage": "analis_pasar", "model": "bagus", "ok": True, "ms": 3000}, {"stage": "analis_pasar", "model": "buruk", "ok": i % 5 != 0, "ms": 9000}],
                     "skor_model": {"analis": {"bagus": {pair: 0.5 + 0.2 * y + rnd.gauss(0, 0.05)}, "buruk": {pair: 0.5 - 0.2 * y + rnd.gauss(0, 0.05)}},
                                    "penantang": {"pen": {pair: 0.5 - 0.2 * y + rnd.gauss(0, 0.05)}}}})
        labels[f"{ts:.0f}|{pair}"] = {"f4": y, "f24": y * 2, "f72": None}
    return runs, labels


def test_kartu_arah_skill_dan_subset(monkeypatch, tmp_path):
    monkeypatch.setattr(ks, "_muat", lambda hari: _data())
    monkeypatch.setattr(ks, "_aktif_set", lambda: ({"analis": {"buruk"}, "penantang": {"pen"}, "risk": set(), "juri": set()}, set()))
    monkeypatch.setattr(ks, "OUT", tmp_path / "k.json")
    r = ks.bangun(b=30)
    k = {(x["jenis"], x["model"]): x for x in r["kartu"]}
    assert k[("analis", "bagus")]["skill_4j"] > 0.8 and k[("analis", "buruk")]["skill_4j"] < -0.8
    assert k[("penantang", "pen")]["skill_4j"] > 0.8                        # cancel tinggi -> hasil buruk = berguna (arah -1)
    assert k[("analis", "bagus")]["skill_24j"] > 0.8 and k[("analis", "bagus")]["skill_72j"] is None
    assert k[("analis", "buruk")]["ok_pct"] == 80 and k[("analis", "bagus")]["median_dtk"] == 3.0
    s = r["subset_analis"]
    assert s["tersedia"] and s["terbaik"]["anggota"] == ["bagus"] and s["aktif"] == ["buruk"] and s["rekomendasi"] == "ganti_disarankan" and not s["semua_negatif"]
    assert ks.OUT.exists()
