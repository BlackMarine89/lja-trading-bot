"""gaya_adaptif.py - Gaya trading ADAPTIF per pair dan per arah (long/short), dipilih dari kondisi pasar, bukan tabel tetap.

Tiga gaya yang realistis dengan struktur biaya (round trip ~1,3%, SL minimum 4%): scalping murni tidak layak (target < biaya), jadi horizon dibagi
  INTRADAY      hold jam (30 mnt - 8 jam)  : pasar sideways/lemah, volatilitas ekstrem, atau setup melawan tren -> keluar cepat
  SWING_PENDEK  hold 2 jam - 3 hari        : tren sedang / mulai terbentuk
  SWING_PANJANG hold 4 jam - 7 hari        : tren kuat, bersih (ADX tinggi, harga bergerak efisien) searah posisi
Dipilih dari fitur 4H pair itu sendiri: ADX, keselarasan EMA20/50 dengan arah, efisiensi gerak, ATR%. Gaya menentukan: pengali target ATR di gerbang biaya,
batas hold (penahan exit terlalu dini), umur tinjauan python di tier, kunci untung short, dan horizon simulasi bayangan.
Umpan balik: hasil trade nyata dan bayangan per gaya dicatat; gaya yang terbukti rugi diberi penalti pemilihan (tidak pernah dipaksa).
Ambang (GAYA_ADX_TREND, GAYA_ADX_RANGE) boleh disetel dewan otonom.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("gaya_adaptif")

_REPO = Path(__file__).resolve().parents[2]
REGISTRI = Path(os.environ.get("GAYA_REGISTRI", str(_REPO / "data/brain/gaya_pair.json")))
HASIL = Path(os.environ.get("GAYA_HASIL", str(_REPO / "data/brain/gaya_hasil.jsonl")))

GAYA = ("INTRADAY", "SWING_PENDEK", "SWING_PANJANG")
PROFIL: dict[str, dict] = {
    "INTRADAY": {"label": "Intraday", "mult_atr": 2.5, "min_hold": 30, "max_hold": 480, "review": 120, "umur_x": 1.0,
                 "lock_arm": 1.8, "lock_keep": 0.70, "horizon_h": 12, "desc": "hold jam; keluar cepat"},
    "SWING_PENDEK": {"label": "Swing pendek", "mult_atr": 3.0, "min_hold": 120, "max_hold": 4320, "review": 480, "umur_x": 4.0,
                     "lock_arm": 2.5, "lock_keep": 0.55, "horizon_h": 48, "desc": "hold 2 jam - 3 hari"},
    "SWING_PANJANG": {"label": "Swing panjang", "mult_atr": 4.0, "min_hold": 240, "max_hold": 10080, "review": 720, "umur_x": 8.0,
                      "lock_arm": 3.5, "lock_keep": 0.45, "horizon_h": 96, "desc": "hold 4 jam - 7 hari; beri ruang tren"},
}
BAWAAN = "INTRADAY"


def _envf(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return d


def ambang() -> dict:
    return {"adx_trend": _envf("GAYA_ADX_TREND", 25.0), "adx_range": _envf("GAYA_ADX_RANGE", 18.0),
            "efisiensi": _envf("GAYA_EFISIENSI", 0.35), "atr_volatil": _envf("GAYA_ATR_VOLATIL", 7.0)}


def profil(gaya: str | None) -> dict:
    return PROFIL.get(str(gaya or ""), PROFIL[BAWAAN])


# ───────────────────────── fitur & pemilihan ─────────────────────────

def _adx(high: list[float], low: list[float], close: list[float], n: int = 14) -> float | None:
    if len(close) < n * 2 + 2:
        return None
    tr, pdm, mdm = [], [], []
    for i in range(1, len(close)):
        up, dn = high[i] - high[i - 1], low[i - 1] - low[i]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        mdm.append(dn if (dn > up and dn > 0) else 0.0)
        tr.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))

    def wilder(x):
        s = sum(x[:n])
        out = [s]
        for v in x[n:]:
            s = s - s / n + v
            out.append(s)
        return out
    atr_s, p_s, m_s = wilder(tr), wilder(pdm), wilder(mdm)
    dx = []
    for a, p, m in zip(atr_s, p_s, m_s):
        if a <= 0:
            continue
        pi, mi = 100 * p / a, 100 * m / a
        dx.append(100 * abs(pi - mi) / (pi + mi) if (pi + mi) > 0 else 0.0)
    if len(dx) < n:
        return None
    adx = sum(dx[:n]) / n
    for v in dx[n:]:
        adx = (adx * (n - 1) + v) / n
    return adx


def _ema(x: list[float], n: int) -> list[float]:
    k, out = 2.0 / (n + 1), []
    for v in x:
        out.append(v if not out else v * k + out[-1] * (1 - k))
    return out


def fitur_4h(df) -> dict | None:
    """Fitur tren dari DataFrame 4H (kolom high/low/close). None bila data kurang."""
    try:
        h = [float(v) for v in df["high"].astype(float).tolist()]
        l = [float(v) for v in df["low"].astype(float).tolist()]
        c = [float(v) for v in df["close"].astype(float).tolist()]
    except Exception:                                              # noqa: BLE001
        return None
    if len(c) < 40:
        return None
    adx = _adx(h, l, c)
    e20, e50 = _ema(c, 20), _ema(c, 50)
    align = 1 if (c[-1] > e20[-1] > e50[-1]) else (-1 if (c[-1] < e20[-1] < e50[-1]) else 0)
    n = 12
    gerak = sum(abs(c[i] - c[i - 1]) for i in range(len(c) - n, len(c)))
    efisiensi = abs(c[-1] - c[-1 - n]) / gerak if gerak > 0 else 0.0
    rng = [h[i] - l[i] for i in range(len(c) - 14, len(c))]
    atr_pct = (sum(rng) / len(rng)) / c[-1] * 100.0 if c[-1] > 0 else 0.0
    return {"adx": round(adx, 1) if adx is not None else None, "align": align, "efisiensi": round(efisiensi, 2),
            "atr_pct": round(atr_pct, 2), "slope_pct": round((e20[-1] / e20[-6] - 1) * 100, 2)}


def _berkas_bukti() -> Path:
    return Path(os.environ.get("GAYA_BUKTI", str(_REPO / "data/brain/gaya_bukti.json")))


def _penalti() -> dict[str, float]:
    """Penalti pemilihan dari bukti hasil (trade nyata + bayangan) per gaya: gaya yang terbukti rugi lebih sulit dipilih."""
    try:
        return json.loads(_berkas_bukti().read_text(encoding="utf-8")).get("penalti", {})
    except Exception:                                              # noqa: BLE001
        return {}


def pilih_gaya(f: dict | None, arah: str = "long") -> tuple[str, str]:
    """(gaya, alasan). Tanpa fitur -> gaya bawaan."""
    if not f or f.get("adx") is None:
        return BAWAAN, "fitur 4H tidak tersedia"
    a = ambang()
    short = str(arah).lower() == "short"
    selaras = (f["align"] == -1) if short else (f["align"] == 1)
    lawan = (f["align"] == 1) if short else (f["align"] == -1)           # setup melawan tren 4H: hold singkat
    adx, efi, atr = f["adx"], f["efisiensi"], f["atr_pct"]
    pen = _penalti()
    if atr >= a["atr_volatil"]:
        gaya, why = "INTRADAY", f"volatilitas ekstrem (ATR4H {atr:.1f}%): jangan tahan lama"
    elif adx >= a["adx_trend"] and selaras and efi >= a["efisiensi"]:
        gaya, why = "SWING_PANJANG", f"tren kuat searah (ADX {adx:.0f}, efisiensi {efi:.2f}, EMA selaras)"
        if pen.get("SWING_PANJANG", 0) > 0.5:
            gaya, why = "SWING_PENDEK", why + " — diturunkan: swing panjang terbukti rugi belakangan"
            if pen.get("SWING_PENDEK", 0) > 0.5:                     # 17 Okt 2026: turun bertingkat — swing pendek juga terbukti rugi -> intraday
                gaya, why = "INTRADAY", why + "; swing pendek juga rugi -> intraday"
    elif lawan and adx >= a["adx_range"]:
        gaya, why = "INTRADAY", f"melawan tren 4H (ADX {adx:.0f}): hold singkat"
    elif adx >= a["adx_range"] and (selaras or efi >= a["efisiensi"] * 0.8):
        gaya, why = "SWING_PENDEK", f"tren sedang (ADX {adx:.0f}, efisiensi {efi:.2f}, {'selaras' if selaras else 'EMA belum selaras'})"
        if pen.get("SWING_PENDEK", 0) > 0.5:
            gaya, why = "INTRADAY", why + " — diturunkan: swing pendek terbukti rugi belakangan"
    else:
        gaya, why = "INTRADAY", f"sideways/lemah atau melawan tren (ADX {adx:.0f}, efisiensi {efi:.2f}, {'selaras' if selaras else 'tidak selaras'})"
    return gaya, why


# ───────────────────────── registri & hasil ─────────────────────────

_cache = {"t": 0.0, "d": {}}


def _muat() -> dict:
    if time.time() - _cache["t"] < 5:
        return _cache["d"]
    try:
        d = json.loads(REGISTRI.read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        d = {}
    _cache.update(t=time.time(), d=d)
    return d


def catat_gaya(pair: str, gaya: str, arah: str = "long", alasan: str = "") -> None:
    try:
        d = dict(_muat())
        d[str(pair)] = {"gaya": gaya, "arah": arah, "ts": time.time(), "alasan": alasan[:160]}
        if len(d) > 400:                                           # simpan 400 terbaru
            d = dict(sorted(d.items(), key=lambda kv: kv[1].get("ts", 0))[-400:])
        REGISTRI.parent.mkdir(parents=True, exist_ok=True)
        tmp = REGISTRI.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, REGISTRI)
        _cache.update(t=time.time(), d=d)
    except Exception:                                              # noqa: BLE001
        log.debug("[GAYA] catat gagal", exc_info=True)


def gaya_pair(pair: str, bawaan: str | None = None) -> str | None:
    e = _muat().get(str(pair))
    return (e or {}).get("gaya") or bawaan


def catat_hasil_trade(pos, pnl_quote: float | None = None) -> None:
    """Satu baris hasil trade tertutup per gaya (untuk belajar gaya mana yang cocok)."""
    try:
        pair = str(getattr(pos, "pair", ""))
        gaya = getattr(pos, "gaya", None) or gaya_pair(pair)
        if not gaya:
            return
        rec = {"ts": time.time(), "pair": pair, "gaya": gaya, "arah": str(getattr(pos, "direction", "long") or "long"),
               "pnl": float(pnl_quote if pnl_quote is not None else getattr(pos, "pnl", 0) or 0), "pnl_pct": float(getattr(pos, "pnl_pct", 0) or 0), "hold_mnt": round(float(getattr(pos, "hold_minutes", 0) or 0)),
               "alasan_exit": str(getattr(pos, "exit_reason", "") or ""), "trade_id": str(getattr(pos, "id", ""))}
        HASIL.parent.mkdir(parents=True, exist_ok=True)
        with HASIL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:                                              # noqa: BLE001
        log.debug("[GAYA] catat hasil gagal", exc_info=True)


def _baca_hasil(hari: float = 30.0) -> list[dict]:
    out, t0 = [], time.time() - hari * 86400
    try:
        for ln in HASIL.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if d.get("ts", 0) >= t0:
                out.append(d)
    except OSError:
        pass
    return out


def laporan() -> dict:
    """Statistik per gaya dari trade nyata dan bayangan."""
    out: dict[str, dict] = {g: {"nyata": {"n": 0, "net": 0.0, "wr": 0.0}, "bayangan": {"n": 0, "rata": 0.0, "wr": 0.0}} for g in GAYA}
    by: dict[str, list[tuple[float, float]]] = {g: [] for g in GAYA}
    for d in _baca_hasil():
        if d.get("gaya") in by:
            by[d["gaya"]].append((float(d.get("pnl", 0)), float(d.get("pnl_pct", 0))))
    for g, v in by.items():
        if v:
            out[g]["nyata"] = {"n": len(v), "net": round(sum(x for x, _ in v), 2), "wr": round(sum(1 for x, _ in v if x > 0) / len(v), 2),
                               "rata_pct": round(sum(y for _, y in v) / len(v), 2)}
    try:
        from core.brain import v2_bayangan as vb
        bb: dict[str, list[float]] = {g: [] for g in GAYA}
        for d in vb.hasil(14):
            if d.get("gaya") in bb:
                bb[d["gaya"]].append(float(d.get("net", 0)))
        for g, v in bb.items():
            if v:
                out[g]["bayangan"] = {"n": len(v), "rata": round(sum(v) / len(v), 2), "wr": round(sum(1 for x in v if x > 0) / len(v), 2)}
    except Exception:                                              # noqa: BLE001
        pass
    return out


def perbarui_bukti() -> dict:
    """Hitung penalti per gaya (0..1) dari bukti dan simpan. Gaya dengan bukti cukup (n >= 12) dan rata-rata rugi jelas mendapat penalti."""
    lap = laporan()
    pen: dict[str, float] = {}
    for g, v in lap.items():
        sinyal = []
        if v["bayangan"]["n"] >= 12:
            sinyal.append(v["bayangan"]["rata"])
        if v["nyata"]["n"] >= 6:
            sinyal.append(v["nyata"].get("rata_pct", 0.0))                         # rata-rata hasil trade nyata (%)
        if sinyal and sum(sinyal) / len(sinyal) < -2.0:
            pen[g] = min(1.0, round(-sum(sinyal) / len(sinyal) / 6.0, 2))
    d = {"ts": time.time(), "penalti": pen, "laporan": lap}
    try:
        _berkas_bukti().write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return d


def blok_prompt() -> str:
    """Blok untuk Ketua: hasil per gaya (hanya bila ada data)."""
    lap = laporan()
    baris = []
    for g, v in lap.items():
        n, b = v["nyata"], v["bayangan"]
        if n["n"] >= 3 or b["n"] >= 8:
            baris.append(f"- {profil(g)['label']}: nyata n={n['n']} net {n['net']:+.1f} USDT menang {int(n['wr'] * 100)}% | bayangan n={b['n']} rata {b['rata']:+.1f}% menang {int(b['wr'] * 100)}%")
    if not baris:
        return ""
    return ("\nHASIL PER GAYA TRADING (pilihan gaya otomatis dari kondisi pasar; pakai sebagai kalibrasi, bukan aturan):\n" + "\n".join(baris) + "\n")


def label(gaya: str | None) -> str:
    return profil(gaya)["label"] if gaya else "-"
