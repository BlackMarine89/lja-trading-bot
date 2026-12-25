"""
V2 Auditor — pemeriksa independen atas keputusan Ketua. HANYA MENYAMPAIKAN: tidak memveto, tidak mengubah keputusan,
tidak mengikat Ketua (Ketua boleh mengabaikan; keputusan tetap di Ketua).

Dua bagian:
  1. Pemeriksa Python (deterministik) atas SETIAP keputusan siklus ini — entry, SKIP/VETO, hold, exit:
       angka_tidak_cocok   : angka RSI/ADX yang dikutip Ketua tidak sesuai data kandidat
       pengulangan         : alasan penolakan hampir identik dengan siklus-siklus sebelumnya
       skor_tinggi_ditolak : pair berskor panel tinggi ditolak tanpa dibahas
       berubah_tanpa_alasan: keputusan berbalik dari keputusan sebelumnya tanpa menyebut alasan baru
       hold_berisiko       : HOLD saat harga sangat dekat stop
       keyakinan_tak_sejalan: keyakinan tinggi padahal skor panel rendah
  2. Tinjauan KEPUTUSAN SEBELUMNYA (retrospektif) dari hasil terukur (v2_experience): peluang terlewat, kerugian
     terhindar, dan kalibrasi (mis. SKIP salah >60%).
LLM lokal terlemah (qwen2.5-coder:3b) hanya merangkum temuan menjadi 1-2 kalimat; fakta datang dari kode Python.
Catatan disimpan di v2_memory.db (tabel catatan_auditor) dan dibawa ke prompt Ketua sebagai masukan tidak mengikat.
Tidak pernah melempar: ini bukan jalur keputusan.
"""
from __future__ import annotations

import json
import logging
import re
import time

log = logging.getLogger("v2_auditor")

TOL = 4.0                 # toleransi angka RSI/ADX yang dikutip vs data
SIM_MIN = 0.50            # kemiripan kata (Jaccard) yang dianggap "alasan sama"
KATA_ALASAN_BARU = ("baru", "berubah", "sejak", "kini", "sekarang", "setelah", "naik ke", "turun ke", "pembalikan")
_ANGKA = re.compile(r"\b(RSI|ADX)\b\s*(?:[=:~≈<>]|di|sekitar)?\s*(\d{1,3}(?:\.\d+)?)(?:\s*[-–]\s*(\d{1,3}(?:\.\d+)?))?", re.I)
_ADX_TEKS = re.compile(r"ADX:\s*(\d+(?:\.\d+)?)")


def _tabel_siap():
    from core.brain import v2_memory as vm
    c = vm._conn()
    c.execute("""CREATE TABLE IF NOT EXISTS catatan_auditor(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, run_id TEXT, jalur TEXT, pair TEXT, fungsi TEXT,
        aksi TEXT, jenis TEXT NOT NULL, tingkat TEXT NOT NULL, catatan TEXT NOT NULL, sumber TEXT NOT NULL,
        kunci TEXT)""")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_catatan_kunci ON catatan_auditor(kunci)")
    c.commit()
    return c


def simpan(run_id: str, ts: float, jalur: str, notes: list[dict]) -> int:
    n = 0
    try:
        c = _tabel_siap()
        try:
            for x in notes:
                try:
                    c.execute("INSERT INTO catatan_auditor(ts,run_id,jalur,pair,fungsi,aksi,jenis,tingkat,catatan,sumber,kunci) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                              (ts, run_id, jalur, x.get("pair"), x.get("fungsi"), x.get("aksi"), x["jenis"],
                               x.get("tingkat", "info"), x["catatan"][:400], x.get("sumber", "py"), x.get("kunci")))
                    n += 1
                except Exception:                                  # noqa: BLE001  (kunci ganda = sudah pernah dicatat)
                    continue
            c.commit()
        finally:
            c.close()
    except Exception:                                              # noqa: BLE001
        log.debug("[V2_AUDITOR] simpan gagal", exc_info=True)
    return n


def terbaru(n: int = 20, sejak: float | None = None) -> list[dict]:
    try:
        c = _tabel_siap()
        try:
            q, a = "SELECT * FROM catatan_auditor", []
            if sejak:
                q += " WHERE ts>=?"
                a.append(sejak)
            q += " ORDER BY ts DESC, id DESC LIMIT ?"
            a.append(n)
            return [dict(r) for r in c.execute(q, a).fetchall()]
        finally:
            c.close()
    except Exception:                                              # noqa: BLE001
        return []


