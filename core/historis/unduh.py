"""Pengunduh candle historis (19 Okt 2026, arahan Pemilik: data 1-5 tahun sebagai bahan belajar bot).

Sumber: REST publik Binance /api/v3/klines (sama dengan data harga yang dipakai bot; Binance punya riwayat lebih panjang dari Bybit).
Disimpan di SSD pusat data: <HISTORIS_DIR>/klines/<tf>/<SYMBOL>.csv.gz (kolom: ts,open,high,low,close,volume; ts = waktu buka candle, detik).
Tambah-saja: pemanggilan berikutnya hanya mengambil candle sesudah candle terakhir yang tersimpan.

    .venv/bin/python -m core.historis.unduh --tahun 1 --tf 1h 4h 1d
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import time
import urllib.request
from pathlib import Path

HISTORIS_DIR = Path(os.environ.get("HISTORIS_DIR", str(Path(__file__).resolve().parents[2] / "data" / "historis")))
_URL = "https://api.binance.com/api/v3/klines?symbol={s}&interval={tf}&startTime={t0}&limit=1000"
_DETIK = {"1h": 3600, "4h": 14400, "1d": 86400}
# stablecoin, emas, dan aset terbungkus tidak dipakai belajar (tidak bergerak seperti aset trading)
_ABAIKAN = {"USDC", "USD1", "RLUSD", "XUSD", "FDUSD", "TUSD", "DAI", "WBTC", "XAUT", "PAXG"}


def semesta() -> list[str]:
    """Daftar pair dari pemindai bot (log terbaru) + pair inti; simbol Binance tanpa garis miring."""
    pairs: list[str] = []
    try:
        import re
        log = Path(__file__).resolve().parents[2] / "logs/trading_bot.log"
        for ln in reversed(log.read_text(encoding="utf-8", errors="ignore").splitlines()[-200000:]):
            if "Dynamic pairs selected" in ln:
                pairs = re.findall(r"'([A-Z0-9]+)/USDT'", ln)
                break
    except OSError:
        pass
    inti = ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT", "LTC", "BCH", "NEAR", "UNI", "AAVE", "ATOM", "TRX", "SUI"]
    out = []
    for b in inti + pairs:
        if b not in _ABAIKAN and b not in out:
            out.append(b)
    return [b + "USDT" for b in out]


def berkas(sym: str, tf: str) -> Path:
    return HISTORIS_DIR / "klines" / tf / f"{sym}.csv.gz"


def baca(sym: str, tf: str) -> list[tuple]:
    p = berkas(sym, tf)
    if not p.exists():
        return []
    with gzip.open(p, "rt") as f:
        next(f, None)
        return [tuple(float(x) for x in ln.split(",")) for ln in f if ln.strip()]


def _ambil(sym: str, tf: str, t0_ms: int) -> list:
    req = urllib.request.Request(_URL.format(s=sym, tf=tf, t0=t0_ms), headers={"User-Agent": "jarvis-historis"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def unduh(sym: str, tf: str, tahun: float) -> int:
    """Lengkapi berkas sym/tf sampai sekarang. Mengembalikan jumlah candle baru."""
    p = berkas(sym, tf)
    p.parent.mkdir(parents=True, exist_ok=True)
    ada = baca(sym, tf)
    mulai = int((time.time() - tahun * 365 * 86400) * 1000)
    t0 = int(ada[-1][0] * 1000) + _DETIK[tf] * 1000 if ada else mulai
    if ada and ada[0][0] * 1000 > mulai + _DETIK[tf] * 1000:      # rentang diperpanjang ke belakang: unduh ulang dari awal
        ada, t0 = [], mulai
    baru = []
    sekarang_ms = int(time.time() * 1000)
    while t0 < sekarang_ms:
        try:
            rows = _ambil(sym, tf, t0)
        except Exception as e:                                     # noqa: BLE001
            if "400" in str(e):                                    # simbol tidak ada di Binance
                return -1
            time.sleep(3)
            continue
        if not rows:
            break
        for r in rows:
            if int(r[6]) < sekarang_ms:                            # hanya candle yang sudah tutup
                baru.append((r[0] / 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])))
        t0 = int(rows[-1][0]) + _DETIK[tf] * 1000
        if len(rows) < 1000:
            break
        time.sleep(0.12)
    semua = ada + baru
    tmp = p.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        f.write("ts,open,high,low,close,volume\n")
        for r in semua:
            f.write(",".join(f"{x:.10g}" for x in r) + "\n")
    os.replace(tmp, p)
    return len(baru)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tahun", type=float, default=1.0)
    ap.add_argument("--tf", nargs="+", default=["1h", "4h", "1d"])
    ap.add_argument("--pair", nargs="*")
    a = ap.parse_args()
    syms = a.pair or semesta()
    ringkas = {}
    HISTORIS_DIR.mkdir(parents=True, exist_ok=True)
    kunci = HISTORIS_DIR / "unduh.lock"                            # penyegaran otomatis bot menunggu selama berkas ini ada
    kunci.write_text(str(time.time()))
    for tf in a.tf:
        for s in syms:
            n = unduh(s, tf, a.tahun)
            ringkas[f"{s}/{tf}"] = n
            print(f"{tf} {s}: {'tidak ada di Binance' if n < 0 else f'+{n} candle'}", flush=True)
    (HISTORIS_DIR / "unduh_terakhir.json").write_text(json.dumps({"ts": time.time(), "tahun": a.tahun, "hasil": ringkas}, indent=1))
    kunci.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
