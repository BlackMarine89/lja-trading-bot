"""
V2 Office — kehidupan kantor tim orkestra di luar siklus trading: memori pantry, memori Ketua, rapat (review, besar),
bantuan lintas unit, dan wawancara Ketua. Semuanya MASUKAN dan HIPOTESIS; hasil harga yang terukur tetap penentu.

Prinsip (disetujui pemilik, 6 Okt 2026):
  * Tim hanya MENGUSULKAN. Perubahan parameter HANYA terjadi setelah pemilik menyetujui usulan (tombol Setuju di
    dashboard, hanya dari localhost/token). Tanpa persetujuan: tidak ada perubahan apa pun.
  * Hanya parameter di daftar putih PARAM yang dapat diubah, dengan batas min/maks. SL/TP, ukuran posisi, batas
    drawdown dan hal-hal risiko lain di luar daftar: hanya boleh jadi catatan/saran manual.
  * Obrolan pantry/wawancara/bantuan berstatus "belum diverifikasi" dan tidak masuk prompt keputusan; ia dibawa ke
    rapat sebagai hipotesis untuk dicek terhadap data.
  * Semua LLM di sini berjalan di thread latar (scheduler) pada jam sepi; kegagalan tidak memengaruhi trading.
Tabel (v2_memory.db): peristiwa_kantor, rapat, usulan, memori_ketua.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import threading
import time

log = logging.getLogger("v2_office")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_BRAIN = os.path.join(_REPO, "data", "brain")
SCHED_PATH = os.path.join(_BRAIN, "office_schedule.json")
OVERRIDE_PATH = os.path.join(_BRAIN, "office_overrides.json")

def _jendela(raw: str) -> list[tuple[int, int]]:
    out = []
    for c in str(raw or "").split(","):
        a, _, b = c.strip().partition("-")
        if a.strip().isdigit() and b.strip().isdigit():
            out.append((int(a), int(b)))
    return out


# Jam rapat mengikuti SESI PASAR di bot (core/ops/wib_trading_session): rapat hanya saat pasar sepi.
#   04-06 WIB = sesi konservatif (paling sepi); 07-10 WIB = pagi (mode normal; trader AS & dunia sudah tidur/belum aktif).
REVIEW_WINDOWS = _jendela(os.environ.get("OFFICE_REVIEW_WINDOWS", "4-6,7-10"))
BESAR_WINDOW = _jendela(os.environ.get("OFFICE_BESAR_WINDOW", "4-6"))[:1] or [(4, 6)]
REVIEW_HOURS = [a for a, _ in REVIEW_WINDOWS]          # untuk tampilan dashboard
PANTRY_EVERY_S = float(os.environ.get("OFFICE_PANTRY_EVERY_S", "420") or 420)
WAWANCARA_EVERY_S = float(os.environ.get("OFFICE_WAWANCARA_EVERY_S", "3300") or 3300)
BANTUAN_EVERY_S = float(os.environ.get("OFFICE_BANTUAN_EVERY_S", "1800") or 1800)
MAX_REVIEW_PER_DAY = 3
AUTOPSI_EVERY_S = float(os.environ.get("AUTOPSI_EVERY_S", "300") or 300)
INSPEKSI_EVERY_S = float(os.environ.get("INSPEKSI_EVERY_S", "10800") or 10800)   # inspeksi sistem Auditor tiap 3 jam

# ════════════════════════════════════════════════════════
# PARAMETER YANG BOLEH DIUBAH (daftar putih, dengan batas)
# ════════════════════════════════════════════════════════
PARAM: dict[str, dict] = {
    "veto_threshold": {"label": "Ambang veto penantang", "tipe": float, "min": 0.6, "max": 0.95, "src": ("o2", "VETO_THRESHOLD")},
    "min_jury": {"label": "Skor juri minimum untuk entry", "tipe": float, "min": 30.0, "max": 80.0, "src": ("o2", "MIN_JURY_BUY")},
    "min_confidence": {"label": "Keyakinan Ketua minimum", "tipe": float, "min": 0.5, "max": 0.9, "src": ("o2", "MIN_CONFIDENCE")},
    "risk_block_score": {"label": "Skor risk yang memblokir", "tipe": float, "min": 0.6, "max": 0.95, "src": ("o2", "RISK_BLOCK_SCORE")},
    "max_cand": {"label": "Jumlah kandidat dinilai per siklus", "tipe": int, "min": 4, "max": 16, "src": ("o2", "MAX_CAND")},
    "shortlist_n": {"label": "Ukuran shortlist", "tipe": int, "min": 10, "max": 30, "src": ("env", "ORCH_SHORTLIST_N", 20)},
    "rest_after": {"label": "Penolakan berturut sebelum pair diistirahatkan", "tipe": int, "min": 2, "max": 6, "src": ("env", "ORCH_REST_AFTER", 3)},
    "rest_min": {"label": "Lama istirahat pair (menit)", "tipe": int, "min": 15, "max": 120, "src": ("env", "ORCH_REST_MIN", 45)},
    "hold_interval_s": {"label": "Interval tinjauan hold (detik)", "tipe": int, "min": 60, "max": 600, "src": ("env", "LLM_HOLD_INTERVAL_S", 120)},
    "entry_cooldown_s": {"label": "Interval siklus entry (detik)", "tipe": int, "min": 300, "max": 1800, "src": ("env", "LLM_ENTRY_COOLDOWN_S", 900)},
    # ── zona otonom v3.2 (env dibaca saat dipakai, jadi langsung berlaku) ──
    "cost_min_net_rr": {"label": "Net RR minimum gerbang biaya", "tipe": float, "min": 1.2, "max": 3.0, "src": ("env", "COST_MIN_NET_RR", 2.0)},
    "cost_sl_min": {"label": "SL minimum (%)", "tipe": float, "min": 2.0, "max": 6.0, "src": ("env", "COST_HARD_SL_MIN_PCT", 4.0)},
    "cost_sl_max": {"label": "SL maksimum (%)", "tipe": float, "min": 5.0, "max": 10.0, "src": ("env", "COST_HARD_SL_MAX_PCT", 8.0)},
    "tier_entry_min_skor": {"label": "Skor juri minimum entry tim", "tipe": float, "min": 50.0, "max": 85.0, "src": ("env", "TIER_ENTRY_MIN_SKOR", 65.0)},
    "tier_sehat_pnl_min": {"label": "PnL minimum posisi sehat (%)", "tipe": float, "min": -3.0, "max": 0.0, "src": ("env", "TIER_SEHAT_PNL_MIN", -1.0)},
    "tier_sehat_dsl_min": {"label": "Jarak minimum ke SL (%)", "tipe": float, "min": 1.5, "max": 6.0, "src": ("env", "TIER_SEHAT_DSL_MIN", 3.0)},
    "tier_sehat_retrace_max": {"label": "Retrace maksimum posisi sehat (%)", "tipe": float, "min": 20.0, "max": 60.0, "src": ("env", "TIER_SEHAT_RETRACE_MAX", 40.0)},
    "tier_sehat_pqs_min": {"label": "PQS minimum posisi sehat", "tipe": float, "min": 0.4, "max": 0.7, "src": ("env", "TIER_SEHAT_PQS_MIN", 0.53)},
    "tier_sehat_umur_min": {"label": "Umur maksimum tinjauan python (menit)", "tipe": float, "min": 30.0, "max": 180.0, "src": ("env", "TIER_SEHAT_MAX_UMUR_MIN", 90.0)},
    "tier_ketua_pnl": {"label": "PnL yang memanggil Ketua (%)", "tipe": float, "min": -6.0, "max": -1.5, "src": ("env", "TIER_KETUA_PNL_PCT", -3.0)},
    "gaya_adx_trend": {"label": "Ambang ADX 4H untuk tren kuat (swing panjang)", "tipe": float, "min": 20.0, "max": 40.0, "src": ("env", "GAYA_ADX_TREND", 25.0)},
    "gaya_adx_range": {"label": "Ambang ADX 4H di bawahnya dianggap sideways (intraday)", "tipe": float, "min": 12.0, "max": 24.0, "src": ("env", "GAYA_ADX_RANGE", 18.0)},
    "gate_rsi_max": {"label": "Gerbang RSI entry maksimum", "tipe": float, "min": 60.0, "max": 90.0, "src": ("mod", "core.risk.gate_rsi_masuk", "AMBANG", "GATE_RSI_MAX_MASUK")},
    "gate_vol_ratio_max": {"label": "Gerbang volume-ratio entry maksimum", "tipe": float, "min": 0.8, "max": 3.0, "src": ("mod", "core.risk.gate_volume_masuk", "AMBANG_TOLAK", "GATE_VOLUME_TOLAK_ABOVE")},
}


_BUTUH = {"tier_": "core.brain.v2_tier", "cost_": "core.risk.cost_gate"}


def tersedia(nama: str) -> bool:
    """Parameter hanya otonom bila modul yang memakainya terpasang di mesin ini (gerbang RSI/volume hanya di Windows, tier hanya bila v2_tier ada)."""
    p = PARAM[nama]
    try:
        import importlib
        for awal, modul in _BUTUH.items():
            if nama.startswith(awal):
                importlib.import_module(modul)
        if p["src"][0] == "mod":
            importlib.import_module(p["src"][1])
        return True
    except Exception:                                              # noqa: BLE001
        return False


def nilai_sekarang(nama: str):
    p = PARAM[nama]
    if p["src"][0] == "mod":
        import importlib
        return p["tipe"](getattr(importlib.import_module(p["src"][1]), p["src"][2]))
    if p["src"][0] == "o2":
        from core.brain import orchestrator_v2 as o2
        return getattr(o2, p["src"][1])
    return p["tipe"](float(os.environ.get(p["src"][1], p["src"][2]) or p["src"][2]))


def _set_nilai(nama: str, v) -> None:
    p = PARAM[nama]
    if p["src"][0] == "mod":
        import importlib
        setattr(importlib.import_module(p["src"][1]), p["src"][2], p["tipe"](v))
        os.environ[p["src"][3]] = str(p["tipe"](v))
        return
    if p["src"][0] == "o2":
        from core.brain import orchestrator_v2 as o2
        setattr(o2, p["src"][1], p["tipe"](v))
    else:
        os.environ[p["src"][1]] = str(p["tipe"](v))


def _jepit(nama: str, v):
    p = PARAM[nama]
    v = float(v)
    v = min(max(v, p["min"]), p["max"])
    return p["tipe"](round(v)) if p["tipe"] is int else round(v, 3)


def _muat_override() -> dict:
    try:
        return json.loads(open(OVERRIDE_PATH, encoding="utf-8").read())
    except Exception:                                              # noqa: BLE001
        return {}


def _simpan_override(d: dict) -> None:
    os.makedirs(os.path.dirname(OVERRIDE_PATH), exist_ok=True)
    tmp = OVERRIDE_PATH + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, OVERRIDE_PATH)


def terapkan_override_tersimpan() -> int:
    """Dipanggil saat bot start: pulihkan parameter yang SUDAH disetujui pemilik sebelumnya."""
    n = 0
    for k, v in _muat_override().items():
        if k in PARAM and tersedia(k):
            try:
                _set_nilai(k, _jepit(k, v))
                n += 1
            except Exception:                                      # noqa: BLE001
                log.warning("[OFFICE] override %s gagal dipulihkan", k)
    return n


# ════════════════════════════════════════════════════════
# DATABASE
# ════════════════════════════════════════════════════════
_siap: set[str] = set()


def _c():
    from core.brain import v2_memory as vm
    c = vm._conn()
    if vm.DB_PATH not in _siap:
        c.execute("""CREATE TABLE IF NOT EXISTS peristiwa_kantor(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
            jenis TEXT NOT NULL, aktor TEXT, lawan TEXT, teks_a TEXT, teks_b TEXT, topik TEXT, status TEXT, ref INTEGER, data TEXT)""")
        c.execute("CREATE INDEX IF NOT EXISTS ix_pk_jenis ON peristiwa_kantor(jenis, ts)")
        c.execute("""CREATE TABLE IF NOT EXISTS rapat(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, jenis TEXT NOT NULL,
            agenda TEXT, notulen TEXT, peserta TEXT, status TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS usulan(id INTEGER PRIMARY KEY AUTOINCREMENT, rapat_id INTEGER, ts REAL NOT NULL,
            param TEXT, nilai_lama REAL, nilai_baru REAL, judul TEXT, alasan TEXT, risiko TEXT, status TEXT NOT NULL,
            ts_putus REAL, ts_terap REAL, nilai_asli REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS memori_ketua(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, jenis TEXT,
            teks TEXT NOT NULL, sumber TEXT, kunci TEXT UNIQUE)""")
        c.commit()
        _siap.add(vm.DB_PATH)
    return c


def _q(sql: str, a: tuple = (), one: bool = False):
    try:
        c = _c()
        try:
            rows = [dict(r) for r in c.execute(sql, a).fetchall()]
        finally:
            c.close()
        return (rows[0] if rows else None) if one else rows
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] query gagal", exc_info=True)
        return None if one else []


def _w(sql: str, a: tuple = ()) -> int:
    try:
        c = _c()
        try:
            cur = c.execute(sql, a)
            c.commit()
            return cur.lastrowid or 0
        finally:
            c.close()
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] tulis gagal", exc_info=True)
        return 0


def catat_peristiwa(jenis: str, aktor: str | None, lawan: str | None, teks_a: str, teks_b: str = "", topik: str = "",
                    status: str = "belum_diverifikasi", ref: int | None = None, data: dict | None = None) -> int:
    eid = _w("INSERT INTO peristiwa_kantor(ts,jenis,aktor,lawan,teks_a,teks_b,topik,status,ref,data) VALUES(?,?,?,?,?,?,?,?,?,?)",
             (time.time(), jenis, aktor, lawan, teks_a[:500], teks_b[:500], topik[:80], status, ref,
              json.dumps(data, ensure_ascii=False) if data else None))
    try:
        _ingat_dari_peristiwa(jenis, aktor, lawan, teks_a, teks_b, topik, data, eid)
    except Exception:                                              # noqa: BLE001
        pass
    return eid


def peristiwa_sejak(id0: int, limit: int = 60) -> list[dict]:
    rows = _q("SELECT * FROM peristiwa_kantor WHERE id>? ORDER BY id LIMIT ?", (id0, limit))
    for r in rows:
        r["data"] = json.loads(r["data"]) if r.get("data") else None
    return rows


def id_terakhir() -> int:
    r = _q("SELECT MAX(id) m FROM peristiwa_kantor", one=True)
    return int((r or {}).get("m") or 0)


def hipotesis_terbaru(n: int = 12, sejak: float | None = None) -> list[dict]:
    a, q = [], "SELECT id,ts,jenis,aktor,lawan,teks_a,teks_b,topik,status,data FROM peristiwa_kantor WHERE jenis IN ('pantry','wawancara','bantuan')"
    if sejak:
        q += " AND ts>=?"
        a.append(sejak)
    rows = _q(q + " ORDER BY ts DESC LIMIT ?", tuple(a) + (n,))
    for r in rows:
        r["data"] = json.loads(r["data"]) if r.get("data") else None
    return rows


# ════════════════════════════════════════════════════════
# DATA BANTU
# ════════════════════════════════════════════════════════

def _o2():
    from core.brain import orchestrator_v2 as o2
    return o2


def agen_keys() -> list[str]:
    o2 = _o2()
    ks = []
    for stage, lst in (("analis_pasar", o2.ANALIS_PASAR), ("analis_konteks", o2.ANALIS_KONTEKS), ("penantang", o2.PENANTANG),
                       ("risk_reviewer", o2.RISK_REVIEWER), ("juri", o2.JURI)):
        ks += [f"{stage}|{m['name']}" for m in lst]
    ks += [f"keuangan|{m['name']}" for m in (list(getattr(o2, "KEUANGAN", [])) + [x for x in (getattr(o2, "BENDAHARA", None), getattr(o2, "AKUNTAN", None)) if x])]
    ks += [f"panel_posisi|{m['name']}" for m in o2.PANEL_POSISI_ANALIS + [x for x in (o2.PANEL_POSISI_PENANTANG, o2.PANEL_POSISI_RISK) if x]]
    ks += [f"ketua|{o2.KETUA['name']}", f"auditor|{o2.AUDITOR['name']}", f"auditor|{o2.PENGAWAS['name']}"]
    return ks


def _posisi_terbuka() -> list[dict]:
    try:
        P = json.load(open(os.path.join(_REPO, "data", "paper_positions.json"), encoding="utf-8"))
        return list(P.values()) if isinstance(P, dict) else list(P)
    except Exception:                                              # noqa: BLE001
        return []


def _slot_penuh() -> bool:
    try:
        return len(_posisi_terbuka()) >= int(os.environ.get("MAX_OPEN_POSITIONS", "8") or 8)
    except Exception:                                              # noqa: BLE001
        return False


def _gerbang_tutup() -> bool:
    try:
        d = json.load(open(os.path.join(_BRAIN, "orchestrator_state.json"), encoding="utf-8"))
        return bool(d.get("entries_diblokir"))
    except Exception:                                              # noqa: BLE001
        return False


def _ringkasan_portofolio() -> str:
    P = _posisi_terbuka()
    baris = [f"Posisi terbuka: {len(P)}" + (" (" + ", ".join(str(p.get("pair")) for p in P[:8]) + ")" if P else "")]
    try:
        with open(os.path.join(_REPO, "logs", "trading_bot.log"), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            tail = f.read().decode("utf-8", "replace")
        m = re.findall(r"\[STATS\][^\n]*", tail)
        if m:
            baris.append(m[-1][:140])
        m = re.findall(r"\[EQUITY_BREAKDOWN\][^\n]*", tail)
        if m:
            baris.append(m[-1][:200])
    except Exception:                                              # noqa: BLE001
        pass
    try:
        T = [json.loads(l) for l in open(os.path.join(_REPO, "data", "trades.jsonl"), encoding="utf-8") if l.strip()]
        baris.append(f"Trade tertutup total: {len(T)}" + (f"; 3 terakhir pnl% {[round(float(t.get('pnl_pct') or 0), 2) for t in T[-3:]]}" if T else ""))
    except Exception:                                              # noqa: BLE001
        pass
    return "\n".join(baris)


def kpi_unit(window_s: float = 7 * 86400) -> dict:
    """KPI per unit (stage): panggilan, % jawaban valid, p50, % dibatalkan kuorum, rata-rata skill (bila cukup data)."""
    try:
        from core.brain import llm_team_stats as lts
        rep = lts.get_report(window_s)
    except Exception:                                              # noqa: BLE001
        return {}
    out: dict[str, dict] = {}
    for key, m in (rep.get("models") or {}).items():
        st = m.get("stage")
        u = out.setdefault(st, {"calls": 0, "ok": 0, "cancel": 0, "p50": [], "skill": [], "models": []})
        u["calls"] += m.get("calls", 0)
        u["ok"] += m.get("ok", 0)
        u["cancel"] += m.get("cancelled", 0)
        if m.get("p50_ms"):
            u["p50"].append(m["p50_ms"])
        q = m.get("kualitas") or {}
        if q.get("cukup") and q.get("skill_rho") is not None:
            u["skill"].append(q["skill_rho"])
        u["models"].append({"model": m.get("model"), "calls": m.get("calls", 0), "ok_pct": m.get("ok_pct"),
                            "cancel": m.get("cancelled", 0)})
    for st, u in out.items():
        u["ok_pct"] = round(100 * u["ok"] / u["calls"]) if u["calls"] else None
        u["cancel_pct"] = round(100 * u["cancel"] / u["calls"]) if u["calls"] else None
        u["p50_s"] = round(sorted(u["p50"])[len(u["p50"]) // 2] / 1000, 1) if u["p50"] else None
        u["skill_rho"] = round(sum(u["skill"]) / len(u["skill"]), 2) if u["skill"] else None
        for k in ("p50", "skill", "ok", "cancel"):
            u.pop(k, None)
    return out


# ════════════════════════════════════════════════════════
# MEMORI KETUA
# ════════════════════════════════════════════════════════

def _upsert_memori(kunci: str, jenis: str, teks: str, sumber: str = "auto") -> None:
    now = time.time()
    if _q("SELECT id FROM memori_ketua WHERE kunci=?", (kunci,), one=True):
        _w("UPDATE memori_ketua SET ts=?, teks=?, jenis=?, sumber=? WHERE kunci=?", (now, teks[:400], jenis, sumber, kunci))
    else:
        _w("INSERT INTO memori_ketua(ts,jenis,teks,sumber,kunci) VALUES(?,?,?,?,?)", (now, jenis, teks[:400], sumber, kunci))


def perbarui_catatan_ketua() -> int:
    """Catatan pribadi Ketua yang disusun dari FAKTA terukur (kinerja unit, akurasi keputusan, hasil rapat)."""
    n = 0
    label = {"analis_pasar": "Analis Pasar", "analis_konteks": "Analis Konteks", "panel_posisi": "Panel Posisi",
             "penantang": "Penantang", "risk_reviewer": "Risk Reviewer", "juri": "Juri", "auditor": "Auditor lokal"}
    for st, u in kpi_unit().items():
        if st in label and (u.get("calls") or 0) >= 10:
            tr = f"{label[st]}: {u['ok_pct']}% jawaban valid, median {u['p50_s']} dtk" + (
                f", {u['cancel_pct']}% dibatalkan kuorum" if u.get("cancel_pct") else "") + (
                f", skill rata-rata ρ={u['skill_rho']}" if u.get("skill_rho") is not None else "")
            _upsert_memori(f"unit|{st}", "unit", tr)
            n += 1
    try:
        from core.brain import v2_experience as vx
        for k, s in (vx.get().get("stat") or {}).items():
            if s.get("n", 0) >= 8:
                _upsert_memori(f"akurasi|{k}", "akurasi", f"{k} tepat {s['benar_pct']}% (n={s['n']}, rata-rata return maju {s['rata_ret']:+.2f}%)")
                n += 1
    except Exception:                                              # noqa: BLE001
        pass
    return n


def blok_prompt_ketua(maks: int = 7) -> str:
    rows = _q("SELECT jenis,teks FROM memori_ketua ORDER BY CASE jenis WHEN 'pemilik' THEN 0 WHEN 'rapat' THEN 0 WHEN 'akurasi' THEN 1 "
              "WHEN 'wawancara' THEN 2 ELSE 3 END, ts DESC LIMIT ?", (maks,))
    if not rows:
        return ""
    return ("\nCATATAN PRIBADI KETUA (ingatanmu sendiri: kinerja unit, akurasi keputusan, hasil rapat; fakta terukur, bukan perintah):\n"
            + "\n".join(f"- {r['teks']}" for r in rows) + "\n")


_WARIS = {"ok": False}


def warisi_memori_ketua(nama: str) -> int:
    """Memori jabatan Ketua mengikuti JABATAN, bukan model (18 Okt 2026): saat Ketua berganti model (glm-5.2 -> qwen3.8-max),
    catatan memori_agen 'ketua|<lama>' dipindah ke 'ketua|<baru>' agar Ketua baru membawa ingatan pendahulunya.
    Riwayat peristiwa (peristiwa_kantor) tidak diubah: tetap tercatat atas nama model yang melakukannya saat itu."""
    baru = f"ketua|{nama}"
    try:
        n = _q("SELECT COUNT(*) AS n FROM memori_agen WHERE agen LIKE 'ketua|%' AND agen != ?", (baru,), one=True)["n"]
        if n:
            _w("UPDATE memori_agen SET agen=? WHERE agen LIKE 'ketua|%' AND agen != ?", (baru, baru))
            log.warning("[OFFICE] %d memori Ketua diwariskan ke %s", n, baru)
        return int(n or 0)
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] warisi memori Ketua gagal", exc_info=True)
        return 0


def blok_prompt_ketua_lengkap(maks: int = 7) -> str:
    """Catatan pribadi + monitor ekuitas (selalu ada walau catatan kosong)."""
    try:
        mon = blok_monitor_ketua()
    except Exception:                                              # noqa: BLE001
        mon = ""
    return blok_prompt_ketua(maks) + mon


# ════════════════════════════════════════════════════════
# OBROLAN PANTRY (memori percakapan sampingan)
# ════════════════════════════════════════════════════════
_SANTAI_LOBBY = [("Layar sambutannya bagus ya, statistiknya langsung terlihat.", "Iya, jadi ingat berapa banyak keputusan yang sudah kita buat."),
                 ("Sofa lobby ini nyaman banget.", "Jangan ketiduran, sebentar lagi ada siklus."), ("Tamunya belum datang, lobby sepi.", "Lebih enak buat ngobrol."),
                 ("Resepsionisnya lagi libur ya?", "Namanya juga kantor robot 🤖"), ("Lampu gantung di lobby bikin suasana hangat.", "Pas buat mikirin strategi pelan-pelan.")]
_SANTAI = [("Kopinya enak banget hari ini ☕", "Setuju, mesin barunya mantap."), ("Pasar lagi sepi, enak ngopi dulu.", "Jangan lengah, bisa bergerak tiba-tiba."),
           ("Ada yang mau camilan?", "Kerupuk di laci kedua!"), ("Capek juga nunggu hasil analisis.", "Sabar, kuorumnya hampir kumpul."),
           ("Menurutmu BTC bakal naik?", "Aku cuma analis, bukan peramal 😄"), ("Rapat tadi panjang banget.", "Namanya juga sidang tim."),
           ("Ada yang tahu jadwal berita CPI?", "Cek kalender narasi, itu tugas kimi-k3.")]


def _pendek(t, n=64):
    return re.sub(r"^tidak dipilih Ketua; ?", "", str(t or ""))[:n]


def topik_pantry(lokasi: str = "pantry") -> tuple[str, str, str, str | None]:
    """(teks_a, teks_b, topik, hipotesis). Topik berbasis data nyata (65%) atau obrolan santai."""
    T: list[tuple[str, str, str, str | None]] = []
    try:
        from core.brain import v2_experience as vx, v2_auditor as va
        d = vx.get()
        for t in (d.get("terlewat") or [])[:2]:
            T.append((f"Eh, ingat {t['pair']} yang kita {t['aksi'].split('/')[1]}? Sempat naik {t['ret']}% lho.",
                      f"Iya... waktu itu {_pendek(t['alasan'])}. Mungkin kita terlalu hati-hati.", "terlewat",
                      f"Penolakan {t['pair']} ({t['aksi']}) mungkin terlalu ketat"))
        for t in (d.get("terhindar") or [])[:1]:
            T.append((f"{t['pair']} yang kita {t['aksi'].split('/')[1]} ternyata turun {abs(t['ret'])}%.", "Syukur nggak jadi masuk. Itu namanya selamat.", "terhindar", None))
        for k in ("entry/SKIP", "entry/VETO"):
            s = (d.get("stat") or {}).get(k)
            if s and s["n"] >= 8:
                T.append((f"Akurasi {k.split('/')[1]} kita {s['benar_pct']}% dari {s['n']} keputusan.",
                          "Hmm, masih mirip lempar koin. Perlu dikalibrasi." if s["benar_pct"] < 55 else "Lumayan, tapi jangan cepat puas.", "akurasi",
                          f"{k.split('/')[1]} kurang akurat ({s['benar_pct']}%) — periksa ambang" if s["benar_pct"] < 55 else None))
        for x in [r for r in va.terbaru(10) if r["tingkat"] == "perhatian"][:2]:
            T.append((f"Auditor bilang: \"{_pendek(x['catatan'], 70)}\"", "Catatan diterima. Keputusan akhir tetap di Ketua kok.", "auditor", None))
    except Exception:                                              # noqa: BLE001
        pass
    for p in _posisi_terbuka()[:2]:
        T.append((f"{p.get('pair')} masih kita HOLD ya?", "Selama tesis valid dan jauh dari stop, santai dulu.", "hold", None))
    if T and random.random() < 0.65:
        return random.choice(T)
    a, b = random.choice(_SANTAI_LOBBY if (lokasi == "lobby" and random.random() < 0.6) else _SANTAI)
    return a, b, "santai", None


def obrolan_pantry_baru() -> int:
    ks = agen_keys()
    if len(ks) < 2:
        return 0
    a, b = random.sample(ks, 2)
    lokasi = "lobby" if random.random() < 0.4 else "pantry"          # tempat berkumpul: pantry atau lobby (penyimpanan percakapan sama)
    ta, tb, topik, hip = topik_pantry(lokasi)
    data = {"lokasi": lokasi}
    if hip:
        data["hipotesis"] = hip
    return catat_peristiwa("pantry", a, b, ta, tb, topik, "belum_diverifikasi", data=data)


# ════════════════════════════════════════════════════════
# PANGGILAN LLM (thread latar)
# ════════════════════════════════════════════════════════

def _perbaiki_json(teks: str) -> dict | None:
    """Perbaiki JSON yang TERPOTONG (token habis di tengah jawaban): buang butir terakhir yang belum lengkap lalu tutup kurung.
    Mengembalikan dict objek utama (bukan objek bersarang pertama seperti salvage umum), atau None."""
    t = (teks or "").strip()
    i = t.find("{")
    if i < 0:
        return None
    t = t[i:]
    try:
        j = json.loads(t)
        return j if isinstance(j, dict) else None
    except Exception:                                              # noqa: BLE001
        pass
    for cut in range(len(t), max(len(t) - 1500, 1), -1):          # coba potong dari belakang pada batas elemen
        if t[cut - 1] not in ('"', "}", "]", ",") and not t[cut - 1].isdigit() and t[cut - 1] not in "el":
            continue
        frag = t[:cut].rstrip().rstrip(",")
        stack, in_str, esc = [], False, False
        for ch in frag:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack:
                stack.pop()
        if in_str:
            continue
        try:
            j = json.loads(frag + "".join(reversed(stack)))
            if isinstance(j, dict) and j:
                return j
        except Exception:                                          # noqa: BLE001
            continue
    return None


def lokal_ringan_aktif() -> bool:
    """Tugas ringan (wawancara, refleksi, post-mortem, pelajaran Akuntan) dikerjakan LLM lokal bila LOKAL_TUGAS_RINGAN=on dan Mac cukup lega."""
    if os.environ.get("LOKAL_TUGAS_RINGAN", "off").strip().lower() not in ("1", "on", "true", "yes"):
        return False
    try:
        from core.brain import llm_lucky as _lk
        if _lk.siap():                                              # PC Lucky yang mengerjakan: memori Mac tidak terbebani
            return True
        from core.brain import llm_gate as _g
        return _g.memori_aman()
    except Exception:                                              # noqa: BLE001
        return False


def _tanya_banyak(daftar: list[tuple[str, str]], system: str, timeout: float = 70, lokal: set[str] | None = None, ringan: bool = False) -> list[dict]:
    """[(model, prompt)] -> [{'model','ok','teks','json'}] paralel. Tidak melempar.
    ringan=True: tugas berisiko rendah -> model lokal (qwen3:8b) menggantikan model cloud bila lokal_ringan_aktif(); nama model asli dipertahankan di hasil."""
    import aiohttp
    o2 = _o2()
    lokal = lokal or set()
    paksa = bool(ringan) and lokal_ringan_aktif()
    lm = os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b").strip()

    async def go():
        sem = asyncio.Semaphore(6)
        async with aiohttp.ClientSession() as sess:
            async def one(m, p):
                if paksa and m not in lokal:
                    r = await o2._call_local(sess, lm, p, system, max(timeout, 120), "rendah")
                    if not r.get("ok"):                                    # lokal gagal/penuh: kembali ke cloud
                        r = await o2._call_cloud(sess, sem, m, p, system, timeout)
                elif m in lokal:
                    r = await o2._call_local(sess, m, p, system, 40)
                else:
                    r = await o2._call_cloud(sess, sem, m, p, system, timeout)
                j = o2._json_dari_teks(r.get("response", "")) if r.get("ok") else None
                if r.get("ok"):
                    jp = _perbaiki_json(r.get("response", ""))      # jawaban terpotong: ambil objek UTAMA yang diperbaiki, bukan objek bersarang
                    if isinstance(jp, dict) and (not isinstance(j, dict) or len(jp) > len(j)):
                        j = jp
                return {"model": m, "ok": bool(r.get("ok")), "teks": r.get("response", ""), "json": j if isinstance(j, dict) else None,
                        "ms": r.get("latency_ms")}
            return await asyncio.gather(*[one(m, p) for m, p in daftar], return_exceptions=True)
    try:
        res = asyncio.run(go())
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] panggilan LLM gagal", exc_info=True)
        return [{"model": m, "ok": False, "teks": "", "json": None} for m, _ in daftar]
    return [r if isinstance(r, dict) else {"model": daftar[i][0], "ok": False, "teks": "", "json": None} for i, r in enumerate(res)]


def _stage_dari_model(model: str) -> str | None:
    for k in agen_keys():
        if k.endswith("|" + model):
            return k.split("|")[0]
    return None


# ════════════════════════════════════════════════════════
# WAWANCARA KETUA & BANTUAN LINTAS UNIT
# ════════════════════════════════════════════════════════

def _titik_data_model() -> tuple[str, str, str] | None:
    """(model, pair, deskripsi) — skor sebuah model yang berselisih dengan hasil harga (bahan wawancara)."""
    try:
        from core.brain import llm_team_stats as lts
        runs = lts.load_runs()[-40:]
        labels = json.load(open(lts.LABELS_PATH, encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return None
    kand = []
    for r in runs:
        ts = r.get("ts", 0)
        for jenis in ("analis", "juri"):
            for model, sk in ((r.get("skor_model") or {}).get(jenis) or {}).items():
                for pair, s in (sk or {}).items():
                    lab = labels.get(f"{ts:.0f}|{pair}") or {}
                    f = lab.get("f4") if lab.get("f4") is not None else lab.get("f1")
                    if f is None:
                        continue
                    tinggi = (s >= 0.65) if jenis == "analis" else (s >= 65)
                    rendah = (s <= 0.35) if jenis == "analis" else (s <= 35)
                    if (tinggi and f < -0.5) or (rendah and f > 0.8):
                        hz = "4 jam" if lab.get("f4") is not None else "1 jam"
                        kand.append((model, pair, f"memberi skor {s} untuk {pair} pada {time.strftime('%H:%M', time.localtime(ts))}; "
                                                  f"harganya {f:+.2f}% dalam {hz} sesudahnya"))
    return random.choice(kand) if kand else None


def wawancara_acak() -> int:
    """Ketua mengajak satu pekerja mengobrol: pertanyaan spesifik berbasis data (bukan opini tentang orang lain)."""
    o2 = _o2()
    ketua = f"ketua|{o2.KETUA['name']}"
    dp = _titik_data_model()
    if dp:
        model, pair, desk = dp
        q = f"{model}, kamu {desk}. Menurutmu apa yang mungkin terlewat saat itu?"
        prompt = (f"Ketua tim trading bertanya kepadamu: \"{q}\" Jawab jujur dalam 1-2 kalimat Bahasa Indonesia, tanpa mengarang "
                  "data baru. Balas JSON: {\"jawaban\":\"...\"}")
        stage = _stage_dari_model(model)
        topik = "skor_vs_hasil"
    else:
        kp = kpi_unit()
        cand = [(s, u) for s, u in kp.items() if s in ("analis_pasar", "analis_konteks", "penantang", "risk_reviewer", "juri") and u.get("calls", 0) >= 10]
        if not cand:
            return 0
        s, u = random.choice(cand)
        mdl = random.choice(u["models"])["model"]
        model, stage = mdl, s
        q = f"{mdl}, unitmu ({s}) menjawab valid {u['ok_pct']}% dan {u.get('cancel_pct') or 0}% dibatalkan kuorum. Apa kendalanya menurutmu?"
        prompt = f"Ketua tim trading bertanya kepadamu: \"{q}\" Jawab 1-2 kalimat Bahasa Indonesia. Balas JSON: {{\"jawaban\":\"...\"}}"
        topik = "kinerja_unit"
    r = _tanya_banyak([(model, prompt)], "Kamu anggota tim trading AI. Jawab ringkas dan jujur. Balas HANYA JSON.", 60, ringan=True)[0]
    jw = ((r.get("json") or {}).get("jawaban") or "").strip() if r.get("ok") else ""
    if not jw:
        return 0
    aktor_b = f"{stage}|{model}" if stage else model
    eid = catat_peristiwa("wawancara", ketua, aktor_b, q, " ".join(jw.split())[:300], topik, "hipotesis", data={"hipotesis": " ".join(jw.split())[:200]})
    _upsert_memori(f"wawancara|{model}|{topik}", "wawancara", f"Wawancara {model} ({topik}): {' '.join(jw.split())[:200]}", "wawancara")
    return eid


def bantuan_postmortem() -> int:
    """Saat sepi: satu analis membantu menganalisis keputusan lama yang terbukti keliru (hipotesis untuk rapat)."""
    try:
        from core.brain import v2_experience as vx
        d = vx.get()
    except Exception:                                              # noqa: BLE001
        return 0
    cand = (d.get("terlewat") or [])[:3]
    if not cand:
        return 0
    t = random.choice(cand)
    model = random.choice(["deepseek-v4-pro:0813", "mistral-large-3:675b", "kimi-k2.6"])
    prompt = (f"Keputusan tim: {t['aksi']} untuk {t['pair']} pada {time.strftime('%H:%M', time.localtime(t['ts']))}; alasan saat itu: "
              f"\"{t['alasan']}\". Hasilnya harga {t['ret']:+.2f}% dalam {t['hz']} sesudahnya. Tuliskan SATU hipotesis singkat mengapa "
              "keputusan itu meleset dan apa yang bisa dicek di data lain. Balas JSON: {\"hipotesis\":\"...\"}")
    r = _tanya_banyak([(model, prompt)], "Kamu analis tim trading AI yang membantu post-mortem. Balas HANYA JSON.", 60, ringan=True)[0]
    h = ((r.get("json") or {}).get("hipotesis") or "").strip() if r.get("ok") else ""
    if not h:
        return 0
    h = " ".join(h.split())[:260]
    stage = _stage_dari_model(model)
    return catat_peristiwa("bantuan", f"{stage}|{model}" if stage else model, None, f"Membantu post-mortem {t['pair']}: {h}", "", "postmortem",
                           "hipotesis", data={"hipotesis": h, "pair": t["pair"]})



# ════════════════════════════════════════════════════════
# KESIAPAN LIVE — dinilai Ketua di rapat besar; LAPORAN saja (tidak pernah mengaktifkan live)
# ════════════════════════════════════════════════════════

def _caffeinate_aktif() -> bool:
    try:
        import subprocess
        out = subprocess.run(["pgrep", "-fl", "caffeinate"], capture_output=True, text=True, timeout=5).stdout
        return any("caffeinate" in l and "grep" not in l and "-w" in l for l in out.splitlines())
    except Exception:                                              # noqa: BLE001
        return False


def kesiapan_live(repo: str | None = None, kpi: dict | None = None, env: dict | None = None, sekarang: float | None = None) -> dict:
    """Gerbang kesiapan uji live dari DATA objektif. Verdict di sini TIDAK dapat dibuat lebih optimistis oleh LLM.
    Gerbang kritis yang gagal atau belum terukur => 'BELUM SIAP'. Tidak ada aksi otomatis menuju live."""
    repo = repo or _REPO
    env = env if env is not None else os.environ
    now = sekarang or time.time()
    kpi = kpi if kpi is not None else kpi_unit()
    T: list[dict] = []
    try:
        T = [json.loads(l) for l in open(os.path.join(repo, "data", "trades.jsonl"), encoding="utf-8") if l.strip()]
    except Exception:                                              # noqa: BLE001
        pass
    T.sort(key=lambda t: float(t.get("closed_at") or 0))
    gates: list[dict] = []

    def g(id_, nama, nilai, target, lulus, kritis=True, catatan=""):
        gates.append({"id": id_, "nama": nama, "nilai": nilai, "target": target, "lulus": lulus, "kritis": kritis, "catatan": catatan})

    n = len(T)
    pn = [float(t.get("pnl_quote") or 0) for t in T]
    wins = sum(1 for x in pn if x > 0)
    pos_s, neg_s = sum(x for x in pn if x > 0), -sum(x for x in pn if x < 0)
    pf = (pos_s / neg_s) if neg_s > 0 else None
    g("jumlah_trade", "Trade tertutup", n, "≥ 50", n >= 50)
    g("win_rate", "Win rate", (f"{100 * wins / n:.0f}%" if n else "—"), "≥ 50% (n≥50)", (wins / n >= 0.5) if n >= 50 else None, True, "belum bermakna bila n<50")
    g("profit_factor", "Profit factor", (round(pf, 2) if pf is not None else ("∞ (belum ada rugi)" if n else "—")), "≥ 1,15 (n≥50)",
      (pf is not None and pf >= 1.15) if n >= 50 and pf is not None else None, True, "butuh ada trade rugi agar teruji")
    eq, peak, mdd = 0.0, 0.0, 0.0
    for x in pn:
        eq += x
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    base = 10000.0
    g("drawdown", "Drawdown realisasi maks", f"{100 * mdd / base:.2f}%", "≤ 25%", (100 * mdd / base <= 25) if n >= 10 else None)
    if n >= 10:
        h = n // 2
        def _pf(xs):
            a, b = sum(x for x in xs if x > 0), -sum(x for x in xs if x < 0)
            return a / b if b > 0 else None
        p1, p2 = _pf(pn[:h]), _pf(pn[h:])
        g("paruh_konsisten", "Profit factor paruh awal & akhir", f"{p1 and round(p1, 2)} / {p2 and round(p2, 2)}", "keduanya ≥ 1,0", (p1 is None or p1 >= 1) and (p2 is None or p2 >= 1))
    else:
        g("paruh_konsisten", "Profit factor paruh awal & akhir", "—", "keduanya ≥ 1,0 (n≥10)", None)
    t0 = min((float(t.get("opened_at") or now) for t in T), default=now)
    hari = (now - t0) / 86400
    g("lama_paper", "Lama uji paper (sejak trade pertama)", f"{hari:.1f} hari", "≥ 14 hari", hari >= 14)
    bias = sorted({str(t.get("btc_bias") or "?") for t in T})
    g("ragam_pasar", "Ragam kondisi pasar (bias BTC) pada trade", ", ".join(bias) or "—", "≥ 2 kondisi termasuk bearish", ("bearish" in bias and len(bias) >= 2))
    why = [str(t.get("exit_reason") or "") for t in T]
    n_sl = sum(1 for w in why if "STOP" in w.upper() and "PROFIT" not in w.upper())
    n_llm = sum(1 for w in why if w.upper().startswith("HERMES_EXIT") or "LLM" in w.upper())
    g("jalur_sl", "Jalur stop-loss pernah terpakai nyata", f"{n_sl} trade", "≥ 3", n_sl >= 3)
    g("jalur_exit_llm", "Jalur EXIT oleh LLM pernah terpakai nyata", f"{n_llm} trade", "≥ 3", n_llm >= 3)
    est = [t for t in T if (t.get("pnl_corrected") or {}).get("estimasi")]
    g("pnl_akurat", "PnL tercatat memakai biaya penuh & bukan perkiraan", f"{n - len(est)}/{n} pasti", "semua pasti", (len(est) == 0 and all(t.get("pnl_basis") == "paper_cost_full" or t.get("trading_mode") == "live" for t in T)) if n else None, False,
      "RENDER/ZRO adalah perkiraan" if est else "")
    lemah = [f"{k} {u['ok_pct']}%" for k, u in kpi.items() if k in ("analis_pasar", "analis_konteks", "penantang", "risk_reviewer", "juri", "ketua") and u.get("ok_pct") is not None and u["ok_pct"] < 85 and u.get("calls", 0) >= 10]
    g("stabilitas_llm", "Unit LLM menjawab valid (7 hari)", ("semua ≥85%" if not lemah else "lemah: " + ", ".join(lemah)), "semua ≥ 85%", not lemah, True)
    # risiko & konfigurasi
    def _f(k, d=0.0):
        try:
            return float(env.get(k, d) or d)
        except (TypeError, ValueError):
            return d
    g("batas_eksposur", "Batas penggunaan modal portofolio (pagar sizer)", f"{_f('PORTFOLIO_USAGE_CAP', 0.9) * 100:.0f}%; porsi per posisi {_f('SIZE_MIN_PCT', 0.03) * 100:.0f}–{_f('SIZE_MAX_PCT', 0.2) * 100:.0f}%; rugi/trade ≤ {_f('RISK_PER_TRADE_MAX_PCT', 0.02) * 100:.1f}%",
      "≤ 90% (keputusan pemilik)", _f("PORTFOLIO_USAGE_CAP", 0.9) <= 0.9 and _f("RISK_PER_TRADE_MAX_PCT", 0.02) > 0)
    g("batas_rugi_harian", "Batas rugi harian", f"drawdown harian {_f('MAX_DAILY_DRAWDOWN_PCT') * 100:.1f}%; batas rugi otak {_f('BRAIN_MAX_DAILY_LOSS_PCT'):.1f}", "aktif", _f("MAX_DAILY_DRAWDOWN_PCT") > 0)
    g("henti_drawdown", "Penghenti drawdown total", f"{_f('MAX_DRAWDOWN_HALT_PCT'):.1f}%", "aktif ≤ 10%", 0 < _f("MAX_DRAWDOWN_HALT_PCT") <= 10)
    try:
        P = json.load(open(os.path.join(repo, "data", "paper_positions.json"), encoding="utf-8"))
        P = list(P.values()) if isinstance(P, dict) else list(P)
        sl = [(float(p["entry_price"]) - float(p.get("stop_loss") or 0)) / float(p["entry_price"]) * 100 for p in P if p.get("entry_price") and p.get("stop_loss")]
        inv = sum(float(p["entry_price"]) * float(p["qty"]) for p in P if p.get("entry_price") and p.get("qty"))
        rata = sum(sl) / len(sl) if sl else None
        g("lebar_sl", "Rata-rata lebar stop-loss posisi terbuka", f"{rata:.1f}%" if rata is not None else "—", "≤ 8%", (rata <= 8) if rata is not None else None, False,
          f"modal terpakai {inv:,.0f} USDT")
    except Exception:                                              # noqa: BLE001
        g("lebar_sl", "Rata-rata lebar stop-loss posisi terbuka", "—", "≤ 8%", None, False)
    # operasional
    g("anti_tidur", "Mac dicegah tidur oleh proses khusus (caffeinate)", "ya" if _caffeinate_aktif() else "tidak", "ya", _caffeinate_aktif())
    # belum terukur oleh sistem (perlu uji micro-live / manual) — memblokir sampai dibuktikan
    for id_, nama in (("fill_nyata", "Perbandingan fill asli Bybit vs model paper"), ("uji_order_gagal", "Uji order gagal / fill sebagian / batas API"),
                      ("rekonsiliasi_asli", "Rekonsiliasi saldo akun asli"), ("alarm_mati", "Alarm otomatis saat bot mati")):
        g(id_, nama, "belum terukur", "terbukti", None, True, "tidak dapat dinilai dari data paper")
    kritis = [x for x in gates if x["kritis"]]
    lulus = sum(1 for x in kritis if x["lulus"] is True)
    belum = [x["nama"] for x in kritis if x["lulus"] is not True]
    verdict = "SIAP MICRO-LIVE (menunggu persetujuan pemilik)" if not belum else "BELUM SIAP"
    rate = (n / max(hari, 0.25)) if n else 0.0
    sisa = []
    if n < 50 and rate > 0:
        sisa.append((50 - n) / rate)
    if hari < 14:
        sisa.append(14 - hari)
    return {"verdict": verdict, "gerbang": gates, "lulus": lulus, "total_kritis": len(kritis), "belum": belum,
            "estimasi_hari_min": round(max(sisa), 1) if sisa else 0.0, "n_trade": n, "ts": now,
            "catatan": "Verdict hanya laporan. Peralihan ke live selalu keputusan pemilik; tidak ada otomatisasi."}


def kesiapan_teks(k: dict) -> str:
    L = [f"KESIAPAN LIVE — {k['verdict']} ({k['lulus']}/{k['total_kritis']} gerbang kritis lulus; estimasi ≥ {k['estimasi_hari_min']} hari lagi untuk gerbang berbasis data)"]
    for x in k["gerbang"]:
        st = "LULUS" if x["lulus"] is True else ("GAGAL" if x["lulus"] is False else "BELUM TERUKUR")
        L.append(f"- [{st}] {x['nama']}: {x['nilai']} (target {x['target']})" + (f" — {x['catatan']}" if x.get("catatan") else ""))
    return "\n".join(L)

# ════════════════════════════════════════════════════════
# RAPAT
# ════════════════════════════════════════════════════════
REVIEW_PESERTA = [("analis_pasar", "deepseek-v4-pro:0813", "Analis Pasar"), ("penantang", "kimi-k2.7-code", "Penantang"),
                  ("risk_reviewer", "nemotron-3-super", "Risk Reviewer"), ("juri", "nemotron-3-nano:30b", "Juri")]
BESAR_PESERTA = REVIEW_PESERTA + [("analis_konteks", "kimi-k3", "Analis Konteks"), ("panel_posisi", "gemma4:31b", "Panel Posisi"),
                                  ("auditor", "qwen2.5-coder:3b", "Auditor lokal")]
def _sys_rapat() -> str:
    from core.brain import filosofi as _f
    return _f.untuk("rapat") + "Kamu anggota tim trading AI dalam rapat. Gunakan HANYA data pada agenda. Balas HANYA JSON valid."


SYSTEM_RAPAT = _sys_rapat()


def _dampak_usulan() -> list[str]:
    """Sebelum/sesudah untuk usulan yang sudah diterapkan: akurasi penolakan entry dan entry."""
    out = []
    try:
        from core.brain import v2_experience as vx
        nilai = vx.semua_nilai()
    except Exception:                                              # noqa: BLE001
        return out

    def akurasi(a, b, ent):
        vs = [v for v in nilai if a <= v["ts"] < b and v["fungsi"] == "entry" and ((v["aksi"] == "ENTRY") == ent)]
        return (len(vs), round(100 * sum(1 for v in vs if v["hasil"] == "benar") / len(vs))) if vs else (0, None)
    for u in _q("SELECT * FROM usulan WHERE status='diterapkan' ORDER BY ts_terap DESC LIMIT 4"):
        t = u["ts_terap"] or 0
        n0, b0 = akurasi(t - 86400, t, False)
        n1, b1 = akurasi(t, time.time(), False)
        out.append(f"Usulan #{u['id']} '{u['judul']}' ({u['param']} {u['nilai_asli']}→{u['nilai_baru']}), diterapkan "
                   f"{time.strftime('%d/%m %H:%M', time.localtime(t))}: akurasi penolakan entry sebelum {b0}% (n={n0}), sesudah {b1}% (n={n1})")
    return out


def _agenda(jenis: str) -> str:
    L = [f"AGENDA RAPAT {jenis.upper()} — {time.strftime('%d/%m/%Y %H:%M')}", "", "1. PORTOFOLIO", _ringkasan_portofolio(), ""]
    try:
        from core.brain import v2_experience as vx, v2_auditor as va
        d = vx.get()
        L.append(f"2. AKURASI KEPUTUSAN (n berlabel {d.get('n_berlabel')}/{d.get('n_keputusan')}, biaya {d.get('biaya_pct')}%)")
        for k, s in (d.get("stat") or {}).items():
            L.append(f"- {k}: n={s['n']}, tepat {s['benar_pct']}%, rata-rata return maju {s['rata_ret']:+.2f}%")
        for t in (d.get("terlewat") or [])[:3]:
            L.append(f"- terlewat: {t['pair']} {t['aksi']} lalu {t['ret']:+.2f}% ({t['hz']})")
        for t in (d.get("terhindar") or [])[:2]:
            L.append(f"- terhindar: {t['pair']} {t['aksi']} lalu {t['ret']:+.2f}% ({t['hz']})")
        L += ["", "3. CATATAN AUDITOR (24 jam, perhatian)"]
        aud = [r for r in va.terbaru(40, sejak=time.time() - 86400) if r["tingkat"] == "perhatian"]
        jml: dict[str, int] = {}
        for r in aud:
            jml[r["jenis"]] = jml.get(r["jenis"], 0) + 1
        L.append("- " + ("; ".join(f"{k}: {v}x" for k, v in jml.items()) if jml else "tidak ada"))
    except Exception:                                              # noqa: BLE001
        pass
    L += ["", "4. KPI UNIT (7 hari)"]
    for st, u in kpi_unit().items():
        L.append(f"- {st}: {u['calls']} panggilan, {u['ok_pct']}% valid, median {u['p50_s']} dtk, {u.get('cancel_pct') or 0}% dibatalkan"
                 + (f", ρ={u['skill_rho']}" if u.get("skill_rho") is not None else ""))
    hip = hipotesis_terbaru(8, sejak=time.time() - 86400)
    L += ["", "5. HIPOTESIS DARI OBROLAN (BELUM DIVERIFIKASI — periksa terhadap data di atas)"]
    for h in hip:
        t = (h.get("data") or {}).get("hipotesis")
        if t:
            L.append(f"- [{h['jenis']}] {t}")
    L += ["", "6. DAMPAK USULAN YANG SUDAH DITERAPKAN"] + (_dampak_usulan() or ["- belum ada"])
    L += ["", "7. PARAMETER YANG BOLEH DIUSULKAN (nama: nilai sekarang, batas)"]
    for k, p in PARAM.items():
        try:
            L.append(f"- {k}: {nilai_sekarang(k)} (batas {p['min']}–{p['max']}) — {p['label']}")
        except Exception:                                          # noqa: BLE001
            continue
    try:
        L += ["", "9. KESIAPAN LIVE (gerbang objektif; Python menentukan verdict, kamu hanya boleh menambah analisis)", kesiapan_teks(kesiapan_live())]
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] kesiapan gagal", exc_info=True)
    try:
        from core.brain import v2_autopsi as _ap, v2_inspeksi as _ins
        au = _ap.baca(8)
        L += ["", "10. AUTOPSI TRADE YANG SUDAH EXIT (oleh Auditor)"] + ([f"- {a['pair']} {a['pnl_quote']:+.2f} USDT [{a['verdict']}]: {a['temuan'][0]}" + (f" Saran: {a['saran'][0]}" if a['saran'] else "") for a in au] or ["- belum ada"])
        for n_ in _ap.pola_exit():
            L.append("- POLA: " + n_["catatan"])
        ip = _ins.baca()
        if ip:
            L += ["", f"11. INSPEKSI SISTEM TERAKHIR (Auditor): {ip.get('status')} — {ip.get('ringkas')}"] + [f"- [{x['tingkat']}] {x['judul']}" for x in ip.get("temuan", [])[:8]]
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] agenda autopsi gagal", exc_info=True)
    menunggu = _q("SELECT param,nilai_baru,judul FROM usulan WHERE status='menunggu'")
    if menunggu:
        L += ["", "8. USULAN MASIH MENUNGGU PERSETUJUAN PEMILIK (jangan diusulkan ulang)"] + [f"- {u['param']}→{u['nilai_baru']} ({u['judul']})" for u in menunggu]
    try:
        from core.brain import v2_struktur as _vst
        L += ["", "10. STRUKTUR TIM & KINERJA BAYANGAN", _vst.blok_struktur()]
        from core.brain import v2_ide as _vi
        L += ["", "11. IDE KARYAWAN (diterima/ditunda; periksa dengan angka sebelum diusulkan)", _vi.blok_agenda()]
    except Exception:                                              # noqa: BLE001
        pass
    return "\n".join(L)


def _num_aman(x, bawaan) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float(bawaan)


def _validasi_usulan(u: dict) -> dict | None:
    try:
        nama = str(u.get("param"))
        if nama not in PARAM or not tersedia(nama):
            return None
        baru = _jepit(nama, u.get("nilai"))
        lama = nilai_sekarang(nama)
        if abs(float(baru) - float(lama)) < 1e-9:
            return None
        if _q("SELECT id FROM usulan WHERE param=? AND status IN ('menunggu','disetujui')", (nama,), one=True):
            return None
        return {"param": nama, "nilai_lama": lama, "nilai_baru": baru, "judul": str(u.get("judul") or PARAM[nama]["label"])[:100],
                "alasan": str(u.get("alasan") or "")[:300], "risiko": str(u.get("risiko") or "")[:200]}
    except Exception:                                              # noqa: BLE001
        return None


def jalankan_rapat(jenis: str = "review") -> int:
    """Rapat: peserta memberi pendapat (paralel) -> Ketua menyusun notulen + usulan (menunggu persetujuan). id rapat / 0."""
    o2 = _o2()
    besar = jenis.startswith("besar")
    peserta = BESAR_PESERTA if besar else REVIEW_PESERTA
    agenda = _agenda(jenis)
    ketua = f"ketua|{o2.KETUA['name']}"
    daftar_param = ", ".join(PARAM)
    pesan = [(m, f"{agenda}\n\nPERANMU: wakil unit {lbl} ({st}). Beri pendapat dari sudut unitmu, boleh mengusulkan perubahan parameter. "
                 f"Param yang boleh diusulkan: {daftar_param}. Jangan usulkan perubahan SL/TP/ukuran posisi/batas risiko. "
                 'Balas JSON: {"pendapat":"2-3 kalimat","usulan":[{"param":"nama","nilai":angka,"alasan":"..."}]} (usulan boleh kosong).')
             for st, m, lbl in peserta]
    hasil = _tanya_banyak(pesan, SYSTEM_RAPAT, 75, lokal={m for st, m, _ in peserta if st == "auditor"})
    suara = []
    for (st, m, lbl), r in zip(peserta, hasil):
        pj = (r.get("json") or {}) if r.get("ok") else {}
        suara.append({"unit": st, "label": lbl, "model": m, "ok": bool(pj), "pendapat": " ".join(str(pj.get("pendapat", "")).split())[:320],
                      "usulan": [x for x in (pj.get("usulan") or []) if isinstance(x, dict)][:2]})
    if sum(1 for s in suara if s["ok"]) < 2:
        log.info("[OFFICE] rapat %s dibatalkan: kurang dari 2 peserta menjawab", jenis)
        return 0
    ringkas = "\n".join(f"- {s['label']}: {s['pendapat']} | usulan: {json.dumps(s['usulan'], ensure_ascii=False)}" for s in suara if s["ok"])
    kprompt = (f"{agenda}\n\nPENDAPAT PESERTA:\n{ringkas}\n\nKamu Ketua. Susun notulen rapat {jenis}. Pilih usulan yang didukung DATA agenda "
               "(maks 3) dan abaikan yang tidak. Hipotesis dari obrolan hanya boleh jadi pelajaran bila didukung angka di agenda. "
               'Balas JSON: {"kesimpulan":["..."],"pelajaran":["..."],"usulan":[{"param":"nama","nilai":angka,"judul":"...","alasan":"...",'
               '"risiko":"..."}],"tindakan":["..."],"reorg":[{"aksi":"pindah|tambah|kurangi","model":"nama persis","dari":"divisi","ke":"divisi","alasan":"berdasar angka bagian STRUKTUR"}]' + (',"laporan_kesiapan":{"ringkasan":"3-5 kalimat penilaianmu atas kesiapan uji live berdasarkan bagian 9 agenda",'
               '"risiko_utama":["..."],"langkah":["urutan langkah menuju micro-live"],"estimasi":"perkiraan waktu dengan alasan"}' if besar else '') +
               '}. Usulan HANYA menunggu persetujuan pemilik; jangan menyatakan sudah diterapkan.' +
               (' Untuk laporan_kesiapan: verdict ditentukan Python (bagian 9) dan TIDAK boleh kamu ubah menjadi lebih optimistis; jelaskan gerbang yang gagal/belum terukur dan apa yang perlu dibuktikan.' if besar else ''))
    kr = _tanya_banyak([(o2.KETUA["name"], kprompt)], SYSTEM_RAPAT, 90)[0]
    nj = (kr.get("json") or {}) if kr.get("ok") else {}
    if nj and "kesimpulan" not in nj:                                # objek bersarang hasil salvage, bukan notulen -> anggap gagal
        nj = {}
    if not nj:
        log.info("[OFFICE] rapat %s: Ketua gagal menyusun notulen", jenis)
        return 0
    notulen = {"kesimpulan": [str(x)[:240] for x in (nj.get("kesimpulan") or [])][:5], "pelajaran": [str(x)[:240] for x in (nj.get("pelajaran") or [])][:5],
               "tindakan": [str(x)[:200] for x in (nj.get("tindakan") or [])][:5], "suara": suara}
    if besar:
        try:
            kz = kesiapan_live()
            lk = nj.get("laporan_kesiapan") if isinstance(nj.get("laporan_kesiapan"), dict) else {}
            notulen["kesiapan"] = {"verdict": kz["verdict"], "lulus": kz["lulus"], "total_kritis": kz["total_kritis"], "belum": kz["belum"],
                                   "estimasi_hari_min": kz["estimasi_hari_min"], "gerbang": kz["gerbang"],
                                   "ketua": {"ringkasan": str(lk.get("ringkasan", ""))[:700], "risiko_utama": [str(x)[:200] for x in (lk.get("risiko_utama") or [])][:5],
                                             "langkah": [str(x)[:200] for x in (lk.get("langkah") or [])][:6], "estimasi": str(lk.get("estimasi", ""))[:300]}}
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] laporan kesiapan gagal", exc_info=True)
    rid = _w("INSERT INTO rapat(ts,jenis,agenda,notulen,peserta,status) VALUES(?,?,?,?,?,?)",
             (time.time(), jenis, agenda, json.dumps(notulen, ensure_ascii=False), json.dumps([m for _, m, _ in peserta]), "selesai"))
    n_us = 0
    saran_manual = []
    for u in (nj.get("usulan") or [])[:3]:
        v = _validasi_usulan(u) if isinstance(u, dict) else None
        if v:
            # 30 Okt 2026 (Pemilik: "usulan rapat tidak perlu saya setujui ketika tim mufakat"): mayoritas peserta yang menjawab
            # mengusulkan param yang sama ke ARAH yang sama -> ditandai MUFAKAT; dewan otonom memutusnya tanpa jeda 24 jam
            # (batas langkah 20%, bukti, parameter beku pasca-rollback & pantau KPI + rollback otomatis tetap berlaku).
            arah_v = 1 if float(v["nilai_baru"]) > float(v["nilai_lama"]) else -1
            dukung = sum(1 for s_ in suara if s_["ok"] and any(
                str(x.get("param")) == v["param"] and ((1 if _num_aman(x.get("nilai"), v["nilai_lama"]) > float(v["nilai_lama"]) else -1) == arah_v)
                for x in s_["usulan"]))
            jawab = sum(1 for s_ in suara if s_["ok"])
            judul = v["judul"]
            if jawab >= 2 and dukung * 2 > jawab:
                judul = f"MUFAKAT {dukung}/{jawab}: {judul}"[:100]
            _w("INSERT INTO usulan(rapat_id,ts,param,nilai_lama,nilai_baru,judul,alasan,risiko,status) VALUES(?,?,?,?,?,?,?,?,?)",
               (rid, time.time(), v["param"], float(v["nilai_lama"]), float(v["nilai_baru"]), judul, v["alasan"], v["risiko"], "menunggu"))
            n_us += 1
        elif isinstance(u, dict):
            saran_manual.append(str(u.get("judul") or u.get("param"))[:120])
    try:
        from core.brain import v2_struktur as _vst
        if isinstance(nj.get("reorg"), list) and nj["reorg"]:
            _vst.ajukan(nj["reorg"], "Ketua (rapat)", rid)           # Ketua mengatur struktur tim; dewan memeriksa bukti & laju
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] reorg dari rapat gagal", exc_info=True)
    if saran_manual:
        notulen["saran_manual"] = saran_manual
        _w("UPDATE rapat SET notulen=? WHERE id=?", (json.dumps(notulen, ensure_ascii=False), rid))
    for i, p in enumerate(notulen["pelajaran"]):
        _upsert_memori(f"rapat|{rid}|{i}", "rapat", f"Rapat {jenis} {time.strftime('%d/%m')}: {p}", "rapat")
    if besar and notulen.get("kesiapan"):
        ks = notulen["kesiapan"]
        _upsert_memori("kesiapan|terakhir", "rapat", f"Kesiapan live ({time.strftime('%d/%m')}): {ks['verdict']}, {ks['lulus']}/{ks['total_kritis']} gerbang kritis lulus", "rapat")
        _kirim_laporan_kesiapan(rid, jenis, notulen, n_us)
    # peristiwa untuk tampilan Kantor: peserta berkumpul, bicara bergantian, lalu bubar
    catat_peristiwa("rapat_mulai", ketua, None, f"Rapat {jenis} dimulai", "", jenis, "info", rid, {"peserta": [f"{st}|{m}" for st, m, _ in peserta], "delay_s": 0})
    t = 6
    for s in suara:
        if s["ok"]:
            catat_peristiwa("rapat_bicara", f"{s['unit']}|{s['model']}", None, s["pendapat"][:200], "", jenis, "info", rid, {"delay_s": t})
            t += 9
    catat_peristiwa("rapat_bicara", ketua, None, (notulen["kesimpulan"] or ["Rapat selesai."])[0][:200], "", jenis, "info", rid, {"delay_s": t})
    catat_peristiwa("rapat_selesai", ketua, None, f"Rapat selesai: {n_us} usulan menunggu persetujuan", "", jenis, "info", rid, {"delay_s": t + 9, "n_usulan": n_us})
    log.info("[OFFICE] rapat %s #%d selesai: %d peserta menjawab, %d usulan menunggu", jenis, rid, sum(1 for s in suara if s["ok"]), n_us)
    return rid



def _kirim_laporan_kesiapan(rid: int, jenis: str, notulen: dict, n_usulan: int) -> bool:
    """Laporan Ketua ke pemilik lewat Telegram setelah rapat besar. Tidak melempar."""
    try:
        from core.ops.telegram_notifier import send_telegram_message
        ks = notulen["kesiapan"]; kt = ks.get("ketua") or {}
        baris = [f"🏛️ <b>Laporan Ketua — rapat {jenis.replace('_', ' ')} #{rid}</b>", f"🚦 <b>{ks['verdict']}</b> ({ks['lulus']}/{ks['total_kritis']} gerbang kritis lulus)"]
        if kt.get("ringkasan"):
            baris.append(kt["ringkasan"])
        if ks.get("belum"):
            baris.append("Belum lulus: " + "; ".join(ks["belum"][:6]))
        if kt.get("langkah"):
            baris.append("Langkah: " + " → ".join(kt["langkah"][:4]))
        baris.append(f"Estimasi: ≥ {ks['estimasi_hari_min']} hari lagi (gerbang berbasis data)" + (f"; {kt['estimasi']}" if kt.get("estimasi") else ""))
        if n_usulan:
            baris.append(f"📝 {n_usulan} usulan menunggu persetujuanmu di dashboard (tab Kantor).")
        baris.append("Catatan: ini laporan saja; peralihan ke live tetap keputusanmu.")
        send_telegram_message("\n".join(baris))
        return True
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] kirim laporan gagal", exc_info=True)
        return False

# ════════════════════════════════════════════════════════
# USULAN: persetujuan pemilik
# ════════════════════════════════════════════════════════

def usulan_daftar(n: int = 20) -> list[dict]:
    return _q("SELECT * FROM usulan ORDER BY CASE status WHEN 'menunggu' THEN 0 ELSE 1 END, ts DESC LIMIT ?", (n,))


def kedaluwarsa_usulan(semua: bool = False, maks_jam: float | None = None) -> int:
    """Tandai usulan 'menunggu' sebagai 'kedaluwarsa' (18 Okt 2026, permintaan Pemilik: usulan menumpuk menunggu persetujuan).
    Otomatis: menunggu > USULAN_KEDALUWARSA_JAM (bawaan 48) ATAU nilai_lama tidak lagi sama dengan nilai sekarang (basi).
    semua=True: semua yang menunggu (tombol "Bersihkan semua"). Riwayat tetap disimpan (tidak dihapus)."""
    maks = float(maks_jam if maks_jam is not None else (os.environ.get("USULAN_KEDALUWARSA_JAM", "48") or 48))
    now, n = time.time(), 0
    for u in _q("SELECT * FROM usulan WHERE status='menunggu'"):
        basi = False
        try:
            cur = nilai_sekarang(u["param"]) if u["param"] in PARAM else None
            basi = cur is not None and u["nilai_lama"] is not None and abs(float(cur) - float(u["nilai_lama"])) > 1e-9
        except Exception:                                          # noqa: BLE001
            basi = False
        if semua or basi or now - float(u["ts"] or now) > maks * 3600:
            _w("UPDATE usulan SET status='kedaluwarsa', ts_putus=? WHERE id=?", (now, u["id"]))
            n += 1
    if n:
        log.info("[OFFICE] %d usulan ditandai kedaluwarsa%s", n, " (dibersihkan Pemilik)" if semua else "")
    return n


def putuskan_usulan(uid: int, aksi: str) -> dict:
    """aksi: setuju | tolak | kembalikan | bersihkan (semua yang menunggu -> kedaluwarsa). Hanya menandai status; penerapan dilakukan scheduler."""
    if aksi == "bersihkan":
        return {"ok": True, "n": kedaluwarsa_usulan(semua=True)}
    u = _q("SELECT * FROM usulan WHERE id=?", (uid,), one=True)
    if not u:
        return {"ok": False, "error": "usulan tidak ditemukan"}
    now = time.time()
    if aksi == "setuju" and u["status"] == "menunggu":
        _w("UPDATE usulan SET status='disetujui', ts_putus=? WHERE id=?", (now, uid))
    elif aksi == "tolak" and u["status"] == "menunggu":
        _w("UPDATE usulan SET status='ditolak', ts_putus=? WHERE id=?", (now, uid))
    elif aksi == "kembalikan" and u["status"] in ("diterapkan",):
        _w("UPDATE usulan SET status='kembali_diminta', ts_putus=? WHERE id=?", (now, uid))
    else:
        return {"ok": False, "error": f"aksi {aksi} tidak berlaku untuk status {u['status']}"}
    return {"ok": True}


def proses_keputusan_usulan() -> int:
    """Di proses bot: terapkan usulan yang disetujui / kembalikan yang diminta. Satu-satunya jalur perubahan parameter."""
    n = 0
    ov = _muat_override()
    for u in _q("SELECT * FROM usulan WHERE status IN ('disetujui','kembali_diminta') ORDER BY ts_putus"):
        nama = u["param"]
        if nama not in PARAM:
            _w("UPDATE usulan SET status='ditolak' WHERE id=?", (u["id"],))
            continue
        try:
            if u["status"] == "disetujui":
                asli = nilai_sekarang(nama)
                baru = _jepit(nama, u["nilai_baru"])
                _set_nilai(nama, baru)
                ov[nama] = baru
                _simpan_override(ov)
                _w("UPDATE usulan SET status='diterapkan', ts_terap=?, nilai_asli=?, nilai_baru=? WHERE id=?", (time.time(), float(asli), float(baru), u["id"]))
                catat_peristiwa("usulan_terapkan", None, None, f"Usulan #{u['id']} diterapkan: {nama} {asli} → {baru}", "", nama, "info", u["id"])
                log.warning("[OFFICE] usulan #%s DITERAPKAN (disetujui pemilik/dewan otonom): %s %s -> %s", u["id"], nama, asli, baru)
            else:
                asli = u["nilai_asli"] if u["nilai_asli"] is not None else u["nilai_lama"]
                _set_nilai(nama, _jepit(nama, asli))
                ov.pop(nama, None)
                _simpan_override(ov)
                _w("UPDATE usulan SET status='dikembalikan' WHERE id=?", (u["id"],))
                catat_peristiwa("usulan_terapkan", None, None, f"Usulan #{u['id']} dikembalikan: {nama} → {asli}", "", nama, "info", u["id"])
                log.warning("[OFFICE] usulan #%s DIKEMBALIKAN: %s -> %s", u["id"], nama, asli)
            n += 1
        except Exception:                                          # noqa: BLE001
            log.error("[OFFICE] gagal memproses usulan #%s", u["id"], exc_info=True)
    return n


def rapat_terbaru(n: int = 3) -> list[dict]:
    rows = _q("SELECT id,ts,jenis,notulen,peserta FROM rapat ORDER BY ts DESC LIMIT ?", (n,))
    for r in rows:
        for k in ("notulen", "peserta"):
            try:
                r[k] = json.loads(r[k]) if r.get(k) else None
            except Exception:                                      # noqa: BLE001
                r[k] = None
    return rows


def memori_ketua_terbaru(n: int = 10) -> list[dict]:
    return _q("SELECT ts,jenis,teks,sumber FROM memori_ketua ORDER BY ts DESC LIMIT ?", (n,))



# ════════════════════════════════════════════════════════
# MEMORI PRIBADI KARYAWAN (diadaptasi dari "AI Town"/Generative Agents, Parcha-ai/ai-office, MIT)
#   - tiap kejadian yang dialami seorang karyawan jadi ingatan berbobot kepentingan 0-9
#   - pengambilan ingatan = kebaruan (0,99^jam) + kepentingan + relevansi kata, masing-masing dinormalkan
#   - REFLEKSI: bila ingatan baru sudah cukup penting, karyawan menyimpulkan 3 pelajaran tingkat tinggi
# Hanya untuk obrolan/tampilan; berstatus "belum diverifikasi" dan TIDAK masuk prompt keputusan.
# ════════════════════════════════════════════════════════
MEM_MAX_PER_AGEN = 200
REFLEKSI_AMBANG = 40.0          # jumlah kepentingan ingatan baru sejak refleksi terakhir
REFLEKSI_JEDA_S = 6 * 3600
_KATA_BERHENTI = {"yang", "dan", "di", "ke", "dari", "itu", "ini", "untuk", "dengan", "pada", "atau", "saya", "kamu", "kita", "nya", "ada", "tidak", "akan", "the", "sudah", "bisa"}


def _tabel_memori() -> None:
    from core.brain import v2_memory as vm
    c = _c()
    if ("agen:" + vm.DB_PATH) not in _siap:
        c.execute("""CREATE TABLE IF NOT EXISTS memori_agen(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, agen TEXT NOT NULL,
            jenis TEXT, teks TEXT NOT NULL, penting REAL DEFAULT 3, akses_ts REAL, ref INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS ix_ma_agen ON memori_agen(agen, ts)")
        c.commit()
        _siap.add("agen:" + vm.DB_PATH)


def ingat(agen: str | None, jenis: str, teks: str, penting: float = 3.0, ref: int | None = None) -> None:
    """Simpan satu ingatan pribadi untuk karyawan `agen` (kunci 'stage|model'). Tidak melempar."""
    if not agen or not teks:
        return
    try:
        _tabel_memori()
        _w("INSERT INTO memori_agen(ts,agen,jenis,teks,penting,akses_ts,ref) VALUES(?,?,?,?,?,?,?)",
           (time.time(), agen, jenis, " ".join(str(teks).split())[:360], max(0.0, min(9.0, float(penting))), time.time(), ref))
        n = _q("SELECT COUNT(*) n FROM memori_agen WHERE agen=?", (agen,), one=True)
        if n and n["n"] > MEM_MAX_PER_AGEN:                          # buang yang paling tidak penting & tua (refleksi dilindungi)
            _w("DELETE FROM memori_agen WHERE id IN (SELECT id FROM memori_agen WHERE agen=? AND jenis!='refleksi' ORDER BY penting ASC, ts ASC LIMIT ?)",
               (agen, n["n"] - MEM_MAX_PER_AGEN))
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] ingat gagal", exc_info=True)


def _kata(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9/]{3,}", (t or "").lower()) if w not in _KATA_BERHENTI}


def ingatan_agen(agen: str, n: int = 6, kueri: str = "", tandai: bool = True) -> list[dict]:
    """Ingatan teratas: skor = norm(kebaruan) + norm(kepentingan) + norm(relevansi kata)."""
    try:
        _tabel_memori()
        rows = _q("SELECT id,ts,jenis,teks,penting,akses_ts FROM memori_agen WHERE agen=? ORDER BY ts DESC LIMIT 120", (agen,))
    except Exception:                                              # noqa: BLE001
        return []
    if not rows:
        return []
    now = time.time()
    kq = _kata(kueri)
    rec = [0.99 ** ((now - (r["akses_ts"] or r["ts"])) / 3600.0) for r in rows]
    imp = [float(r["penting"] or 0) for r in rows]
    rel = [(len(kq & _kata(r["teks"])) / max(1, len(kq))) if kq else 0.0 for r in rows]

    def nrm(v: list[float]) -> list[float]:
        lo, hi = min(v), max(v)
        return [(x - lo) / (hi - lo) if hi > lo else 0.0 for x in v]
    nr, ni, nl = nrm(rec), nrm(imp), nrm(rel)
    skor = sorted(((nr[i] + ni[i] + nl[i], i) for i in range(len(rows))), reverse=True)[:n]
    out = [dict(rows[i], skor=round(s, 2)) for s, i in skor]
    if tandai and out:
        for r in out:
            _w("UPDATE memori_agen SET akses_ts=? WHERE id=?", (now, r["id"]))
    return out


def blok_ingatan(agen: str, kueri: str = "", n: int = 5) -> str:
    ms = ingatan_agen(agen, n, kueri)
    if not ms:
        return ""
    return "INGATAN PRIBADIMU (pengalamanmu sendiri di kantor; belum tentu terbukti benar):\n" + "\n".join(
        f"- [{'refleksi' if m['jenis'] == 'refleksi' else time.strftime('%d/%m %H:%M', time.localtime(m['ts']))}] {m['teks']}" for m in ms) + "\n\n"


def ingatan_terbaru(agen: str, n: int = 12) -> list[dict]:
    try:
        _tabel_memori()
        return _q("SELECT ts,jenis,teks,penting FROM memori_agen WHERE agen=? ORDER BY CASE jenis WHEN 'refleksi' THEN 0 ELSE 1 END, ts DESC LIMIT ?", (agen, n))
    except Exception:                                              # noqa: BLE001
        return []


def _nama_pendek(k: str | None) -> str:
    return (k or "").split("|")[-1]


def _ingat_dari_peristiwa(jenis: str, aktor: str | None, lawan: str | None, ta: str, tb: str, topik: str, data: dict | None, eid: int) -> None:
    """Turunkan ingatan pribadi dari peristiwa kantor (dipanggil otomatis oleh catat_peristiwa)."""
    if jenis == "pantry":
        lok = (data or {}).get("lokasi", "pantry")
        ingat(aktor, "pantry", f"Ngobrol santai di {lok} dengan {_nama_pendek(lawan)}. Saya: {ta} Jawab: {tb}", 2, eid)
        ingat(lawan, "pantry", f"Ngobrol santai di {lok} dengan {_nama_pendek(aktor)}. Dia: {ta} Saya: {tb}", 2, eid)
    elif jenis == "wawancara":
        ingat(aktor, "wawancara", f"Saya (Ketua) mewawancarai {_nama_pendek(lawan)}: {ta} Jawabannya: {tb}", 5, eid)
        ingat(lawan, "wawancara", f"Ketua menanyai saya: {ta} Jawaban saya: {tb}", 6, eid)
    elif jenis == "bantuan":
        ingat(aktor, "bantuan", f"Saya membantu unit lain: {ta}", 4, eid)
    elif jenis == "rapat_diskusi":                                 # diskusi dua arah di rapat keputusan: pembicara dan lawan bicara sama-sama belajar
        ingat(aktor, "rapat", f"Di rapat saya berkata kepada {_nama_pendek(lawan)}: {ta}", 5, eid)
        if lawan:
            ingat(lawan, "rapat", f"Di rapat {_nama_pendek(aktor)} berkata kepada saya: {ta}", 5, eid)
    elif jenis == "rapat_hasil":
        pass                                                        # ingatan hasil ditulis langsung oleh v2_rapat.tinjau_hasil
    elif jenis == "rapat_bicara":
        if not (data or {}).get("ui"):                              # 'ui' = hanya untuk animasi (ingatan sudah ditulis oleh peristiwa rapat_diskusi)
            ingat(aktor, "rapat", f"Di rapat saya berkata: {ta}", 4, eid)
    elif jenis == "auditor":
        ingat(aktor, "auditor", ta, 5, eid)
    elif jenis == "chat_pemilik":
        if lawan and "|" in lawan:
            ingat(lawan, "pemilik", f"Pemilik berkata kepada saya: {ta}", 7, eid)
    elif jenis == "chat_balasan":
        ingat(aktor, "pemilik", f"Saya menjawab pemilik: {ta}", 6, eid)


def refleksi_agen(agen: str, paksa: bool = False) -> int:
    """Bila ingatan baru sejak refleksi terakhir cukup penting, minta karyawan menyimpulkan 3 pelajaran. Mengembalikan jumlah refleksi."""
    try:
        _tabel_memori()
        last = _q("SELECT MAX(ts) t FROM memori_agen WHERE agen=? AND jenis='refleksi'", (agen,), one=True)
        t0 = (last or {}).get("t") or 0
        if not paksa and time.time() - t0 < REFLEKSI_JEDA_S:
            return 0
        baru = _q("SELECT id,teks,penting FROM memori_agen WHERE agen=? AND jenis!='refleksi' AND ts>? ORDER BY ts DESC LIMIT 60", (agen, t0))
        if not baru or (not paksa and sum(float(r["penting"] or 0) for r in baru) < REFLEKSI_AMBANG):
            return 0
        info = _info_agen(agen)
        daftar = "\n".join(f"{i + 1}. {r['teks']}" for i, r in enumerate(baru[::-1]))
        pr = (f"Kamu {info['model']} ({info['label']}) di Jarvis Trading Company. Berikut kejadian yang kamu alami belakangan:\n{daftar}\n\n"
              "Dari kejadian-kejadian itu, tarik 3 pelajaran/kesimpulan tingkat tinggi tentang pekerjaanmu, rekan, atau cara tim bekerja. "
              "Jangan mengarang fakta di luar daftar; tiap pelajaran satu kalimat Bahasa Indonesia. "
              'Balas HANYA JSON: {"pelajaran":["...","...","..."]}')
        r = _tanya_banyak([(info["model"], pr)], "Kamu karyawan perusahaan trading AI yang merenungkan pengalamanmu. Balas HANYA JSON.", 70, lokal={info["model"]} if info["lokal"] else None, ringan=True)[0]
        ps = [str(x).strip() for x in ((r.get("json") or {}).get("pelajaran") or []) if str(x).strip()][:3] if r.get("ok") else []
        for p in ps:
            ingat(agen, "refleksi", p, 8)
        return len(ps)
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] refleksi gagal", exc_info=True)
        return 0


def refleksi_berikut() -> str | None:
    """Pilih satu karyawan yang paling layak merefleksi (ingatan baru paling banyak & melewati ambang)."""
    try:
        _tabel_memori()
        kand = []
        for k in agen_keys():
            last = _q("SELECT MAX(ts) t FROM memori_agen WHERE agen=? AND jenis='refleksi'", (k,), one=True)
            t0 = (last or {}).get("t") or 0
            if time.time() - t0 < REFLEKSI_JEDA_S:
                continue
            s = _q("SELECT SUM(penting) s FROM memori_agen WHERE agen=? AND jenis!='refleksi' AND ts>?", (k, t0), one=True)
            if s and (s["s"] or 0) >= REFLEKSI_AMBANG:
                kand.append((s["s"], k))
        return max(kand)[1] if kand else None
    except Exception:                                              # noqa: BLE001
        return None


# ════════════════════════════════════════════════════════
# PERTANGGUNGJAWABAN KETUA ATAS TRADE TERAKHIR (diminta pemilik)
#   Fakta disusun dari data (trade + keputusan Ketua pada saat itu + autopsi); Ketua hanya menjelaskan & menyimpulkan.
#   Bersifat laporan: tidak mengubah parameter apa pun (usulan tetap lewat rapat + persetujuan pemilik).
# ════════════════════════════════════════════════════════
_PJ_KATA = re.compile(r"(pertanggung\s*jawab|tanggung\s*jawab|evaluasi\s+(?:\d+\s+)?trade|trade\s+terakhir|\d+\s+trade|kenapa\s+(?:rugi|loss|merah))", re.I)
_pj_kunci = threading.Lock()
_pj_jalan = {"on": False}


def _fakta_trade(t: dict) -> dict:
    from core.brain import v2_memory as vm
    op, cl = float(t.get("opened_at") or 0), float(t.get("closed_at") or 0)
    kep = [r for r in vm.riwayat(str(t.get("pair")), limit=40) if op - 3600 <= float(r["ts"]) <= cl + 900]
    kep = sorted(kep, key=lambda r: r["ts"])
    entri = next((r for r in kep if r["fungsi"] == "entry" and r["aksi"] == "ENTRY"), None)
    hold = [r for r in kep if r["fungsi"] == "hold"]
    ex = next((r for r in reversed(kep) if r["fungsi"] == "exit"), None)
    aut = next((a for a in __import__("core.brain.v2_autopsi", fromlist=["baca"]).baca(60) if a.get("trade_id") == t.get("trade_id")), None)
    return {
        "pair": t.get("pair"), "hasil_pct": round(float(t.get("pnl_pct") or 0), 2), "pnl_usdt": round(float(t.get("pnl_quote") or 0), 2),
        "durasi_jam": round(float(t.get("hold_minutes") or 0) / 60, 1), "sl_pct": round(float(t.get("sl_pct") or 0) * 100, 1),
        "puncak_untung_pct": round(float(t.get("mfe_pct") or t.get("max_profit_pct") or 0), 2), "terburuk_pct": round(float(t.get("mae_pct") or 0), 2),
        "alasan_exit": t.get("exit_reason"), "alasan_entry_bot": str(t.get("entry_reason") or "")[:140],
        "ketua_entry": (entri or {}).get("alasan", "")[:160] if entri else "(tidak tercatat di memori V2)",
        "ketua_hold_terakhir": [f"{h['alasan'][:110]}" for h in hold[-2:]], "ketua_exit": (ex or {}).get("alasan", "")[:160] if ex else "",
        "n_keputusan_hold": len(hold), "autopsi": (aut or {}).get("verdict"), "autopsi_temuan": ((aut or {}).get("temuan") or [])[:2],
    }


def pertanggungjawaban(n: int = 10) -> dict:
    """Ketua mempertanggungjawabkan n trade terakhir. Mengembalikan {'ok', 'id', 'laporan'}."""
    if not _pj_kunci.acquire(blocking=False):
        return {"ok": False, "error": "laporan sedang disusun"}
    try:
        _pj_jalan["on"] = True
        T = []
        try:
            T = [json.loads(l) for l in open(os.path.join(os.path.dirname(os.path.dirname(_BRAIN)), "data", "trades.jsonl"), encoding="utf-8") if l.strip()][-n:]
        except Exception:                                          # noqa: BLE001
            pass
        if not T:
            return {"ok": False, "error": "belum ada trade tertutup"}
        fakta = [_fakta_trade(t) for t in T]
        rugi = [f for f in fakta if f["hasil_pct"] < 0]
        ring = f"{len(fakta)} trade: {len(fakta) - len(rugi)} untung / {len(rugi)} rugi, total {sum(f['pnl_usdt'] for f in fakta):+.2f} USDT"
        info = _info_agen(f"ketua|{_o2().KETUA['name']}")
        kepala = (f"Kamu {_o2().KETUA['name']}, Ketua tim Jarvis Trading Company. PEMILIK menuntut pertanggungjawabanmu atas {len(fakta)} trade terakhir.\n"
                  f"RINGKASAN: {ring}\n\nFAKTA TIAP TRADE (dari data, bukan opini; urut lama→baru, nomor 1..{len(fakta)}):\n{json.dumps(fakta, ensure_ascii=False)}\n\n"
                  "Pertanggungjawabkan secara jujur dan spesifik, TANPA berdalih dan TANPA menyalahkan pihak lain; pakai angka dari FAKTA dan jangan mengarang "
                  + __import__("core.brain.filosofi", fromlist=["x"]).blok_pertanggungjawaban() +
                  "(bila tidak tercatat, katakan tidak tercatat). Untuk tiap trade: keputusan (apa yang kamu putuskan & alasannya saat itu), penilaian (apa yang salah/benar), "
                  "jenis (keputusan | parameter | pasar), pelajaran. SETIAP isian maksimal 25 kata.\n")
        sep = len(fakta) // 2
        fmt_t = '{"trade":[{"pair":"...","keputusan":"...","penilaian":"...","jenis":"...","pelajaran":"..."}]}'
        p1 = kepala + f"Uraikan HANYA trade nomor 1 sampai {sep}. Balas HANYA JSON: " + fmt_t
        p2 = kepala + f"Uraikan HANYA trade nomor {sep + 1} sampai {len(fakta)}. Balas HANYA JSON: " + fmt_t
        p3 = (kepala.split("Untuk tiap trade")[0] + f"JANGAN menguraikan per trade. Simpulkan keseluruhan {len(fakta)} trade: ringkasan jujur (maks 60 kata), pola kesalahan terbesar (maks 3, pakai angka), "
              "komitmen = USULAN perubahan (bukan perintah; berlaku setelah pemilik menyetujui; maks 3), dan hal yang perlu dibahas di rapat (maks 3). "
              'Balas HANYA JSON: {"ringkasan":"...","pola_kesalahan":["..."],"komitmen":["..."],"yang_perlu_dibahas_di_rapat":["..."]}')
        sis = "Kamu Ketua yang bertanggung jawab di hadapan pemilik. Jujur, spesifik, berbasis angka. Balas HANYA JSON."
        rs = _tanya_banyak([(info["model"], p1), (info["model"], p2), (info["model"], p3)], sis, 150)
        js_ = [(r.get("json") or {}) if r.get("ok") else {} for r in rs]
        j = dict(js_[2])
        j["trade"] = [x for jj in js_[:2] for x in (jj.get("trade") or []) if isinstance(x, dict) and x.get("pair")]
        if not j["trade"] and not j.get("ringkasan"):
            return {"ok": False, "error": "Ketua belum bisa menyusun laporan (model tidak merespons); coba lagi"}
        laporan = {"n": len(fakta), "ring": ring, "fakta": fakta, "isi": j, "ts": time.time()}
        eid = catat_peristiwa("pertanggungjawaban", f"ketua|{_o2().KETUA['name']}", "pemilik", str(j.get("ringkasan") or ring)[:480], "", "pertanggungjawaban", "belum_diverifikasi", None, laporan)
        pola = [str(x)[:140] for x in (j.get("pola_kesalahan") or [])[:2]]
        if pola:
            _upsert_memori("pj|terbaru", "rapat", f"Pertanggungjawaban {len(fakta)} trade ({time.strftime('%d/%m %H:%M')}): " + " | ".join(pola), "pj")
        return {"ok": True, "id": eid, "laporan": laporan}
    except Exception:                                              # noqa: BLE001
        log.error("[OFFICE] pertanggungjawaban gagal", exc_info=True)
        return {"ok": False, "error": "gagal menyusun laporan"}
    finally:
        _pj_jalan["on"] = False
        _pj_kunci.release()


def pj_terbaru() -> dict | None:
    r = _q("SELECT id,ts,data FROM peristiwa_kantor WHERE jenis='pertanggungjawaban' ORDER BY id DESC LIMIT 1", one=True)
    if not r:
        return None
    try:
        d = json.loads(r["data"] or "{}")
    except Exception:                                              # noqa: BLE001
        d = {}
    d["id"], d["sedang_disusun"] = r["id"], _pj_jalan["on"]
    return d


def minta_pertanggungjawaban(n: int = 10) -> dict:
    """Mulai penyusunan di thread latar (dipanggil dari endpoint/obrolan)."""
    if _pj_jalan["on"]:
        return {"ok": True, "status": "sedang disusun"}
    threading.Thread(target=pertanggungjawaban, args=(n,), name="pj-ketua", daemon=True).start()
    return {"ok": True, "status": "mulai disusun"}


# ════════════════════════════════════════════════════════
# OBROLAN DENGAN PEMILIK (panel di tab Kantor)
# ════════════════════════════════════════════════════════
_chat_lock = threading.Lock()
_chat_ts = {"t": 0.0, "aktif": 0}
CHAT_MAX_CHAR = 400


def _info_agen(key: str) -> dict:
    """{stage, model, role, desc, lokal, label} untuk kunci 'stage|model'."""
    o2 = _o2()
    stage, _, model = key.partition("|")
    daftar = {"analis_pasar": o2.ANALIS_PASAR, "analis_konteks": o2.ANALIS_KONTEKS, "penantang": o2.PENANTANG, "risk_reviewer": o2.RISK_REVIEWER, "juri": o2.JURI,
              "panel_posisi": o2.PANEL_POSISI_ANALIS + [x for x in (o2.PANEL_POSISI_PENANTANG, o2.PANEL_POSISI_RISK) if x], "ketua": [o2.KETUA], "auditor": [o2.AUDITOR, o2.PENGAWAS],
              "keuangan": list(getattr(o2, "KEUANGAN", [])) + [x for x in (getattr(o2, "BENDAHARA", None), getattr(o2, "AKUNTAN", None)) if x]}
    label = {"analis_pasar": "Analis Pasar", "analis_konteks": "Analis Konteks", "penantang": "Penantang", "risk_reviewer": "Risk Reviewer", "juri": "Juri",
             "panel_posisi": "Panel Posisi", "ketua": "Ketua", "auditor": "Auditor", "keuangan": "Keuangan"}
    for m in daftar.get(stage, []):
        if m["name"] == model:
            return {"stage": stage, "model": model, "role": m.get("role", ""), "desc": m.get("desc", ""), "lokal": bool(m.get("local")), "label": label.get(stage, stage)}
    return {"stage": stage, "model": model, "role": "", "desc": "", "lokal": False, "label": label.get(stage, stage)}


def _konteks_chat() -> str:
    """Ringkasan FAKTA terkini untuk bahan jawaban (tanpa mengarang): portofolio, posisi, keputusan terakhir, akurasi, kesiapan, autopsi."""
    L = [_ringkasan_portofolio()]
    try:
        P = _posisi_terbuka()
        L.append("Posisi: " + "; ".join(f"{p.get('pair')} (umur {int((time.time() - float(p.get('opened_at') or time.time())) / 3600)}j, SL {((1 - float(p['stop_loss']) / float(p['entry_price'])) * 100):.1f}%)" for p in P[:8]))
    except Exception:                                              # noqa: BLE001
        pass
    for nm, f in (("Keputusan HOLD terakhir", "orchestrator_hold_state.json"), ("Keputusan entry terakhir", "orchestrator_state.json")):
        try:
            d = json.load(open(os.path.join(_BRAIN, f), encoding="utf-8"))
            L.append(f"{nm}: {str(d.get('analysis') or '')[:260]}")
        except Exception:                                          # noqa: BLE001
            pass
    try:
        from core.brain import v2_experience as vx, v2_autopsi as ap
        d = vx.get()
        L.append("Akurasi keputusan: " + "; ".join(f"{k} tepat {s['benar_pct']}% (n={s['n']})" for k, s in (d.get("stat") or {}).items() if s.get("n", 0) >= 8))
        for n_ in ap.pola_exit()[:1]:
            L.append("Autopsi: " + n_["catatan"])
    except Exception:                                              # noqa: BLE001
        pass
    try:
        k = kesiapan_live(kpi=kpi_unit())
        L.append(f"Kesiapan live: {k['verdict']} ({k['lulus']}/{k['total_kritis']} gerbang kritis lulus)")
    except Exception:                                              # noqa: BLE001
        pass
    r = rapat_terbaru(1)
    if r and r[0].get("notulen"):
        L.append("Rapat terakhir: " + "; ".join(r[0]["notulen"].get("kesimpulan", [])[:2])[:300])
    return "\n".join(x for x in L if x)


def riwayat_chat(n: int = 30, sejak_id: int = 0) -> list[dict]:
    rows = _q("SELECT id,ts,jenis,aktor,lawan,teks_a,ref FROM peristiwa_kantor WHERE jenis IN ('chat_pemilik','chat_balasan') AND id>? ORDER BY id DESC LIMIT ?", (sejak_id, n))
    return rows[::-1]


def kirim_pesan_pemilik(pesan: str, target: str = "ketua", nicks: dict | None = None) -> dict:
    """Simpan pesan pemilik dan balas lewat thread latar. target: 'ketua' | 'tim' | 'stage|model'."""
    pesan = " ".join(str(pesan or "").split())[:CHAT_MAX_CHAR]
    if not pesan:
        return {"ok": False, "error": "pesan kosong"}
    with _chat_lock:
        now = time.time()
        if now - _chat_ts["t"] < 2.0:
            return {"ok": False, "error": "terlalu cepat, tunggu sebentar"}
        if _chat_ts["aktif"] >= 2:
            return {"ok": False, "error": "tim masih menjawab pesan sebelumnya"}
        _chat_ts["t"] = now
        _chat_ts["aktif"] += 1
    if _PJ_KATA.search(pesan) and not _pj_jalan["on"]:               # pemilik menuntut pertanggungjawaban -> laporan nyata, bukan janji
        minta_pertanggungjawaban(10)
        catat_peristiwa("chat_pemilik", "pemilik", "ketua", pesan, "", "chat", "info")
        catat_peristiwa("chat_balasan", f"ketua|{_o2().KETUA['name']}", "pemilik", "Baik, saya susun pertanggungjawaban 10 trade terakhir berdasarkan data (keputusan saat itu, hasil, dan pelajaran). Laporan lengkap akan muncul di panel 'Rapat & Usulan' (kartu Pertanggungjawaban) dalam sekitar 1-2 menit.", "", "chat", "info")
        with _chat_lock:
            _chat_ts["aktif"] = max(0, _chat_ts["aktif"] - 1)
        return {"ok": True, "id": 0, "pj": True}
    target = str(target or "ketua")[:80]
    if target != "ketua" and target != "tim" and target not in agen_keys():
        target = "ketua"
    mid = catat_peristiwa("chat_pemilik", "pemilik", target, pesan, "", "chat", "info")
    if target in ("ketua", "tim"):                                  # masukan untuk Ketua (bukan perintah): jenis 'pemilik' di memori Ketua
        _upsert_memori(f"pemilik|{mid}", "pemilik", f"Pesan pemilik {time.strftime('%d/%m %H:%M')}: {pesan[:240]} (masukan; keputusan tetap mengikuti aturan dan pagar risiko)", "pemilik")
        for r in _q("SELECT kunci FROM memori_ketua WHERE jenis='pemilik' ORDER BY ts DESC LIMIT 50 OFFSET 3"):
            _w("DELETE FROM memori_ketua WHERE kunci=?", (r["kunci"],))
    threading.Thread(target=_balas_pemilik, args=(mid, pesan, target, nicks or {}), name="chat-pemilik", daemon=True).start()
    return {"ok": True, "id": mid}


def _prompt_balas(info: dict, nama: str, pesan: str, konteks: str, riwayat: str, rekan: str = "") -> str:
    return (f"Kamu {nama}, {info['label']} di Jarvis Trading Company (tim trading otomatis berbasis LLM; bot paper trading kripto). "
            f"Peranmu: {info['desc'] or info['role'] or 'anggota tim'}. Pemilik perusahaan sedang mengobrol denganmu lewat panel kantor.\n\n"
            + __import__("core.brain.filosofi", fromlist=["x"]).untuk("chat") + "\n\n"
            f"DATA TERKINI (satu-satunya sumber fakta; jangan mengarang angka atau kejadian):\n{konteks}\n\n"
            + blok_ingatan(info["stage"] + "|" + info["model"], pesan)
            + (f"PERCAKAPAN SEBELUMNYA:\n{riwayat}\n\n" if riwayat else "")
            + f"PESAN PEMILIK: {pesan}\n\n"
            "Jawab dalam Bahasa Indonesia yang santai tetapi profesional, 2-4 kalimat, dari sudut pandang perananmu. Jujur bila tidak tahu atau datanya tidak ada. "
            "Kamu TIDAK dapat mengubah pengaturan, membuka/menutup posisi, atau menerapkan perubahan; jika pemilik meminta perubahan, jelaskan bahwa itu diusulkan lewat rapat "
            "dan baru berlaku setelah disetujui pemilik. JANGAN menjanjikan tindakan yang tidak bisa kamu lakukan dari obrolan ini (menjadwalkan/mengadakan rapat, mengubah apa pun, melapor di waktu tertentu): "
            "bila pemilik meminta itu, katakan terus terang bahwa dari obrolan kamu hanya bisa menjawab dan mencatat masukan, dan sarankan memakai tombol di panel. " + rekan + 'Balas HANYA JSON: {"balasan":"..."}')


def _balas_pemilik(mid: int, pesan: str, target: str, nicks: dict) -> None:
    try:
        o2 = _o2()
        ketua_key = f"ketua|{o2.KETUA['name']}"
        if target == "ketua":
            penjawab = [ketua_key]
        elif target == "tim":
            lain = [k for k in agen_keys() if not k.startswith(("ketua|", "auditor|"))]
            penjawab = [ketua_key] + random.sample(lain, 2)
        else:
            penjawab = [target]
        konteks = _konteks_chat()
        sebelum = [r for r in riwayat_chat(8) if r["id"] < mid]
        riw = "\n".join((f"Pemilik: {r['teks_a']}" if r["jenis"] == "chat_pemilik" else f"{(nicks.get(r['aktor']) or r['aktor'].split('|')[-1])}: {r['teks_a']}") for r in sebelum)
        daftar, lokal, nama_of = [], set(), {}
        for k in penjawab:
            info = _info_agen(k)
            nama = nicks.get(k) or info["model"]
            nama_of[info["model"]] = k
            rekan = "Kamu salah satu dari beberapa anggota tim yang menjawab; jawab singkat (1-2 kalimat) dan jangan mengulang yang lain. " if target == "tim" and k != ketua_key else ""
            daftar.append((info["model"], _prompt_balas(info, nama, pesan, konteks, riw, rekan)))
            if info["lokal"]:
                lokal.add(info["model"])
        hasil = _tanya_banyak(daftar, "Kamu karyawan sebuah perusahaan trading AI yang mengobrol dengan pemilik. Balas HANYA JSON.", 70, lokal=lokal)
        n_ok = 0
        for (model, _), r in zip(daftar, hasil):
            teks = ((r.get("json") or {}).get("balasan") or "").strip() if r.get("ok") else ""
            if not teks and r.get("ok"):
                teks = " ".join(str(r.get("teks") or "").split())[:300]
            if teks:
                catat_peristiwa("chat_balasan", nama_of[model], "pemilik", " ".join(teks.split())[:600], "", "chat", "info", mid)
                n_ok += 1
        if not n_ok:
            catat_peristiwa("chat_balasan", penjawab[0], "pemilik", "Maaf, saya belum bisa menjawab sekarang (model sedang tidak merespons). Coba lagi sebentar lagi.", "", "chat", "info", mid)
    except Exception:                                              # noqa: BLE001
        log.error("[OFFICE] balas pemilik gagal", exc_info=True)
    finally:
        with _chat_lock:
            _chat_ts["aktif"] = max(0, _chat_ts["aktif"] - 1)


# ════════════════════════════════════════════════════════
# MONITOR EKUITAS KETUA (equity, unrealized, realized, PnL) + KEPEDULIAN KETUA
#   Angka murni dari data (runtime_state, trades.jsonl sejak baseline, equity_curve). Ketua membaca blok ini di setiap keputusan dan
#   bereaksi di kantor saat status memburuk/membaik. Hanya panduan & tampilan: tidak mengubah parameter/posisi.
# ════════════════════════════════════════════════════════
WASPADA_PCT = float(os.environ.get("MONITOR_WASPADA_PCT", "1.5") or 1.5)     # rugi dari modal (%) -> waspada
BAHAYA_PCT = float(os.environ.get("MONITOR_BAHAYA_PCT", "3.0") or 3.0)       # rugi dari modal (%) -> bahaya


def _data_dir() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(_BRAIN)), "data")