def blok_prompt(maks: int = 7, umur_s: float = 3600) -> str:
    """Masukan untuk Ketua ("" bila tidak ada). Eksplisit: tidak mengikat."""
    rows = terbaru(30, sejak=time.time() - umur_s)
    # autopsi trade, pola exit, dan inspeksi sistem berlaku 24 jam (lebih jarang, lebih penting untuk pembelajaran)
    rows += [r for r in terbaru(40, sejak=time.time() - 86400) if r["jenis"] in ("autopsi_profit", "autopsi_loss", "pola_exit", "inspeksi")
             and r not in rows]
    if not rows:
        return ""
    pilih, jenis_ada = [], set()
    prioritas = {"autopsi_profit": 0, "autopsi_loss": 0, "pola_exit": 1, "inspeksi": 1}
    rows = sorted(rows, key=lambda r: (prioritas.get(r["jenis"], 2), -r["ts"]))
    for r in rows:                                                  # prioritas autopsi/pola/inspeksi; satu catatan per (jenis, pair)
        k = (r["jenis"], r["pair"], r["catatan"][:30] if r["jenis"] == "inspeksi" else "")
        if k in jenis_ada or r["sumber"] == "llm":
            continue
        jenis_ada.add(k)
        pilih.append(r)
        if len(pilih) >= maks:
            break
    llm = next((r for r in rows if r["sumber"] == "llm"), None)
    if not pilih and not llm:
        return ""
    baris = [f"- [{r['tingkat'].upper()}] {r['catatan']}" for r in pilih]
    if llm:
        baris.append(f"- [ringkasan model lokal lemah, bisa keliru] {llm['catatan']}")
    return ("\nCATATAN AUDITOR (masukan dari pemeriksa Python + model lokal; TIDAK MENGIKAT — keputusan tetap di Ketua. "
            "Boleh diabaikan; bila kamu mengabaikannya, sebut singkat alasannya):\n" + "\n".join(baris) + "\n")


# ── pemeriksa deterministik ─────────────────────────────────────────────────

def _kata(teks: str) -> set[str]:
    return {w for w in re.findall(r"[a-zA-Z0-9_/\.]+", (teks or "").lower()) if len(w) > 3}


