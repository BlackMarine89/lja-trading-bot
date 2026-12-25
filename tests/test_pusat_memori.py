import json

from core.memori import pusat


def _siap(monkeypatch, tmp_path):
    repo, ssd = tmp_path / "repo", tmp_path / "ssd" / "pusat"
    (repo / "data/brain").mkdir(parents=True)
    (tmp_path / "ssd").mkdir()
    monkeypatch.setenv("PUSAT_MEMORI_REPO", str(repo))
    monkeypatch.setenv("PUSAT_MEMORI_DIR", str(ssd))
    monkeypatch.setenv("PUSAT_MEMORI_MODE", "on")
    monkeypatch.setattr(pusat, "ARSIP", ["data/trades.jsonl"])
    monkeypatch.setattr(pusat, "KEADAAN", ["data/brain/*.json"])
    monkeypatch.setattr(pusat, "SQLITE", [])
    return repo, ssd


def test_tambah_saja_dan_tahan_pemangkasan(monkeypatch, tmp_path):
    repo, ssd = _siap(monkeypatch, tmp_path)
    t = repo / "data/trades.jsonl"
    t.write_text("".join(json.dumps({"i": i}) + "\n" for i in range(5)))
    pusat.sinkron()
    with t.open("a") as f:
        f.write(json.dumps({"i": 5}) + "\n" + '{"i": 6')                 # baris terakhir belum lengkap
    pusat.sinkron()
    ar = (ssd / "arsip/data/trades.jsonl").read_text().splitlines()
    assert [json.loads(x)["i"] for x in ar] == [0, 1, 2, 3, 4, 5]
    # pemangkas lokal: hanya 3 baris terakhir tersisa + baris baru
    t.write_text("".join(json.dumps({"i": i}) + "\n" for i in (4, 5, 6, 7)))
    pusat.sinkron()
    ar = (ssd / "arsip/data/trades.jsonl").read_text().splitlines()
    assert [json.loads(x)["i"] for x in ar] == list(range(8))           # tidak ada duplikat, tidak ada yang hilang


def test_keadaan_harian_dan_pulihkan(monkeypatch, tmp_path):
    repo, ssd = _siap(monkeypatch, tmp_path)
    (repo / "data/brain/aturan_belajar.json").write_text('{"aturan": [1]}')
    (repo / "data/trades.jsonl").write_text('{"i": 1}\n{"i": 2}\n')
    pusat.sinkron()
    assert (ssd / "keadaan/data/brain/aturan_belajar.json").is_file()
    (repo / "data/brain/aturan_belajar.json").unlink()
    (repo / "data/trades.jsonl").unlink()
    pulih = pusat.pulihkan()
    assert set(pulih) == {"data/trades.jsonl", "data/brain/aturan_belajar.json"}
    assert (repo / "data/trades.jsonl").read_text().count("\n") == 2
    with (repo / "data/trades.jsonl").open("a") as f:
        f.write('{"i": 3}\n')
    pusat.sinkron()
    assert (ssd / "arsip/data/trades.jsonl").read_text().count("\n") == 3   # setelah pulih tidak menggandakan


def test_ssd_tidak_terpasang(monkeypatch, tmp_path):
    monkeypatch.setenv("PUSAT_MEMORI_DIR", str(tmp_path / "tidak_ada" / "pusat"))
    monkeypatch.setenv("PUSAT_MEMORI_REPO", str(tmp_path))
    h = pusat.sinkron()
    assert h["terpasang"] is False and pusat.pulihkan() == []


def test_riwayat_tanpa_rahasia(monkeypatch, tmp_path):
    repo, ssd = _siap(monkeypatch, tmp_path)
    (repo / "data/archive/reset_x").mkdir(parents=True)
    (repo / "data/archive/reset_x/trades.jsonl").write_text('{"i":1}\n')
    (repo / "data/archive/env_sebelum.bak").write_text("API_KEY=rahasia")
    pusat.sinkron()
    assert (ssd / "riwayat/data/archive/reset_x/trades.jsonl").is_file()
    assert not (ssd / "riwayat/data/archive/env_sebelum.bak").exists()