def _jbaca(p: str, d=None):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return d


def pnl_monitor(sparkline: int = 0) -> dict:
    """Equity, unrealized, realized (sejak baseline), PnL & status. Tidak melempar."""
    D = _data_dir()
    rt = _jbaca(os.path.join(D, "live", "runtime_state.json"), {}) or {}
    wal = _jbaca(os.path.join(D, "paper_wallet_state.json"), {}) or {}
    cap = _jbaca(os.path.join(D, "capital.json"), {}) or {}
    bl = (_jbaca(os.path.join(D, "paper_baseline.json"), {}) or {})
    t0 = float(bl.get("ts") or 0)
    modal = float(bl.get("modal") or cap.get("initial_capital") or wal.get("starting_balance") or 0)
    equity = float(rt.get("current_equity") or rt.get("equity_quote") or cap.get("last_known_equity") or 0)
    unreal = float(rt.get("total_unrealized_pnl_quote") or 0)
    real, n_tr, n_win = 0.0, 0, 0
    try:
        for ln in open(os.path.join(D, "trades.jsonl"), encoding="utf-8"):
            if not ln.strip():
                continue
            t = json.loads(ln)
            if t0 > 0 and float(t.get("closed_at") or 0) < t0:
                continue
            q = float(t.get("pnl_quote") or 0)
            real += q
            n_tr += 1
            n_win += q > 0
    except Exception:                                              # noqa: BLE001
        pass
    pnl = equity - modal if modal else 0.0
    pct = pnl / modal * 100 if modal else 0.0
    peak = max(float(cap.get("peak_equity") or 0), equity)
    dd = (peak - equity) / peak * 100 if peak else 0.0
    rugi = -pct
    status = "bahaya" if rugi >= BAHAYA_PCT or dd >= BAHAYA_PCT * 1.5 else ("waspada" if rugi >= WASPADA_PCT or dd >= WASPADA_PCT * 1.5 else "aman")
    out = {"ts": time.time(), "equity": round(equity, 2), "modal": round(modal, 2), "kas": round(float(rt.get("cash_quote") or wal.get("cash_quote") or 0), 2),
           "unrealized": round(unreal, 2), "realized": round(real, 2), "pnl": round(pnl, 2), "pnl_pct": round(pct, 2), "dd_pct": round(dd, 2),
           "posisi": len(rt.get("positions") or []), "n_trade": n_tr, "n_menang": int(n_win), "status": status, "sejak": t0,
           "batas": {"waspada": WASPADA_PCT, "bahaya": BAHAYA_PCT}}
    if sparkline:
        pts = []
        try:
            for ln in open(os.path.join(D, "equity_curve.csv"), encoding="utf-8").read().splitlines()[-4000:]:
                a = ln.split(",")
                if len(a) >= 2:
                    pts.append(float(a[1]))
        except Exception:                                          # noqa: BLE001
            pass
        if len(pts) > sparkline:
            step = len(pts) / sparkline
            pts = [pts[int(i * step)] for i in range(sparkline)]
        out["kurva"] = pts
    return out


