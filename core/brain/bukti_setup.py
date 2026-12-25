"""Bukti setup sendiri (18 Okt 2026, permintaan Pemilik: memori bot "tidak hanya mengingat tapi menjadi sumber keputusan bot").

Dari simulasi bayangan (kandidat yang dinilai, 7 hari) + trade nyata sejak reset, hitung hasil per SETUP:
  (arah, skenario), (arah, pola candle utama), (arah, gaya)
lalu skor yang disusutkan ke nol bila sampel kecil (empirical Bayes: skor = rata * n / (n + K)).

Dipakai sebagai SUMBER KEPUTUSAN:
  1) baris tiap kandidat di prompt analis/penantang/juri/Ketua: "BUKTI SENDIRI ..." (analis & juri melihat apakah setup ini terbukti menang/kalah);
  2) trade belajar & mufakat: skor juri disesuaikan dengan bukti setup (setup terbukti menang didahulukan, terbukti kalah dihindari);
  3) blok ringkas untuk Ketua: setup terbaik/terburuk + efisiensi exit dari kurva belajar.
Cache 10 menit; tidak melempar.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_CACHE: dict = {"t": 0.0, "d": None}
K_SUSUT = 15.0


def _bobot(ts) -> float:
    """Bobot kebaruan (18 Okt 2026, ide FinMem): kejadian berumur BUKTI_PARUH_HARI (bawaan 3) hari berbobot separuh.
    Bot lebih cepat menyesuaikan saat watak pasar berubah, tanpa melupakan pola lama sepenuhnya."""
    try:
        umur = max(0.0, (time.time() - float(ts)) / 86400.0)
    except (TypeError, ValueError):
        return 0.5
    return 0.5 ** (umur / max(0.25, float(os.environ.get("BUKTI_PARUH_HARI", "3") or 3)))


def _f(v, d=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _kunci(arah: str, f: dict, gaya) -> list[tuple[str, str, str]]:
    out = []
    if f.get("skenario"):
        out.append(("skenario", arah, str(f["skenario"])))
    pola = f.get("pola") or (f.get("skenario_fitur") or {}).get("pola_utama")
    if pola and pola != "tidak_ada":
        out.append(("pola", arah, str(pola)))
    if gaya:
        out.append(("gaya", arah, str(gaya)))
    return out


def hitung(hari: float = 7.0) -> dict:
    """{(jenis|arah|nilai): {n, rata, menang, skor}}"""
    if _CACHE["d"] is not None and time.time() - _CACHE["t"] < 600:
        return _CACHE["d"]
    acc: dict[str, list[float]] = {}
    try:
        from core.brain import v2_bayangan as _vb
        for r in _vb.hasil(hari):
            f = r.get("fitur") or {}
            arah = str(r.get("arah") or f.get("arah") or "long")
            w = _bobot(r.get("ts"))
            for k in _kunci(arah, f, r.get("gaya") or f.get("gaya")):
                acc.setdefault("|".join(k), []).append((_f(r.get("net")), w))
    except Exception:                                              # noqa: BLE001
        pass
    # trade belajar (hasil nyata dengan fitur) dihitung ganda bobotnya: eksekusi sungguhan
    try:
        from core.brain import trade_belajar as _tb
        for r in _tb.hasil_bersama():                     # 29 Okt 2026: + trade belajar bot lain
            if r.get("jenis") != "hasil":
                continue
            f = r.get("fitur") or {}
            w = 2.0 * _bobot(r.get("ts"))                           # eksekusi sungguhan: bobot ganda
            for k in _kunci(str(f.get("arah") or "long"), f, f.get("gaya")):
                acc.setdefault("|".join(k), []).append((_f(r.get("pnl_pct")), w))
    except Exception:                                              # noqa: BLE001
        pass
    d = {}
    for k, v in acc.items():
        n = len(v)
        sw = sum(w for _, w in v) or 1e-9
        rata = sum(x * w for x, w in v) / sw                       # rata tertimbang kebaruan
        menang = sum(w for x, w in v if x > 0) / sw
        d[k] = {"n": n, "n_efektif": round(sw, 1), "rata": round(rata, 2), "menang": round(menang, 2), "skor": round(rata * sw / (sw + K_SUSUT), 2)}
    _CACHE.update(t=time.time(), d=d)
    return d


def untuk_kandidat(s: dict, gaya=None) -> dict:
    """Bukti untuk satu kandidat: daftar setup yang cocok + skor gabungan (rata skor tersusut)."""
    d = hitung()
    arah = "short" if str(s.get("arah") or "").lower() == "short" else "long"
    cocok = []
    for k in _kunci(arah, s, gaya or s.get("gaya")):
        v = d.get("|".join(k))
        if v and v["n"] >= 8 and v.get("n_efektif", v["n"]) >= 4:
            cocok.append((k, v))
    skor = round(sum(v["skor"] for _, v in cocok) / len(cocok), 2) if cocok else 0.0
    return {"cocok": cocok, "skor": skor}


def teks(s: dict, gaya=None) -> str:
    b = untuk_kandidat(s, gaya)
    if not b["cocok"]:
        return ""
    bag = [f"{k[0]} {k[2]} {k[1]}: n={v['n']} rata {v['rata']:+.2f}% menang {int(v['menang'] * 100)}%" for k, v in b["cocok"]]
    label = "TERBUKTI MENANG" if b["skor"] >= 0.3 else ("TERBUKTI KALAH" if b["skor"] <= -0.5 else "campur")
    return f"BUKTI SENDIRI ({label}, skor {b['skor']:+.2f}): " + "; ".join(bag)


def penyesuaian_juri(s: dict, gaya=None) -> float:
    """Poin juri tambahan dari bukti setup (dibatasi +-15): setup terbukti menang naik, terbukti kalah turun."""
    sk = untuk_kandidat(s, gaya)["skor"]
    return max(-15.0, min(15.0, sk * float(os.environ.get("BUKTI_POIN_PER_PCT", "6") or 6)))


def blok_ketua() -> str:
    """Ringkas untuk Ketua: setup terbaik & terburuk (n >= 15) + efisiensi exit (kurva belajar)."""
    d = hitung()
    rows = sorted(((k, v) for k, v in d.items() if v["n"] >= 15 and v.get("n_efektif", 99) >= 6 and k.startswith("skenario|")), key=lambda kv: -kv[1]["skor"])
    L = []
    if rows:
        f = lambda kv: f"{kv[0].split('|')[2]} {kv[0].split('|')[1]} (n={kv[1]['n']}, rata {kv[1]['rata']:+.2f}%, menang {int(kv[1]['menang'] * 100)}%)"
        L.append("- setup terbaik: " + "; ".join(f(x) for x in rows[:3]))
        L.append("- setup terburuk: " + "; ".join(f(x) for x in rows[-3:][::-1]))
    try:
        kb = json.loads((_REPO / "data/brain/kurva_belajar.json").read_text(encoding="utf-8"))
        ef = (kb.get("efisiensi_exit") or {})
        if ef.get("n"):
            L.append(f"- efisiensi exit (untung terealisasi / puncak, n={ef['n']}): {int(_f(ef.get('rata')) * 100)}% — "
                     + ("posisi yang pernah untung menyerahkan untungnya; jangan HOLD posisi hijau yang mulai berbalik tanpa bukti" if _f(ef.get("rata")) < 0.3 else "cukup baik"))
        if kb.get("ekspektasi_10_terakhir") is not None:
            L.append(f"- ekspektasi 10 trade terakhir: {kb['ekspektasi_10_terakhir']:+.2f}%/trade")
    except Exception:                                              # noqa: BLE001
        pass
    if not L:
        return ""
    return ("\nBUKTI SENDIRI (hasil setup dari simulasi & trade nyata 7 hari; SUMBER KEPUTUSAN — utamakan setup terbukti menang, hindari yang terbukti kalah):\n"
            + "\n".join(L) + "\n")


# ═══ KUALITAS ENTRY RELATIF (21 Okt 2026, Pemilik: "perbaiki kualitas entry, tapi jangan sampai bot tidak trading") ═══
# Skor bukti lama ABSOLUT: di simulasi bayangan semua setup negatif -> semua kandidat dihukum sama, pembeda hilang. Di sini skor RELATIF terhadap
# rata-rata arahnya (rata-rata penyesuaian ~0 -> jumlah trade tidak turun; kandidat diurutkan ulang). Fitur dipilih dari uji LUAR SAMPEL 30 hari
# (latih 40/50/60%, uji sisanya): gerak 24 jam + RSI + gaya memisahkan sepertiga atas vs bawah di KEDUA arah pada ketiga pembagian
# (long +0,30..+0,62 poin%, short +0,79..+2,37). Pola utama: masuk MELAWAN gerakan yang sudah terjadi lebih baik daripada mengejarnya
# (long setelah anjlok +, long setelah melonjak -, short setelah anjlok -). Diterapkan ke skor juri SEMUA kandidat (maks +-KUALITAS_POIN_MAKS).
_CACHE_K: dict = {"t": 0.0, "d": None}


def _kunci_kualitas(arah: str, f: dict, gaya) -> list[tuple[str, str, str]]:
    """22 Okt 2026: fitur dipilih ulang dengan LABEL EXIT NYATA (trailing + pembatal tesis, core/brain/label_exit_nyata), uji luar sampel 4
    pembagian (latih 40/50/60/70%): sepertiga atas - bawah long +0,10..+0,47, short +0,38..+0,79 poin% (fitur lama gerak24/RSI/gaya: -0,68..+0,29).
    Long: keselarasan multi-TF, ATR 1 jam, net RR, gaya. Short: volume relatif, net RR, jam WIB, efisiensi tren 4 jam."""
    out = []

    def _n(k):
        v = f.get(k)
        return float(v) if isinstance(v, (int, float)) else None
    if arah == "long":
        if f.get("selaras") is not None:
            out.append(("selaras", arah, str(f.get("selaras"))))
        x = _n("atr_pct")
        if x is not None:
            out.append(("atr", arah, "rendah" if x <= 0.9 else "sedang" if x <= 1.6 else "tinggi"))
        x = _n("net_rr")
        if x is not None:
            out.append(("net_rr", arah, "<0.6" if x < 0.6 else "0.6-1.2" if x < 1.2 else ">1.2"))
        g = gaya or f.get("gaya")
        if g:
            out.append(("gaya", arah, str(g)))
    else:
        x = _n("vol_ratio")
        if x is not None:
            out.append(("vol", arah, "sepi" if x < 0.85 else "ramai"))
        x = _n("net_rr")
        if x is not None:
            out.append(("net_rr", arah, "<0.8" if x < 0.8 else ">=0.8"))
        x = _n("jam_wib")
        if x is not None:
            out.append(("jam", arah, "00-05" if x < 5 else "05-12" if x < 12 else "12-18" if x < 18 else "18-24"))
        x = _n("efisiensi")
        if x is not None:
            out.append(("efisiensi", arah, "rendah" if x < 0.14 else "sedang" if x < 0.3 else "tinggi"))
    return out


def hitung_kualitas(hari: float = 30.0) -> dict:
    """{(jenis|arah|nilai): {n, relatif, skor}} — rata hasil relatif terhadap rata arah, disusutkan (n/(n+K)). Cache 10 menit."""
    if _CACHE_K["d"] is not None and time.time() - _CACHE_K["t"] < 600:
        return _CACHE_K["d"]
    sampel: list[tuple[str, dict, float, float]] = []
    try:
        from core.brain import aturan_belajar as _ab
        _sb = []
        if os.environ.get("KUALITAS_LABEL", "exit_nyata").strip().lower() == "exit_nyata":
            from core.brain import label_exit_nyata as _lxn          # 22 Okt 2026: hasil dengan aturan exit nyata
            _sb = _lxn.sampel(hari)
        if len(_sb) < 300:
            _sb = _ab.sampel_bayangan(hari)                          # cadangan: label lama
        for s in _sb:
            if s.get("net") is not None:
                f = dict(s.get("fitur") or {})
                sampel.append((str(s.get("arah") or "long"), f, _f(s.get("net")), 1.0))
    except Exception:                                              # noqa: BLE001
        pass
    try:                                                           # trade belajar nyata: bobot ganda
        from core.brain import trade_belajar as _tb
        for r in _tb.hasil_bersama():                     # 29 Okt 2026: + trade belajar bot lain
            if r.get("jenis") == "hasil":
                f = r.get("fitur") or {}
                sampel.append((str(f.get("arah") or "long"), f, _f(r.get("pnl_pct")), 2.0))
    except Exception:                                              # noqa: BLE001
        pass
    rata_arah = {}
    for a in ("long", "short"):
        v = [(x, w) for ar, _, x, w in sampel if ar == a]
        rata_arah[a] = sum(x * w for x, w in v) / (sum(w for _, w in v) or 1e-9) if v else 0.0
    acc: dict[str, list[tuple[float, float]]] = {}
    for a, f, x, w in sampel:
        for k in _kunci_kualitas(a, f, f.get("gaya")):
            acc.setdefault("|".join(k), []).append((x - rata_arah.get(a, 0.0), w))
    d = {}
    for k, v in acc.items():
        sw = sum(w for _, w in v)
        if len(v) < 8:
            continue
        rel = sum(x * w for x, w in v) / sw
        d[k] = {"n": len(v), "relatif": round(rel, 2), "skor": round(rel * sw / (sw + K_SUSUT), 3)}
    _CACHE_K.update(t=time.time(), d=d)
    return d


def skor_kualitas(s: dict, gaya=None) -> dict:
    d = hitung_kualitas()
    arah = "short" if str(s.get("arah") or "").lower() == "short" else "long"
    cocok = [(k, d["|".join(k)]) for k in _kunci_kualitas(arah, s, gaya) if "|".join(k) in d]
    skor = sum(v["skor"] for _, v in cocok) / len(cocok) if cocok else 0.0
    return {"skor": round(skor, 3), "cocok": cocok}


def penyesuaian_kualitas(s: dict, gaya=None) -> float:
    """Poin juri dari kualitas entry relatif (KUALITAS_POIN_PER_PCT=6 per 1% relatif, maks +-KUALITAS_POIN_MAKS=12). KUALITAS_ENTRY_MODE=off -> 0."""
    if os.environ.get("KUALITAS_ENTRY_MODE", "on").strip().lower() == "off":
        return 0.0
    sk = skor_kualitas(s, gaya)["skor"]
    m = float(os.environ.get("KUALITAS_POIN_MAKS", "12") or 12)
    return round(max(-m, min(m, sk * float(os.environ.get("KUALITAS_POIN_PER_PCT", "6") or 6))), 1)


def teks_kualitas(s: dict, gaya=None) -> str:
    b = skor_kualitas(s, gaya)
    if not b["cocok"]:
        return ""
    bag = [f"{k[0]} {k[2]}: {v['relatif']:+.2f}% vs rata {k[1]} (n={v['n']})" for k, v in b["cocok"]]
    return f"KUALITAS ENTRY (relatif, {penyesuaian_kualitas(s, gaya):+.1f} poin juri): " + "; ".join(bag)
