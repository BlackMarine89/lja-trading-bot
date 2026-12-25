"""shortlib.py - fungsi murni untuk posisi SHORT (tanpa I/O): arah, nilai posisi, level SL/TP, biaya pendanaan, konfigurasi.

Model akuntansi paper (1x, tanpa leverage): membuka short mengunci margin = harga_masuk x qty dari kas (sama seperti membeli);
nilai posisi saat ini = margin + untung/rugi belum terealisasi = qty x (2 x entry - harga); saat ditutup kas menerima margin + pnl bersih.
Dengan begitu ekuitas (kas + nilai posisi) konsisten untuk long maupun short.
"""
from __future__ import annotations

import os


def _env(k: str, d: str = "") -> str:
    return os.environ.get(k, d).strip()


def _envf(k: str, d: float) -> float:
    try:
        return float(_env(k, str(d)) or d)
    except ValueError:
        return d


def mode_aktif() -> bool:
    """SHORT_MODE=on: bot boleh membuka posisi short (paper; live hanya bila SHORT_LIVE_ENABLED=1)."""
    return _env("SHORT_MODE", "off").lower() in ("on", "1", "true", "yes")


def maks_posisi() -> int:
    return max(0, int(_envf("SHORT_MAX_POSITIONS", 3)))


def maks_posisi_long() -> int:
    """Batas long serentak (22 Okt 2026, Review #16): posisi long kripto cenderung bergerak bersama."""
    return max(0, int(_envf("LONG_MAX_POSITIONS", 99)))


def pengali_ukuran() -> float:
    """Short lebih kecil dari long karena risiko kerugian tak terbatas secara teori dan squeeze (bawaan 0,7)."""
    return min(1.0, max(0.1, _envf("SHORT_SIZE_MULT", 0.7)))


def funding_8j_pct() -> float:
    """Perkiraan biaya pendanaan perpetual per 8 jam (% dari nilai), dibebankan sebagai biaya (konservatif)."""
    return max(0.0, _envf("SHORT_FUNDING_8H_PCT", 0.01))


def blok_squeeze_24j_pct() -> float:
    """Pair yang naik > batas ini dalam 24 jam tidak dijadikan kandidat short (risiko squeeze)."""
    return _envf("SHORT_SQUEEZE_BLOCK_24H_PCT", 30.0)


def eksekusi() -> str:
    return _env("SHORT_EXECUTION", "paper").lower()


def live_diizinkan() -> bool:
    """Short LIVE butuh dua kunci: SHORT_LIVE_ENABLED=1 dan konfirmasi izin derivatif Bybit."""
    return _env("SHORT_LIVE_ENABLED", "0").lower() in ("1", "true", "on") and _env("BYBIT_LINEAR_CONFIRMED", "0").lower() in ("1", "true", "on")


def long_perpetual() -> bool:
    """5 Nov 2026 (Pemilik): LONG_VENUE=linear -> long baru lewat perpetual, kanal spot tidak membuka posisi baru. Butuh dua kunci short live."""
    return _env("LONG_VENUE", "spot").lower() == "linear" and live_diizinkan()


def di_perpetual(pos) -> bool:
    """Posisi berada di perpetual linear (bukan dompet spot): semua short, plus long dengan venue=linear."""
    if isinstance(pos, dict):
        d, v = pos.get("direction"), pos.get("venue")
    else:
        d, v = getattr(pos, "direction", "long"), getattr(pos, "venue", "")
    return str(d or "long").strip().lower() == "short" or str(v or "").strip().lower() == "linear"


def leverage_target(sl_frac: float, maks_bursa: float = 0.0) -> int:
    """Leverage untuk entry baru (5 Nov 2026, latihan di akun demo). Ukuran posisi TIDAK ikut berubah: leverage hanya memperkecil margin.
    Pagar: hanya BYBIT_DEMO=1 dan tanpa LIVE_UANG_ASLI (selain itu 1x); tidak melebihi batas Bybit per simbol; jarak likuidasi >= 1,5x jarak SL."""
    if _env("BYBIT_DEMO", "0") not in ("1", "true", "on") or _env("LIVE_UANG_ASLI", "0") in ("1", "true", "on"):
        return 1
    lev = _envf("LEVERAGE_TARGET", 1.0)
    if maks_bursa > 0:
        lev = min(lev, maks_bursa)
    if sl_frac > 0:
        lev = min(lev, 1.0 / (1.5 * sl_frac + 0.01))
    return max(1, int(lev))


def is_short(pos) -> bool:
    d = pos.get("direction") if isinstance(pos, dict) else getattr(pos, "direction", "long")
    return str(d or "long").strip().lower() == "short"


def ret_signed(entry: float, price: float, short: bool) -> float:
    """Return belum terealisasi sebagai pecahan (0,01 = 1%), positif = untung."""
    if entry <= 0 or price <= 0:
        return 0.0
    return (entry - price) / entry if short else (price - entry) / entry


def nilai_posisi(entry: float, qty: float, price: float, short: bool) -> float:
    """Nilai posisi untuk ekuitas: long = qty*harga; short = margin + pnl = qty*(2*entry - harga)."""
    if qty <= 0:
        return 0.0
    if short:
        return qty * (2.0 * entry - price)
    return qty * price


def level(harga: float, sl_frac: float, tp_frac: float, short: bool) -> tuple[float, float]:
    """(stop, target) dalam harga. short: stop di ATAS, target di BAWAH."""
    if short:
        return harga * (1.0 + sl_frac), harga * (1.0 - tp_frac)
    return harga * (1.0 - sl_frac), harga * (1.0 + tp_frac)


def biaya_funding(notional: float, hold_s: float) -> float:
    return max(0.0, notional) * funding_8j_pct() / 100.0 * max(0.0, hold_s) / (8 * 3600.0)


def stop_tertembus(harga: float, stop: float, short: bool) -> bool:
    if stop <= 0 or harga <= 0:
        return False
    return harga >= stop if short else harga <= stop
