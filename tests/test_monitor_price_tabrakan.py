from types import SimpleNamespace

from core.exchange import monitor_price as mp


def _pos():
    return SimpleNamespace(pair="LIT/USDT", entry_price=3.1642, monitor_last_good=3.161, monitor_last_ts=0.0)


def test_harga_salah_berulang_tidak_diterima(monkeypatch):
    """Kasus LIT 19 Okt 2026: Binance 0,743 (Litentry) berulang, Bybit 3,16 -> harga Bybit yang dipakai, hard stop tidak terpicu."""
    monkeypatch.setattr(mp, "_reference_price", lambda pos: 3.161)
    monkeypatch.setattr(mp, "_harga_bursa_eksekusi", lambda pair: 3.16)
    p = _pos()
    for _ in range(3):                                            # muncul berkali-kali
        px, rejected, why = mp.validate_monitor_price("LIT/USDT", 0.743, p)
        assert px == 3.16 and why == "harga_bursa_eksekusi"


def test_lonjakan_nyata_dikonfirmasi_bursa_eksekusi(monkeypatch):
    monkeypatch.setattr(mp, "_reference_price", lambda pos: 3.161)
    monkeypatch.setattr(mp, "_harga_bursa_eksekusi", lambda pair: 2.0)
    px, rejected, why = mp.validate_monitor_price("LIT/USDT", 2.01, _pos())
    assert px == 2.01 and not rejected and why == "ok_dikonfirmasi"


def test_tanpa_konfirmasi_ditolak_walau_berulang(monkeypatch):
    monkeypatch.setattr(mp, "_reference_price", lambda pos: 3.161)
    monkeypatch.setattr(mp, "_harga_bursa_eksekusi", lambda pair: 0.0)
    p = _pos()
    for _ in range(3):
        px, rejected, _ = mp.validate_monitor_price("LIT/USDT", 0.743, p)
        assert rejected and px == 3.161
