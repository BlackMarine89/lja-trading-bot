"""
LLM Self-Review — Belajar dari Keputusan Sendiri
=================================================
Setiap N trade, LLM mereview keputusan masa lalunya dan mencatat pelajaran.
Hasilnya masuk ke prompt berikutnya supaya LLM tidak mengulang kesalahan.
"""

import json
import os
import re
import threading
import time
import logging

log = logging.getLogger("llm_self_review")

BRAIN_DIR = os.path.join(os.getcwd(), "data", "brain")
REVIEW_FILE = os.path.join(BRAIN_DIR, "self_reviews.jsonl")
LESSONS_FILE = os.path.join(BRAIN_DIR, "lessons.json")

# Review setiap N outcome baru
REVIEW_EVERY_N = 5

_REVIEW_LOCK = threading.Lock()      # satu review sekaligus (berjalan di thread latar)
MAX_LLM_LESSONS = 15                 # pelajaran buatan LLM yang disimpan (terbaru)


def _norm_key(text: str) -> str:
    """Kunci kemiripan: angka diganti '#', supaya "6 trade rugi" dan "4 trade rugi" sama."""
    return re.sub(r"[\d.,%+\-]+", "#", str(text or "").lower()).strip()


def _compact(lessons: list[dict]) -> list[dict]:
    """Satu pelajaran per kerangka kalimat; yang TERBARU menang (urutan asli dipertahankan)."""
    seen: dict[str, int] = {}
    for i, l in enumerate(lessons):
        seen[_norm_key(l.get("lesson", ""))] = i
    return [l for i, l in enumerate(lessons) if seen[_norm_key(l.get("lesson", ""))] == i]


def _load_outcomes(n: int = 20) -> list[dict]:
    """Ambil N outcome terakhir."""
    path = os.path.join(BRAIN_DIR, "memory_outcomes.jsonl")
    if not os.path.exists(path):
        return []
    lines = open(path).readlines()
    outcomes = []
    for l in lines[-n:]:
        try:
            outcomes.append(json.loads(l))
        except Exception:
            pass
    return outcomes


def _load_decisions(n: int = 20) -> list[dict]:
    """Ambil N decision terakhir."""
    path = os.path.join(BRAIN_DIR, "memory_decisions.jsonl")
    if not os.path.exists(path):
        return []
    lines = open(path).readlines()
    decisions = []
    for l in lines[-n:]:
        try:
            decisions.append(json.loads(l))
        except Exception:
            pass
    return decisions


def _load_lessons() -> dict:
    """Muat pelajaran yang sudah dipelajari."""
    if os.path.exists(LESSONS_FILE):
        try:
            return json.loads(open(LESSONS_FILE).read())
        except Exception:
            pass
    return {"lessons": [], "last_review_outcome_count": 0, "total_reviews": 0}


def _save_lessons(data: dict) -> None:
    """Simpan pelajaran."""
    os.makedirs(BRAIN_DIR, exist_ok=True)
    # M3: backup before overwrite
    import shutil as _shutil
    if os.path.exists(LESSONS_FILE) and os.path.getsize(LESSONS_FILE) > 10:
        try:
            _shutil.copy2(LESSONS_FILE, LESSONS_FILE + ".bak")
        except Exception:
            pass
    with open(LESSONS_FILE, "w") as f:
        json.dump(data, f, indent=2)


def get_lessons_summary() -> str:
    """Ambil ringkasan pelajaran untuk prompt LLM."""
    data = _load_lessons()
    lessons = data.get("lessons", [])
    if not lessons:
        return "(belum ada pelajaran dari review)"

    lines = []
    for l in lessons[-10:]:  # 10 pelajaran terakhir
        lines.append("- %s (dari %s)" % (l.get("lesson", ""), l.get("source", "?")))
    return "\n".join(lines)


def get_review_context() -> str:
    """Konteks review untuk prompt LLM (dipanggil setiap siklus).
    
    Lessons di-generate dari 5 trade tapi baru dikirim ke LLM setelah 30 trade.
    Sebelum 30 trade: catatan saja (dashboard), tidak mempengaruhi keputusan.
    """
    data = _load_lessons()
    total = data.get("total_reviews", 0)
    lessons = data.get("lessons", [])

    if not lessons:
        return ""

    # Tier 1: <30 trade = catatan saja, tidak masuk prompt
    if total < 3:
        return ""

    # Tier 2: >=3 review = masuk prompt dengan label
    label = "REFERENSI" if total < 3 else "BERLAKU"
    lessons = _compact(lessons)
    # Campur dua sumber supaya pelajaran LLM tidak tenggelam oleh statistik otomatis:
    # 3 terbaru dari review LLM + 3 terbaru dari statistik.
    _llm = [l for l in lessons if l.get("source") == "llm_review"][-3:]
    _stat = [l for l in lessons if l.get("source") != "llm_review"][-3:]
    pilih = _stat + _llm
    ctx = "\n\nPELAJARAN DARI REVIEW MANDIRI [%s] (%d review, %d pelajaran):\n" % (label, total, len(lessons))
    for l in pilih:
        tag = " (analisis LLM)" if l.get("source") == "llm_review" else ""
        ctx += "- %s%s\n" % (l.get("lesson", ""), tag)
    return ctx


