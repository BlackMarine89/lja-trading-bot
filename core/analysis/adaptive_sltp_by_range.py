#!/usr/bin/env python3
"""
MODUL BARU: core/analysis/adaptive_sltp_by_range.py

SL & TP ADAPTIF dari RENTANG HARIAN PAIR (bukan angka tetap).

PERMINTAAN PEMILIK (verbatim):
  "candle hype dalam 1 hari lebar sekali. kita harus sesuaikan ini.
   karena kenaikan dan penurunan dalam 1 hari nya lebar sekali.
   sedangkan target kita besar."
  -> SL 1,5x rentang harian, TP 3,0x rentang harian (RR 2,0)
  -> hitung ulang tiap 24 jam

BUKTI PENGUKURAN (candle 1D nyata, Bybit):
  pair    rentang median   SL 1,5x   TP 3,0x
  WIF        7,86%          11,8%      23,6%
  HYPE       7,05%          10,6%      21,2%
  ARB        6,80%          10,2%      20,4%
  SUI        6,28%           9,4%      18,8%
  ADA        5,71%           8,6%      17,1%
  SOL        5,08%           7,6%      10,2%
  ETH        4,38%           6,6%       8,8%
  BTC        2,83%           4,3%       5,7%

  SL FIX 8% SALAH: BTC terlalu lebar (2,8x rentang),
  HYPE/WIF terlalu tipis (1,0x rentang -> kena noise 1 candle: 9% hari).

DESAIN:
  - Ambil candle 1D dari Bybit, hitung rentang median (mis. 60 candle)
  - Cache 24 jam di data/analysis/adaptive_sltp_cache.json
  - Fail-open: kalau data gagal, pakai SL/TP dari config (jangan blokir)
  - Batas: SL minimal 3%, maksimal 25% (pengaman)
"""
import json
import os
import statistics
import time
import urllib.request
from pathlib import Path
from core.exchange import wilayah

REPO = Path.home() / "trading-system" / "JarvistradingBybit"

CACHE_FILE = REPO / "data" / "analysis" / "adaptive_sltp_cache.json"
CACHE_TTL_S = 86400          # 24 jam
LOOKBACK = 60                # candle harian untuk hitung rentang
K_SL = 1.5
K_TP = 3.0
SL_MIN = 0.03
SL_MAX = 0.25

FALLBACK = {
    "HYPEUSDT": 0.0705, "WIFUSDT": 0.0786, "ARBUSDT": 0.0680,
    "SUIUSDT": 0.0628, "ADAUSDT": 0.0571, "SOLUSDT": 0.0508,
    "ETHUSDT": 0.0438, "BTCUSDT": 0.0283,
}
FALLBACK_DEFAULT = 0.0555      # median global dari 24 pair


def _load_cache():
    try:
        if CACHE_FILE.exists():
            raw_txt = CACHE_FILE.read_text(encoding="utf-8")
            try:
                d = json.loads(raw_txt)
            except Exception as _je:
                # PATCH X1: JANGAN telan error. Cache rusak = semua pair
                # dapat fallback 8,33%/16,65% -> SALAH UKURAN. Harus terlihat.
                _log_cache_issue(
                    f"JSON RUSAK ({_je}); ukuran={len(raw_txt)}B; "
                    f"ekor={raw_txt[-14:]!r}. Pair akan pakai FALLBACK."
                )
                return None
            if time.time() - float(d.get("ts", 0)) < CACHE_TTL_S:
                # PERBAIKAN-AG: normalisasi kunci cache ke format bot.
                # Cache lama menyimpan "BTCUSDT"; bot bertanya "BTC/USDT".
                raw = d.get("pairs", {}) or {}
                out = {}
                for k, v in raw.items():
                    out[_bot_symbol(k)] = v
                return out
    except Exception as e:
        _log_cache_issue(f"baca cache gagal: {e}")
    return None


