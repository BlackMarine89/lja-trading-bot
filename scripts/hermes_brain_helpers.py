#!/usr/bin/env python3
"""
HERMES BRAIN — helper bersama (Mac & VPS memakai modul yang sama).

PRINSIP: baca data yang SUDAH ADA di disk (ditulis bot), bukan fetch ulang.
  * fetch_ohlcv dingin = 1.105 ms/pair  ->  20 pair = 22 detik
  * baca state dari disk = ~5 ms        ->  400x lebih murah

Hermes TIDAK boleh memboroskan kuota API exchange bot.
"""
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEC_PATH = ROOT / "data" / "experiments" / "hermes_brain_decisions.jsonl"
STATE_PATH = ROOT / "data" / "experiments" / "hermes_brain_state.json"
NEWS_PATH = ROOT / "data" / "ops" / "news_intelligence_state.json"
JOURNAL_PATH = ROOT / "data" / "ai_journal" / "candidates.jsonl"
RUNTIME_PATH = ROOT / "data" / "live" / "runtime_state.json"
RUNTIME_FALLBACK = ROOT / "data" / "runtime_state.json"
WATCH_PATH = ROOT / "data" / "scanner_watchlist_state.json"
CONVICTION_PATH = ROOT / "data" / "ops" / "market_conviction_state.json"

MAX_DEC = int(os.getenv("HERMES_LOCAL_MAX_DEC", "3"))
STOP_MIN, STOP_MAX = 0.005, 0.10
TGT_MIN, TGT_MAX = 0.005, 0.30
MIN_RR = 1.5
MIN_SKOR = float(os.getenv("HERMES_LOCAL_MIN_SKOR", "0.55"))
MAX_UMUR_STATE_S = float(os.getenv("HERMES_MAX_STATE_AGE_S", "1800"))  # 30 menit

# Kandidat lebih tua dari ini dianggap tidak mewakili pasar sekarang dan
# TIDAK diserahkan ke otak. Lihat alasannya di konteks_kandidat().
MAX_UMUR_KANDIDAT_S = float(os.getenv("HERMES_KANDIDAT_MAX_UMUR_S", "3600"))  # 1 jam
# Bot menulis pair yang sama berkali-kali per menit, jadi jendela baca harus
# jauh lebih lebar dari jumlah pair yang diharapkan.
MAX_BARIS_JURNAL = int(os.getenv("HERMES_KANDIDAT_MAX_BARIS", "4000"))


