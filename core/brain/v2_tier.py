"""Keputusan berjenjang Orkestra (11 Okt 2026, disetujui Pemilik): tim memutuskan sendiri kasus rutin, Ketua hanya untuk kasus penting.

Tahap 0 (Python, tanpa LLM)   : posisi 'sehat' menurut angka -> cukup HOLD; kandidat yang gagal gerbang biaya/veto -> SKIP.
Tahap 1 (tim memutuskan)      : Panel Posisi sepakat HOLD -> HOLD; tesis batal + analis EXIT + rugi -> EXIT (menurunkan risiko tidak perlu Ketua);
                                kandidat entry di bawah ambang skor -> SKIP.
Tahap 2 (rapat + Ketua)       : entry yang lolos semua syarat (maks TIER_ENTRY_MAX_KETUA per siklus), posisi yang tim tidak sepakat / dekat SL /
                                rugi besar. Aturan simetris: menurunkan risiko mudah, menambah risiko (entry) selalu lewat Ketua.

Mode per fungsi: TIER_ENTRY_MODE / TIER_HOLD_MODE / TIER_EXIT_MODE = off | shadow | enforce  (bawaan shadow = hanya mencatat apa yang akan terjadi
ke data/analytics/tier_shadow.jsonl, keputusan tetap seperti biasa). Hanya MENENTUKAN siapa yang memutuskan; batas keselamatan Python
(SL, batas posisi, cooldown, audit) tetap berlaku untuk semua keputusan.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]
SHADOW_LOG = Path(os.environ.get("TIER_SHADOW_LOG", str(_REPO / "data/analytics/tier_shadow.jsonl")))


def ketua_penuh() -> bool:
    """5 Nov 2026 (Pemilik: "lepaskan agar ketua sepenuhnya bertanggung jawab"): hanya Ketua yang membuka posisi baru. Veto tim, risk reviewer,
    aturan belajar, dan gerbang biaya menjadi informasi; mufakat tim dan trade belajar tidak mengeksekusi. Pengaman risiko tetap berlaku."""
    return os.environ.get("KETUA_PENUH", "off").strip().lower() in ("on", "1", "true")


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


def mode(fungsi: str) -> str:
    m = os.environ.get(f"TIER_{fungsi.upper()}_MODE", "shadow").strip().lower()
    return m if m in ("off", "shadow", "enforce") else "shadow"


def aktif() -> bool:
    return any(mode(f) != "off" for f in ("entry", "hold", "exit"))


def _num(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _dsl_pct(p: dict) -> float | None:
    cur, sl = _num(p.get("current_price")), _num(p.get("stop_loss"))
    if cur > 0 and sl > 0 and str(p.get("direction") or "long").lower() == "short":
        return (sl / cur - 1) * 100                                    # short: stop di atas harga
    return (cur / sl - 1) * 100 if cur > 0 and sl > 0 else None


# ── posisi ──────────────────────────────────────────────────────────────
_TINJAU: dict[str, dict] = {}                                          # pair -> {ts, pnl, pqs}: kondisi saat LLM terakhir meninjau posisi itu


def catat_tinjauan(positions: list[dict], now: float | None = None) -> None:
    """Dipanggil setelah Panel Posisi/Ketua meninjau posisi: simpan kondisi sebagai pembanding (tesis memburuk = turun dari kondisi ini)."""
    now = now or time.time()
    for p in positions or []:
        _TINJAU[str(p.get("pair"))] = {"ts": now, "pnl": _num(p.get("pnl_pct")), "pqs": _num(p.get("pqs"), -1.0)}
    for k in [k for k in _TINJAU if now - _TINJAU[k]["ts"] > 86400]:
        _TINJAU.pop(k, None)


def python_sehat(p: dict, now: float | None = None) -> tuple[bool, str]:
    """Tahap 0: tesis posisi masih sehat menurut angka saja (tanpa LLM). Selama sehat, hold boleh lama; LLM dipanggil bila tesis memburuk
    (PQS melemah/turun, rugi membesar, dekat SL, turun dari puncak) atau sebagai tinjauan berkala (TIER_SEHAT_MAX_UMUR_MIN)."""
    now = now or time.time()
    try:                                                               # aturan TINJAU yang dipelajari: posisi ini tidak boleh diputus 'sehat' oleh Python
        from core.brain import aturan_belajar as _ab
        _wajib, _why = _ab.posisi_tinjau(p)
        if _wajib:
            return False, _why
    except Exception:                                              # noqa: BLE001
        pass
    pnl, ret = _num(p.get("pnl_pct")), _num(p.get("retrace_from_peak"))
    pqs, st = _num(p.get("pqs"), -1.0), str(p.get("pqs_state") or "")
    dsl = _dsl_pct(p)
    try:                                                               # gaya adaptif: swing diberi umur tinjauan lebih panjang dan toleransi retrace lebih longgar
        from core.brain import gaya_adaptif as _ga
        _pg = _ga.profil(p.get("gaya")) if p.get("gaya") else None
    except Exception:                                              # noqa: BLE001
        _pg = None
    umur_x = float(_pg["umur_x"]) if _pg else 1.0
    retrace_x = {"INTRADAY": 1.0, "SWING_PENDEK": 1.15, "SWING_PANJANG": 1.3}.get(str(p.get("gaya") or ""), 1.0)
    if pnl <= _f("TIER_KETUA_PNL_PCT", -3.0):
        return False, f"rugi besar {pnl:+.2f}%"
    if pnl < _f("TIER_SEHAT_PNL_MIN", -1.0):
        return False, f"rugi {pnl:+.2f}%"
    if dsl is not None and dsl < _f("TIER_SEHAT_DSL_MIN", 3.0):
        return False, f"dekat SL ({dsl:.1f}%)"
    if ret > _f("TIER_SEHAT_RETRACE_MAX", 40.0) * retrace_x:
        return False, f"turun {ret:.0f}% dari puncak"
    if st in ("WEAKENING", "LOW_QUALITY", "EXIT_REQUIRED") or (pqs >= 0 and pqs < _f("TIER_SEHAT_PQS_MIN", 0.53)):
        return False, f"tesis melemah (PQS {pqs:.2f} {st})"
    b = _TINJAU.get(str(p.get("pair")))
    if b is None:
        return False, "belum pernah ditinjau LLM"
    if now - b["ts"] > _f("TIER_SEHAT_MAX_UMUR_MIN", 90.0) * umur_x * 60:
        return False, f"tinjauan berkala (>{int(_f('TIER_SEHAT_MAX_UMUR_MIN', 90.0) * umur_x)} mnt sejak tinjauan terakhir; gaya {p.get('gaya') or '-'})"
    if pqs >= 0 and b["pqs"] >= 0 and b["pqs"] - pqs > _f("TIER_PQS_TURUN", 0.10):
        return False, f"PQS turun {b['pqs']:.2f}->{pqs:.2f} sejak tinjauan terakhir"
    if b["pnl"] - pnl > _f("TIER_PNL_TURUN", 1.0):
        return False, f"PnL turun {b['pnl']:+.2f}%->{pnl:+.2f}% sejak tinjauan terakhir"
    return True, (f"tesis sehat: pnl {pnl:+.2f}%, PQS {('%.2f' % pqs) if pqs >= 0 else 'n/a'}, jarak SL {('%.1f%%' % dsl) if dsl is not None else '?'}, "
                  f"turun dari puncak {ret:.0f}%")


def klasifikasi_python(positions: list[dict]) -> dict[str, dict]:
    out = {}
    for p in positions or []:
        ok, why = python_sehat(p)
        out[str(p.get("pair"))] = {"tier": "python_sehat" if ok else "perlu_panel", "alasan": why}
    return out


_HINT = re.compile(r":\s*([A-Za-z_]+)\s+tesis_valid")


def _tokens(hints: list[str]) -> list[str]:
    out = []
    for h in hints or []:
        m = _HINT.search(str(h))
        out.append((m.group(1) if m else str(h).split(":", 1)[-1].strip().split(" ")[0]).upper())
    return out


_KETUA_HOLD: dict[str, tuple[float, float]] = {}                      # pair -> (waktu, pnl) saat Ketua terakhir memutuskan HOLD


def catat_hold_ketua(pair: str, pnl) -> None:
    """Dipanggil setelah Ketua memutuskan HOLD sebuah posisi (dasar jeda tanya-ulang)."""
    try:
        _KETUA_HOLD[str(pair)] = (time.time(), float(pnl))
    except (TypeError, ValueError):
        pass


def _ketua_baru_hold(pair: str, pnl: float) -> str | None:
    """19 Okt 2026: posisi kritis dulu dikirim ke Ketua tiap siklus hold (2 menit) walau Ketua baru memutuskan HOLD -> 20 panggilan/jam
    (kuota Qwen habis sebelum subuh). Jeda TIER_KETUA_ULANG_MENIT (15) menit kecuali rugi memburuk >= TIER_KETUA_ULANG_MEMBURUK (1,0) poin."""
    x = _KETUA_HOLD.get(pair)
    if not x:
        return None
    umur = (time.time() - x[0]) / 60.0
    if umur < _f("TIER_KETUA_ULANG_MENIT", 15.0) and pnl > x[1] - _f("TIER_KETUA_ULANG_MEMBURUK", 1.0):
        return f"Ketua memutuskan HOLD {umur:.0f} mnt lalu (pnl saat itu {x[1]:+.2f}%)"
    return None


def klasifikasi_posisi(positions: list[dict], pra: dict[str, dict], panel_posisi: dict) -> dict[str, dict]:
    """Tahap 1/2 untuk tiap posisi: python_sehat | tim_hold | tim_exit | ketua."""
    out: dict[str, dict] = {}
    for p in positions or []:
        pair = str(p.get("pair"))
        pra_p = pra.get(pair, {})
        pnl = _num(p.get("pnl_pct"))
        if pra_p.get("tier") == "python_sehat":
            out[pair] = {"tier": "python_sehat", "alasan": pra_p.get("alasan", "")}
            continue
        d = (panel_posisi or {}).get(pair)
        if not d:                                                       # panel tidak menjawab -> Ketua
            out[pair] = {"tier": "ketua", "alasan": "panel posisi tidak menjawab; " + pra_p.get("alasan", "")}
            continue
        tok, inv, near = _tokens(d.get("hint")), list(d.get("invalid") or []), list(d.get("near_sl") or [])
        n_exit = sum(1 for t in tok if t.startswith("EXIT"))
        if pnl <= _f("TIER_KETUA_PNL_PCT", -3.0) or near:
            out[pair] = {"tier": "ketua", "alasan": ("dekat SL; " if near else "") + f"pnl {pnl:+.2f}%"}
        elif inv and n_exit and pnl < 0:
            out[pair] = {"tier": "tim_exit", "alasan": f"tesis batal ({inv[0][:60]}) + analis EXIT, pnl {pnl:+.2f}%"}
        elif inv or n_exit:
            out[pair] = {"tier": "ketua", "alasan": "tim tidak sepakat (tesis batal=%d, EXIT=%d)" % (len(inv), n_exit)}
        elif tok and all(t.startswith("HOLD") for t in tok):
            out[pair] = {"tier": "tim_hold", "alasan": f"panel sepakat HOLD ({len(tok)} suara), tesis utuh"}
        else:
            out[pair] = {"tier": "ketua", "alasan": "suara panel tidak jelas: %s" % ",".join(tok)[:40]}
    for pair, v in out.items():                                         # jeda tanya-ulang Ketua untuk posisi yang baru diputuskan HOLD
        if v["tier"] == "ketua":
            pnl = next((_num(p.get("pnl_pct")) for p in positions or [] if str(p.get("pair")) == pair), 0.0)
            j = _ketua_baru_hold(pair, pnl)
            if j:
                out[pair] = {"tier": "tim_hold", "alasan": j + "; " + v["alasan"]}
    return out


# ── entry ───────────────────────────────────────────────────────────────
def klasifikasi_entry(panel: dict, sl_untuk_ketua: list[dict]) -> dict[str, dict]:
    """Tiap kandidat: tim_skip | ketua. Kandidat yang lolos syarat & berskor teratas (maks N) naik ke Ketua."""
    trace, cand = panel.get("trace") or {}, panel.get("cand") or []
    veto, blok = panel.get("veto") or {}, panel.get("blok_risk") or {}
    biaya, fin, jury = trace.get("biaya") or {}, trace.get("keuangan") or {}, panel.get("jury") or {}
    analis = trace.get("analis") or {}
    min_skor, n_max = _f("TIER_ENTRY_MIN_SKOR", 65.0), int(_f("TIER_ENTRY_MAX_KETUA", 2))
    try:                                                               # 5 Nov 2026 (dua Ketua): Jev murah, jadi batas skor & jumlah yang menghemat Ketua tidak perlu saat Jev siap
        from core.brain import jev as _jev
        if _jev.aktif() and not _jev.sedang_jeda():
            min_skor, n_max = 0.0, 10 ** 6
    except Exception:                                                  # noqa: BLE001
        pass
    lolos_ketua = {str(s.get("pair")) for s in sl_untuk_ketua}
    out: dict[str, dict] = {}
    layak = []
    if ketua_penuh():
        return {str(s.get("pair")): {"tier": "ketua", "alasan": "Ketua penuh: semua kandidat diputuskan Ketua"} for s in cand or []}
    for s in cand or []:
        pair = str(s.get("pair"))
        b = biaya.get(pair) or {}
        if pair in veto:
            out[pair] = {"tier": "tim_skip", "alasan": "veto penantang"}
        elif pair in blok:
            out[pair] = {"tier": "tim_skip", "alasan": "diblokir risk/keuangan"}
        elif pair not in lolos_ketua:
            out[pair] = {"tier": "tim_skip", "alasan": "tidak lolos panel"}
        elif b and b.get("lolos") is False:
            out[pair] = {"tier": "tim_skip", "alasan": "gerbang biaya: " + str(b.get("alasan") or "net_rr rendah")}
        elif (fin.get(pair) or {}).get("veto"):
            out[pair] = {"tier": "tim_skip", "alasan": "Direktur Keuangan: target tidak realistis"}
        elif pair not in analis:
            out[pair] = {"tier": "tim_skip", "alasan": "tanpa skor analis"}
        else:
            skor = _num(jury.get(pair), 0.0)
            if skor < min_skor:
                out[pair] = {"tier": "tim_skip", "alasan": f"skor beli {skor:.0f} < {min_skor:.0f}"}
            else:
                layak.append((skor, pair))
    layak.sort(reverse=True)
    for i, (skor, pair) in enumerate(layak):
        out[pair] = ({"tier": "ketua", "alasan": f"lolos semua syarat, skor beli {skor:.0f}"} if i < n_max
                     else {"tier": "tim_skip", "alasan": f"lolos tetapi di luar {n_max} teratas (skor {skor:.0f})"})
    return out


# ── keputusan tim (tanpa Ketua) ─────────────────────────────────────────
def keputusan_tim(positions: list[dict], tp: dict[str, dict], ent: dict[str, dict], mode_hold: str, mode_exit: str) -> dict:
    """Bangun keputusan dalam format Ketua untuk kasus yang dipegang tim/Python."""
    holds, exits = [], []
    for p in positions or []:
        pair = str(p.get("pair"))
        t = tp.get(pair, {})
        if t.get("tier") == "tim_exit" and mode_exit == "enforce":
            exits.append({"pair": pair, "action": "EXIT", "reason": "[Tim] " + t.get("alasan", "")})
        elif t.get("tier") in ("python_sehat", "tim_hold") or (t.get("tier") == "tim_exit"):
            who = "Python" if t.get("tier") == "python_sehat" else "Tim"
            holds.append({"pair": pair, "reason": f"[{who}] {t.get('alasan', '')}"})
    return {"entries": [], "exits": exits, "holds": holds,
            "analysis": "Diputuskan tim/Python tanpa Ketua (keputusan berjenjang): " + ("; ".join(
                f"{k}: {v['tier']}" for k, v in {**tp, **ent}.items())[:300] or "tidak ada kasus"),
            "model": "Tim (tanpa Ketua)"}


def perlu_ketua(positions: list[dict], tp: dict, sl_untuk_ketua: list[dict], ent: dict, n_cand: int = 0) -> tuple[bool, list[dict]]:
    """Apakah Ketua perlu dipanggil siklus ini, dan daftar kandidat yang diteruskan ke Ketua (sesuai mode).
    Fungsi yang masih 'shadow'/'off' tetap memakai alur lama (Ketua dipanggil seperti biasa)."""
    m_entry, m_hold, m_exit = mode("entry"), mode("hold"), mode("exit")
    if m_entry == "enforce":
        cand_ke = [s for s in sl_untuk_ketua if (ent.get(str(s.get("pair"))) or {}).get("tier") == "ketua"]
        butuh_entry = bool(cand_ke)
    else:
        cand_ke = list(sl_untuk_ketua)
        butuh_entry = n_cand > 0
    butuh_pos = False
    for p in positions or []:
        t = (tp.get(str(p.get("pair"))) or {}).get("tier")
        if t == "ketua" or t is None:
            butuh_pos = True
        elif t in ("python_sehat", "tim_hold") and m_hold != "enforce":
            butuh_pos = True
        elif t == "tim_exit" and not (m_exit == "enforce" and m_hold == "enforce"):
            butuh_pos = True
    return (butuh_entry or butuh_pos), cand_ke


# ── pencatatan bayangan ─────────────────────────────────────────────────
def catat(run_id: str, jalur: str, tp: dict, ent: dict, keputusan: dict, oleh: str) -> None:
    try:
        ke = {"entries": [str(e.get("pair")) for e in keputusan.get("entries", [])],
              "exits": [str(x.get("pair")) for x in keputusan.get("exits", [])],
              "holds": [str(h.get("pair")) for h in keputusan.get("holds", [])]}
        div = []
        for pair, t in ent.items():
            if pair in ke["entries"] and t["tier"] == "tim_skip":
                div.append(f"entry:{pair}: Ketua entry tetapi tim SKIP ({t['alasan']})")
        for pair, t in tp.items():
            if pair in ke["exits"] and t["tier"] in ("python_sehat", "tim_hold"):
                div.append(f"exit:{pair}: Ketua EXIT tetapi {t['tier']} ({t['alasan']})")
            if pair in ke["holds"] and t["tier"] == "tim_exit":
                div.append(f"hold:{pair}: Ketua HOLD tetapi tim EXIT ({t['alasan']})")
        SHADOW_LOG.parent.mkdir(parents=True, exist_ok=True)
        with SHADOW_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "run_id": run_id, "jalur": jalur, "oleh": oleh,
                                "mode": {k: mode(k) for k in ("entry", "hold", "exit")},
                                "butuh_ketua_penuh": any(v["tier"] == "ketua" for v in list(tp.values()) + list(ent.values())),
                                "posisi": tp, "entry": ent, "ketua": ke, "divergensi": div}, ensure_ascii=False) + "\n")
    except Exception:                                                  # noqa: BLE001
        log.debug("[TIER] catat gagal", exc_info=True)