def blok_monitor_ketua() -> str:
    """Blok prompt Ketua: angka monitor + sikap menurut status. Panduan, bukan perintah eksekusi."""
    m = pnl_monitor()
    if not m["modal"]:
        return ""
    sikap = {"aman": "Kondisi aman: bertindak normal sesuai filosofi dan data.",
             "waspada": "WASPADA: kamu CONCERN. Perketat seleksi entry (hanya yang searah tren dan berbukti kuat), tinjau posisi rugi untuk potong cepat, jangan menambah risiko.",
             "bahaya": "BAHAYA: kamu sangat CONCERN. Lindungi modal: utamakan potong rugi, entry baru hanya bila keyakinan sangat tinggi dan sizing kecil, jangan melonggarkan apa pun."}[m["status"]]
    return (f"\nMONITOR EKUITAS DI RUANGANMU (kamu bertanggung jawab atasnya; sejak baseline reset): equity {m['equity']:,.2f} dari modal {m['modal']:,.2f} USDT | "
            f"PnL {m['pnl']:+,.2f} ({m['pnl_pct']:+.2f}%) | realized {m['realized']:+,.2f} ({m['n_trade']} trade, {m['n_menang']} menang) | unrealized {m['unrealized']:+,.2f} | "
            f"drawdown dari puncak {m['dd_pct']:.2f}% | posisi terbuka {m['posisi']}. Status: {m['status'].upper()}. {sikap} "
            "Ini panduan sikap, tidak mengalahkan pagar risiko atau persetujuan pemilik.\n")