def _atomic_write_json(path, payload) -> bool:
    """Tulis JSON secara ATOMIK: tmp file -> flush -> fsync -> os.replace.

    Diperbaiki 21 Sep 2026 (PATCH X1). Sebelumnya pakai path.write_text()
    yang TIDAK atomik: proses terpotong / dua penulis bersamaan bisa
    menghasilkan file setengah jadi. Bukti nyata dari audit: file cache
    berakhir ' }\n}}' (satu } berlebih) -> json.loads GAGAL -> _load_cache()
    return None -> SEMUA pair jatuh ke fallback SL/TP tanpa satu pun log error.

    os.replace() atomik di POSIX: pembaca hanya melihat file LAMA yang utuh
    atau file BARU yang utuh, tidak pernah setengah.
    """
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".tmp{os.getpid()}")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=1))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except Exception:
                pass
        os.replace(tmp, p)
        return True
    except Exception as e:
        _log_cache_issue(f"tulis cache gagal: {e}")
        return False


_WARNED = {"load": False, "save": False}


def _log_cache_issue(msg: str) -> None:
    """Catat masalah cache SEKALI per jenis (jangan banjiri log).

    Diperbaiki 21 Sep 2026 (PATCH X1): sebelumnya `except: pass` menelan
    JSONDecodeError TANPA JEJAK, sehingga kerusakan cache tak terlihat
    sampai ada yang mengukur SL/TP dan menemukan fallback.
    """
    try:
        key = "save" if "tulis" in msg else "load"
        if _WARNED.get(key):
            return
        _WARNED[key] = True
        import logging as _lg
        _lg.getLogger(__name__).warning("[ADAPTIVE_SLTP] CACHE MASALAH: %s", msg)
    except Exception:
        pass


def _save_cache(pairs):
    _atomic_write_json(CACHE_FILE, {"ts": time.time(), "pairs": pairs})


def _bybit_symbol(sym: str) -> str:
    """PERBAIKAN-AG: Bybit API butuh simbol TANPA garis miring.
    Terbukti: BTCUSDT -> retCode 0 ; BTC/USDT -> retCode 10001."""
    return (sym or "").upper().replace("/", "").replace("-", "")


def _bot_symbol(sym: str) -> str:
    """Format kanonik bot: BTCUSDT -> BTC/USDT."""
    s = (sym or "").upper().replace("/", "").replace("-", "")
    if s.endswith("USDT"):
        return s[:-4] + "/USDT"
    return s


def _klines_daily(sym, limit=LOOKBACK + 20):
    u = wilayah.rest("/v5/market/kline?category=spot"
         f"&symbol={_bybit_symbol(sym)}&interval=D&limit={limit}")
    try:
        with urllib.request.urlopen(u, timeout=15) as r:
            d = json.loads(r.read().decode())
        if d.get("retCode") != 0:
            return []
        rows = d["result"]["list"]
        rows.reverse()
        return [{"h": float(k[2]), "l": float(k[3])} for k in rows]
    except Exception:
        return []


def daily_range_pct(sym):
    """rentang harian median (fraksi), atau None."""
    k = _klines_daily(sym)
    if len(k) < 20:
        return None
    rng = [(x["h"]-x["l"])/x["l"] for x in k if x["l"] > 0]
    if not rng:
        return None
    return statistics.median(rng)


def refresh(pairs):
    """hitung ulang rentang untuk daftar pair. return dict."""
    out = {}
    for s in pairs:
        r = daily_range_pct(s)
        if r is not None and 0.005 < r < 0.60:
            # PERBAIKAN-AG: simpan pakai format kanonik bot ("BTC/USDT")
            out[_bot_symbol(s)] = round(r, 6)
    if out:
        _save_cache(out)
    return out


def get_sltp(sym):
    """
    Return (sl_pct, tp_pct, sumber).
      sl_pct = clamp(K_SL x rentang, SL_MIN, SL_MAX)
      tp_pct = K_TP x rentang  (dijamin >= 2 x sl_pct)
    Fail-open: kalau tidak ada data, pakai FALLBACK lalu default.
    """
    # PERBAIKAN-AG: cari dengan format bot, lalu format Bybit, lalu fallback.
    sym_raw = (sym or "").upper()
    sym = _bot_symbol(sym_raw)
    pairs = _load_cache()
    if pairs is None:
        pairs = {}
    rng = pairs.get(sym)
    if rng is None:
        rng = pairs.get(sym_raw)
    sumber = "cache"
    if rng is None:
        rng = FALLBACK.get(sym) or FALLBACK.get(sym_raw)
        sumber = "fallback_pair" if rng else "fallback_default"
    if rng is None:
        rng = FALLBACK_DEFAULT
    sl = max(SL_MIN, min(SL_MAX, K_SL * rng))
    tp = K_TP * rng
    if tp < sl * 2.0:
        tp = sl * 2.0
    return sl, tp, sumber


