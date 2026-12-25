"""
Experience — pengalaman terukur untuk LLM (belajar dari data, dengan penjaga overfit).

Tujuan: LLM tidak hanya membaca ringkasan hasil, tetapi menerima KECENDERUNGAN yang telah terbukti
berulang di data jurnal kandidat (ai_journal: fitur saat kandidat dinilai + return maju 1j/4j/24j).

Cara kerja
  * Dijalankan di PROSES TERPISAH (python -m core.brain.experience --build) supaya parsing jurnal
    116 MB tidak menahan loop trading (GIL). Hasil: data/brain/experience_digest.json.
  * Hanya hipotesis yang sudah ditetapkan di HIPOTESIS (daftar kecil, bukan menggali semua kombinasi)
    sehingga risiko "menemukan pola kebetulan" tetap rendah.
  * Sebuah efek hanya masuk prompt bila KONSISTEN antar hari: >= MIN_HARI hari dengan data cukup
    dan >= MIN_KONSISTEN searah dengan efek gabungan, dan besarnya >= MIN_EFEK poin.
  * Digest dihitung ulang berkala (EXPERIENCE_REFRESH_S, bawaan 1800 dtk). Efek yang menghilang
    di data baru otomatis gugur dari prompt — pengalaman ikut berubah bersama pasar.

Hanya informasi untuk LLM (advisory); tidak mengubah konfigurasi atau eksekusi.
"""
from __future__ import annotations

import collections
import datetime
import json
import logging
import os
import statistics as st
import subprocess
import sys
import time

log = logging.getLogger("experience")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_JOURNAL = os.path.join(_REPO, "data", "ai_journal", "candidates.jsonl")
_TRADES = os.path.join(_REPO, "data", "trades.jsonl")
_DIGEST = os.path.join(_REPO, "data", "brain", "experience_digest.json")
_LOCK = os.path.join(_REPO, "data", "brain", ".experience_build.lock")

HORIZON_S = 14400            # 4 jam
BIAYA_PCT = 0.35             # ambang "menang" (biaya putaran)
MIN_N_HARI = 30              # n minimum per sisi per hari
MIN_HARI = 5                 # hari berdata cukup minimum
MIN_KONSISTEN = 0.8          # porsi hari searah dengan efek gabungan
MIN_EFEK = 0.3               # poin persen
REFRESH_S = float(os.environ.get("EXPERIENCE_REFRESH_S", "1800") or 1800)

# (kunci, deskripsi untuk prompt, fungsi pemilih kelompok A; pembanding = semua sisanya)
HIPOTESIS = [
    ("rsi_35_45", "kandidat RSI 35-45 dibanding RSI lain", lambda r: r["rsi"] is not None and 35 <= r["rsi"] < 45),
    ("rsi_lt35", "kandidat RSI < 35 dibanding RSI lain", lambda r: r["rsi"] is not None and r["rsi"] < 35),
    ("edge_tinggi", "skor edge bot >= 0.75 dibanding skor lebih rendah", lambda r: r["edge"] is not None and r["edge"] >= 0.75),
    ("conf_tinggi", "kalibrasi keyakinan bot >= 0.80 dibanding lebih rendah", lambda r: r["conf"] is not None and r["conf"] >= 0.80),
    ("btc_bullish", "saat bias BTC bullish dibanding lainnya", lambda r: r["btc"] == "bullish"),
    ("adx_tinggi", "ADX >= 30 dibanding ADX lebih rendah", lambda r: r["adx"] is not None and r["adx"] >= 30),
    ("trap_tinggi", "probabilitas jebakan >= 0.4 dibanding lebih rendah", lambda r: r["trap"] is not None and r["trap"] >= 0.4),
    ("ekspansi_sehat", "ekspansi HEALTHY_EXPANSION dibanding lainnya", lambda r: r["exp"] == "HEALTHY_EXPANSION"),
]


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _load_rows() -> list[dict]:
    cand: dict[str, dict] = {}
    lab: dict[str, float] = {}
    with open(_JOURNAL, encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            try:
                r = json.loads(ln)
            except Exception:
                continue
            k = r.get("kind")
            if k == "candidate":
                ft = r.get("features") or {}
                cand[r["candidate_id"]] = {
                    "ts": r.get("ts"), "pair": r.get("pair"),
                    "rsi": _f(ft.get("rsi_at_entry")), "adx": _f(ft.get("adx_at_entry")),
                    "edge": _f(ft.get("final_edge_score")), "conf": _f(ft.get("calibrated_confidence")),
                    "trap": _f(ft.get("trap_probability")), "btc": ft.get("btc_bias"),
                    "exp": ft.get("expansion_state"),
                }
            elif k == "label" and r.get("horizon_s") == HORIZON_S and r.get("fwd_return_pct") is not None:
                v = _f(r.get("fwd_return_pct"))
                if v is not None:
                    lab[r["candidate_id"]] = v
    rows = []
    for cid, v in lab.items():
        c = cand.get(cid)
        if c and c.get("ts"):
            c = dict(c)
            c["h"] = v
            rows.append(c)
    return rows


def _own_trades() -> dict:
    try:
        T = [json.loads(l) for l in open(_TRADES, encoding="utf-8") if l.strip()]
    except Exception:
        return {}
    pn = [float(t.get("pnl_pct") or 0) for t in T]
    if not pn:
        return {}
    cb = collections.defaultdict(list)
    for t in T:
        c = t.get("confidence_at_entry")
        if isinstance(c, (int, float)):
            cb["%.1f-%.1f" % (int(c * 10) / 10, int(c * 10) / 10 + 0.1)].append(float(t.get("pnl_pct") or 0))
    return {
        "n": len(T), "win_rate": round(sum(1 for x in pn if x > 0) / len(pn) * 100, 1),
        "mean_pnl_pct": round(st.mean(pn), 3), "worst_pnl_pct": round(min(pn), 2),
        "by_confidence": {k: {"n": len(v), "win_rate": round(sum(1 for x in v if x > 0) / len(v) * 100)}
                          for k, v in sorted(cb.items()) if len(v) >= 8},
    }


def build() -> dict:
    t0 = time.time()
    rows = _load_rows()
    byday: dict = collections.defaultdict(list)
    for r in rows:
        byday[datetime.date.fromtimestamp(r["ts"])].append(r)
    efek = []
    for key, desc, sel in HIPOTESIS:
        a_all = [r["h"] for r in rows if sel(r)]
        b_all = [r["h"] for r in rows if not sel(r)]
        if len(a_all) < MIN_N_HARI or len(b_all) < MIN_N_HARI:
            efek.append({"key": key, "desc": desc, "valid": False, "alasan": "data kurang", "n_a": len(a_all)})
            continue
        diff_all = st.mean(a_all) - st.mean(b_all)
        harian = []
        for d, rs in sorted(byday.items()):
            a = [r["h"] for r in rs if sel(r)]
            b = [r["h"] for r in rs if not sel(r)]
            if len(a) >= MIN_N_HARI and len(b) >= MIN_N_HARI:
                harian.append(st.mean(a) - st.mean(b))
        searah = sum(1 for x in harian if (x > 0) == (diff_all > 0))
        valid = (len(harian) >= MIN_HARI and searah / len(harian) >= MIN_KONSISTEN and abs(diff_all) >= MIN_EFEK)
        efek.append({
            "key": key, "desc": desc, "valid": bool(valid), "diff_pct": round(diff_all, 3),
            "n_a": len(a_all), "n_b": len(b_all), "hari_dinilai": len(harian), "hari_searah": searah,
            "win_a": round(sum(1 for x in a_all if x > BIAYA_PCT) / len(a_all) * 100),
            "win_b": round(sum(1 for x in b_all if x > BIAYA_PCT) / len(b_all) * 100),
        })
    out = {
        "updated": time.time(), "horizon_s": HORIZON_S, "journal_rows": len(rows),
        "days": len(byday), "hypotheses_tested": len(HIPOTESIS), "effects": efek,
        "own_trades": _own_trades(), "build_seconds": round(time.time() - t0, 1),
    }
    os.makedirs(os.path.dirname(_DIGEST), exist_ok=True)
    tmp = _DIGEST + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _DIGEST)
    return out


