import time

from core.exchange import bybit_derivatif as bd
from core.exchange import bybit_pengumuman as bp


def test_teks_kerumunan_relatif():
    d = {"funding_pct": 0.0047, "oi_1j_pct": 0.4, "oi_4j_pct": 1.7, "long_pct": 75.0, "basis_pct": -0.04, "long_median": 74.0}
    t = bd.teks(d)
    assert "akun long 75%" in t and "condong" not in t                 # 75% normal di Bybit -> bukan kerumunan
    d2 = dict(d, long_pct=82.0)
    assert "lebih condong LONG dari biasa" in bd.teks(d2)
    d3 = dict(d, long_pct=60.0, funding_pct=-0.05)
    t3 = bd.teks(d3)
    assert "lebih condong SHORT dari biasa" in t3 and "funding negatif" in t3
    assert bd.teks(None) == ""


def test_blokir_delisting(monkeypatch):
    now = time.time()
    monkeypatch.setattr(bp, "daftar", lambda: [
        {"jenis": "delistings", "judul": "Delisting of STGUSDT Perpetual Contract", "ts": now - 5 * 86400, "simbol": ["STG"]},
        {"jenis": "delistings", "judul": "Delisting of OLDUSDT", "ts": now - 25 * 86400, "simbol": ["OLD"]},
        {"jenis": "new_crypto", "judul": "Listing of SOLUSDT", "ts": now, "simbol": ["SOL"]}])
    b = bp.blokir(["STG/USDT", "OLD/USDT", "SOL/USDT"])
    assert list(b) == ["STG/USDT"]                                       # > 21 hari & pengumuman listing tidak memblokir
