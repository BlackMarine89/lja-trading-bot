"""Shadow trade Jev (7 Nov 2026, Pemilik: "saya ingin jev 100% trading ... ubah kondisi yang di atur bot").

Portofolio bayangan tanpa order yang tidak memakai syarat bot: tanpa saringan kandidat, gerbang entry, SL, TP, batas slot, atau jeda pair.
  scan  : tiap JEV_SHADOW_SCAN_S, JEV_SHADOW_SEMESTA pair USDT perpetual teramai di Bybit dinilai Jev untuk long dan short, memakai data bursa langsung.
  entry : arah bernilai tertinggi dibuka bila nilainya >= 0,50 (JEV_SHADOW_MIN_ENTRY), yaitu saat Jev menjawab "ya".
  porsi : jawaban score Jev pada skala 3-12%. Jev gagal menjawab berarti tidak ada trade; tidak ada nilai pengganti dari Python.
  exit  : hanya Jev, ditanya tiap JEV_SHADOW_TINJAU_S, ditutup bila nilainya >= 0,50 (JEV_SHADOW_MIN_EXIT).
Yang tetap bukan keputusan Jev: daftar pair teramai (agar kuota terkendali), skala porsi, biaya 0,21%, dan total posisi tidak melebihi equity (tanpa leverage).
Mesin ini berjalan sebagai utas di proses dashboard dan tidak mengirim order, sehingga bot utama dan setelannya tidak berubah.
Hasil: jev_shadow_state.json dan jev_shadow_trades.jsonl. JEV_SHADOW=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request

from core.brain import jev as _jev
from core.brain.jev_evaluasi import BIAYA
from core.exchange import wilayah

log = logging.getLogger("jev_shadow")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIR = os.path.join(_REPO, "data", "brain")
_KUNCI = threading.RLock()
_MULAI = {"sudah": False}
_ENV_JEV = {"JEV_API_KEY", "JEV_MODEL", "JEV_TIMEOUT_S", "JEV_JEDA_S", "JEV_RAPOR_MIN_N"}


def _f(nama: str, bawaan: float) -> float:
    return _jev._f(nama, bawaan)


def setelan() -> dict:
    return {"min_entry": _f("JEV_SHADOW_MIN_ENTRY", 0.50), "min_exit": _f("JEV_SHADOW_MIN_EXIT", 0.50), "modal": _f("JEV_SHADOW_MODAL", 1000.0),
            "semesta": int(_f("JEV_SHADOW_SEMESTA", 25)), "scan_s": _f("JEV_SHADOW_SCAN_S", 900), "tinjau_s": _f("JEV_SHADOW_TINJAU_S", 900)}


def _muat_env() -> None:
    """Dashboard tidak memuat .env bot. Hanya nama Jev yang dibaca, dan nilainya tidak pernah ditulis ke log."""
    try:
        with open(os.path.join(_REPO, ".env"), encoding="utf-8") as f:
            for b in f:
                k, _, v = b.strip().partition("=")
                if (k in _ENV_JEV or k.startswith("JEV_SHADOW")) and v:
                    os.environ.setdefault(k, v.strip().strip("\"'"))
    except OSError:
        log.warning("[JEV_SHADOW] .env tidak terbaca")


def _ambil(url: str) -> dict:
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "jarvis-bot"}), timeout=15))


def _pasar_bursa() -> dict[str, dict]:
    hasil = {}
    for x in _ambil(wilayah.rest("/v5/market/tickers?category=linear"))["result"]["list"]:
        if x.get("symbol", "").endswith("USDT") and x.get("lastPrice"):
            hasil[x["symbol"]] = {"harga": float(x["lastPrice"]), "ramai": float(x.get("turnover24h") or 0), "chg24": float(x.get("price24hPcnt") or 0) * 100,
                                  "funding": float(x.get("fundingRate") or 0) * 100}
    return hasil


def hitung_teknikal(c: list[list[float]]) -> str:
    """c = candle 1 jam [high, low, close, volume], terlama lebih dulu."""
    if len(c) < 26:
        return "teknikal: tidak tersedia"
    tutup = [x[2] for x in c]
    naik = turun = 0.0
    for a, b in zip(tutup[-15:-1], tutup[-14:]):
        naik, turun = naik + max(b - a, 0), turun + max(a - b, 0)
    rsi = 100 - 100 / (1 + naik / turun) if turun else 100.0
    atr = sum(max(x[0] - x[1], abs(x[0] - p), abs(x[1] - p)) for x, p in zip(c[-14:], tutup[-15:-1])) / 14 / tutup[-1] * 100
    vol = c[-1][3] / (sum(x[3] for x in c[-25:-1]) / 24 or 1)
    return f"1j={(tutup[-1] / tutup[-2] - 1) * 100:+.2f}% 4j={(tutup[-1] / tutup[-5] - 1) * 100:+.2f}% RSI14={rsi:.0f} ATR={atr:.2f}% vol_ratio={vol:.1f}x"


def _teknikal_bursa(simbol: str) -> str:
    try:
        r = _ambil(wilayah.rest(f"/v5/market/kline?category=linear&symbol={simbol}&interval=60&limit=30"))["result"]["list"]
        return hitung_teknikal([[float(x[2]), float(x[3]), float(x[4]), float(x[5])] for x in reversed(r)])
    except Exception:                                                  # noqa: BLE001
        return "teknikal: tidak tersedia"


def _simbol(pair) -> str:
    return str(pair).replace("/", "")


def _pnl_pct(p: dict, harga: float) -> float:
    return (harga / p["masuk"] - 1) * 100 * (-1 if p["arah"] == "short" else 1) - BIAYA


def _baca_state(d: str, sekarang: float) -> dict:
    try:
        with open(os.path.join(d, "jev_shadow_state.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        pass
    return {"mulai": sekarang, "realized": 0.0, "buka": [], "ts": sekarang, "galat": "", "jev_gagal": 0, "scan_ts": 0.0, "scan_terakhir": [],
            "hitung": {"scan": 0, "dinilai": 0, "setuju": 0, "dibuka": 0, "lewat_modal": 0}}


def _tulis_state(d: str, st: dict) -> None:
    p = os.path.join(d, "jev_shadow_state.json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def _tutup(d: str, st: dict, p: dict, harga: float, alasan: str, sekarang: float, jev_tutup: float | None = None) -> None:
    pct = _pnl_pct(p, harga)
    usd = p["notional"] * pct / 100
    st["realized"] = st["realized"] + usd
    st["buka"].remove(p)
    with open(os.path.join(d, "jev_shadow_trades.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"pair": p["pair"], "arah": p["arah"], "ts_buka": p["ts"], "ts_tutup": round(sekarang, 1), "masuk": p["masuk"], "keluar": harga, "porsi": p["porsi"],
                            "notional": round(p["notional"], 2), "pnl_pct": round(pct, 3), "pnl_usd": round(usd, 3), "alasan": alasan, "jev_masuk": p["jev"], "jev_tutup": jev_tutup,
                            "hold_min": round((sekarang - p["ts"]) / 60, 1)}, ensure_ascii=False) + "\n")


def _baris_posisi(p: dict, teknikal, sekarang: float) -> str:
    return (f"- {p['arah'].upper()} {p['pair']} masuk={p['masuk']:.6g} kini={p['harga']:.6g} PnL setelah biaya={_pnl_pct(p, p['harga']):+.2f}% "
            f"umur={(sekarang - p['ts']) / 60:.0f} mnt {teknikal(_simbol(p['pair']))}")


def _tinjau_exit(d: str, st: dict, cfg: dict, tanya, teknikal, sekarang: float) -> None:
    daftar = [p for p in st["buka"] if sekarang - p["tinjau_ts"] >= cfg["tinjau_s"]]
    if not daftar:
        return
    q = {f"tutup_{i}": {"type": "noul", "instructions": f"Posisi {p['arah'].upper()} {p['pair']} sebaiknya DITUTUP sekarang, baik untuk mengunci untung maupun memotong rugi, menurut data pada state."}
         for i, p in enumerate(daftar)}
    jawab = tanya("POSISI TERBUKA (portofolio bayangan tanpa SL dan TP, keputusan keluar sepenuhnya di tanganmu):\n" + "\n".join(_baris_posisi(p, teknikal, sekarang) for p in daftar) + _jev._rapor(), q)
    if not jawab:
        st["jev_gagal"] += 1
        return
    for i, p in enumerate(daftar):
        n = _jev._nilai(jawab, f"tutup_{i}", "noul")
        if n is None:
            continue
        p["tinjau_ts"], p["jev_tutup"] = sekarang, round(n, 3)
        if n >= cfg["min_exit"]:
            _tutup(d, st, p, p["harga"], "Jev menutup", sekarang, round(n, 3))


def _semesta(pasar: dict, cfg: dict, dipegang: set) -> list[str]:
    urut = sorted(pasar, key=lambda s: -pasar[s]["ramai"])[:cfg["semesta"]]
    return [s for s in urut if s not in dipegang]


def _scan_entry(st: dict, cfg: dict, pasar: dict, tanya, teknikal, sekarang: float) -> None:
    if sekarang - st.get("scan_ts", 0) < cfg["scan_s"]:
        return
    st["scan_ts"] = sekarang                                           # gagal: dicoba lagi pada jadwal berikutnya, agar kuota dan bursa tidak dibanjiri
    simbol = _semesta(pasar, cfg, {_simbol(p["pair"]) for p in st["buka"]})
    if not simbol:
        return
    baris = [f"- {s[:-4]}/USDT harga={pasar[s]['harga']:.6g} 24j={pasar[s]['chg24']:+.2f}% funding={pasar[s]['funding']:+.4f}% {teknikal(s)}" for s in simbol]
    q = {}
    for i, s in enumerate(simbol):
        for arah in ("long", "short"):
            q[f"{arah}_{i}"] = {"type": "noul", "instructions": f"ENTRY {arah.upper()} {s[:-4]}/USDT sebaiknya dibuka sekarang menurut data pada state, setelah biaya bolak-balik {BIAYA}%."}
    jawab = tanya("PASAR SAAT INI (portofolio bayangan tanpa SL dan TP, keputusan sepenuhnya di tanganmu):\n" + "\n".join(baris) + _jev._rapor(), q)
    if not jawab:
        st["jev_gagal"] += 1
        return
    hit, nilai = st["hitung"], []
    hit["scan"] += 1
    for i, s in enumerate(simbol):
        nl, ns = _jev._nilai(jawab, f"long_{i}", "noul"), _jev._nilai(jawab, f"short_{i}", "noul")
        if nl is None or ns is None:
            continue
        hit["dinilai"] += 1
        arah, n = ("long", nl) if nl >= ns else ("short", ns)
        nilai.append({"pair": s[:-4] + "/USDT", "arah": arah, "jev": round(n, 3), "px": pasar[s]["harga"]})
    nilai.sort(key=lambda x: -x["jev"])
    st["scan_terakhir"] = [{"pair": x["pair"], "arah": x["arah"], "jev": x["jev"]} for x in nilai[:8]]
    calon = [x for x in nilai if x["jev"] >= cfg["min_entry"]]
    hit["setuju"] += len(calon)
    if not calon:
        return
    q = {k: v for k, v in _jev.susun_pertanyaan(calon, []).items() if k.startswith("porsi_")}
    jawab = tanya("KANDIDAT YANG BARU KAMU SETUJUI (portofolio bayangan):\n" + "\n".join(baris) + _jev._rapor(), q)
    if not jawab:
        st["jev_gagal"] += 1
        return
    equity = cfg["modal"] + st["realized"]
    terpakai = sum(p["notional"] for p in st["buka"])
    for i, c in enumerate(calon):
        s = _jev._nilai(jawab, f"porsi_{i}", "score")
        if s is None:
            continue
        porsi = _jev._PORSI[0] + max(0.0, min(1.0, s)) * (_jev._PORSI[-1] - _jev._PORSI[0])
        notional = equity * porsi
        if terpakai + notional > equity:                               # tanpa leverage: total posisi tidak melebihi equity
            hit["lewat_modal"] += 1
            continue
        terpakai += notional
        st["buka"].append({"pair": c["pair"], "arah": c["arah"], "ts": round(sekarang, 1), "masuk": c["px"], "harga": c["px"], "porsi": round(porsi, 3), "notional": notional,
                           "jev": c["jev"], "jev_tutup": None, "tinjau_ts": sekarang})
        hit["dibuka"] += 1


def langkah(direktori: str | None = None, tanya=None, pasar=None, teknikal=None, sekarang: float | None = None) -> dict:
    """Satu putaran: perbarui harga -> tinjauan exit Jev -> scan entry Jev. Data bursa gagal: putaran dilewati, posisi tetap."""
    d, now, cfg = direktori or _DIR, sekarang or time.time(), setelan()
    tanya, pasar, teknikal = tanya or _jev.tanya, pasar or _pasar_bursa, teknikal or _teknikal_bursa
    with _KUNCI:
        st = _baca_state(d, now)
        try:
            data = pasar()
            for p in st["buka"]:
                h = data.get(_simbol(p["pair"]))
                if h:
                    p["harga"] = h["harga"]
            _tinjau_exit(d, st, cfg, tanya, teknikal, now)
            _scan_entry(st, cfg, data, tanya, teknikal, now)
            st["galat"] = ""
        except Exception as e:                                         # noqa: BLE001
            st["galat"] = type(e).__name__
            log.warning("[JEV_SHADOW] putaran gagal: %s", type(e).__name__)
        st["ts"] = now
        _tulis_state(d, st)
        return st


def mulai_latar(jeda_s: float = 60) -> bool:
    """Dipanggil sekali saat dashboard menyala. Tanpa kunci Jev atau JEV_SHADOW=off: tidak berjalan."""
    if _MULAI["sudah"]:
        return False
    _muat_env()
    if os.environ.get("JEV_SHADOW", "on").strip().lower() in ("off", "0", "false") or not _jev.aktif():
        return False
    _MULAI["sudah"] = True

    def jalan():
        while True:
            try:
                langkah()
            except Exception:                                          # noqa: BLE001
                log.warning("[JEV_SHADOW] putaran gagal", exc_info=True)
            time.sleep(jeda_s)
    threading.Thread(target=jalan, name="jev_shadow", daemon=True).start()
    return True


def _ringkas(tr: list[dict]) -> dict:
    v = [float(t["pnl_usd"]) for t in tr]
    untung, rugi = sum(x for x in v if x > 0), -sum(x for x in v if x < 0)
    return {"n": len(v), "pnl": round(sum(v), 2), "menang_pct": round(100 * sum(x > 0 for x in v) / len(v)) if v else None,
            "rata_pct": round(sum(float(t["pnl_pct"]) for t in tr) / len(tr), 3) if tr else None, "pf": round(untung / rugi, 2) if rugi else None}


def laporan(direktori: str | None = None, pembanding: bool = True) -> dict:
    """Isi tab dashboard. Hanya membaca berkas, tanpa panggilan jaringan."""
    d, cfg = direktori or _DIR, setelan()
    try:
        with open(os.path.join(d, "jev_shadow_state.json"), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return {"ok": False, "error": "Mesin shadow belum berjalan", "setelan": cfg}
    tr = []
    try:
        with open(os.path.join(d, "jev_shadow_trades.jsonl"), errors="replace") as f:
            for b in f:
                try:
                    tr.append(json.loads(b))
                except ValueError:
                    pass
    except OSError:
        pass
    buka = [dict(p, pnl_pct=round(_pnl_pct(p, p["harga"]), 3), pnl_usd=round(p["notional"] * _pnl_pct(p, p["harga"]) / 100, 3)) for p in st["buka"]]
    mengambang = sum(p["pnl_usd"] for p in buka)
    equity, kurva, alasan = cfg["modal"], [{"ts": st["mulai"], "equity": cfg["modal"]}], {}
    for t in tr:
        equity += float(t["pnl_usd"])
        kurva.append({"ts": t["ts_tutup"], "equity": round(equity, 2)})
        alasan.setdefault(t["alasan"], []).append(t)
    out = {"ok": True, "setelan": cfg, "mulai": st["mulai"], "ts": st["ts"], "galat": st.get("galat", ""), "jev_gagal": st.get("jev_gagal", 0), "model": _jev.model(), "hitung": st["hitung"], "scan_terakhir": st.get("scan_terakhir", []),
           "equity": round(equity + mengambang, 2), "mengambang": round(mengambang, 2), "semua": _ringkas(tr), "kurva": kurva[-500:],
           "per_arah": {a: _ringkas([t for t in tr if t["arah"] == a]) for a in ("long", "short")}, "per_alasan": {k: _ringkas(v) for k, v in alasan.items()},
           "buka": sorted(buka, key=lambda p: -p["ts"]), "riwayat": tr[-100:][::-1], "pembanding": None}
    if pembanding:
        try:
            from core.brain import bot_cermin as _bc
            a = _bc.laporan(float(st["mulai"]))
            if a.get("ok") and a.get("equity_awal"):
                out["pembanding"] = {"n": a["asli"].get("n"), "pnl": a["asli"].get("pnl"), "pnl_pct": round(100 * float(a["asli"].get("pnl") or 0) / float(a["equity_awal"]), 2)}
        except Exception:                                              # noqa: BLE001
            log.debug("[JEV_SHADOW] pembanding gagal", exc_info=True)
    return out
