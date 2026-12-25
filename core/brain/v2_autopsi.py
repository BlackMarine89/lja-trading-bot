"""
V2 Autopsi — Auditor mempelajari SETIAP posisi yang sudah exit (profit maupun loss) dan memberi masukan kepada Ketua.

  profit : apakah exit sudah optimal? (berapa persen puncak yang ditangkap, apakah harga naik lagi sesudah exit, apakah profit
           floor/TP berperan) -> bagaimana seharusnya
  loss   : apakah exit tepat? (harga terus turun atau justru pulih, kapan sebenarnya sudah layak keluar, apakah sempat untung dulu,
           berapa persen jarak SL terpakai) -> bagaimana seharusnya
Fakta dihitung kode dari catatan trade + candle 15 menit (selama hold dan 4 jam SESUDAH exit). Hasil: data/brain/autopsi.jsonl,
catatan_auditor (dibawa ke prompt Ketua sebagai masukan TIDAK MENGIKAT) dan pola lintas trade. Tidak mengubah keputusan apa pun.
"""
from __future__ import annotations

import json
import logging
import os
import statistics as st
import time
from core.exchange import wilayah

log = logging.getLogger("v2_autopsi")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AUTOPSI_PATH = os.path.join(_REPO, "data", "brain", "autopsi.jsonl")
TRADES_PATH = os.path.join(_REPO, "data", "trades.jsonl")
DELAY_H = float(os.environ.get("AUTOPSI_DELAY_H", "4") or 4)        # tunggu jendela pasca-exit lengkap
POST_H = 4.0
TERLALU_DINI_PCT = 1.5          # harga naik >= segini lagi sesudah exit profit => exit dini
CAPTURE_BAIK = 0.75
CAPTURE_BURUK = 0.5


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def ambil_candle(pair: str, since_s: float, until_s: float) -> list[list[float]]:
    """Candle 15m Bybit spot publik [ts_ms,o,h,l,c,v] dari since..until. [] bila gagal."""
    try:
        import ccxt
        ex = ccxt.bybit(wilayah.opsi_ccxt({"timeout": 20000, "enableRateLimit": True, "options": {"defaultType": "spot"}}))
        rows, since = [], int(since_s * 1000) - 900_000
        while since < until_s * 1000:
            r = ex.fetch_ohlcv(pair, "15m", since=since, limit=1000)
            if not r:
                break
            rows += r
            if r[-1][0] >= until_s * 1000 or len(r) < 2:
                break
            since = r[-1][0] + 1
        return [c for c in rows if c[0] <= until_s * 1000]
    except Exception:                                              # noqa: BLE001
        log.debug("[AUTOPSI] candle %s gagal", pair, exc_info=True)
        return []


