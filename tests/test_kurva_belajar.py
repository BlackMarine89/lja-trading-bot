import json

from core.brain import kurva_belajar as kb


def test_hitung_tanpa_data_tidak_galat(tmp_path, monkeypatch):
    monkeypatch.setattr(kb, "BERKAS", tmp_path / "k.json")
    monkeypatch.setattr(kb, "_trades", lambda base: [
        {"closed_at": 1_000_000.0 + i * 86400, "pnl_quote": (-5 if i < 4 else 5), "pnl_pct": (-2.0 if i < 4 else 1.0)} for i in range(8)])
    d = kb.hitung()
    assert d["total"]["n"] == 8 and d["tren_separuh"] == 3.0 and json.loads((tmp_path / "k.json").read_text())["total"]["n"] == 8