if __name__ == "__main__":
    import sys
    print("=" * 90)
    print("MODUL SL/TP ADAPTIF — uji mandiri")
    print("=" * 90)
    tests = sys.argv[1:] or ["HYPEUSDT", "BTCUSDT", "WIFUSDT", "ETHUSDT",
                             "SOLUSDT", "ARBUSDT"]
    for s in tests:
        r = daily_range_pct(s)
        sl, tp, src = get_sltp(s)
        rr = tp/sl if sl else 0
        rs = f"{r*100:6.2f}%" if r else "  n/a "
        print(f"  {s:10} rentang={rs}  SL={sl*100:5.2f}%  TP={tp*100:5.2f}%  "
              f"RR={rr:4.2f}  [{src}]")


def _pair_dari_posisi() -> list:
    """Pair dari posisi TERBUKA + pending orders. HARUS selalu segar."""
    out = []
    try:
        import json as _j
        from pathlib import Path as _P
        # posisi runtime
        # H25 (23 Sep 2026): file sebenarnya = data/live_positions.json
        # (list posisi runtime, TIDAK ada data/live/open_positions.json)
        for nama in ("data/live_positions.json", "data/live/open_positions.json", "data/open_positions.json"):
            p = _P(nama)
            if not p.exists():
                continue
            try:
                d = _j.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(d, dict):
                d = d.get("positions") or d.get("open") or list(d.values())
            if isinstance(d, list):
                for x in d:
                    if isinstance(x, dict):
                        pr = x.get("pair")
                        if pr:
                            out.append(str(pr))
    except Exception:
        pass
    return out


def _universe_bybit(limit: int = 120) -> list:
    """Pair dari universe BYBIT (bursa EKSEKUSI bot).

    Diperbaiki 21 Sep 2026 (PATCH X2). Sebelumnya _daftar_pair_refresh hanya
    mengambil dari market_scanner (sumber Binance). Akibat terukur: HYPE/USDT
    tidak pernah masuk cache karena Binance tidak punya simbol itu
    ('binance does not have market symbol HYPE/USDT'), padahal bot
    mengeksekusi di Bybit. HYPE selalu dapat SL fallback 8,33%.
    FAIL-OPEN: gagal -> daftar kosong.
    """
    out = []
    try:
        import urllib.request as _ur
        import json as _js
        url = (wilayah.rest("/v5/market/tickers?category=spot"))
        with _ur.urlopen(url, timeout=8) as r:
            d = _js.loads(r.read().decode())
        lst = (((d or {}).get("result") or {}).get("list")) or []
        for it in lst:
            sym = str(it.get("symbol") or "")
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4]
            if not base or base in ("USDC", "USD1", "RLUSD", "XUSD", "USDE"):
                continue
            out.append(f"{base}/USDT")
    except Exception:
        return []
    return out[:limit]