def analisis_trade(t: dict, candles: list, skor_entry: dict | None = None) -> dict:
    """Murni (tanpa I/O): analisis satu trade tertutup. Mengembalikan dict hasil dengan temuan/saran dalam Bahasa Indonesia."""
    pair = str(t.get("pair"))
    entry = _f(t.get("entry_price"))
    exit_p = _f(t.get("exit_price"))
    if str(t.get("direction") or "long").lower() == "short" and entry > 0:
        # SHORT: cerminkan harga (p' = entry^2 / p) agar logika analisis long berlaku apa adanya (untung = harga cermin naik)
        _e2 = entry * entry
        exit_p = (_e2 / exit_p) if exit_p > 0 else exit_p
        candles = [[c[0], _e2 / c[1], _e2 / c[3], _e2 / c[2], _e2 / c[4]] + list(c[5:]) for c in candles if c[1] > 0 and c[2] > 0 and c[3] > 0 and c[4] > 0]
    t_open, t_close = _f(t.get("opened_at")), _f(t.get("closed_at"))
    pnl_q, pnl_pct = _f(t.get("pnl_quote")), _f(t.get("pnl_pct"))
    gross_pct = _f(t.get("pnl_pct_gross"), pnl_pct)
    hold = _f(t.get("hold_minutes")) or ((t_close - t_open) / 60 if t_open and t_close else 0.0)
    mfe = _f(t.get("max_profit_pct", t.get("mfe_pct")))
    mae = _f(t.get("mae_pct")) * 100.0 if abs(_f(t.get("mae_pct"))) < 1.5 else _f(t.get("mae_pct"))     # pecahan -> persen
    sl_pct, tp_pct = _f(t.get("sl_pct")) * 100, _f(t.get("tp_pct")) * 100
    reason = str(t.get("exit_reason") or "")
    profit = pnl_q > 0
    # dari candle: puncak/lembah selama hold dan sesudah exit
    hold_c = [c for c in candles if t_open * 1000 - 900_000 <= c[0] <= t_close * 1000]
    post_c = [c for c in candles if c[0] > t_close * 1000 - 900_000 and c[0] <= (t_close + POST_H * 3600) * 1000]
    m: dict = {"hold_min": round(hold), "mfe_pct": round(mfe, 2), "mae_pct": round(mae, 2), "sl_pct": round(sl_pct, 1), "tp_pct": round(tp_pct, 1),
               "exit_reason": reason, "pnl_net_pct": round(pnl_pct, 2), "pnl_gross_pct": round(gross_pct, 2)}
    if entry > 0 and hold_c:
        m["puncak_hold_pct"] = round((max(c[2] for c in hold_c) / entry - 1) * 100, 2)
        m["lembah_hold_pct"] = round((min(c[3] for c in hold_c) / entry - 1) * 100, 2)
        tp_ = max(hold_c, key=lambda c: c[2])[0]
        m["menit_ke_puncak"] = round((tp_ / 1000 - t_open) / 60)
    if exit_p > 0 and post_c:
        m["pasca_max_pct"] = round((max(c[2] for c in post_c) / exit_p - 1) * 100, 2)
        m["pasca_min_pct"] = round((min(c[3] for c in post_c) / exit_p - 1) * 100, 2)
        m["pasca_tutup_pct"] = round((post_c[-1][4] / exit_p - 1) * 100, 2)
        m["pulih_ke_entry"] = bool(entry > 0 and max(c[2] for c in post_c) >= entry)
    m["n_candle_pasca"] = len(post_c)
    temuan: list[str] = []
    saran: list[str] = []
    cf: dict = {}
    puncak = max(mfe, m.get("puncak_hold_pct", 0.0))
    if skor_entry:
        m["skor_entry"] = skor_entry
    biaya = _f(t.get("total_execution_drag_quote"))
    if biaya and abs(pnl_q) > 0:
        m["biaya_usdt"] = round(biaya, 2)

    if profit:
        capture = (gross_pct / puncak) if puncak > 0 else None
        m["capture"] = round(capture, 2) if capture is not None else None
        pasca = m.get("pasca_max_pct")
        if pasca is not None and pasca >= TERLALU_DINI_PCT:
            verdict = "TERLALU DINI"
            temuan.append(f"Harga naik lagi {pasca:.1f}% dalam {POST_H:.0f} jam sesudah exit (exit {gross_pct:+.2f}% kotor, tutup 4 jam kemudian {m.get('pasca_tutup_pct', 0):+.1f}% dari harga exit).")
            saran.append("Kunci sebagian profit di profit floor (partial exit) lalu biarkan sisa berjalan dengan trailing, bukan menutup seluruhnya.")
        elif capture is not None and capture < CAPTURE_BURUK and puncak >= 1.0:
            verdict = "MENGEMBALIKAN KEUNTUNGAN"
            temuan.append(f"Puncak +{puncak:.2f}% tetapi keluar +{gross_pct:.2f}% (hanya {capture * 100:.0f}% dari puncak tertangkap).")
            saran.append(f"Naikkan kunci profit setelah MFE ≥ {max(1.0, puncak * 0.6):.1f}% (mis. trailing {max(0.5, puncak * 0.3):.1f}% dari puncak) agar tidak mengembalikan >50% keuntungan.")
        elif capture is not None and capture >= CAPTURE_BAIK and (pasca is None or pasca < 1.0):
            verdict = "OPTIMAL"
            temuan.append(f"Exit dekat puncak: {capture * 100:.0f}% dari puncak +{puncak:.2f}% tertangkap" + (f"; harga pasca-exit hanya naik maks {pasca:.1f}%." if pasca is not None else "."))
        else:
            verdict = "BAIK"
            temuan.append(f"Profit {gross_pct:+.2f}% kotor dari puncak +{puncak:.2f}%" + (f" ({capture * 100:.0f}% tertangkap)" if capture is not None else "") + ".")
        if tp_pct > 0 and puncak > 0 and tp_pct > 3 * puncak:
            temuan.append(f"TP {tp_pct:.1f}% jauh di atas puncak yang pernah dicapai ({puncak:.1f}%); profit floor yang menutup posisi, TP tidak berperan.")
            saran.append("Selaraskan TP dengan jarak yang realistis (atau pakai target bertahap) agar jalur keluar tidak hanya bergantung pada profit floor.")
        if puncak > 0:
            cf = {"tutup_di_puncak_pct": round(puncak, 2), "trailing_1pct_dari_puncak_pct": round(max(puncak - 1.0, 0.0), 2)}
            if "pasca_tutup_pct" in m:
                cf["tahan_4_jam_pct"] = round(gross_pct + m["pasca_tutup_pct"], 2)
    else:
        lembah = m.get("lembah_hold_pct", mae)
        verdict = "TEPAT"
        pulih = m.get("pulih_ke_entry")
        pasca_min = m.get("pasca_min_pct")
        if pulih:
            verdict = "TERLALU DINI / SL TERLALU KETAT"
            temuan.append(f"Harga pulih ke level entry dalam {POST_H:.0f} jam sesudah exit (rugi {gross_pct:+.2f}% kotor saat keluar).")
            saran.append("Periksa apakah alasan exit benar-benar baru (tesis rusak) atau hanya noise; pertimbangkan memberi napas lebih bila tesis utuh.")
        elif pasca_min is not None and pasca_min <= -1.0:
            verdict = "TEPAT (harga terus turun)"
            temuan.append(f"Harga terus turun {pasca_min:.1f}% lagi sesudah exit; exit menghindari kerugian lebih besar.")
        elif pasca_min is not None:
            temuan.append(f"Sesudah exit harga bergerak mendatar (maks turun {pasca_min:.1f}%, tutup 4 jam {m.get('pasca_tutup_pct', 0):+.1f}%).")
        if mfe >= 1.0:
            temuan.append(f"Posisi sempat untung +{mfe:.2f}% sebelum berakhir rugi.")
            saran.append("Kunci profit saat MFE ≥ 1% (mis. geser SL ke impas atau partial exit) agar trade yang sempat untung tidak berakhir rugi.")
        # kapan seharusnya sudah keluar: pertama kali drawdown melewati -2%
        if entry > 0 and hold_c:
            dini = next((c for c in hold_c if c[3] <= entry * 0.98), None)
            if dini is not None:
                menit = round((dini[0] / 1000 - t_open) / 60)
                hemat = abs(gross_pct) - 2.0
                if hemat > 0.3:
                    temuan.append(f"Drawdown melewati −2% pada menit ke-{menit}, tetapi baru keluar menit ke-{round(hold)} ({gross_pct:+.2f}%).")
                    saran.append(f"Tinjau ulang posisi saat drawdown −2% (aturan: tesis masih valid? jika tidak, exit) — pada kasus ini bisa menghemat sekitar {hemat:.1f} poin persen.")
                    cf["keluar_saat_dd_2pct_pct"] = -2.0
        if sl_pct > 0:
            m["pakai_jarak_sl_pct"] = round(abs(gross_pct) / sl_pct * 100)
            if "HERMES" in reason.upper() or "LLM" in reason.upper():
                temuan.append(f"Keluar oleh keputusan LLM pada {abs(gross_pct) / sl_pct * 100:.0f}% jarak SL ({sl_pct:.1f}%); tanpa itu rugi bisa mencapai {sl_pct:.1f}%.")
        if hold > 360 and gross_pct < -3:
            temuan.append(f"Posisi tertahan {hold / 60:.1f} jam di zona rugi sebelum keluar.")
            saran.append("Tetapkan batas waktu: posisi merah > 4–6 jam tanpa pemulihan harus punya alasan tahan yang baru.")
    if skor_entry and skor_entry.get("juri") is not None and not profit and skor_entry.get("juri", 0) >= 65:
        temuan.append(f"Entry berasal dari sinyal kuat (juri {skor_entry.get('juri')}, analis {skor_entry.get('analis')}); catat faktor yang terlewat saat itu.")
    if not temuan:
        temuan.append("Data candle belum cukup untuk analisis rinci; hanya ringkasan angka.")
    return {"trade_id": t.get("trade_id"), "pair": pair, "ts": time.time(), "closed_at": t_close, "hasil": "profit" if profit else "loss",
            "pnl_quote": round(pnl_q, 2), "verdict": verdict if candles else "DATA TERBATAS", "metrik": m, "temuan": temuan, "saran": saran, "counterfactual": cf}