def _pesan_cemas(m: dict, lama: str) -> str:
    p = f"{m['pnl_pct']:+.2f}% (equity {m['equity']:,.0f})"
    if m["status"] == "bahaya":
        return f"Perhatian, PnL {p}. Saya sangat khawatir: modal harus dilindungi — entry hanya keyakinan sangat tinggi, utamakan potong rugi."
    if m["status"] == "waspada":
        return f"PnL {p} mulai memburuk. Saya perketat seleksi entry dan tinjau posisi yang rugi."
    return f"Kondisi membaik, PnL {p}. Tetap disiplin: potong rugi cepat, biarkan untung berjalan." if lama in ("waspada", "bahaya") else ""


def pantau_ketua(now: float | None = None, S: dict | None = None) -> bool:
    """Dipanggil scheduler: catat reaksi Ketua saat status berubah (atau tiap 30 mnt selagi tidak aman). True bila ada peristiwa baru."""
    now = now or time.time()
    m = pnl_monitor()
    if not m["modal"]:
        return False
    sendiri = S is None
    S = _jadwal() if sendiri else S
    lama = S.get("mon_status", "aman")
    ulang = m["status"] != "aman" and now - S.get("mon_ts", 0) >= 1800
    if m["status"] == lama and not ulang:
        return False
    S["mon_status"], S["mon_ts"] = m["status"], now
    if sendiri:
        _simpan_jadwal(S)
    msg = _pesan_cemas(m, lama)
    if not msg:
        return False
    ketua = f"ketua|{_o2().KETUA['name']}"
    catat_peristiwa("monitor", ketua, None, msg, "", "monitor", "info", None, {"status": m["status"], "pnl_pct": m["pnl_pct"], "equity": m["equity"]})
    _upsert_memori("monitor|terakhir", "akurasi", f"Monitor ekuitas {time.strftime('%d/%m %H:%M')}: status {m['status']}, PnL {m['pnl_pct']:+.2f}%, drawdown {m['dd_pct']:.2f}%", "monitor")
    return True


