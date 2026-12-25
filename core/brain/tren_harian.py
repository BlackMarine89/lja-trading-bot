"""Tren harian dan pembanding tanpa LLM (6 Nov 2026, riset Pemilik; uji di docs/rencana_kelanjutan.md).

Aturan dari Zarattini, Pagani & Barbon 2025 (versi 3 lookback): masuk saat close menembus close tertinggi/terendah lookback, stop berjalan di tengah kanal.
Hanya pengukuran: tidak pernah membuka order dan tidak masuk ke prompt Ketua, karena uji pada entry nyata belum lolos kriteria.
- nilai_pair: status tren -1..1, dicatat di scan Jev supaya hasil searah vs melawan bisa diuji maju.
- perbarui_bayangan: portofolio long tanpa LLM per hari UTC (tren_bayangan.jsonl), pembanding hasil bot pada review 12 Nov.
TREN_BAYANGAN=off mematikan catatan portofolio.
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
import urllib.request
from core.exchange import wilayah

log = logging.getLogger("tren_harian")
_LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain", "tren_bayangan.jsonl")
LOOKBACK = (20, 60, 150)
BIAYA_PUTARAN = 0.21
_STABIL = {"USDC", "USDE", "FDUSD", "TUSD", "DAI", "USD1", "RLUSD", "XUSD", "WBTC", "XAUT", "PAXG", "USDT"}
_CACHE: dict[str, tuple[int, list[float]]] = {}


def _hari(t: float | None = None) -> int:
    return int((t or time.time()) // 86400)


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "jarvis-bot"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def closes_harian(pair: str) -> list[float]:
    """Close harian yang sudah selesai (candle hari ini dibuang), tersimpan per hari UTC. Kosong bila gagal."""
    h = _hari()
    c = _CACHE.get(pair)
    if c and c[0] == h:
        return c[1]
    try:
        r = _get(wilayah.rest(f"/v5/market/kline?category=linear&symbol={pair.replace('/', '')}&interval=D&limit=400"))
        b = sorted((int(x[0]) // 1000, float(x[4])) for x in r["result"]["list"])
        nilai = [v for t, v in b if t // 86400 < h]
    except Exception:                                              # noqa: BLE001
        log.debug("[TREN] candle %s gagal", pair, exc_info=True)
        return []
    _CACHE[pair] = (h, nilai)
    return nilai


def ensemble(closes: list[float], lookback: tuple[int, ...] = LOOKBACK, short: bool = True) -> float | None:
    """-1..1 rata-rata posisi tiap lookback yang datanya cukup; None bila semuanya kurang data."""
    tot, n = 0, 0
    for L in lookback:
        if len(closes) <= L:
            continue
        pos, stop = 0, 0.0
        for i in range(L, len(closes)):
            w = closes[i - L:i]
            hi, lo, c = max(w), min(w), closes[i]
            mid = (hi + lo) / 2
            if pos == 1:
                stop = max(stop, mid)
                pos = 0 if c < stop else 1
            elif pos == -1:
                stop = min(stop, mid)
                pos = 0 if c > stop else -1
            if pos == 0:
                if c > hi:
                    pos, stop = 1, mid
                elif short and c < lo:
                    pos, stop = -1, mid
        tot, n = tot + pos, n + 1
    return round(tot / n, 3) if n else None


def nilai_pair(pair: str) -> float | None:
    return ensemble(closes_harian(pair))


def semesta(n: int = 20) -> list[str]:
    r = _get(wilayah.rest("/v5/market/tickers?category=linear"))["result"]["list"]
    info = _get(wilayah.rest("/v5/market/instruments-info?category=linear&limit=1000"))["result"]["list"]
    kripto = {str(x.get("symbol")) for x in info if not x.get("symbolType")}          # saham, ETF, komoditas, forex punya symbolType sendiri
    u = [x for x in r if x.get("symbol") in kripto and str(x["symbol"]).endswith("USDT") and str(x["symbol"])[:-4] not in _STABIL]
    u.sort(key=lambda x: -float(x.get("turnover24h") or 0))
    return [str(x["symbol"])[:-4] + "/USDT" for x in u[:n]]


def bobot_long(pairs: list[str], ambil=closes_harian) -> dict[str, float]:
    """Bobot portofolio: arah tren (long saja) x target volatilitas 25% per tahun, dibagi rata antar pair, total maksimal 2x."""
    hasil: dict[str, float] = {}
    for p in pairs:
        c = ambil(p)
        if len(c) < 91:
            continue
        s = ensemble(c, short=False) or 0.0
        ret = [c[i] / c[i - 1] - 1 for i in range(len(c) - 90, len(c))]
        rata = sum(ret) / len(ret)
        vol = math.sqrt(sum((x - rata) ** 2 for x in ret) / len(ret)) * math.sqrt(365)
        if s > 0 and vol > 0:
            hasil[p] = s * min(0.25 / vol, 2.0) / len(pairs)
    tot = sum(hasil.values())
    return {k: round(v * (2.0 / tot if tot > 2.0 else 1.0), 5) for k, v in hasil.items()}


def perbarui_bayangan(path: str | None = None, ambil=closes_harian, ambil_semesta=semesta, sekarang: float | None = None) -> bool:
    """Tambah satu baris per hari UTC: hasil bobot kemarin setelah biaya, lalu bobot baru. True bila baris ditulis."""
    if os.environ.get("TREN_BAYANGAN", "on").strip().lower() == "off":
        return False
    path, h = path or _LOG, _hari(sekarang)
    lalu = None
    try:
        with open(path, errors="replace") as f:
            for b in f:
                lalu = json.loads(b)
    except OSError:
        pass
    if lalu and lalu.get("hari") == h:
        return False
    bobot = bobot_long(ambil_semesta(), ambil)
    hasil = 0.0
    if lalu and lalu.get("hari") == h - 1:
        for p, w in (lalu.get("bobot") or {}).items():
            c = ambil(p)
            if len(c) >= 2:
                hasil += float(w) * (c[-1] / c[-2] - 1)
        ganti = sum(abs(bobot.get(p, 0.0) - float((lalu.get("bobot") or {}).get(p, 0.0))) for p in set(bobot) | set(lalu.get("bobot") or {}))
    else:
        ganti = sum(bobot.values())
    hasil -= ganti * BIAYA_PUTARAN / 2 / 100
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"hari": h, "hasil_pct": round(hasil * 100, 4), "eksposur": round(sum(bobot.values()), 3), "bobot": bobot}, ensure_ascii=False) + "\n")
    return True


def ringkas_bayangan(path: str | None = None) -> dict:
    baris = []
    try:
        with open(path or _LOG, errors="replace") as f:
            baris = [json.loads(b) for b in f]
    except OSError:
        pass
    eq = 1.0
    for x in baris:
        eq *= 1 + float(x.get("hasil_pct") or 0) / 100
    return {"hari": len(baris), "hasil_pct": round((eq - 1) * 100, 2), "eksposur": baris[-1].get("eksposur") if baris else None}
