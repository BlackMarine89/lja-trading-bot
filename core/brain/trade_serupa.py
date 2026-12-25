"""Trade paling mirip (kNN) untuk tiap kandidat (18 Okt 2026; ide dari qrak/LLM_trader, dihitung Python tanpa biaya LLM).

Untuk kandidat (arah sama), cari K kejadian masa lalu yang fiturnya paling mirip dari:
  - simulasi bayangan 14 hari (kandidat yang dinilai, hasil maju bersih), dan
  - trade belajar nyata (bobot jarak dikali 0,7 = didahulukan bila sama mirip).
Fitur: rsi, adx (1H), vol (1H), rsi_slope, change_24h, atr_pct + kecocokan skenario. Jarak = selisih ternormalisasi (skala tetap per fitur).
Hasil berupa satu baris teks untuk prompt ("TRADE SERUPA: ...") dan ringkasan (rata hasil, % menang) — menambah memori sebagai sumber keputusan.
Cache 10 menit; tidak melempar.
"""
from __future__ import annotations

import math
import time

_SKALA = {"rsi": 15.0, "adx1": 12.0, "vol1": 1.0, "rsi_slope": 8.0, "change_24h": 5.0, "atr_pct": 2.0}
_CACHE: dict = {"t": 0.0, "d": None}


def _f(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _fitur_kandidat(s: dict) -> dict:
    sf = s.get("skenario_fitur") or {}
    return {"rsi": _f(s.get("rsi")), "adx1": _f(sf.get("adx")), "vol1": _f(sf.get("vol")), "rsi_slope": _f(sf.get("rsi_slope")),
            "change_24h": _f(s.get("change_24h")), "atr_pct": _f(s.get("atr_pct")), "skenario": s.get("skenario"),
            "arah": "short" if str(s.get("arah") or "").lower() == "short" else "long"}


def _sampel() -> list[dict]:
    if _CACHE["d"] is not None and time.time() - _CACHE["t"] < 600:
        return _CACHE["d"]
    out: list[dict] = []
    try:
        from core.brain import v2_bayangan as _vb
        for r in _vb.hasil(14):
            f = r.get("fitur") or {}
            out.append({"pair": r.get("pair"), "ts": r.get("ts"), "arah": str(r.get("arah") or f.get("arah") or "long"), "hasil": _f(r.get("net")),
                        "nyata": False, **{k: _f(f.get(k)) for k in _SKALA}, "skenario": f.get("skenario")})
    except Exception:                                              # noqa: BLE001
        pass
    try:
        from core.brain import trade_belajar as _tb
        for r in _tb._baca():
            if r.get("jenis") != "hasil":
                continue
            f = r.get("fitur") or {}
            out.append({"pair": r.get("pair"), "ts": r.get("ts"), "arah": str(f.get("arah") or "long"), "hasil": _f(r.get("pnl_pct")), "nyata": True,
                        "rsi": _f(f.get("rsi")), "change_24h": _f(f.get("change_24h")), "atr_pct": _f(f.get("atr_pct")), "skenario": f.get("skenario"),
                        "adx1": None, "vol1": _f(f.get("vol_ratio")), "rsi_slope": None})
    except Exception:                                              # noqa: BLE001
        pass
    out = [x for x in out if x.get("hasil") is not None]
    _CACHE.update(t=time.time(), d=out)
    return out


def jarak(a: dict, b: dict) -> float | None:
    """Jarak ternormalisasi; None bila terlalu sedikit fitur yang sama-sama ada (< 3)."""
    tot, n = 0.0, 0
    for k, sk in _SKALA.items():
        x, y = a.get(k), b.get(k)
        if x is None or y is None:
            continue
        tot += ((x - y) / sk) ** 2
        n += 1
    if n < 3:
        return None
    d = math.sqrt(tot / n)
    if a.get("skenario") and b.get("skenario") and a["skenario"] != b["skenario"]:
        d += 0.5                                                   # skenario berbeda = kurang mirip
    return d


def cari(s: dict, k: int = 3, sampel: list[dict] | None = None) -> list[tuple[float, dict]]:
    a = _fitur_kandidat(s)
    hasil = []
    for b in (sampel if sampel is not None else _sampel()):
        if b.get("arah") != a["arah"] or b.get("pair") == s.get("pair") and abs((b.get("ts") or 0) - time.time()) < 3600:
            continue
        d = jarak(a, b)
        if d is None:
            continue
        if b.get("nyata"):
            d *= 0.7
        try:                                                       # kebaruan (ide FinMem): kejadian lama kurang mirip — +0,07 per hari
            d += 0.07 * max(0.0, (time.time() - float(b.get("ts") or time.time())) / 86400.0)
        except (TypeError, ValueError):
            pass
        hasil.append((d, b))
    hasil.sort(key=lambda t: t[0])
    return hasil[:k]


def teks(s: dict, k: int = 3) -> str:
    tetangga = [t for t in cari(s, k) if t[0] <= 1.2]               # hanya yang cukup mirip
    if not tetangga:
        return ""
    rata = sum(b["hasil"] for _, b in tetangga) / len(tetangga)
    menang = sum(1 for _, b in tetangga if b["hasil"] > 0)
    bag = [f"{b.get('pair', '?').replace('/USDT', '')} {('nyata' if b.get('nyata') else 'simulasi')} {b['hasil']:+.1f}%" for _, b in tetangga]
    return f"TRADE SERUPA ({len(tetangga)} paling mirip, rata {rata:+.2f}%, menang {menang}/{len(tetangga)}): " + "; ".join(bag)
