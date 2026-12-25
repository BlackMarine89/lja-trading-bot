"""Bot Cermin (29 Okt 2026, Pemilik: "bot bayangan yang memasang posisi berlawanan dengan bot; exit berbarengan; mode shadow dengan equity yang sama").

Tidak mengirim order apa pun. Setiap trade live bot asli dicerminkan: arah dibalik (long <-> short), harga masuk, harga keluar, waktu dan
ukuran (notional) SAMA, lalu dikenai biaya yang sama dengan trade asli. Karena exit-nya memakai exit trade asli, cermin selalu keluar
berbarengan. Posisi yang masih terbuka dicerminkan dari harga terkini (data/live/runtime_state.json).

  untung kotor cermin = -untung kotor asli (pnl_gross_quote)
  biaya cermin        = biaya asli (fee_total_quote)
  lain-lain (funding) = dibalik tandanya (short menerima yang long bayar)
Equity awal cermin = equity asli pada titik mulai (equity sekarang - PnL asli sejak titik mulai), jadi keduanya mulai dari angka yang sama.
Batasan: slippage cermin dianggap sama dengan asli; pasar spot tidak bisa short sungguhan (ini hanya hitungan bayangan).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
TRADES = _REPO / "data" / "trades.jsonl"
RUNTIME = _REPO / "data" / "live" / "runtime_state.json"
POSISI = _REPO / "data" / "live_positions.json"
TITIK = {"titik_nol": ("2026-10-22 10:19", "Sejak titik nol masa uji (22 Okt)"), "titik_potong": ("2026-10-27 08:19", "Sejak titik potong (27 Okt)")}


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _baca(p: Path, bawaan):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return bawaan


def _balik(a: str) -> str:
    return "long" if str(a).lower() == "short" else "short"


def _ringkas(L: list[float]) -> dict:
    w = [x for x in L if x > 0]
    k = [x for x in L if x < 0]
    return {"n": len(L), "menang_pct": round(100 * len(w) / len(L), 1) if L else None, "pnl": round(sum(L), 2),
            "pf": round(sum(w) / abs(sum(k)), 2) if k else None, "rata": round(sum(L) / len(L), 2) if L else None}


def sejak_ts(sejak: str | float | None) -> tuple[float, str]:
    if sejak in TITIK:
        s, lab = TITIK[sejak]
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M")), lab
    if sejak == "hari_ini":
        t = time.localtime()
        return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)), "Sejak hari ini 00:00"
    v = _f(sejak, 0.0)
    if v > 0:
        return v, time.strftime("Sejak %d %b %H:%M", time.localtime(v))
    return sejak_ts("titik_nol")


def laporan(sejak: str | float | None = "titik_nol") -> dict:
    t0, label = sejak_ts(sejak)
    tutup = []
    try:
        with open(TRADES, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if (d.get("trading_mode") != "live" or d.get("trade_outcome_class") == "system_failure"
                        or _f(d.get("opened_at")) < t0 or not d.get("closed_at")):
                    continue
                nyata = _f(d.get("pnl_quote"))
                kotor = _f(d.get("pnl_gross_quote"), nyata + _f(d.get("fee_total_quote")))
                biaya = _f(d.get("fee_total_quote"))
                lain = nyata - kotor + biaya                                   # funding dsb. (tanda dibalik untuk cermin)
                cermin = -kotor - biaya - lain
                tutup.append({"pair": d.get("pair"), "arah_asli": d.get("direction"), "arah_cermin": _balik(d.get("direction")),
                              "masuk": _f(d.get("entry_price")), "keluar": _f(d.get("exit_price")), "notional": round(_f(d.get("notional")), 2),
                              "dibuka": _f(d.get("opened_at")), "ditutup": _f(d.get("closed_at")), "exit": d.get("exit_reason"),
                              "pnl_asli": round(nyata, 2), "pnl_cermin": round(cermin, 2), "biaya": round(biaya, 2),
                              "pct_cermin": round(100 * cermin / _f(d.get("notional"), 1) if _f(d.get("notional")) else 0, 3)})
    except OSError:
        pass
    tutup.sort(key=lambda x: x["ditutup"])

    rt = _baca(RUNTIME, {})
    lp = _baca(POSISI, {})
    lp = lp.get("positions", lp) if isinstance(lp, dict) else lp
    lp = list(lp.values()) if isinstance(lp, dict) else (lp or [])
    detail = {str(x.get("pair")): x for x in lp if isinstance(x, dict)}
    buka = []
    for p in rt.get("positions") or []:
        pair, arah = str(p.get("pair")), str(p.get("direction") or "long")
        x = detail.get(pair, {})
        masuk, qty, kini = _f(x.get("entry_price") or x.get("avg_entry")), _f(p.get("qty") or x.get("qty")), _f(p.get("current_price"))
        if masuk <= 0 or qty <= 0 or kini <= 0 or _f(x.get("opened_at")) < t0:
            continue
        kotor = (kini - masuk) * qty * (1 if arah == "long" else -1)
        biaya_masuk = _f(x.get("fee_entry_quote"))
        buka.append({"pair": pair, "arah_asli": arah, "arah_cermin": _balik(arah), "masuk": masuk, "kini": kini, "notional": round(masuk * qty, 2),
                     "dibuka": _f(x.get("opened_at")), "pnl_asli": round(kotor - biaya_masuk, 2),
                     "pnl_cermin": round(-kotor - biaya_masuk, 2)})          # biaya keluar dibebankan saat ditutup (sama dengan asli)

    eq_kini = _f(rt.get("equity_quote") or rt.get("current_equity"))
    real_asli = sum(x["pnl_asli"] for x in tutup)
    buka_asli = sum(x["pnl_asli"] for x in buka)
    eq_awal = eq_kini - real_asli - buka_asli if eq_kini else 0.0
    kurva, ca, cc = [{"ts": t0, "asli": round(eq_awal, 2), "cermin": round(eq_awal, 2)}], eq_awal, eq_awal
    for x in tutup:
        ca += x["pnl_asli"]
        cc += x["pnl_cermin"]
        kurva.append({"ts": x["ditutup"], "asli": round(ca, 2), "cermin": round(cc, 2)})
    buka_cermin = sum(x["pnl_cermin"] for x in buka)
    if buka:
        kurva.append({"ts": time.time(), "asli": round(ca + buka_asli, 2), "cermin": round(cc + buka_cermin, 2), "mengambang": True})
    per_arah = {}
    for a in ("long", "short"):
        per_arah[a] = {"asli": _ringkas([x["pnl_asli"] for x in tutup if x["arah_asli"] == a]),
                       "cermin": _ringkas([x["pnl_cermin"] for x in tutup if x["arah_cermin"] == a])}
    return {"ok": True, "ts": time.time(), "sejak": t0, "label": label, "equity_awal": round(eq_awal, 2),
            "asli": {**_ringkas([x["pnl_asli"] for x in tutup]), "mengambang": round(buka_asli, 2), "equity": round(ca + buka_asli, 2)},
            "cermin": {**_ringkas([x["pnl_cermin"] for x in tutup]), "mengambang": round(buka_cermin, 2), "equity": round(cc + buka_cermin, 2),
                       "biaya": round(sum(x["biaya"] for x in tutup), 2)},
            "per_arah": per_arah, "terbuka": buka, "riwayat": list(reversed(tutup))[:200], "kurva": kurva}
