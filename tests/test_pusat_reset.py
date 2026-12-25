import json

from core.memori import pusat


def test_reset_ekuitas_tidak_dipulihkan(tmp_path, monkeypatch):
    repo, ssd = tmp_path / "repo", tmp_path / "ssd"
    (ssd / "arsip" / "data").mkdir(parents=True)
    (ssd / "arsip" / "data" / "trades.jsonl").write_text('{"a":1}\n')
    (ssd / "arsip" / "data" / "lain.jsonl").write_text('{"b":1}\n')
    (repo / "data").mkdir(parents=True)
    (repo / "data" / "trades.jsonl").write_text("")
    (repo / "data" / "reset_ekuitas.json").write_text(json.dumps({"ts": 1, "dikosongkan": ["data/trades.jsonl"]}))
    monkeypatch.setattr(pusat, "aktif", lambda: True)
    monkeypatch.setattr(pusat, "terpasang", lambda: True)
    monkeypatch.setattr(pusat, "akar", lambda: ssd)
    monkeypatch.setattr(pusat, "_repo", lambda: repo)
    monkeypatch.setattr(pusat, "_muat_katalog", lambda: {"arsip": {}})
    monkeypatch.setattr(pusat, "_simpan_katalog", lambda k: None)
    out = pusat.pulihkan()
    assert (repo / "data" / "trades.jsonl").read_text() == ""          # reset disengaja: tetap kosong
    assert "data/lain.jsonl" in [o.replace("\\", "/") for o in out]    # berkas lain yang hilang tetap dipulihkan