def _sudah() -> set[str]:
    try:
        return {json.loads(l).get("trade_id") for l in open(AUTOPSI_PATH, encoding="utf-8") if l.strip()}
    except OSError:
        return set()


def _skor_entry(t: dict) -> dict | None:
    try:
        from core.brain import v2_memory as vm
        rs = vm.riwayat(str(t.get("pair")), limit=1, fungsi="entry", sebelum=_f(t.get("opened_at")) + 900)
        if rs and rs[0].get("aksi") == "ENTRY" and rs[0].get("panel"):
            p = rs[0]["panel"]
            return {"analis": p.get("analis"), "juri": p.get("juri")}
    except Exception:                                              # noqa: BLE001
        pass
    return None


def tinjau_baru(maks: int = 3, ambil=ambil_candle, sekarang: float | None = None, simpan_catatan=True) -> list[dict]:
    """Tinjau trade tertutup yang belum diautopsi dan sudah melewati jendela pasca-exit. Mengembalikan hasil baru."""
    now = sekarang or time.time()
    try:
        T = [json.loads(l) for l in open(TRADES_PATH, encoding="utf-8") if l.strip()]
    except OSError:
        return []
    sudah = _sudah()
    antre = [t for t in T if t.get("trade_id") and t["trade_id"] not in sudah and _f(t.get("closed_at")) and now - _f(t["closed_at"]) >= DELAY_H * 3600]
    out: list[dict] = []
    for t in antre[:maks]:
        c = ambil(str(t["pair"]), _f(t.get("opened_at")) - 900, min(now, _f(t["closed_at"]) + POST_H * 3600))
        if not c:
            continue
        a = analisis_trade(t, c, _skor_entry(t))
        os.makedirs(os.path.dirname(AUTOPSI_PATH), exist_ok=True)
        with open(AUTOPSI_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")
        out.append(a)
    if out and simpan_catatan:
        try:
            _catat(out)
        except Exception:                                          # noqa: BLE001
            log.debug("[AUTOPSI] catat gagal", exc_info=True)
    return out


def _catat(hasil: list[dict]) -> None:
    from core.brain import v2_auditor as va
    notes = []
    for a in hasil:
        baik = a["verdict"] in ("OPTIMAL", "BAIK", "TEPAT", "TEPAT (harga terus turun)", "DATA TERBATAS")
        teks = f"{a['pair']} {a['pnl_quote']:+.2f} USDT — {a['verdict']}: {a['temuan'][0]}" + (f" Saran: {a['saran'][0]}" if a["saran"] else "")
        notes.append({"jenis": "autopsi_" + a["hasil"], "tingkat": "info" if baik else "perhatian", "pair": a["pair"], "fungsi": "exit",
                      "kunci": f"autopsi|{a['trade_id']}", "catatan": teks[:390]})
    notes += pola_exit()
    va.simpan(f"autopsi{int(time.time())}", time.time(), "audit", notes)


def baca(n: int = 20) -> list[dict]:
    try:
        rows = [json.loads(l) for l in open(AUTOPSI_PATH, encoding="utf-8") if l.strip()]
    except OSError:
        return []
    return rows[-n:][::-1]


def pola_exit(n_min: int = 4, jendela: int = 12) -> list[dict]:
    """Pola lintas trade dari autopsi terakhir (dipakai sebagai masukan untuk Ketua dan agenda rapat)."""
    rs = baca(jendela)
    notes: list[dict] = []
    pro = [r for r in rs if r["hasil"] == "profit"]
    ru = [r for r in rs if r["hasil"] == "loss"]
    if len(pro) >= n_min:
        caps = [r["metrik"]["capture"] for r in pro if r["metrik"].get("capture") is not None]
        dini = sum(1 for r in pro if r["verdict"] == "TERLALU DINI")
        kembali = sum(1 for r in pro if r["verdict"] == "MENGEMBALIKAN KEUNTUNGAN")
        if caps:
            med = st.median(caps)
            sar = ("profit floor menutup terlalu dini; pertimbangkan partial exit + trailing" if dini >= len(pro) / 2 else
                   ("keuntungan sering dikembalikan; pertimbangkan kunci profit bertingkat" if kembali >= len(pro) / 3 else "pola exit profit cukup baik"))
            notes.append({"jenis": "pola_exit", "tingkat": "perhatian" if (dini + kembali) >= len(pro) / 2 else "info", "kunci": f"pola|profit|{len(pro)}",
                          "catatan": f"Pola {len(pro)} profit terakhir: capture median {med * 100:.0f}% dari puncak, {dini} keluar terlalu dini, {kembali} mengembalikan >50% — {sar}."})
    if len(ru) >= 2:
        pulih = sum(1 for r in ru if "TERLALU DINI" in r["verdict"])
        sempat = sum(1 for r in ru if (r["metrik"].get("mfe_pct") or 0) >= 1.0)
        notes.append({"jenis": "pola_exit", "tingkat": "perhatian" if (pulih or sempat) else "info", "kunci": f"pola|loss|{len(ru)}",
                      "catatan": f"Pola {len(ru)} loss terakhir: {pulih} pulih sesudah exit, {sempat} sempat untung ≥1% sebelum rugi. Total {sum(r['pnl_quote'] for r in ru):+.2f} USDT."})
    return notes
