"""Bukti historis (19 Okt 2026, arahan Pemilik: data entry/exit masa lalu 1-5 tahun sebagai bahan belajar & pembanding LLM).

Sumber: uji balik sinyal JARVIS GC4 (core/historis/uji_balik.py) atas candle historis di SSD pusat data -> data/brain/bukti_historis.json.
Dipakai sebagai SUMBER KEPUTUSAN tambahan (patokan awal; bukti sendiri yang baru tetap lebih berat):
  1) baris per kandidat: status GC4 pair itu sekarang (1h/4h) + statistik historis sinyal yang sama + hasil pair itu;
  2) blok ringkas untuk Ketua: sinyal mana yang historisnya lebih baik dari masuk acak, dan perbandingan exit bot vs exit GC4.
Status GC4 per pair disegarkan di thread latar tiap HISTORIS_SEGAR_MENIT (60) menit (unduh candle baru secara bertahap). Tidak melempar.
HISTORIS_MODE=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("bukti_historis")
_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("HISTORIS_BERKAS", str(_REPO / "data/brain/bukti_historis.json")))
STATUS = Path(os.environ.get("HISTORIS_STATUS", str(_REPO / "data/brain/gc4_status.json")))
_CACHE: dict = {"t": 0.0, "d": None, "st_t": 0.0, "st": None}
_SEGAR = {"jalan": False, "t": 0.0}


def aktif() -> bool:
    return os.environ.get("HISTORIS_MODE", "on").strip().lower() != "off"


def _data() -> dict:
    if _CACHE["d"] is None or time.time() - _CACHE["t"] > 600:
        try:
            _CACHE["d"] = json.loads(BERKAS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _CACHE["d"] = {}
        _CACHE["t"] = time.time()
    return _CACHE["d"] or {}


def _status() -> dict:
    if _CACHE["st"] is None or time.time() - _CACHE["st_t"] > 120:
        try:
            _CACHE["st"] = json.loads(STATUS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _CACHE["st"] = {}
        _CACHE["st_t"] = time.time()
    return _CACHE["st"] or {}


def _fmt(x: dict | None) -> str:
    if not x:
        return "?"
    return f"n={x['n']} menang {int(x['menang'] * 100)}% rata {x['rata']:+.2f}%"


# ── penyegaran status GC4 (thread latar) ──
def _segarkan() -> None:
    try:
        from core.historis import gc4, unduh
        if not unduh.HISTORIS_DIR.parent.exists():                 # SSD tidak terpasang: jangan membuat folder palsu di /Volumes
            return
        kunci = unduh.HISTORIS_DIR / "unduh.lock"
        if kunci.exists() and time.time() - kunci.stat().st_mtime < 7200:
            return                                                 # unduhan besar sedang berjalan: jangan menulis berkas yang sama
        out = {"ts": time.time(), "pair": {}}
        for sym in unduh.semesta():
            st = {}
            for tf in ("1h", "4h"):
                if unduh.unduh(sym, tf, 0.02) < 0:                 # tambah candle terbaru saja
                    continue
                rows = unduh.baca(sym, tf)[-400:]
                if len(rows) < 250:
                    continue
                df = gc4.hitung(gc4.dari_klines(rows))
                n = len(df)
                for arah in ("long", "short"):
                    idx = [i for i in range(n - 3, n) if bool(df[f"{arah}_sinyal"].iloc[i])]
                    ex = [i for i in range(n - 3, n) if bool(df[f"{arah}_exit"].iloc[i])]
                    if idx:
                        i = idx[-1]
                        st[f"{tf}|{arah}"] = {"grade": str(df[f"{arah}_grade"].iloc[i]), "jenis": str(df[f"{arah}_jenis"].iloc[i]),
                                              "konfirmasi": int(df[f"{arah}_konfirmasi"].iloc[i]), "candle_lalu": n - 1 - i}
                    if ex:
                        st[f"{tf}|{arah}|exit"] = n - 1 - ex[-1]
                x = df.iloc[-1]
                st[f"{tf}|sar"] = "hijau" if x["close"] > x["psar"] else "merah"
            if st:
                out["pair"][sym.replace("USDT", "/USDT")] = st
        tmp = STATUS.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, STATUS)
        _CACHE["st"] = None
        log.info("[HISTORIS] status GC4 disegarkan: %d pair", len(out["pair"]))
    except Exception:                                              # noqa: BLE001
        log.warning("[HISTORIS] penyegaran gagal", exc_info=True)
    finally:
        _SEGAR["jalan"] = False


def segarkan_jika_perlu() -> None:
    if not aktif() or _SEGAR["jalan"]:
        return
    try:
        umur = time.time() - STATUS.stat().st_mtime
    except OSError:
        umur = 1e9
    if umur < float(os.environ.get("HISTORIS_SEGAR_MENIT", "60") or 60) * 60 or time.time() - _SEGAR["t"] < 600:
        return
    _SEGAR.update(jalan=True, t=time.time())
    threading.Thread(target=_segarkan, name="historis_segar", daemon=True).start()


def _sken(nama: str | None, arah: str) -> str:
    """Statistik historis 5 tahun untuk skenario bot (uji_skenario) dibanding masuk acak searah."""
    h = ((_data().get("skenario") or {}).get("hasil") or {})
    a, b = h.get(f"intraday|{nama}"), h.get(f"swing|{nama}")
    if not (a and b):
        return ""
    ra, rb = h.get(f"intraday|acak|{arah}"), h.get(f"swing|acak|{arah}")
    return (f"skenario {nama} historis 5 th: intraday {a['rata']:+.2f}% / swing {b['rata']:+.2f}% (n={a['n']})"
            + (f" vs acak {ra['rata']:+.2f}% / {rb['rata']:+.2f}%" if ra and rb else ""))


# ── teks untuk prompt ──
def teks_kandidat(s: dict) -> str:
    """Satu baris per kandidat: sinyal GC4 pair itu (<= 2 candle lalu) + statistik historis sinyal sejenis + hasil pair itu."""
    if not aktif():
        return ""
    d, st = _data(), (_status().get("pair") or {}).get(str(s.get("pair")), {})
    if not d:
        return ""
    arah = "short" if str(s.get("arah") or "").lower() == "short" else "long"
    eb, acak = d.get("exit_bot") or {}, d.get("dasar_acak") or {}
    bag = []
    sk_t = _sken(s.get("skenario"), arah)
    if sk_t:
        bag.append(sk_t)
    for tf in ("4h", "1h"):
        g = st.get(f"{tf}|{arah}")
        if g and g["candle_lalu"] <= 2:
            h = eb.get(f"{tf}|{arah}|{g['grade']}")
            a = acak.get(f"{tf}|{arah}")
            pp = (d.get("per_pair") or {}).get(f"{str(s.get('pair')).replace('/', '')}|{tf}|{arah}")
            bag.append(f"GC4 {tf} {g['grade']} {arah} ({g['jenis']}, {g['konfirmasi']}/5, {g['candle_lalu']} candle lalu): historis {_fmt(h)}"
                       + (f" vs masuk acak {a['rata']:+.2f}%" if a else "") + (f"; pair ini {_fmt(pp)}" if pp else ""))
        lawan = "short" if arah == "long" else "long"
        if st.get(f"{tf}|{lawan}") and st[f"{tf}|{lawan}"]["candle_lalu"] <= 2:
            bag.append(f"GC4 {tf}: sinyal {lawan.upper()} baru muncul (arah LAWAN)")
    sar = st.get("4h|sar")
    if sar and ((arah == "long" and sar == "merah") or (arah == "short" and sar == "hijau")):
        bag.append(f"SAR 4h {sar} (melawan arah)")
    return ("HISTORIS: " + " | ".join(bag)) if bag else ""


def blok_ketua() -> str:
    """Ringkas untuk Ketua (sekitar 5 baris)."""
    if not aktif():
        return ""
    d = _data()
    eb, acak, eg = d.get("exit_bot") or {}, d.get("dasar_acak") or {}, d.get("exit_gc4") or {}
    if not eb:
        return ""
    th = ""
    try:
        r = d.get("rentang") or {}
        th = f"{time.strftime('%b %Y', time.localtime(r['mulai']))}–{time.strftime('%b %Y', time.localtime(r['akhir']))}, "
    except Exception:                                              # noqa: BLE001
        pass
    L = [f"\nBUKTI HISTORIS (uji balik sinyal JARVIS GC4, {th}{d.get('n_pair', '?')} pair, biaya {d.get('biaya_pct', 0.21)}%; patokan awal — bukti sendiri yang baru lebih berat):"]
    for tf in ("4h", "1h", "1d"):
        bag = []
        for arah in ("long", "short"):
            x, a, g = eb.get(f"{tf}|{arah}|semua"), acak.get(f"{tf}|{arah}"), eg.get(f"{tf}|{arah}|semua")
            if x:
                bag.append(f"{arah} {x['rata']:+.2f}% (menang {int(x['menang'] * 100)}%, n={x['n']}" + (f"; masuk acak {a['rata']:+.2f}%" if a else "")
                           + (f"; bila keluar saat SAR/Stoch GC4 berbalik {g['rata']:+.2f}%" if g else "") + ")")
        if bag:
            L.append(f"- {tf}: " + "; ".join(bag))
    terbaik = sorted(((k, v) for k, v in eb.items() if v["n"] >= 150 and k.count("|") >= 3), key=lambda kv: -kv[1]["rata"])
    if terbaik:
        L.append("- kondisi terbaik: " + "; ".join(f"{k} {_fmt(v)}" for k, v in terbaik[:3]))
        L.append("- kondisi terburuk: " + "; ".join(f"{k} {_fmt(v)}" for k, v in terbaik[-3:][::-1]))
    hs = ((d.get("skenario") or {}).get("hasil") or {})
    if hs:
        L.append("- skenario bot (5 th, exit bot, intraday/swing): " + "; ".join(
            f"{n} {hs[f'intraday|{n}']['rata']:+.2f}/{hs[f'swing|{n}']['rata']:+.2f}%" for n in ("SHORT_LANJUT", "LONG_LANJUT", "SHORT_BALIK", "LONG_PANTUL")
            if f"intraday|{n}" in hs and f"swing|{n}" in hs)
            + (f" | masuk acak long {hs['intraday|acak|long']['rata']:+.2f}/{hs['swing|acak|long']['rata']:+.2f}%, short {hs['intraday|acak|short']['rata']:+.2f}/{hs['swing|acak|short']['rata']:+.2f}%"
               if "intraday|acak|long" in hs and "swing|acak|short" in hs else "")
            + ". Kekuatan skor skenario tidak menambah hasil; swing lebih baik dari intraday untuk short.")
    L.append("Pakai sebagai pembanding: sinyal yang historisnya kalah dari masuk acak bukan alasan masuk; baris HISTORIS per kandidat menunjukkan sinyal GC4 pair itu sekarang.\n")
    return "\n".join(L)