def should_review() -> bool:
    """Cek apakah sudah waktunya review."""
    data = _load_lessons()
    last_count = data.get("last_review_outcome_count", 0)
    outcomes = _load_outcomes(100)
    current_count = len(outcomes)
    return (current_count - last_count) >= REVIEW_EVERY_N


def _default_llm_call(prompt: str, system: str) -> str | None:
    """Panggil Cloud Pro (tanpa thinking), cadangan Cloud Fast. Memakai _call_llm yang tanpa
    state bersama, supaya tidak menimpa penanda model Master di orchestrator."""
    from core.brain import orchestrator as o

    for model, tmo in ((o.OLLAMA_CLOUD_MODEL, 45), (o.OLLAMA_FAST_MODEL, 30)):
        try:
            r = o._call_llm(o.OLLAMA_CLOUD_URL, model, prompt, system, timeout=tmo,
                            api_key=o.OLLAMA_CLOUD_KEY, think=False)
        except Exception:
            r = None
        if r:
            return r
    return None


def _llm_insight(outcomes: list[dict], existing: list[dict], llm_call_fn) -> list[dict]:
    """Minta LLM merangkum pola dari data nyata menjadi 1-3 pelajaran BARU.

    Bersifat penasihat: hasilnya hanya masuk ke prompt berikutnya, tidak mengubah konfigurasi
    atau eksekusi. Semua keluaran divalidasi; yang tidak lolos dibuang.
    """
    rows = []
    # 5 Okt 2026: sumber utama kini trades.jsonl (alasan masuk, keyakinan, MFE/MAE ikut tercatat) agar
    # LLM bisa menghubungkan KEPUTUSAN dengan HASIL; memory_outcomes hanya punya pair/pnl/exit.
    try:
        _tp = os.path.join(os.getcwd(), "data", "trades.jsonl")
        _tr = [json.loads(l) for l in open(_tp, encoding="utf-8") if l.strip()][-20:]
        for t in _tr:
            _r = " ".join(str(t.get("entry_reason") or "").split())[:90]
            rows.append("%s | masuk karena: %s | keyakinan=%s | exit=%s | pnl=%s%% | puncak=%s%% | turun terdalam=%s%% | hold=%sm" % (
                t.get("pair", "?"), _r or "?", t.get("confidence_at_entry", "?"), t.get("exit_reason", "?"),
                t.get("pnl_pct", "?"), t.get("mfe_pct", "?"), t.get("mae_pct", "?"),
                ("%.0f" % t["hold_minutes"]) if isinstance(t.get("hold_minutes"), (int, float)) else "?"))
    except Exception:
        rows = []
    if not rows:
        for o_ in outcomes[-20:]:
            pnl = o_.get("pnl_pct")
            if pnl in (None, 0) and o_.get("pnl_quote"):
                pnl = o_.get("pnl_quote")
            rows.append("%s | %s | pnl=%s | hold=%sm" % (
                o_.get("pair", "?"), o_.get("exit_reason", "?"),
                ("%.2f" % pnl) if isinstance(pnl, (int, float)) else "?",
                ("%.0f" % o_["hold_min"]) if isinstance(o_.get("hold_min"), (int, float)) else "?"))
    xr = ""
    try:
        e = json.loads(open(os.path.join(BRAIN_DIR, "exit_lessons.json")).read())
        st = e.get("stats", {})
        xr = "Statistik review exit: %s trade, early_exit=%s%%, peak_exit=%s%%, bad_exit=%s%%\n" % (
            st.get("total_reviews", 0), st.get("early_exit_rate", 0), st.get("peak_exit_rate", 0), st.get("bad_exit_rate", 0))
        for l in e.get("lessons", [])[-8:]:
            xr += "- %s: %s [%s]\n" % (l.get("pair", "?"), l.get("detail", ""), l.get("verdict", ""))
    except Exception:
        pass
    ada = "\n".join("- " + str(l.get("lesson", "")) for l in existing[-12:]) or "(belum ada)"
    prompt = (
        "Kamu menganalisis hasil trade bot paper trading crypto spot untuk menemukan POLA yang bisa "
        "diperbaiki. Gunakan HANYA data di bawah.\n\n"
        "HASIL TRADE TERAKHIR (pair | alasan masuk | keyakinan | exit | pnl | puncak | turun terdalam | hold):\n" + "\n".join(rows) + "\n\n"
        + xr + "\nPELAJARAN YANG SUDAH ADA (jangan diulang):\n" + ada + "\n\n"
        "Tulis 1-3 pelajaran BARU yang spesifik dan bisa ditindaklanjuti (sebut pair/alasan exit/angka dari data). "
        "Jangan mengarang data yang tidak ada. Jangan menyarankan mengubah batas risiko. Balas HANYA JSON:\n"
        '{"lessons":[{"lesson":"kalimat pelajaran 1-2 kalimat","evidence":"angka/baris data yang mendasari"}]}'
    )
    system = "Kamu analis kuantitatif. Jawab HANYA JSON valid. Tanpa markdown."
    try:
        resp = llm_call_fn(prompt, system)
    except Exception as ex:                                  # noqa: BLE001
        log.info("[SELF_REVIEW] insight LLM gagal: %s", str(ex)[:80])
        return []
    if not resp:
        return []
    try:
        from core.brain.orchestrator import ekstrak_json
        parsed = ekstrak_json(resp)
    except Exception:
        parsed = None
    items = (parsed or {}).get("lessons") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        log.info("[SELF_REVIEW] insight LLM: balasan tidak bisa dipakai")
        return []
    import difflib
    sudah = [str(l.get("lesson", "")).lower() for l in existing]
    out = []
    for it in items[:3]:
        if not isinstance(it, dict):
            continue
        text = " ".join(str(it.get("lesson") or "").split())
        evid = " ".join(str(it.get("evidence") or "").split())[:200]
        if not (25 <= len(text) <= 420) or not evid:
            continue
        if re.search(r"https?://|```|ignore|abaikan semua|system prompt", text, re.I):
            continue
        low = text.lower()
        if any(difflib.SequenceMatcher(None, low, x).ratio() > 0.8 for x in sudah):
            continue
        out.append({"lesson": text, "evidence": evid, "source": "llm_review",
                    "ts": time.strftime("%Y-%m-%d %H:%M")})
        sudah.append(low)
    return out