def _daftar_pair_refresh(limit: int = 400) -> list:
    """Daftar pair untuk refresh cache: sumber SAMA dengan bot scan.

    Urutan: (1) universe dari market_scanner, (2) config TRADE/FALLBACK_PAIRS,
    (3) daftar baku. Bot scan 80-225 pair -- jangan cuma 3.
    """
    # 0. SELALU: pair dari posisi terbuka (paling penting — sudah ada uang di sana)
    _buka = _pair_dari_posisi()
    if _buka:
        _out = []
        for _p in _buka:
            if _p not in _out:
                _out.append(_p)
        # lanjut tambah dari universe; gabungan di akhir
    else:
        _out = []
    _kumpul = []          # PATCH X2b: wadah gabungan semua sumber

    try:
        from core.analysis import market_scanner as _ms
        # NAMA YANG BENAR (terverifikasi): get_tradeable_pairs / _fetch_all_quote_pairs
        for nm in ("get_tradeable_pairs", "_fetch_all_quote_pairs"):
            fn = getattr(_ms, nm, None)
            if not callable(fn):
                continue
            try:
                u = fn()
            except TypeError:
                try:
                    u = fn(None)
                except Exception:
                    continue
            except Exception:
                continue
            # hasil bisa dict {pair: info} atau list
            if isinstance(u, dict):
                u = list(u.keys())
            if isinstance(u, (list, tuple, set)) and len(u) >= 10:
                out = [str(x) for x in u if str(x).endswith("/USDT")]
                if len(out) >= 10:
                    # PATCH X2b: JANGAN return di sini -- kumpulkan dulu,
                    # supaya sumber berikutnya (Bybit, config) tetap dijalankan.
                    _kumpul.extend(out)
    except Exception:
        pass

    try:
        import config as _c
        for nm in ("TRADE_PAIRS", "FALLBACK_PAIRS", "PAIRS", "SYMBOLS"):
            v = getattr(_c, nm, None)
            if isinstance(v, (list, tuple, set)) and len(v) >= 10:
                _gab = list(dict.fromkeys(list(_out) + list(v)))
                return _gab[:limit]
    except Exception:
        pass

    # PATCH X2: tambah universe BYBIT (bursa eksekusi) sebelum daftar baku
    # PATCH X3 (23 Sep 2026): 120 -> 400. Bybit punya 391 pair USDT;
    # potongan 120 membuang HYPE/USDT (indeks 332) dkk tanpa jejak.
    try:
        import config as _c2
        _lim = int(getattr(_c2, "ADAPTIVE_SLTP_BYBIT_LIMIT", 400) or 400)
    except Exception:
        _lim = 400
    _bybit = _universe_bybit(_lim)
    if _bybit:
        _kumpul.extend(_bybit)

    _baku = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "ADA/USDT", "SUI/USDT",
            "LINK/USDT", "AVAX/USDT", "DOT/USDT", "NEAR/USDT", "LTC/USDT",
            "ATOM/USDT", "UNI/USDT", "ARB/USDT", "OP/USDT", "INJ/USDT",
             "TIA/USDT", "APT/USDT"]
    # PATCH X2b: SATU titik return -- gabungan _out + semua sumber + daftar baku
    _gab = list(dict.fromkeys(list(_out) + list(_kumpul) + list(_baku)))
    return _gab[:limit]


def ensure_fresh(logger=None) -> bool:
    """Pastikan cache SL/TP adaptif SEGAR. Panggil dari siklus bot.

    Kembalikan True kalau cache segar (sudah/baru di-refresh), False kalau gagal.
    FAIL-OPEN: kalau refresh gagal, cache lama TETAP dipakai (jangan dihapus).
    """
    import time as _t
    from pathlib import Path as _P

    try:
        import config as _cfgmod
    except Exception:
        _cfgmod = None

    ttl_s = 24 * 3600.0
    try:
        if _cfgmod is not None:
            th = float(getattr(_cfgmod, "ADAPTIVE_SLTP_CACHE_TTL_HOURS", 24) or 24)
            ttl_s = th * 3600.0
    except Exception:
        pass

    def _umur_detik():
        try:
            # X5 (21 Sep 2026): sebelumnya mencari nama _cache_path/_path_cache/
            # _cache_file/CACHE_PATH yang TIDAK ADA di modul ini (konstanta sebenarnya
            # CACHE_FILE, baris 43) -> umur selalu None -> refresh tiap siklus.
            p = globals().get("CACHE_FILE")
            if p is None:
                return None
            p = _P(p)
            if not p.exists():
                return None
            import json as _j
            d = _j.loads(p.read_text(encoding="utf-8"))
            ts = float(d.get("ts") or 0)
            return (_t.time() - ts) if ts else None
        except Exception:
            return None

    umur = _umur_detik()
    perlu = (umur is None) or (umur > ttl_s)

    if not perlu:
        if logger:
            logger.debug(f"[ADAPTIVE_SLTP] cache segar ({umur/3600:.2f} jam)")
        return True

    # refresh
    try:
        pairs = _daftar_pair_refresh(400)

        ok = False
        if "refresh" in globals() and callable(refresh):
            try:
                r = refresh(pairs) if pairs else refresh()
                ok = bool(r) if r is not None else True
            except TypeError:
                ok = bool(refresh())
        if logger:
            logger.info(
                f"[ADAPTIVE_SLTP] refresh OTOMATIS ({len(pairs)} pair) "
                f"umur_sebelum={'None' if umur is None else f'{umur/3600:.2f}j'} "
                f"hasil={'OK' if ok else 'GAGAL'}"
            )
        return ok
    except Exception as e:
        if logger:
            logger.warning(f"[ADAPTIVE_SLTP] refresh otomatis gagal (fail-open): {e}")
        return False
