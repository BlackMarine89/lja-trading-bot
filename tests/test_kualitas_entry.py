"""Kualitas entry relatif (core/brain/bukti_setup.py): skor relatif terhadap rata arah, disusutkan, dibatasi; tidak memblokir apa pun."""
import time

from core.brain import bukti_setup as bs


def _sampel(monkeypatch, rows):
    from core.brain import aturan_belajar as ab
    from core.brain import trade_belajar as tb
    monkeypatch.setattr(ab, "sampel_bayangan", lambda hari=30.0: rows)
    monkeypatch.setattr(tb, "_baca", lambda: [])
    monkeypatch.setenv("KUALITAS_LABEL", "lama")                       # uji memakai sampel tiruan (bukan berkas label exit nyata)
    bs._CACHE_K.update(t=0.0, d=None)


def test_relatif_dan_batas(monkeypatch):
    rows = []
    for i in range(40):                                                 # 22 Okt 2026: fitur label exit nyata (long: net RR, selaras)
        rows.append({"arah": "long", "net": -4.0, "fitur": {"net_rr": 0.4, "selaras": -1}})
        rows.append({"arah": "long", "net": 0.0, "fitur": {"net_rr": 1.5, "selaras": 1}})
    _sampel(monkeypatch, rows)
    lemah = bs.penyesuaian_kualitas({"arah": "long", "net_rr": 0.3, "selaras": -1})
    kuat = bs.penyesuaian_kualitas({"arah": "long", "net_rr": 1.8, "selaras": 1})
    assert lemah < 0 < kuat                                             # relatif: walau semua negatif, pembeda tetap ada
    assert abs(lemah) <= 12 and abs(kuat) <= 12
    assert bs.penyesuaian_kualitas({"arah": "short", "vol_ratio": 0.5}) == 0.0     # arah lain tanpa data -> netral
    monkeypatch.setenv("KUALITAS_ENTRY_MODE", "off")
    assert bs.penyesuaian_kualitas({"arah": "long", "net_rr": 0.3, "selaras": -1}) == 0.0


def test_sampel_kecil_diabaikan(monkeypatch):
    _sampel(monkeypatch, [{"arah": "long", "net": -9.0, "fitur": {"net_rr": 0.3}}] * 5)
    assert bs.penyesuaian_kualitas({"arah": "long", "net_rr": 0.3}) == 0.0