# ════════════════════════════════════════════════════════
# SCHEDULER (thread latar di proses bot)
# ════════════════════════════════════════════════════════
_thread: threading.Thread | None = None
_lock = threading.Lock()


def _jadwal() -> dict:
    try:
        return json.loads(open(SCHED_PATH, encoding="utf-8").read())
    except Exception:                                              # noqa: BLE001
        return {}


def _simpan_jadwal(s: dict) -> None:
    try:
        os.makedirs(os.path.dirname(SCHED_PATH), exist_ok=True)
        tmp = SCHED_PATH + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f)
        os.replace(tmp, SCHED_PATH)
    except OSError:
        pass



def sesi_pasar(now: float | None = None) -> dict:
    """Penanda sesi pasar milik bot (wib_trading_session): mode aggressive/normal/conservative/neutral + jendela berbahaya."""
    try:
        from core.ops import wib_trading_session as w
        sn = w.session_snapshot(now=now)
        if sn.get("enabled"):
            return {"mode": str(sn.get("mode")), "berbahaya": bool(sn.get("dangerous_window")), "akhir_pekan": bool(sn.get("weekend")),
                    "waktu": sn.get("now_wib", ""), "sumber": "wib_trading_session"}
    except Exception:                                              # noqa: BLE001
        pass
    lt = time.localtime(now or time.time())                        # cadangan bila penanda sesi mati: pakai jam WIB bawaan
    h = lt.tm_hour
    mode = "aggressive" if (h >= 20 or h < 2) else ("conservative" if 3 <= h < 6 else ("normal" if 6 <= h < 10 else "neutral"))
    return {"mode": mode, "berbahaya": (19 <= h < 23), "akhir_pekan": lt.tm_wday >= 5, "waktu": time.strftime("%H:%M", lt), "sumber": "cadangan"}