def run_self_review_async() -> bool:
    """Jalankan run_self_review di thread latar. False bila review lain masih berjalan."""
    if not _REVIEW_LOCK.acquire(blocking=False):
        return False

    def _work():
        try:
            run_self_review()
        except Exception as ex:                              # noqa: BLE001
            log.warning("[SELF_REVIEW] gagal: %s", str(ex)[:100])
        finally:
            _REVIEW_LOCK.release()

    threading.Thread(target=_work, name="self-review", daemon=True).start()
    return True


def run_self_review(llm_call_fn=None) -> dict:
    """
    Jalankan self-review. LLM mereview keputusan masa lalunya.

    Args:
        llm_call_fn: fungsi untuk panggil LLM (prompt, system) -> str

    Returns:
        {review: str, lessons: [...], ok: bool}
    """
    outcomes = _load_outcomes(20)
    decisions = _load_decisions(20)
    data = _load_lessons()

    if len(outcomes) < 5:
        return {"review": "belum cukup data (butuh 5, baru %d)" % len(outcomes), "lessons": [], "ok": False}

    # Analisa statistik sederhana (tanpa LLM)
    def _pnl(o):
        """Get PnL% — use pnl_quote as fallback."""
        pct = o.get("pnl_pct", 0) or 0
        if pct == 0 and o.get("pnl_quote"):
            # Derive from pnl_quote / notional if available
            notional = o.get("notional", 0) or 0
            if notional > 0:
                pct = o["pnl_quote"] / notional * 100
            else:
                # Use pnl_quote directly as rough indicator
                pct = o["pnl_quote"]
        return pct

    wins = [o for o in outcomes if _pnl(o) > 0]
    losses = [o for o in outcomes if _pnl(o) < 0]
    win_rate = len(wins) / len(outcomes) * 100 if outcomes else 0
    avg_win = sum(_pnl(o) for o in wins) / len(wins) if wins else 0
    avg_loss = sum(_pnl(o) for o in losses) / len(losses) if losses else 0

    # Cari pola exit
    exit_patterns = {}
    for o in outcomes:
        er = o.get("exit_reason", "?")
        pnl = _pnl(o)
        if er not in exit_patterns:
            exit_patterns[er] = {"count": 0, "total_pnl": 0, "wins": 0}
        exit_patterns[er]["count"] += 1
        exit_patterns[er]["total_pnl"] += pnl
        if pnl > 0:
            exit_patterns[er]["wins"] += 1

    # Cari pair berulang rugi
    pair_losses = {}
    for o in outcomes:
        pair = o.get("pair", "?")
        pnl = _pnl(o)
        if pair not in pair_losses:
            pair_losses[pair] = {"count": 0, "total_pnl": 0}
        pair_losses[pair]["count"] += 1
        pair_losses[pair]["total_pnl"] += pnl

    bad_pairs = [p for p, v in pair_losses.items() if v["total_pnl"] < -2 and v["count"] >= 2]

    # Generate lessons dari analisa statistik
    new_lessons = []

    if win_rate < 45:
        new_lessons.append({
            "lesson": "Win rate %.0f%% — kurang dari 45%%. Perlu seleksi entry lebih ketat." % win_rate,
            "source": "auto_stats",
            "ts": time.strftime("%Y-%m-%d %H:%M"),
        })

    if avg_loss != 0 and abs(avg_win / avg_loss) < 1.0:
        new_lessons.append({
            "lesson": "R:R realized %.2f < 1.0 — rata-rata rugi lebih besar dari rata-rata untung. Perlu perbaiki exit." % abs(avg_win / avg_loss),
            "source": "auto_stats",
            "ts": time.strftime("%Y-%m-%d %H:%M"),
        })

    for er, stats in exit_patterns.items():
        if stats["count"] >= 3 and stats["wins"] == 0:
            new_lessons.append({
                "lesson": "Exit '%s' selalu rugi (%d trade, total %.2f%%). Pertimbangkan ganti strategi exit." % (er, stats["count"], stats["total_pnl"]),
                "source": "auto_stats",
                "ts": time.strftime("%Y-%m-%d %H:%M"),
            })

    if bad_pairs:
        new_lessons.append({
            "lesson": "Pair berulang rugi: %s. Hindari atau kurangi frekuensi." % ", ".join(bad_pairs[:3]),
            "source": "auto_stats",
            "ts": time.strftime("%Y-%m-%d %H:%M"),
        })

    # Cek apakah LLM pernah bilang "holding for TP" tapi ternyata rugi
    hold_then_loss = 0
    for o in outcomes:
        if _pnl(o) < -1 and o.get("exit_reason", "") in ("HERMES_EXIT", "HARD_STOP_LOSS"):
            hold_then_loss += 1
    if hold_then_loss >= 3:
        new_lessons.append({
            "lesson": "%d trade rugi >1%% setelah hold. Trailing stop harus lebih agresif — jangan tunggu hard stop." % hold_then_loss,
            "source": "auto_stats",
            "ts": time.strftime("%Y-%m-%d %H:%M"),
        })

    # Simpan review
    review_entry = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "outcomes_analyzed": len(outcomes),
        "win_rate": round(win_rate, 1),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "new_lessons": len(new_lessons),
        "bad_pairs": bad_pairs,
    }

    os.makedirs(BRAIN_DIR, exist_ok=True)
    with open(REVIEW_FILE, "a") as f:
        f.write(json.dumps(review_entry) + "\n")

    # Insight LLM (opsional; LLM_SELF_REVIEW_LLM=0 mematikan). Gagal = review statistik tetap jalan.
    if os.environ.get("LLM_SELF_REVIEW_LLM", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            _ins = _llm_insight(outcomes, data.get("lessons", []) + new_lessons,
                                llm_call_fn or _default_llm_call)
            if _ins:
                new_lessons = new_lessons + _ins
                log.info("[SELF_REVIEW] %d pelajaran baru dari analisis LLM", len(_ins))
        except Exception as _ie:                             # noqa: BLE001
            log.info("[SELF_REVIEW] insight LLM dilewati: %s", str(_ie)[:80])

    # Update lessons: satu kerangka kalimat satu entri (terbaru menang), pelajaran LLM dibatasi
    data["lessons"] = _compact(data["lessons"] + new_lessons)
    _llm_l = [l for l in data["lessons"] if l.get("source") == "llm_review"]
    if len(_llm_l) > MAX_LLM_LESSONS:
        _buang = {id(l) for l in _llm_l[:-MAX_LLM_LESSONS]}
        data["lessons"] = [l for l in data["lessons"] if id(l) not in _buang]
    data["last_review_outcome_count"] = len(_load_outcomes(1000))
    data["total_reviews"] = data.get("total_reviews", 0) + 1
    # Keep only last 50 lessons
    data["lessons"] = data["lessons"][-50:]
    _save_lessons(data)

    log.info("[SELF_REVIEW] %d outcomes, WR=%.0f%%, %d new lessons",
             len(outcomes), win_rate, len(new_lessons))
    for l in new_lessons:
        log.info("[SELF_REVIEW] %s", l["lesson"])

    return {
        "review": review_entry,
        "lessons": new_lessons,
        "ok": True,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    result = run_self_review()
    print(json.dumps(result, indent=2))