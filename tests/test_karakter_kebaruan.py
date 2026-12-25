import json
import time

from core.brain import bukti_setup, kurva_belajar


def test_faktor_karakter(tmp_path, monkeypatch):
    p = tmp_path / "kb.json"
    monkeypatch.setattr(kurva_belajar, "BERKAS", p)
    assert kurva_belajar.faktor_karakter() == 1.0                      # tak ada data
    for eks, n, f in [(1.77, 32, 1.4), (-4.0, 32, 0.6), (0.8, 32, 1.2), (3.0, 3, 1.0)]:
        p.write_text(json.dumps({"ekspektasi_10_terakhir": eks, "total": {"n": n}}))
        assert kurva_belajar.faktor_karakter() == f


def test_bobot_kebaruan(monkeypatch):
    monkeypatch.setenv("BUKTI_PARUH_HARI", "3")
    assert abs(bukti_setup._bobot(time.time()) - 1.0) < 1e-3
    assert abs(bukti_setup._bobot(time.time() - 3 * 86400) - 0.5) < 1e-3
    assert bukti_setup._bobot(None) == 0.5
