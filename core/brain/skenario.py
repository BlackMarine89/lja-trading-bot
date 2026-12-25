"""Skenario pasar per pair: RSI BUKAN penentu arah.

RSI tinggi bisa berarti tren berlanjut ATAU puncak; RSI rendah bisa berarti pantulan ATAU jatuh berlanjut. Modul ini menimbang BUKTI
(tren/ADX/DI, volume candle selesai, struktur swing, divergensi RSI, sumbu candle, jarak dari EMA) untuk empat skenario:

    LONG_LANJUT  naik berlanjut        -> long   (ikut tren)
    SHORT_BALIK  naik lalu berbalik    -> short  (puncak)
    SHORT_LANJUT turun berlanjut       -> short  (ikut tren)
    LONG_PANTUL  turun lalu memantul   -> long   (dasar)

Hasilnya FAKTA untuk tim (bukan vonis). Skenario hanya dilabeli bila bukti unggul jelas; selain itu TIDAK_JELAS (tim cenderung skip).
Label dicatat di kandidat -> bayangan -> aturan_belajar, sehingga tingkat keberhasilan tiap skenario diuji dari hasil nyata, bukan asumsi.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

ARAH = {"LONG_LANJUT": "long", "LONG_PANTUL": "long", "SHORT_LANJUT": "short", "SHORT_BALIK": "short"}


def mode_aktif() -> bool:
    return os.environ.get("SKENARIO_MODE", "on").strip().lower() != "off"


def _rsi_seri(c: list[float], n: int = 14) -> list[float]:
    out: list[float] = []
    if len(c) <= n:
        return out
    g = [max(c[i] - c[i - 1], 0.0) for i in range(1, len(c))]
    l = [max(c[i - 1] - c[i], 0.0) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(l[:n]) / n
    for i in range(n, len(g) + 1):
        if i > n:
            ag, al = (ag * (n - 1) + g[i - 1]) / n, (al * (n - 1) + l[i - 1]) / n
        out.append(100.0 if al == 0 else 100 - 100 / (1 + ag / al))
    return out


def _di(h: list[float], l: list[float], c: list[float], n: int = 14) -> tuple[float, float, float] | None:
    """(adx, +DI, -DI)."""
    if len(c) < n * 2 + 2:
        return None
    tr, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        mdm.append(dn if (dn > up and dn > 0) else 0.0)
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))

    def w(x):
        s, o = sum(x[:n]), []
        o.append(s)
        for v in x[n:]:
            s = s - s / n + v
            o.append(s)
        return o
    a, p, m = w(tr), w(pdm), w(mdm)
    dx, pi, mi = [], 0.0, 0.0
    for ai, pv, mv in zip(a, p, m):
        if ai <= 0:
            continue
        pi, mi = 100 * pv / ai, 100 * mv / ai
        dx.append(100 * abs(pi - mi) / (pi + mi) if pi + mi else 0.0)
    if len(dx) < n:
        return None
    adx = sum(dx[:n]) / n
    for v in dx[n:]:
        adx = (adx * (n - 1) + v) / n
    return adx, pi, mi


def _ema(x: list[float], n: int) -> list[float]:
    k, o = 2.0 / (n + 1), []
    for v in x:
        o.append(v if not o else v * k + o[-1] * (1 - k))
    return o


def fitur(df) -> dict | None:
    """Fitur dari DataFrame 1H (open/high/low/close/volume), candle terakhir dianggap BELUM selesai dan dibuang. None bila data kurang."""
    try:
        o = [float(v) for v in df["open"].tolist()][:-1]
        h = [float(v) for v in df["high"].tolist()][:-1]
        l = [float(v) for v in df["low"].tolist()][:-1]
        c = [float(v) for v in df["close"].tolist()][:-1]
        v = [float(x) for x in df["volume"].tolist()][:-1]
    except Exception:                                              # noqa: BLE001
        return None
    if len(c) < 40:
        return None
    rs = _rsi_seri(c)
    di = _di(h, l, c)
    if not rs or di is None:
        return None
    adx, pdi, mdi = di
    adx_lalu = (_di(h[:-6], l[:-6], c[:-6]) or (adx, 0, 0))[0]
    e20, e50 = _ema(c, 20), _ema(c, 50)
    rng = [h[i] - l[i] for i in range(len(c) - 14, len(c))]
    atr = sum(rng) / len(rng)
    dasar = v[-21:-1] or v[:-1]
    avg = sum(dasar) / len(dasar) if dasar else 0.0
    vr = v[-1] / avg if avg > 0 else 1.0
    vr3 = (sum(v[-3:]) / 3) / avg if avg > 0 else 1.0
    r = max(h[-1] - l[-1], 1e-12)
    wick_atas = (h[-1] - max(o[-1], c[-1])) / r
    wick_bawah = (min(o[-1], c[-1]) - l[-1]) / r
    # divergensi: harga membuat ekstrem baru dalam 12 candle tetapi RSI tidak
    w = 12
    div_bear = h[-1] >= max(h[-w:]) * 0.998 and rs[-1] < max(rs[-w:]) - 5
    div_bull = l[-1] <= min(l[-w:]) * 1.002 and rs[-1] > min(rs[-w:]) + 5
    try:
        from core.brain import pola_candle as _pc
        pola = _pc.deteksi(o, h, l, c)
    except Exception:                                              # noqa: BLE001
        pola = []
    utama = next((x["nama"] for x in pola if x["jenis"] != "netral"), (pola[0]["nama"] if pola else "tidak_ada"))
    # struktur swing sederhana: bandingkan dua blok 6 candle
    hl = min(l[-6:]) > min(l[-12:-6])
    lh = max(h[-6:]) < max(h[-12:-6])
    hh = max(h[-6:]) > max(h[-12:-6])
    ll = min(l[-6:]) < min(l[-12:-6])
    return {"rsi": round(rs[-1], 1), "rsi_slope": round(rs[-1] - rs[-5], 1), "adx": round(adx, 1), "adx_slope": round(adx - adx_lalu, 1),
            "pdi": round(pdi, 1), "mdi": round(mdi, 1), "ema_align": 1 if c[-1] > e20[-1] > e50[-1] else (-1 if c[-1] < e20[-1] < e50[-1] else 0),
            "jarak_ema20_atr": round((c[-1] - e20[-1]) / atr, 2) if atr > 0 else 0.0, "vol": round(vr, 2), "vol3": round(vr3, 2),
            "wick_atas": round(wick_atas, 2), "wick_bawah": round(wick_bawah, 2), "div_bear": bool(div_bear), "div_bull": bool(div_bull),
            "mom5": round((c[-1] / c[-6] - 1) * 100, 2), "pola": [x["nama"] for x in pola], "pola_utama": utama, "hl": bool(hl), "lh": bool(lh), "hh": bool(hh), "ll": bool(ll), "atr_pct": round(atr / c[-1] * 100, 2) if c[-1] > 0 else 0.0}


def nilai(f: dict | None, condong: str | None = None) -> dict:
    """Timbang bukti empat skenario. Mengembalikan {'skenario','arah','skor','bukti','kontra','semua'}."""
    if not f:
        return {"skenario": "TIDAK_ADA_DATA", "arah": None, "skor": 0, "bukti": [], "kontra": [], "semua": {}}
    rsi, adx = f["rsi"], f["adx"]
    kuat = adx >= 25
    S: dict[str, tuple[list[str], list[str]]] = {k: ([], []) for k in ARAH}

    def p(k, ok, t):
        if ok:
            S[k][0].append(t)

    def k_(k, ok, t):
        if ok:
            S[k][1].append(t)

    # naik berlanjut
    p("LONG_LANJUT", f["ema_align"] == 1, "EMA 20>50 naik"); p("LONG_LANJUT", kuat and f["pdi"] > f["mdi"], f"ADX {adx:.0f} +DI dominan")
    p("LONG_LANJUT", (f["vol"] >= 1.2 or f["vol3"] >= 1.2) and f.get("mom5", 1) > 0, "volume mendukung kenaikan"); p("LONG_LANJUT", f["hl"] and f["hh"], "higher-high & higher-low")
    p("LONG_LANJUT", f["adx_slope"] >= 0 and f["pdi"] > f["mdi"], "tren naik menguat")
    k_("LONG_LANJUT", f["div_bear"], "divergensi RSI turun"); k_("LONG_LANJUT", f["wick_atas"] >= 0.5, "sumbu atas panjang (penolakan)")
    k_("LONG_LANJUT", f["jarak_ema20_atr"] >= 3.5, f"terlalu jauh dari EMA20 ({f['jarak_ema20_atr']:.1f} ATR)"); k_("LONG_LANJUT", f["rsi_slope"] < -8, "RSI turun cepat")
    # naik lalu berbalik
    p("SHORT_BALIK", rsi >= 68, f"RSI {rsi:.0f} tinggi"); p("SHORT_BALIK", f["div_bear"], "divergensi RSI turun"); p("SHORT_BALIK", f["wick_atas"] >= 0.5, "sumbu atas panjang")
    p("SHORT_BALIK", f["rsi_slope"] < -3, "RSI mulai turun"); p("SHORT_BALIK", f["jarak_ema20_atr"] >= 3.0, "teregang jauh dari EMA20")
    p("SHORT_BALIK", f["vol"] < 0.8 and f["vol3"] < 1.0, "volume kenaikan mengering"); p("SHORT_BALIK", f["lh"], "lower-high")
    k_("SHORT_BALIK", f["hh"] and f["hl"] and f["adx_slope"] > 2, "tren naik masih menguat"); k_("SHORT_BALIK", f["vol"] >= 1.5 and f["wick_atas"] < 0.25, "volume besar tanpa penolakan")
    # turun berlanjut
    p("SHORT_LANJUT", f["ema_align"] == -1, "EMA 20<50 turun"); p("SHORT_LANJUT", kuat and f["mdi"] > f["pdi"], f"ADX {adx:.0f} -DI dominan")
    p("SHORT_LANJUT", (f["vol"] >= 1.0 or f["vol3"] >= 1.0) and f.get("mom5", -1) < 0, "volume jual"); p("SHORT_LANJUT", f["lh"] and f["ll"], "lower-high & lower-low")
    p("SHORT_LANJUT", f["adx_slope"] >= 0 and f["mdi"] > f["pdi"], "tren turun menguat")
    k_("SHORT_LANJUT", f["div_bull"], "divergensi RSI naik"); k_("SHORT_LANJUT", f["wick_bawah"] >= 0.5, "sumbu bawah panjang (penyerapan)")
    k_("SHORT_LANJUT", f["jarak_ema20_atr"] <= -3.5, "terlalu jauh di bawah EMA20"); k_("SHORT_LANJUT", f["vol"] >= 2.5 and f["wick_bawah"] >= 0.35, "volume kapitulasi")
    # turun lalu memantul
    p("LONG_PANTUL", rsi <= 32, f"RSI {rsi:.0f} rendah"); p("LONG_PANTUL", f["div_bull"], "divergensi RSI naik"); p("LONG_PANTUL", f["wick_bawah"] >= 0.5, "sumbu bawah panjang")
    p("LONG_PANTUL", f["rsi_slope"] > 3, "RSI mulai naik"); p("LONG_PANTUL", f["vol"] >= 2.0, "volume kapitulasi"); p("LONG_PANTUL", f["hl"], "higher-low terbentuk")
    p("LONG_PANTUL", f["jarak_ema20_atr"] <= -3.0, "teregang jauh di bawah EMA20")
    k_("LONG_PANTUL", f["ll"] and f["lh"] and f["adx_slope"] > 2, "tren turun masih menguat"); k_("LONG_PANTUL", f["mdi"] > f["pdi"] + 15 and kuat, "tekanan jual dominan kuat")

    # pola candlestick (sumber ajar finex 16 pola): bukti hanya bila konteksnya cocok; Doji/Spinning Top = ragu (kontra bagi skenario lanjut)
    pola = set(f.get("pola") or [])
    for nm in pola & {"hammer", "bullish_engulfing", "piercing_line", "morning_star"}:
        p("LONG_PANTUL", True, f"pola {nm}")
        k_("SHORT_LANJUT", True, f"pola bullish {nm}")
    if "inverted_hammer" in pola and f["rsi_slope"] > 0:
        p("LONG_PANTUL", True, "pola inverted_hammer terkonfirmasi RSI naik")
    for nm in pola & {"shooting_star", "bearish_engulfing", "dark_cloud_cover", "evening_star"}:
        p("SHORT_BALIK", True, f"pola {nm}")
        k_("LONG_LANJUT", True, f"pola bearish {nm}")
    if "hanging_man" in pola and f["rsi_slope"] < 0:
        p("SHORT_BALIK", True, "pola hanging_man terkonfirmasi RSI turun")
    for nm in pola & {"three_white_soldiers", "rising_three_methods"}:
        p("LONG_LANJUT", True, f"pola {nm}")
    for nm in pola & {"three_black_crows", "falling_three_methods"}:
        p("SHORT_LANJUT", True, f"pola {nm}")
    if pola & {"doji", "spinning_top"}:
        k_("LONG_LANJUT", True, "pola ragu (doji/spinning top)")
        k_("SHORT_LANJUT", True, "pola ragu (doji/spinning top)")

    # kecenderungan pasar (market breadth + bias BTC, masukan Pemilik 15 Okt 2026): satu bukti searah, satu kontra bagi skenario melawan arus
    if condong == "SHORT":
        p("SHORT_LANJUT", True, "pasar condong SHORT (breadth+BTC)"); k_("LONG_LANJUT", True, "melawan kecenderungan pasar SHORT")
        k_("LONG_PANTUL", True, "melawan kecenderungan pasar SHORT")
    elif condong == "LONG":
        p("LONG_LANJUT", True, "pasar condong LONG (breadth+BTC)"); k_("SHORT_LANJUT", True, "melawan kecenderungan pasar LONG")
        k_("SHORT_BALIK", True, "melawan kecenderungan pasar LONG")

    skor = {k: len(a) - 1.5 * len(b) for k, (a, b) in S.items()}
    # syarat dasar: pantulan hanya masuk akal setelah penurunan (RSI tidak tinggi), pembalikan turun hanya setelah kenaikan (RSI tidak rendah)
    if rsi > 45:
        skor["LONG_PANTUL"] = -9.0
    if rsi < 55:
        skor["SHORT_BALIK"] = -9.0
    urut = sorted(skor.items(), key=lambda t: -t[1])
    (b1, s1), (_, s2) = urut[0], urut[1]
    # 19 Okt 2026 (Pemilik: "tidak ada alasan bot tidak trading karena terkunci situasi"): di pasar tanpa arah 19/20 pair TIDAK_JELAS
    # sehingga trade belajar & kandidat short berhenti total. 'condong' = skenario teratas dengan bukti LEBIH LEMAH (skor >= 1,5,
    # unggul >= 1) — hanya dipakai trade belajar (ukuran kecil) & kandidat short, dicatat terpisah agar hasilnya diuji.
    try:
        _cmin = float(os.environ.get("SKENARIO_CONDONG_MIN", "1.5") or 1.5)
    except ValueError:
        _cmin = 1.5
    condong = b1 if (s1 >= _cmin and s1 - s2 >= 1.0) else None
    if s1 >= 3 and s1 - s2 >= 1.5:
        return {"skenario": b1, "arah": ARAH[b1], "skor": round(s1, 1), "bukti": S[b1][0], "kontra": S[b1][1], "semua": {k: round(v, 1) for k, v in skor.items()},
                "condong": b1}
    return {"skenario": "TIDAK_JELAS", "arah": None, "skor": round(s1, 1), "bukti": S[b1][0], "kontra": S[b1][1], "semua": {k: round(v, 1) for k, v in skor.items()},
            "condong": condong}


def untuk_pair(pair: str, ambil=None, condong: str | None = None) -> dict:
    """Fitur + penilaian untuk satu pair. `ambil(pair)` -> DataFrame 1H (bawaan: data.fetch_ohlcv). Tidak melempar."""
    try:
        if ambil is None:
            from data import fetch_ohlcv
            ambil = lambda p: fetch_ohlcv(p, timeframe="1h", limit=100)      # noqa: E731
        f = fitur(ambil(pair))
        r = nilai(f, condong)
        r["fitur"] = f
        return r
    except Exception:                                              # noqa: BLE001
        log.debug("[SKENARIO] gagal %s", pair, exc_info=True)
        return {"skenario": "TIDAK_ADA_DATA", "arah": None, "skor": 0, "bukti": [], "kontra": [], "semua": {}, "fitur": None}


def teks(r: dict) -> str:
    """Satu baris ringkas untuk prompt tim."""
    if not r or r.get("skenario") in (None, "TIDAK_ADA_DATA"):
        return ""
    f = r.get("fitur") or {}
    k = r.get("kontra") or []
    return (f"SKENARIO={r['skenario']}(skor {r['skor']}) bukti=[{'; '.join(r.get('bukti') or []) or '-'}]"
            + (f" kontra=[{'; '.join(k)}]" if k else "")
            + (f" | ADX={f.get('adx')} +DI={f.get('pdi')} -DI={f.get('mdi')} RSI={f.get('rsi')}({f.get('rsi_slope'):+})" if f else ""))