def pasar_sepi(now: float | None = None) -> tuple[bool, str]:
    """(sepi?, alasan). Sepi = sesi konservatif (jam 3–6 WIB) atau pagi/normal (6–10 WIB) dan bukan jendela berbahaya (US-open).
    Ramai (aggressive / jendela berbahaya / siang-sore 'neutral') => tidak ada rapat."""
    sn = sesi_pasar(now)
    if sn["berbahaya"] or sn["mode"] == "aggressive":
        return False, f"pasar ramai (sesi {sn['mode']}{', jendela US-open' if sn['berbahaya'] else ''})"
    if sn["mode"] in ("conservative", "normal"):
        return True, f"pasar sepi (sesi {sn['mode']})"
    return False, f"sesi {sn['mode']}: belum jam sepi"

def _tenang() -> bool:
    """Jam sepi: tidak ada worker sibuk dan siklus entry berikutnya masih >6 menit (atau slot penuh)."""
    try:
        from core.brain import orchestrator_worker as w
        if w.status("entry")["busy"] or w.status("hold")["busy"]:
            return False
    except Exception:                                              # noqa: BLE001
        pass
    if _slot_penuh():
        return True
    try:
        sc = json.load(open(os.path.join(_BRAIN, "eval_schedule.json"), encoding="utf-8"))
        cd = int(os.environ.get("LLM_ENTRY_COOLDOWN_S", "900") or 900)
        return float(sc.get("last_entry_eval_ts", 0)) + cd - time.time() > 360
    except Exception:                                              # noqa: BLE001
        return True


