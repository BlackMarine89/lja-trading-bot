"""Pembatal tesis: rugi + RSI 1 jam melawan arah setelah >= 2 jam -> keluar; selain itu tidak pernah."""
import time
from types import SimpleNamespace

from core.strategy import pembatal_tesis as pt


def _pos(arah, entry, umur_jam):
    return SimpleNamespace(pair="X/USDT", direction=arah, entry_price=entry, opened_at=time.time() - umur_jam * 3600)


def test_aturan(monkeypatch):
    monkeypatch.delenv("PEMBATAL_TESIS_MODE", raising=False)
    monkeypatch.setenv("PEMBATAL_RSI", "48")
    monkeypatch.setattr(pt, "rsi_1j", lambda pair: 40.0)
    assert "TESIS BATAL" in pt.periksa(_pos("long", 100, 3), 98)            # long rugi + RSI 40 < 48
    assert pt.periksa(_pos("long", 100, 3), 101) is None                   # sedang untung -> tidak
    assert pt.periksa(_pos("long", 100, 1), 98) is None                    # belum 2 jam -> tidak
    assert pt.periksa(_pos("short", 100, 3), 102) is None                  # short + RSI 40 = searah short -> tidak
    monkeypatch.setattr(pt, "rsi_1j", lambda pair: 60.0)
    assert "TESIS BATAL" in pt.periksa(_pos("short", 100, 3), 102)         # short rugi + RSI 60 > 52
    p = _pos("short", 100, 3)
    assert pt.periksa(p, 102) and pt.periksa(p, 102) is None               # dibatasi sekali per menit per posisi
    monkeypatch.setenv("PEMBATAL_TESIS_MODE", "off")
    assert pt.periksa(_pos("short", 100, 3), 102) is None


def test_rsi_data_kosong_aman(monkeypatch):
    monkeypatch.setattr(pt, "rsi_1j", lambda pair: None)
    assert pt.periksa(_pos("long", 100, 3), 98) is None
