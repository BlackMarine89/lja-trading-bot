"""Ingatan bersama Mac+PC: sampel bot lain ikut dihitung, duplikat (pair|bucket|arah) sekali, milik sendiri didahulukan."""
import json

from core.brain import ingatan_bersama as ib


def test_gabung_tanpa_duplikat(tmp_path, monkeypatch):
    peer = tmp_path / "peer" / "pc_lucky"
    peer.mkdir(parents=True)
    (peer / "x.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"pair": "A/USDT", "bucket": 1, "arah": "short", "gross": 9.0},
        {"pair": "B/USDT", "bucket": 1, "arah": "long", "gross": 1.0}]))
    monkeypatch.setattr(ib, "PEER", tmp_path / "peer")
    lain = ib.baris("x.jsonl")
    assert len(lain) == 2 and all(x["sumber"] == "pc_lucky" for x in lain)
    milik = [{"pair": "A/USDT", "bucket": 1, "arah": "short", "gross": -1.0}]
    g = ib.gabung(milik, lain)
    assert len(g) == 2 and g[0]["gross"] == -1.0 and g[1]["pair"] == "B/USDT"


def test_mati(tmp_path, monkeypatch):
    monkeypatch.setattr(ib, "PEER", tmp_path)
    monkeypatch.setenv("INGATAN_BERSAMA", "off")
    assert ib.baris("x.jsonl") == []