def _jaccard(a: str, b: str) -> float:
    x, y = _kata(a), _kata(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def _adx(tek: str) -> float | None:
    m = _ADX_TEKS.search(tek or "")
    return float(m.group(1)) if m else None


def periksa_siklus(*, keputusan: dict, cand: list[dict], teknikal: dict[str, str], jury: dict, analis: dict,
                   veto: dict, positions: list[dict], analisis_lalu: list[str], riwayat_fn, ts: float,
                   jalur: str = "entry") -> list[dict]:
    notes: list[dict] = []
    analisis = str(keputusan.get("analysis") or "")
    teks_semua = analisis + " " + " ".join(str(x.get("reason", "")) for k in ("entries", "exits", "holds")
                                           for x in keputusan.get(k, []) or [])

    # A. angka yang dikutip vs data kandidat
    data = {"RSI": [float(s["rsi"]) for s in cand if s.get("rsi") not in (None, "")],
            "ADX": [a for a in (_adx(teknikal.get(str(s.get("pair")), "")) for s in cand) if a is not None]}
    seen = set()
    for m in _ANGKA.finditer(teks_semua):
        nama = m.group(1).upper()
        v = data.get(nama)
        if not v or nama in seen:
            continue
        lo = float(m.group(2))
        hi = float(m.group(3)) if m.group(3) else lo
        lo, hi = min(lo, hi), max(lo, hi)
        if lo < min(v) - TOL or hi > max(v) + TOL:
            seen.add(nama)
            notes.append({"jenis": "angka_tidak_cocok", "tingkat": "perhatian", "kunci": f"ang|{ts:.0f}|{nama}",
                          "catatan": f"Ketua menyebut {nama} {m.group(2)}{('–' + m.group(3)) if m.group(3) else ''}, tetapi "
                                     f"{nama} kandidat siklus ini berkisar {min(v):.0f}–{max(v):.0f}. Periksa angka yang dikutip."})

    # B. pengulangan alasan penolakan
    if not keputusan.get("entries") and analisis and analisis_lalu:
        n = 0
        for lalu in analisis_lalu[:4]:
            if _jaccard(analisis, lalu) >= SIM_MIN:
                n += 1
            else:
                break
        if n >= 2:
            notes.append({"jenis": "pengulangan", "tingkat": "perhatian", "kunci": f"ulang|{ts:.0f}",
                          "catatan": f"Alasan penolakan ini hampir identik dengan {n} siklus berturut-turut sebelumnya. "
                                     "Pastikan ada pertimbangan baru pada data terbaru, bukan sekadar mengulang."})

    # C. skor panel tinggi tetapi ditolak tanpa dibahas
    masuk = {str(e.get("pair")) for e in keputusan.get("entries", []) or []}
    for s in cand:
        p = str(s.get("pair"))
        if p in masuk or p in veto:
            continue
        a, j = analis.get(p), jury.get(p)
        if a is not None and j is not None and a >= 0.65 and j >= 60 and not re.search(r"\b" + re.escape(p.split("/")[0]) + r"\b", analisis, re.I):
            notes.append({"jenis": "skor_tinggi_ditolak", "tingkat": "info", "pair": p, "fungsi": "entry", "aksi": "SKIP",
                          "kunci": f"skor|{ts:.0f}|{p}",
                          "catatan": f"{p}: skor analis {a:.2f} dan juri {j:.0f} tinggi, tetapi tidak dipilih dan tidak dibahas "
                                     "dalam alasan Ketua."})

    # D. keputusan berbalik tanpa menyebut alasan baru
    for k, aksi_now in (("entries", "ENTRY"), ("exits", "EXIT"), ("holds", "HOLD")):
        for x in keputusan.get(k, []) or []:
            p = str(x.get("pair"))
            try:
                lalu = riwayat_fn(p, 1)
            except Exception:                                      # noqa: BLE001
                lalu = []
            if not lalu:
                continue
            a0 = lalu[0].get("aksi")
            berbalik = (aksi_now == "ENTRY" and a0 in ("SKIP", "VETO", "DIBUANG_AUDIT")) or \
                       (aksi_now == "EXIT" and a0 == "HOLD") or (aksi_now == "HOLD" and a0 == "EXIT")
            if berbalik and not any(w in str(x.get("reason", "")).lower() for w in KATA_ALASAN_BARU):
                notes.append({"jenis": "berubah_tanpa_alasan", "tingkat": "perhatian", "pair": p, "fungsi": k[:-1],
                              "aksi": aksi_now, "kunci": f"balik|{ts:.0f}|{p}",
                              "catatan": f"{p}: keputusan sebelumnya {a0}, sekarang {aksi_now}, tetapi alasan tidak menyebut "
                                         "apa yang berubah."})

    # E. hold berisiko
    hold = {str(h.get("pair")) for h in keputusan.get("holds", []) or []}
    for p_ in positions or []:
        p = str(p_.get("pair"))
        try:
            cur, sl = float(p_.get("current_price") or 0), float(p_.get("stop_loss") or 0)
            jarak = (cur - sl) / cur * 100 if cur > 0 and sl > 0 else None
        except (TypeError, ValueError):
            jarak = None
        if p in hold and jarak is not None and jarak < 1.5:
            notes.append({"jenis": "hold_berisiko", "tingkat": "perhatian", "pair": p, "fungsi": "hold", "aksi": "HOLD",
                          "kunci": f"holdrisk|{ts:.0f}|{p}",
                          "catatan": f"{p}: HOLD saat harga hanya {jarak:.1f}% di atas stop-loss."})

    # F. keyakinan tinggi tetapi skor panel rendah
    for e in keputusan.get("entries", []) or []:
        p = str(e.get("pair"))
        try:
            conf = float(e.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        if conf >= 0.8 and ((jury.get(p) is not None and jury[p] < 60) or (analis.get(p) is not None and analis[p] < 0.5)):
            notes.append({"jenis": "keyakinan_tak_sejalan", "tingkat": "perhatian", "pair": p, "fungsi": "entry",
                          "aksi": "ENTRY", "kunci": f"conf|{ts:.0f}|{p}",
                          "catatan": f"{p}: keyakinan Ketua {conf:.2f} tinggi, tetapi skor analis {analis.get(p)} / juri "
                                     f"{jury.get(p)} rendah."})
    return notes


# ── tinjauan keputusan sebelumnya ───────────────────────────────────────────

def retrospektif(ts: float) -> list[dict]:
    notes: list[dict] = []
    try:
        from core.brain import v2_experience as vx
        d = vx.get()
    except Exception:                                              # noqa: BLE001
        return notes
    for t in (d.get("terlewat") or [])[:2]:
        notes.append({"jenis": "retro_terlewat", "tingkat": "info", "pair": t["pair"],
                      "kunci": f"retro|lewat|{t['ts']:.0f}|{t['pair']}|{t['aksi']}",
                      "catatan": f"Tinjauan: {t['pair']} ({t['aksi']}) pada {time.strftime('%H:%M', time.localtime(t['ts']))} "
                                 f"kemudian naik {t['ret']:+.2f}% ({t['hz']}); alasan saat itu: {t['alasan'][:90]}"})
    for t in (d.get("terhindar") or [])[:1]:
        notes.append({"jenis": "retro_terhindar", "tingkat": "info", "pair": t["pair"],
                      "kunci": f"retro|hindar|{t['ts']:.0f}|{t['pair']}|{t['aksi']}",
                      "catatan": f"Tinjauan: {t['pair']} ({t['aksi']}) pada {time.strftime('%H:%M', time.localtime(t['ts']))} "
                                 f"kemudian turun {t['ret']:+.2f}% ({t['hz']}) — keputusan tepat."})
    for k, s in (d.get("stat") or {}).items():
        if s.get("n", 0) >= 8:
            blok = s["n"] // 8
            if k == "entry/SKIP" and s["benar_pct"] <= 40:
                notes.append({"jenis": "kalibrasi", "tingkat": "perhatian", "kunci": f"kal|{k}|{blok}",
                              "catatan": f"Kalibrasi: SKIP hanya tepat {s['benar_pct']}% (n={s['n']}); mayoritas pair yang ditolak "
                                         "kemudian naik melebihi biaya. Periksa apakah syarat entry terlalu ketat."})
            elif k == "entry/VETO" and s["benar_pct"] < 50:
                notes.append({"jenis": "kalibrasi", "tingkat": "perhatian", "kunci": f"kal|{k}|{blok}",
                              "catatan": f"Kalibrasi: VETO penantang hanya tepat {s['benar_pct']}% (n={s['n']}) — pair yang di-veto "
                                         "sering justru naik."})
            elif k in ("hold/HOLD", "exit/EXIT") and s["benar_pct"] < 50:
                notes.append({"jenis": "kalibrasi", "tingkat": "perhatian", "kunci": f"kal|{k}|{blok}",
                              "catatan": f"Kalibrasi: {k} hanya tepat {s['benar_pct']}% (n={s['n']})."})
    return notes


def ringkas_llm(notes: list[dict], kritik_fn) -> dict | None:
    """1-2 kalimat dari LLM lokal terlemah yang merangkum temuan (tanpa menambah fakta). None bila gagal."""
    if not notes or kritik_fn is None:
        return None
    temuan = "\n".join(f"- {x['catatan']}" for x in notes[:6])
    prompt = ("Temuan pemeriksa Python atas keputusan Ketua trading:\n" + temuan +
              "\n\nRangkum menjadi 1-2 kalimat masukan singkat untuk Ketua dalam Bahasa Indonesia. "
              "Jangan menambah fakta baru. Balas HANYA JSON: {\"catatan\":\"...\"}")
    try:
        teks, ms, ok = kritik_fn(prompt)
        if not ok:
            return None
        p = json.loads(re.search(r"\{.*\}", teks, re.S).group(0))
        c = " ".join(str(p.get("catatan", "")).split())[:300]
        return {"jenis": "ringkasan_llm", "tingkat": "info", "sumber": "llm", "catatan": c, "ms": ms} if c else None
    except Exception:                                              # noqa: BLE001
        return None


def audit(*, run_id: str, ts: float, jalur: str, keputusan: dict, panel: dict, positions: list[dict],
          analisis_lalu: list[str], teknikal: dict[str, str], riwayat_fn, kritik_fn=None) -> list[dict]:
    """Jalankan semua pemeriksaan siklus ini + tinjauan sebelumnya, simpan, dan kembalikan catatan baru."""
    trace = panel.get("trace") or {}
    notes = periksa_siklus(keputusan=keputusan, cand=panel.get("cand") or [], teknikal=teknikal,
                           jury=trace.get("jury") or {}, analis=trace.get("analis") or {}, veto=panel.get("veto") or {},
                           positions=positions, analisis_lalu=analisis_lalu, riwayat_fn=riwayat_fn, ts=ts, jalur=jalur)
    if jalur == "entry":
        notes += retrospektif(ts)
    llm = ringkas_llm([n for n in notes if n.get("tingkat") == "perhatian"] or notes, kritik_fn) if notes else None
    if llm:
        notes.append(llm)
    baru = []
    for x in notes:
        if simpan(run_id, ts, jalur, [x]):
            baru.append(x)
    return baru
