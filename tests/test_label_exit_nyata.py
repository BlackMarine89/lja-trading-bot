"""Label exit nyata (core/brain/label_exit_nyata.simulasi): SL, trailing kunci untung, TP — sama dengan aturan posisi sungguhan."""
from core.brain import label_exit_nyata as ln

T0 = 1_800_000_000  # detik, kelipatan 15 menit


def _c(harga: list[tuple[float, float, float]]) -> list[list[float]]:
    """[(high, low, close)] -> candle 15 mnt mulai T0 (open = close sebelumnya, candle pertama open 100)."""
    out, o = [], 100.0
    for i, (h, lo, c) in enumerate(harga):
        out.append([(T0 + i * 900) * 1000, o, h, lo, c, 1.0])
        o = c
    return out


def test_sl_long(monkeypatch):
    monkeypatch.setenv("PEMBATAL_TESIS_MODE", "off")
    c = _c([(100.2, 99.5, 99.8), (99.9, 95.5, 96.0)])
    h = ln.simulasi(c, T0, False, 4.0, 8.0, 24 * 3600, 0.21)
    assert h["exit"] == "sl" and round(h["gross"], 2) == -4.0


def test_trailing_kunci_untung_long(monkeypatch):
    monkeypatch.setenv("PEMBATAL_TESIS_MODE", "off")
    monkeypatch.setenv("TRAIL_IMPAS_PICU_PCT", "1.0")
    monkeypatch.setenv("TRAIL_IMPAS_KEEP", "0.8")
    c = _c([(100.5, 99.9, 100.4), (103.0, 100.3, 102.8), (102.9, 100.2, 100.4)])
    h = ln.simulasi(c, T0, False, 4.0, 8.0, 24 * 3600, 0.21)
    assert h["exit"] == "trailing" and h["gross"] > 0


def test_tp_short(monkeypatch):
    monkeypatch.setenv("PEMBATAL_TESIS_MODE", "off")
    c = _c([(100.1, 99.0, 99.2), (99.3, 91.0, 91.5)])
    h = ln.simulasi(c, T0, True, 4.0, 8.0, 24 * 3600, 0.21)
    assert h["exit"] in ("tp", "trailing") and h["gross"] > 0