def _tick(now: float | None = None) -> list[str]:
    """Satu putaran scheduler. Mengembalikan daftar aksi yang dijalankan (untuk uji)."""
    now = now or time.time()
    did: list[str] = []
    if not _WARIS["ok"]:                                           # sekali per proses: memori jabatan Ketua ikut Ketua yang sedang menjabat
        _WARIS["ok"] = True
        try:
            warisi_memori_ketua(_o2().KETUA["name"])
        except Exception:                                          # noqa: BLE001
            pass
    try:
        from core.brain import v2_otonom as _ot
        did += _ot.tick(now)                                       # otonomi penuh (OTONOM_MODE=on): dewan memutus usulan sebelum diterapkan
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] otonom gagal", exc_info=True)
    try:
        kedaluwarsa_usulan()                                       # usulan basi / > 48 jam tidak menumpuk menunggu Pemilik
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] kedaluwarsa usulan gagal", exc_info=True)
    if proses_keputusan_usulan():
        did.append("usulan")
    S = _jadwal()
    lt = time.localtime(now)
    tgl = time.strftime("%Y-%m-%d", lt)
    tenang = _tenang()
    if now - S.get("kartu_skor", 0) >= 6 * 3600:                    # kartu skor efisiensi karyawan dihitung ulang tiap 6 jam
        try:
            from core.brain import v2_kartu_skor as _ks
            _ks.bangun()
            did.append("kartu_skor")
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] kartu skor gagal", exc_info=True)
        S["kartu_skor"] = now
    if now - S.get("rapat_hasil", 0) >= 1800:                      # pelajaran dari hasil rapat keputusan (benar/salah setelah harga 4j/24j diketahui)
        try:
            from core.brain import v2_rapat as _vr
            if _vr.tinjau_hasil():
                did.append("rapat_hasil")
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] tinjau hasil rapat gagal", exc_info=True)
        S["rapat_hasil"] = now
    if now - S.get("keuangan", 0) >= 300:                          # Divisi Keuangan v3.1: Akuntan pasca-trade + laporan biaya
        try:
            from core.brain import v2_keuangan as _vk
            did += _vk.tick()
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] keuangan gagal", exc_info=True)
        S["keuangan"] = now
    if tenang and now - S.get("aturan", 0) >= 12 * 3600:               # Ketua belajar aturan dari pengalaman tiap 12 jam (saat sepi)
        S["aturan"] = now
        try:
            from core.brain import aturan_belajar as _abl
            if _abl.aktif() and _abl.tinjau_ketua() is not None:
                did.append("aturan_tinjau")
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] tinjau aturan gagal", exc_info=True)
    if tenang and now - S.get("ide", 0) >= 900:                      # karyawan menghampiri Ketua membawa ide (maks 6/hari, jeda 90 mnt)
        S["ide"] = now
        try:
            from core.brain import v2_ide as _vi
            if _vi.tick():
                did.append("ide")
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] ide gagal", exc_info=True)
    if tenang and now - S.get("struktur", 0) >= 24 * 3600:           # Ketua meninjau struktur tim sendiri tiap 24 jam (saat sepi)
        S["struktur"] = now
        try:
            from core.brain import v2_struktur as _vst
            if _vst.aktif() and _vst.tinjau_ketua() is not None:
                did.append("struktur_tinjau")
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] tinjau struktur gagal", exc_info=True)
    if now - S.get("rekan", 0) >= 3600:                              # memori bersama dengan PC Lucky (fakta hasil trade; hanya pertimbangan tambahan)
        S["rekan"] = now
        try:
            from core.brain import v2_rekan as _rk
            if _rk.aktif() and _rk.sinkron().get("tarik"):
                did.append("rekan")
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] rekan gagal", exc_info=True)
    if now - S.get("catatan_ketua", 0) >= 1800:
        perbarui_catatan_ketua()
        S["catatan_ketua"] = now
        did.append("catatan_ketua")
    if now - S.get("pantry", 0) >= PANTRY_EVERY_S:
        if obrolan_pantry_baru():
            did.append("pantry")
        S["pantry"] = now
    if tenang and now - S.get("refleksi", 0) >= 1200:                # satu karyawan merefleksi tiap >=20 mnt, hanya saat sepi
        S["refleksi"] = now
        k_ref = refleksi_berikut()
        if k_ref and refleksi_agen(k_ref):
            did.append("refleksi")
    try:
        if pantau_ketua(now, S):
            did.append("monitor")
    except Exception:                                              # noqa: BLE001
        log.debug("[OFFICE] pantau_ketua gagal", exc_info=True)
    # Auditor: autopsi trade yang sudah exit (tanpa LLM, ringan) dan inspeksi sistem + pekerjaan karyawan tiap 3 jam
    if now - S.get("autopsi", 0) >= AUTOPSI_EVERY_S:
        S["autopsi"] = now
        try:
            from core.brain import v2_autopsi as _ap
            hasil = _ap.tinjau_baru()
            if hasil:
                did.append("autopsi")
                a = hasil[0]
                catat_peristiwa("auditor", f"auditor|{_o2().AUDITOR['name']}", None,
                                f"Autopsi {a['pair']}: {a['verdict']}. {(a['saran'] or a['temuan'])[0]}"[:240], "", "autopsi", "info", None, {"n": len(hasil)})
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] autopsi gagal", exc_info=True)
    if now - S.get("inspeksi", 0) >= INSPEKSI_EVERY_S:
        S["inspeksi"] = now
        try:
            from core.brain import v2_inspeksi as _ins
            lap = _ins.jalankan(kpi=kpi_unit(86400))
            did.append("inspeksi")
            catat_peristiwa("auditor", f"auditor|{_o2().AUDITOR['name']}", None, f"Inspeksi sistem: {lap['status']} ({lap['ringkas']})"[:240], "", "inspeksi", "info", None, {"status": lap["status"]})
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] inspeksi gagal", exc_info=True)
    rapat_jenis = None
    sepi, alasan_sepi = pasar_sepi(now)
    ramai = (not sepi) and (sesi_pasar(now)["mode"] == "aggressive" or sesi_pasar(now)["berbahaya"])
    jam = lt.tm_hour
    di_besar = any(a_ <= jam < b_ for a_, b_ in BESAR_WINDOW)
    if tenang and sepi:
        if not S.get("besar_perdana") and di_besar and os.environ.get("OFFICE_PERDANA", "1") != "0":
            rapat_jenis, kunci = "besar_perdana", ("besar_perdana", True)
        elif lt.tm_mday == 1 and di_besar and S.get("besar_bulanan") != time.strftime("%Y-%m", lt):
            rapat_jenis, kunci = "besar_bulanan", ("besar_bulanan", time.strftime("%Y-%m", lt))
        elif lt.tm_wday == 6 and di_besar and S.get("besar_mingguan") != time.strftime("%Y-%W", lt):
            rapat_jenis, kunci = "besar_mingguan", ("besar_mingguan", time.strftime("%Y-%W", lt))
        else:
            for a_, b_ in REVIEW_WINDOWS:
                if a_ <= jam < b_ and S.get(f"review|{tgl}|{a_}") is None and S.get("review_hari", {}).get(tgl, 0) < MAX_REVIEW_PER_DAY:
                    rapat_jenis, kunci = "review", (f"review|{tgl}|{a_}", True)
                    break
            else:
                if _gerbang_tutup() and now - S.get("review_terakhir", 0) >= 6 * 3600 and S.get("review_hari", {}).get(tgl, 0) < MAX_REVIEW_PER_DAY:
                    rapat_jenis, kunci = "review", (f"review|{tgl}|cooldown", True)
    if rapat_jenis:
        S[kunci[0]] = kunci[1]
        S["review_terakhir"] = now
        rh = S.setdefault("review_hari", {})
        rh[tgl] = rh.get(tgl, 0) + (1 if rapat_jenis == "review" else 0)
        S["review_hari"] = {k: v for k, v in rh.items() if k == tgl}
        _simpan_jadwal(S)
        if jalankan_rapat(rapat_jenis):
            did.append("rapat:" + rapat_jenis)
    elif tenang and not ramai and now - S.get("wawancara", 0) >= WAWANCARA_EVERY_S:
        S["wawancara"] = now
        _simpan_jadwal(S)
        if wawancara_acak():
            did.append("wawancara")
    elif (tenang or _slot_penuh()) and not ramai and now - S.get("bantuan", 0) >= BANTUAN_EVERY_S:
        S["bantuan"] = now
        _simpan_jadwal(S)
        if bantuan_postmortem():
            did.append("bantuan")
    _simpan_jadwal(S)
    return did


def _loop() -> None:
    while True:
        try:
            _tick()
        except Exception:                                          # noqa: BLE001
            log.error("[OFFICE] tick gagal", exc_info=True)
        time.sleep(30)


def ensure_started() -> bool:
    """Mulai scheduler sekali per proses (dipanggil saat worker orkestra pertama kali dipakai)."""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        if os.environ.get("OFFICE_DISABLE", "").strip().lower() in ("1", "true", "yes"):
            return False
        try:
            n = terapkan_override_tersimpan()
            if n:
                log.warning("[OFFICE] %d parameter hasil persetujuan pemilik dipulihkan", n)
        except Exception:                                          # noqa: BLE001
            log.debug("[OFFICE] pulihkan override gagal", exc_info=True)
        _thread = threading.Thread(target=_loop, name="v2-office", daemon=True)
        _thread.start()
        return True


if __name__ == "__main__":
    import sys
    if "--rapat" in sys.argv:
        jenis = sys.argv[sys.argv.index("--rapat") + 1] if len(sys.argv) > sys.argv.index("--rapat") + 1 else "review"
        print("rapat id:", jalankan_rapat(jenis))