def rd(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def rdl(p):
    out = []
    try:
        for line in Path(p).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return out


def _umur_s(p):
    try:
        return time.time() - Path(p).stat().st_mtime
    except Exception:
        return None


# ═══════════════════════════════════════════════════════════════════
# PASAR dari state bot — NOL fetch jaringan
# ═══════════════════════════════════════════════════════════════════
def baca_pasar_dari_state():
    """
    Baca kondisi pasar dari state yang SUDAH ditulis bot.
    Return (dict pasar, nama_sumber, umur_detik).
    """
    # prioritas 1: runtime_state di data/live/ (paling lengkap & segar)
    for path, label in ((RUNTIME_PATH, "runtime_state"),
                        (RUNTIME_FALLBACK, "runtime_state(root)"),
                        (WATCH_PATH, "scanner_watchlist_state")):
        d = rd(path)
        if not isinstance(d, dict):
            continue
        um = _umur_s(path)
        if um is not None and um > MAX_UMUR_STATE_S:
            continue
        pas = _ekstrak_pasar(d, label)
        if pas and pas.get("breadth_ratio") is not None:
            return pas, f"{label} (disk)", um

    # prioritas 2: state berita (kadang menyimpan breadth)
    d = rd(NEWS_PATH)
    if isinstance(d, dict):
        pas = _ekstrak_pasar(d, "news_state")
        if pas and pas.get("breadth_ratio") is not None:
            return pas, "news_state (disk)", _umur_s(NEWS_PATH)

    return {}, "tidak ada", None


def _ekstrak_pasar(d, label):
    """Ambil breadth/regime/detail dari dict state apa pun yang punya."""
    out = {}
    # khusus runtime_state: market_sentiment nested
    ms = d.get("market_sentiment")
    if isinstance(ms, dict):
        if isinstance(ms.get("breadth_ratio"), (int, float)):
            out["breadth_ratio"] = float(ms["breadth_ratio"])
        if ms.get("classification"):
            out["klasifikasi"] = str(ms["classification"])
        out["sentimen_skor"] = ms.get("score")
        out["bullish_count"] = ms.get("bullish_count")
        out["bearish_count"] = ms.get("bearish_count")
    # conviction
    mc = d.get("market_conviction")
    if isinstance(mc, dict):
        out["conviction"] = mc.get("market_conviction_score")
        out["market_state"] = mc.get("market_state")
    for k in ("breadth_ratio", "breadth", "market_breadth"):
        v = d.get(k)
        if isinstance(v, (int, float)):
            out["breadth_ratio"] = float(v)
            break
        if isinstance(v, dict) and isinstance(v.get("ratio"), (int, float)):
            out["breadth_ratio"] = float(v["ratio"])
            break
    # H75b: btc_bias sebagai fallback breadth kalau market_sentiment kosong
    if out.get("breadth_ratio") is None:
        bias = d.get("btc_bias") or d.get("btc_trend") or ""
        if isinstance(bias, str) and bias:
            # bullish -> 0.65, bearish -> 0.35, neutral -> 0.50
            bias_map = {"bullish": 0.65, "bearish": 0.35, "neutral": 0.50}
            out["breadth_ratio"] = bias_map.get(bias.lower(), 0.50)
            out["btc_bias"] = bias
    for k in ("regime_pasar", "regime", "market_regime", "market_state"):
        v = d.get(k)
        if isinstance(v, str) and v:
            out["regime_pasar"] = v.upper() if v.isupper() else v
            break
    for k in ("btc_bias", "bias"):
        v = d.get(k)
        if isinstance(v, str) and v:
            out["btc_bias"] = v
            break
    # detail per pair (kalau ada)
    for k in ("detail", "pairs", "market", "tickers"):
        v = d.get(k)
        if isinstance(v, dict) and v:
            out["detail"] = v
            break
    # hitung breadth dari detail kalau belum ada
    if "breadth_ratio" not in out and isinstance(out.get("detail"), dict):
        naik = turun = 0
        for _p, info in out["detail"].items():
            if not isinstance(info, dict):
                continue
            r = info.get("ret1d") or info.get("change_24h") or info.get("chg24h")
            try:
                r = float(r)
            except Exception:
                continue
            if r > 0.3:
                naik += 1
            elif r < -0.3:
                turun += 1
        tot = naik + turun
        if tot > 0:
            out["breadth_ratio"] = round(naik / tot, 3)
            out["naik"], out["turun"] = naik, turun
    # normalisasi nilai regime ke BULL/BEAR/SIDE
    r = str(out.get("regime_pasar") or "").upper()
    if r in ("FAVORABLE", "STRONG", "BULLISH", "TRENDING_UP"):
        out["regime_pasar"] = "BULL"
    elif r in ("UNFAVORABLE", "WEAK", "BEARISH", "TRENDING_DOWN"):
        out["regime_pasar"] = "BEAR"
    elif r in ("NEUTRAL", "MIXED", "RANGING"):
        out["regime_pasar"] = "SIDE"
    elif r and r not in ("BULL", "BEAR", "SIDE"):
        out["regime_pasar"] = "SIDE"
    return out


# ═══════════════════════════════════════════════════════════════════
def konteks_berita():
    st = rd(NEWS_PATH, {}) or {}
    mac = st.get("macro_risk") or {}
    items = st.get("items") or []
    return {"macro_risk_level": mac.get("risk_level"),
            "macro_risk_score": mac.get("macro_risk_score"),
            "n_items": len(items),
            "judul_terakhir": [str(i.get("title") or "")[:120] for i in items[-8:]],
            "umur_s": _umur_s(NEWS_PATH)}


def konteks_kandidat():
    """
    Kandidat terbaru per pair dari jurnal bot.

    DUA HAL YANG DULU SALAH DI SINI (diperbaiki 27 Sep 2026)
    ───────────────────────────────────────────────────────────────────
    1. TIDAK ADA PEMERIKSAAN UMUR. Jurnal membeku 25 Sep 18:46, dan
       fungsi ini terus menyerahkan entri berumur 38 jam seolah segar.
       Hermes menilai foto lama dan mengira itu pasar hari ini — tanpa
       satu pun peringatan. Sekarang entri basi dibuang, sehingga jurnal
       yang mati menghasilkan "0 kandidat" (kelihatan, dan bot fail-closed)
       bukan keputusan percaya diri di atas data mati.

    2. JENDELA 500 BARIS TERLALU SEMPIT. Bot menulis pair yang sama tiap
       ~8 detik, jadi 500 baris sering hanya memuat 1-2 pair. Otak utama
       tidak boleh memilih dari dua pilihan gara-gara jendela baca.

    Umur maksimum bisa diatur lewat HERMES_KANDIDAT_MAX_UMUR_S.
    """
    batas = time.time() - MAX_UMUR_KANDIDAT_S

    # JENDELA DIHITUNG PER KANDIDAT, BUKAN PER BARIS (28 Sep 2026).
    #
    # candidates.jsonl memuat TIGA jenis rekaman di satu file: candidate,
    # label, outcome. Versi sebelumnya mengambil 4.000 BARIS terakhir, lalu
    # melewati rekaman tanpa 'pair' — tapi baris label tetap memakan jatah
    # jendela itu.
    #
    # Terukur 28 Sep: pelabel menulis ~19.000 baris label dalam satu batch
    # 00:49. Seluruh 651 rekaman 'dievaluasi' terdorong keluar jendela, dan
    # otak melaporkan "kandidat: 0" padahal datanya ada di file. Otak lalu
    # tidak menulis keputusan apa pun, router membacanya sebagai "otak diam",
    # dan gerbang berhenti mengizinkan entry. Satu jendela baca melumpuhkan
    # seluruh rantai — tanpa satu pun error.
    #
    # rdl() memang sudah membaca seluruh file, jadi menyaring dulu baru
    # memotong TIDAK menambah biaya sama sekali.
    semua = [d for d in rdl(JOURNAL_PATH)
             if isinstance(d, dict) and d.get("kind", "candidate") == "candidate"]
    res, seen = [], set()
    for d in reversed(semua[-MAX_BARIS_JURNAL:]):
        pr = str(d.get("pair") or "")
        if not pr or pr in seen:
            continue
        try:
            ts = float(d.get("ts") or 0.0)
        except Exception:
            ts = 0.0
        # ts tidak terbaca = umur tidak diketahui = jangan dipakai.
        if ts < batas:
            continue
        seen.add(pr)
        f = d.get("features") or {}
        res.append({"pair": pr, "ts_iso": d.get("ts_iso"),
                    "regime": d.get("regime"), "strategy": d.get("strategy_name"),
                    "rsi": f.get("rsi"), "adx": f.get("adx"),
                    "vol_ratio": f.get("vol_ratio"),
                    "ml_confidence": f.get("ml_confidence") or d.get("ml_confidence"),
                    "final_edge": f.get("final_edge_score"),
                    # rentang14h_pct = PERSEN (4.0 berarti 4%)
                    "rentang14h_pct": f.get("rentang14h_pct"),
                    # atr_frac = PECAHAN (0.04 berarti 4%). Dua kunci ini
                    # TIDAK boleh digabung dengan `or` seperti sebelumnya:
                    # satuannya beda 100x, dan mencampurnya menghasilkan
                    # stop 0,5% tanpa satu pun error.
                    "atr_frac": f.get("atr_frac"),
                    "trap_prob": f.get("trap_probability")})
        if len(res) >= 15:
            break
    return res


def konteks_posisi_bot():
    """
    Posisi terbuka di BUKU UTAMA bot (bukan buku simulasi Hermes).

    konteks_buku() membaca hermes_brain_state.json — buku terpisah yang
    tidak pernah dipakai trading nyata. Untuk memutuskan exit, Hermes harus
    melihat posisi yang benar-benar terbuka, dan itu ada di runtime_state.
    """
    st = rd(RUNTIME_PATH, None) or rd(RUNTIME_FALLBACK, {}) or {}
    out = []
    for p in (st.get("positions") or []):
        if not isinstance(p, dict):
            continue
        try:
            out.append({
                "pair": str(p.get("pair") or ""),
                "entry": float(p.get("entry") or 0.0),
                "harga": float(p.get("current_price") or 0.0),
                "pnl_pct": float(p.get("unrealized_pnl_pct") or 0.0),
                "umur_jam": _umur_jam(p),
                "heat": str(p.get("heat_zone") or ""),
                "health": float(p.get("health_score") or 0.0),
                "strategi": str(p.get("strategy_name") or ""),
            })
        except Exception:
            continue
    return [p for p in out if p["pair"]]


def _umur_jam(p):
    """Umur posisi dalam jam. age_label berbentuk '10h59m'."""
    lbl = str(p.get("age_label") or "")
    try:
        jam = menit = 0.0
        if "h" in lbl:
            jam = float(lbl.split("h")[0])
            sisa = lbl.split("h")[1]
            if "m" in sisa:
                menit = float(sisa.split("m")[0] or 0)
        elif "m" in lbl:
            menit = float(lbl.split("m")[0])
        return jam + menit / 60.0
    except Exception:
        return 0.0


def konteks_buku():
    st = rd(STATE_PATH, {}) or {}
    return {"equity": st.get("equity"), "cash": st.get("cash"),
            "entered_count": st.get("entered_count"),
            "closed_count": st.get("closed_count"),
            "positions": list((st.get("positions") or {}).keys())}


# ═══════════════════════════════════════════════════════════════════
def jepit(v, lo, hi, dflt):
    try:
        return max(lo, min(hi, float(v)))
    except Exception:
        return dflt


def hitung_keputusan(pasar, berita, kandidat, buku):
    breadth = float(pasar.get("breadth_ratio") or 0.5)
    reg = str(pasar.get("regime_pasar") or "SIDE").upper()
    lvl = str(berita.get("macro_risk_level") or "").upper()

    makro_mult = {"RED": 0.85, "ORANGE": 0.95, "GREEN": 1.05}.get(lvl, 1.0)
    regime_mult = {"BULL": 1.08, "SIDE": 1.0, "BEAR": 0.90}.get(reg, 1.0)
    breadth_mult = 1.0 + (breadth - 0.5) * 0.4

    decisions, diag = [], []
    pos_skrg = set(buku.get("positions") or [])

    for k in kandidat[:MAX_DEC * 4]:
        pair = str(k.get("pair") or "")
        if not pair:
            continue
        if pair in pos_skrg:
            diag.append(f"    {pair:14} LEWAT (sudah ada di buku)")
            continue
        try:
            edge_f = float(k.get("final_edge"))
        except Exception:
            diag.append(f"    {pair:14} LEWAT (edge tidak ada)")
            continue

        skor = edge_f * makro_mult * regime_mult * breadth_mult
        diag.append(f"    {pair:14} edge {edge_f:.4f} x makro {makro_mult:.2f} "
                    f"x regime {regime_mult:.2f} x breadth {breadth_mult:.3f} = {skor:.4f}")

        if skor < MIN_SKOR:
            diag[-1] += "  -> SKIP"
            decisions.append({"pair": pair, "action": "skip",
                              "confidence": round(min(0.95, skor), 3),
                              "reason": f"skor {skor:.3f} < {MIN_SKOR} "
                                        f"(makro {lvl or '-'}, regime {reg})",
                              "decided_at": time.time()})
            continue

        # ── SL/TP adaptif volatilitas ─────────────────────────────────
        # Sampai 27 Sep 2026 cabang adaptif ini TIDAK PERNAH jalan: fitur
        # sumbernya nol kali muncul di 30.635 kandidat, jadi semua keputusan
        # jatuh ke fallback 3%/6%. Sapu pita mengukur stop 3% sebagai yang
        # TERBURUK — ia berada di dalam derau normal kripto, sehingga posisi
        # terbunuh sebelum tren sempat berkembang.
        #
        # SATUAN — jangan digabung:
        #   rentang14h_pct : PERSEN  (4.0  = 4%)  -> bagi 100
        #   atr_frac       : PECAHAN (0.04 = 4%)  -> pakai apa adanya
        vol_frac = None
        try:
            v = k.get("atr_frac")
            if v is not None and 0.0 < float(v) < 1.0:
                vol_frac = float(v)
        except Exception:
            vol_frac = None
        if vol_frac is None:
            try:
                r = k.get("rentang14h_pct")
                if r is not None and float(r) > 0:
                    vol_frac = float(r) / 100.0
            except Exception:
                vol_frac = None

        if vol_frac:
            # Stop di 1,5x volatilitas harian: cukup jauh dari derau, cukup
            # dekat untuk membatasi kerugian. Target 2x stop menjaga R:R >= 2.
            stop = jepit(vol_frac * 1.5, STOP_MIN, STOP_MAX, 0.03)
            tgt = jepit(stop * 2.0, TGT_MIN, TGT_MAX, 0.06)
        else:
            stop = jepit(0.03 * (1.15 if reg == "BEAR" else 1.0), STOP_MIN, STOP_MAX, 0.03)
            tgt = jepit(0.06 * (1.15 if reg == "BULL" else 1.0), TGT_MIN, TGT_MAX, 0.06)
        if tgt / stop < MIN_RR:
            tgt = jepit(stop * MIN_RR, TGT_MIN, TGT_MAX, 0.06)

        # PATCH 46B: harga pasar saat keputusan diambil -> dipakai consider_entry
        # sebagai sumber harga ke-2 (dan satu-satunya yang masih sahih kalau
        # keputusan diproses terlambat).
        _ph = 0.0
        for _k in ("price", "last", "mark", "close", "last_price", "px"):
            try:
                _v = float(k.get(_k) or 0.0)
            except Exception:
                _v = 0.0
            if _v > 0:
                _ph = _v
                break
        decisions.append({
            "candidate_id": f"hermes-{int(time.time())}-{pair.replace('/', '').lower()}",
            "price_hint": round(_ph, 10),
            "pair": pair, "action": "enter",
            "confidence": round(min(0.95, max(0.5, skor)), 3),
            "stop_pct": round(stop, 4), "target_pct": round(tgt, 4),
            "reason": (f"skor {skor:.3f}: edge {edge_f:.3f} "
                       f"(ml {k.get('ml_confidence')}), makro {lvl or '-'}, "
                       f"regime {reg}, breadth {breadth:.2f}"
                       + (f", vol {vol_frac*100:.2f}%" if vol_frac else
                          ", vol n/a (stop fallback)")),
            "decided_at": time.time(),
        })
        diag[-1] += "  -> ENTER"
        if len([d for d in decisions if d["action"] == "enter"]) >= MAX_DEC:
            break
    return decisions, diag


# ═══════════════════════════════════════════════════════════════════
# EXIT — sisi yang selama ini bisu
# ═══════════════════════════════════════════════════════════════════
# core/brain/exits.py, jalur BRAIN_EXIT di execution.py, dan wewenang
# exit yang selalu aktif: semuanya sudah jadi dan menunggu perintah
# `action: "exit"`. Fungsi ini tidak pernah ada, jadi perintah itu tidak
# pernah ditulis. Hermes punya kewenangan menutup posisi tapi tidak punya
# mulut untuk mengucapkannya.

# ATURAN "UANG MATI" DIHAPUS (27 Sep 2026, atas permintaan pemilik).
#
# Saya sempat memasang ambang 48 jam / ±1% untuk menutup posisi yang tidak
# bergerak. Itu salah dengan cara yang sama seperti semua angka sihir yang
# sudah kita bongkar sepanjang sesi ini — stop 3%, target 6%, MIN_SKOR 0,55:
# dipilih dari intuisi, bukan dari pengukuran. Lebih buruk lagi, laju
# perputaran posisi nyata adalah 1-3 jam, jadi ambang 48 jam tidak akan
# pernah menyala sekali pun. Angka yang tidak diukur dan tidak berfungsi.
#
# Menggantinya dengan angka tebakan lain hanya memindahkan kesalahannya.
# Ambang yang benar hanya bisa datang dari distribusi umur & kemajuan posisi
# yang nyata — dan data itu belum ada karena jurnal masih beku.
#
# Sampai data itu ada, Hermes TIDAK menutup posisi karena umur.


def keputusan_exit(posisi, berita, pasar):
    """
    Usulan penutupan posisi.

    ═══════════════════════════════════════════════════════════════════
    INI HIPOTESIS, BUKAN STRATEGI TERUJI
    ═══════════════════════════════════════════════════════════════════
    Tidak ada satu pun data yang kita punya yang memberi tahu aturan exit
    mana yang bekerja. Aturan di bawah dipilih supaya TIDAK bertabrakan
    dengan hal-hal yang SUDAH terukur:

      * Beli-dan-tahan +24,4% mengalahkan semua pita (+1,3-1,8%).
        -> jangan menutup posisi yang sedang menang. Tidak ada aturan
           ambil-untung di sini, sengaja.
      * Stop 3% berada di dalam derau dan justru merusak.
        -> jangan menutup karena gerakan merugi yang kecil. Stop lokal
           sudah menangani kerugian; Hermes tidak menambah stop kedua.

    Yang TERSISA hanya satu, dan ia bukan ambang angka melainkan keadaan:
    makro RED sambil posisi sudah merugi. Dua-duanya fakta biner yang
    dibaca dari state, bukan garis yang saya gambar sendiri.

    Aturan umur/"uang mati" sengaja DIHAPUS — lihat catatan di atas.

    SETIAP exit yang dikeluarkan di sini harus diukur belakangan terhadap
    "seandainya ditahan". Kalau menahan lebih baik, aturan ini salah dan
    harus dibuang — bukan diperhalus.
    """
    lvl = str((berita or {}).get("macro_risk_level") or "").upper()
    keluar = []
    for p in (posisi or []):
        pair = p.get("pair")
        if not pair:
            continue
        pnl = float(p.get("pnl_pct") or 0.0)

        alasan = None
        if lvl == "RED" and pnl < 0:
            alasan = (f"makro RED sambil rugi {pnl:.2f}% — stres pasar "
                      f"pada posisi yang sudah salah arah")
        if not alasan:
            continue

        keluar.append({
            "candidate_id": f"hermes-exit-{int(time.time())}-"
                            f"{pair.replace('/', '').lower()}",
            "pair": pair,
            "action": "exit",
            "confidence": 0.6,
            "reason": alasan,
            "decided_at": time.time(),
        })
    return keluar


DETAK_PATH = ROOT / "data" / "experiments" / "hermes_brain_heartbeat.json"


def tulis_detak(info=None):
    """
    Tandai bahwa otak BARU SAJA BERJALAN — terlepas dari ia memutuskan
    sesuatu atau tidak.

    KENAPA INI PERLU (28 Sep 2026)
    ───────────────────────────────────────────────────────────────────
    router.kesehatan_otak() mengukur hidup-matinya otak dari mtime berkas
    keputusan. Itu benar selama otak selalu punya sesuatu untuk ditulis.

    Tapi otak yang berjalan sempurna dan menyimpulkan "tidak ada yang perlu
    dilakukan" tidak menulis apa pun. Berkas keputusan tidak berubah, router
    membacanya sebagai 'otak diam 455 menit', gerbang menolak semua entry,
    dan buku menyusut tanpa pernah terisi lagi.

    Diam BUKAN mati. Detak memisahkan dua sinyal yang berbeda:
      * detak   -> prosesnya hidup dan menghitung
      * keputusan -> ia memang memutuskan sesuatu

    Keduanya tetap diukur lewat mtime berkas, jadi sifat fail-closed-nya
    utuh: detak basi = otak mati = tidak boleh masuk posisi.
    """
    try:
        DETAK_PATH.parent.mkdir(parents=True, exist_ok=True)
        d = {"ts": time.time(), "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        if isinstance(info, dict):
            d.update({k: info[k] for k in
                      ("kandidat", "posisi", "enter", "exit", "skip")
                      if k in info})
        tmp = DETAK_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(DETAK_PATH)
        return True
    except Exception:
        return False


def tulis_keputusan(recs):
    """Tulis keputusan ke kanal file.

    PATCH 46C (Hermes): price_hint diisi dari feed ticker hidup saat keputusan
    ditulis. Tanpa ini consider_entry() menggugurkan keputusan karena harga
    tidak diketahui (price_of bisa 0 dan price_hint dulu tidak pernah ditulis).
    Fail-safe: kalau harga tidak didapat, price_hint tetap 0.0 (bukan None),
    supaya 'tidak terukur' bisa dibedakan dari 'nol'.
    """
    if not recs:
        return 0
    try:
        from data import fetch_ticker as _ft
    except Exception:
        _ft = None
    DEC_PATH.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with DEC_PATH.open("a", encoding="utf-8") as f:
        for r in recs:
            try:
                if _ft is not None and not float(r.get("price_hint") or 0.0):
                    _px = float((_ft(str(r.get("pair") or "")) or {}).get("last") or 0.0)
                    if _px > 0:
                        r["price_hint"] = round(_px, 10)
            except Exception:
                pass
            if "price_hint" not in r:
                r["price_hint"] = 0.0
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += 1
    return n