def _maybe_refresh() -> None:
    """Jalankan build di proses terpisah bila digest basi. Tidak memblokir; gagal = diam."""
    try:
        age = time.time() - os.path.getmtime(_DIGEST) if os.path.exists(_DIGEST) else 1e9
        if age < REFRESH_S:
            return
        if os.path.exists(_LOCK) and time.time() - os.path.getmtime(_LOCK) < 900:
            return
        os.makedirs(os.path.dirname(_LOCK), exist_ok=True)
        open(_LOCK, "w").close()
        subprocess.Popen(
            ["nice", "-n", "10", sys.executable, "-m", "core.brain.experience", "--build"],
            cwd=_REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except Exception:  # noqa: BLE001
        log.debug("[EXPERIENCE] refresh gagal dijalankan", exc_info=True)


def get_context() -> str:
    """Blok teks untuk prompt LLM ("" bila belum ada efek yang lolos)."""
    _maybe_refresh()
    try:
        d = json.loads(open(_DIGEST, encoding="utf-8").read())
    except Exception:
        return ""
    lines = []
    for e in d.get("effects", []):
        if not e.get("valid"):
            continue
        arah = "lebih baik" if e["diff_pct"] > 0 else "lebih buruk"
        lines.append("- %s: rata-rata %+.2f poin (%s) pada +4 jam; searah %d dari %d hari; n=%d (menang >0,35%%: %s%% vs %s%%)"
                     % (e["desc"], e["diff_pct"], arah, e["hari_searah"], e["hari_dinilai"], e["n_a"],
                        e.get("win_a", "?"), e.get("win_b", "?")))
    own = d.get("own_trades") or {}
    if own:
        lines.append("- hasil trade bot sendiri: %d trade, menang %.0f%%, rata-rata %+.2f%%, terburuk %.1f%%"
                     % (own["n"], own["win_rate"], own["mean_pnl_pct"], own["worst_pnl_pct"]))
    if not lines:
        return ""
    head = ("\nPENGALAMAN TERUKUR (otomatis dari %d kandidat berlabel, %d hari, %d hipotesis diuji; hanya efek yang "
            "konsisten antar hari ditampilkan):\n" % (d.get("journal_rows", 0), d.get("days", 0), d.get("hypotheses_tested", 0)))
    tail = ("Ini kecenderungan masa lalu pada satu periode pasar, bukan jaminan: pakai sebagai bobot tambahan, "
            "bukan aturan mutlak.\n")
    return head + "\n".join(lines) + "\n" + tail


if __name__ == "__main__":
    if "--build" in sys.argv:
        try:
            r = build()
            print("digest ok: %d baris, %d hari, %.1fs" % (r["journal_rows"], r["days"], r["build_seconds"]))
        finally:
            try:
                os.remove(_LOCK)
            except OSError:
                pass
    else:
        print(get_context())
