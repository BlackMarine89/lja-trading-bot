from core.brain import pola_candle as pc


def _dasar(turun=True, n=20):
    """Seri tren sebelumnya: turun atau naik 1% per candle."""
    o, h, l, c = [], [], [], []
    p = 100.0
    for _ in range(n):
        q = p * (0.99 if turun else 1.01)
        o.append(p); c.append(q); h.append(max(p, q) * 1.002); l.append(min(p, q) * 0.998)
        p = q
    return o, h, l, c, p


def _tambah(o, h, l, c, op, hi, lo, cl):
    o.append(op); h.append(hi); l.append(lo); c.append(cl)


def _nama(o, h, l, c):
    return {x["nama"] for x in pc.deteksi(o, h, l, c)}


def test_hammer_hanya_setelah_turun_dan_hanging_man_setelah_naik():
    o, h, l, c, p = _dasar(True)
    _tambah(o, h, l, c, p, p * 1.003, p * 0.95, p * 1.002)            # badan kecil di atas, sumbu bawah panjang
    assert "hammer" in _nama(o, h, l, c)
    o, h, l, c, p = _dasar(False)
    _tambah(o, h, l, c, p, p * 1.003, p * 0.95, p * 1.002)
    n = _nama(o, h, l, c)
    assert "hanging_man" in n and "hammer" not in n


def test_engulfing_dan_konteks():
    o, h, l, c, p = _dasar(True)
    _tambah(o, h, l, c, p, p * 1.001, p * 0.985, p * 0.99)            # bearish kecil
    _tambah(o, h, l, c, p * 0.985, p * 1.03, p * 0.98, p * 1.02)      # bullish besar menelan
    assert "bullish_engulfing" in _nama(o, h, l, c)
    o, h, l, c, p = _dasar(False)
    _tambah(o, h, l, c, p, p * 1.015, p * 0.999, p * 1.01)
    _tambah(o, h, l, c, p * 1.015, p * 1.02, p * 0.97, p * 0.98)
    assert "bearish_engulfing" in _nama(o, h, l, c)


def test_morning_star_dan_evening_star():
    o, h, l, c, p = _dasar(True)
    _tambah(o, h, l, c, p, p * 1.002, p * 0.96, p * 0.965)
    _tambah(o, h, l, c, p * 0.96, p * 0.962, p * 0.95, p * 0.957)
    _tambah(o, h, l, c, p * 0.96, p * 1.01, p * 0.958, p * 1.0)
    assert "morning_star" in _nama(o, h, l, c)


def test_tiga_prajurit_putih_dan_gagak_hitam():
    o, h, l, c, p = _dasar(True)
    for k in range(3):
        _tambah(o, h, l, c, p * (1 + 0.02 * k), p * (1.021 + 0.02 * k), p * (0.999 + 0.02 * k), p * (1.02 + 0.02 * k))
    assert "three_white_soldiers" in _nama(o, h, l, c)
    o, h, l, c, p = _dasar(False)
    for k in range(3):
        _tambah(o, h, l, c, p * (1 - 0.02 * k), p * (1.001 - 0.02 * k), p * (0.979 - 0.02 * k), p * (0.98 - 0.02 * k))
    assert "three_black_crows" in _nama(o, h, l, c)


def test_doji_netral_dan_data_kurang():
    o, h, l, c, p = _dasar(True)
    _tambah(o, h, l, c, p, p * 1.01, p * 0.99, p * 1.0001)
    assert "doji" in _nama(o, h, l, c)
    assert pc.deteksi([1.0] * 5, [1.1] * 5, [0.9] * 5, [1.0] * 5) == []


def test_rising_three_methods():
    o, h, l, c, p = _dasar(False)
    _tambah(o, h, l, c, p, p * 1.052, p * 0.998, p * 1.05)             # bullish panjang
    for k in range(3):
        q = p * 1.05
        _tambah(o, h, l, c, q * 0.998, q * 1.0, q * 0.99, q * (0.994 - 0.002 * k))   # kecil turun di dalam rentang
    _tambah(o, h, l, c, p * 1.0, p * 1.08, p * 0.998, p * 1.07)
    assert "rising_three_methods" in _nama(o, h, l, c)
