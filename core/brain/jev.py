"""Ketua lewat Jev (TypeSafe System One), 5 Nov 2026, permintaan Pemilik: "gunakan itu sebagai ketua karena itu ai untuk pengambilan keputusan".

Jev BUKAN model teks: ia menerima state + pertanyaan bertipe dan hanya menjawab probabilitas (tidak bisa menulis alasan atau JSON bebas).
Jadi modul ini menjadi penyambung: prompt Ketua yang sama dijadikan state, tiap kandidat dan posisi dijadikan pertanyaan, lalu jawabannya
disusun ke bentuk JSON Ketua, sehingga auditor, validasi klaim, dan pagar risiko berjalan seperti biasa.
  entry : noul "layak masuk" -> approve bila >= JEV_MIN_ENTRY; nilainya menjadi confidence. score "porsi" -> size_pct.
  exit  : noul "tutup posisi" -> EXIT bila >= JEV_MIN_EXIT; selain itu HOLD (aturan Ketua: tidak yakin = HOLD).
Yang tidak bisa dilakukan Jev: quarantine, suggest_pair, adjust_config, setel_python, pemantauan -> diisi Qwen saat Qwen dipanggil.
Gagal, kena batas, atau kunci ditolak -> None, rantai Ketua turun ke Qwen. Setelan .env: JEV_API_KEY, KETUA_JEV=off mematikan,
JEV_MODEL, JEV_MIN_ENTRY, JEV_MIN_EXIT, JEV_TIMEOUT_S, JEV_JEDA_S.

DUA KETUA (ketua_ganda, 5 Nov 2026, Pemilik setuju rekomendasi): Jev menyaring tiap siklus, Qwen hanya untuk yang perlu penalaran.
  entry : < JEV_BATAS_ABU (0,30) ditolak Jev | area abu-abu sampai JEV_MIN_ENTRY -> Qwen | >= JEV_MIN_ENTRY disetujui Jev (saat pergantian arah -> Qwen).
  posisi: sehat -> Jev | rugi atau dekat SL (TIER_SEHAT_PNL_MIN, TIER_SEHAT_DSL_MIN) -> Qwen.
  Qwen juga dipanggil berkala (JEV_QWEN_TINJAU_S, 4 jam) untuk karantina dan penyetelan. Qwen gagal: abu-abu ditolak, posisi memakai nilai Jev.
  Setiap penilaian dicatat ke data/brain/ketua_ganda.jsonl untuk dibandingkan pada review.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger("jev")
_URL = "https://api.typesafe.ai/v1/systemone"
_JEDA = {"sampai": 0.0}
_LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain", "ketua_ganda.jsonl")
_QWEN_TERAKHIR = {"ts": 0.0}
_PORSI = (0.03, 0.06, 0.09, 0.12)                                 # pagar Python (portfolio_sizer) tetap memotong yang melampaui batas


def _f(nama: str, bawaan: float) -> float:
    try:
        return float(os.environ.get(nama, "") or bawaan)
    except ValueError:
        return bawaan


def model() -> str:
    return os.environ.get("JEV_MODEL", "jev-1.14.0").strip()


def aktif() -> bool:
    return bool(os.environ.get("JEV_API_KEY", "").strip().strip('"\'')) and os.environ.get("KETUA_JEV", "on").strip().lower() not in ("off", "0", "false")


def sedang_jeda() -> bool:
    return time.time() < _JEDA["sampai"]


def tanya(state: str, questions: dict, timeout: float | None = None) -> dict | None:
    """Jawaban per nama pertanyaan; None bila jeda/gagal. Tidak melempar."""
    if not aktif() or sedang_jeda():
        return None
    req = urllib.request.Request(_URL, data=json.dumps({"state": state, "model": model(), "questions": questions}).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + os.environ.get("JEV_API_KEY", "").strip().strip('"\''),
                                          "Content-Type": "application/json", "User-Agent": "jarvis-bot"})
    try:
        with urllib.request.urlopen(req, timeout=timeout or _f("JEV_TIMEOUT_S", 20)) as r:
            return json.loads(r.read().decode("utf-8")).get("answers") or None
    except urllib.error.HTTPError as e:
        if e.code in (401, 402, 403, 429):
            _JEDA["sampai"] = time.time() + (_f("JEV_JEDA_S", 60) if e.code == 429 else 3600)
            log.warning("[JEV] HTTP %s -> dijeda, Ketua turun ke cadangan", e.code)
        else:
            log.warning("[JEV] HTTP %s", e.code)
    except Exception as e:                                         # noqa: BLE001
        log.warning("[JEV] gagal: %s", type(e).__name__)
    return None


def _arah(x: dict) -> str:
    return "short" if str(x.get("arah") or x.get("direction") or "").lower() == "short" else "long"


def susun_pertanyaan(kandidat: list[dict], posisi: list[dict]) -> dict:
    q: dict = {}
    for i, c in enumerate(kandidat):
        ar = _arah(c)
        q[f"masuk_{i}"] = {"type": "noul", "instructions": (
            f"Sebagai Ketua, setujui ENTRY {ar.upper()} {c.get('pair')} sekarang: bukti berangka mendukung (2+ konfirmasi), setup segar, "
            "layak setelah biaya, dan tidak melanggar aturan pada state.")}
        q[f"porsi_{i}"] = {"type": "score", "instructions": f"Porsi modal yang pantas untuk {ar} {c.get('pair')} menurut kekuatan buktinya",
                           "criteria": ["Sangat kecil, bukti pas-pasan", "Kecil, keyakinan sedang", "Sedang, bukti cukup kuat", "Normal, bukti sangat kuat"]}
    for i, p in enumerate(posisi):
        q[f"tutup_{i}"] = {"type": "noul", "instructions": (
            f"Posisi {_arah(p).upper()} {p.get('pair')} harus DITUTUP sekarang: harga mendekati SL, tesis rusak dengan bukti berangka, berita sangat negatif, "
            "atau blok DISIPLIN RUGI memintanya. Bila tidak yakin jawab tidak; mengunci untung bukan alasan, itu tugas Python.")}
    return q


def _state(system: str, prompt: str) -> str:
    i = prompt.rfind("Buat keputusan. JSON:")                      # format jawaban JSON tidak berlaku untuk Jev
    return (system.replace("Jawab HANYA JSON valid. Tanpa markdown.", "") + "\n\n" + (prompt[:i] if i >= 0 else prompt)).strip()


def _nilai(jawab: dict, nama: str, kunci: str) -> float | None:
    try:
        return float((jawab.get(nama) or {}).get(kunci))
    except (TypeError, ValueError):
        return None


def susun_keputusan(jawab: dict, kandidat: list[dict], posisi: list[dict]) -> str | None:
    """JSON bentuk Ketua. None bila ada pertanyaan yang tak terjawab (keputusan sebagian lebih buruk daripada turun ke Qwen).
    Alasan memakai persen bulat, bukan desimal: _validasi_klaim membuang entry yang desimalnya tidak ada di prompt."""
    min_e, min_x = _f("JEV_MIN_ENTRY", 0.6), _f("JEV_MIN_EXIT", 0.7)
    entries, exits, holds, dinilai = [], [], [], []
    for i, c in enumerate(kandidat):
        n, s = _nilai(jawab, f"masuk_{i}", "noul"), _nilai(jawab, f"porsi_{i}", "score")
        if n is None or s is None:
            return None
        dinilai.append(f"{c.get('pair')} {round(n * 100)}%")
        if n >= min_e:
            s = max(0.0, min(1.0, s))
            entries.append({"pair": c.get("pair"), "confidence": round(n, 2), "approve": True,
                            "size_pct": round(_PORSI[0] + s * (_PORSI[-1] - _PORSI[0]), 3), "reason": f"Jev menyetujui entry {_arah(c)} dengan probabilitas {round(n * 100)}%"})
    for i, p in enumerate(posisi):
        n = _nilai(jawab, f"tutup_{i}", "noul")
        if n is None:
            return None
        (exits if n >= min_x else holds).append(
            {"pair": p.get("pair"), **({"action": "EXIT"} if n >= min_x else {}), "reason": f"Jev: probabilitas perlu ditutup {round(n * 100)}%"})
    return json.dumps({"entries": entries, "exits": exits, "partial_exits": [], "holds": holds, "quarantine": [], "release": [], "suggest_pair": [], "adjust_config": [],
                       "analysis": "Keputusan Jev (probabilitas setuju): " + (", ".join(dinilai) or "tidak ada kandidat")}, ensure_ascii=False)


def _rapor() -> str:
    try:
        from core.brain import jev_evaluasi as _ev
        return _ev.blok_state()
    except Exception:                                              # noqa: BLE001
        log.debug("[JEV] rapor gagal", exc_info=True)
        return ""


def _tren(pair) -> float | None:
    """Status tren harian untuk uji maju; hanya dicatat, tidak dibaca Jev."""
    try:
        from core.brain import tren_harian as _th
        return _th.nilai_pair(str(pair))
    except Exception:                                              # noqa: BLE001
        return None


def scan_nilai(kandidat: list[dict], baris: list[str], konteks: str = "", path: str | None = None) -> int:
    """Penilaian cepat seluruh shortlist sebelum rapat tim: hanya dicatat, tidak pernah membuka posisi. Ini memberi Jev jauh lebih banyak keputusan untuk dievaluasi."""
    kandidat = [c for c in kandidat or [] if c.get("pair")]
    if not kandidat or os.environ.get("JEV_SCAN", "on").strip().lower() == "off":
        return 0
    q = {f"masuk_{i}": {"type": "noul", "instructions": f"ENTRY {_arah(c).upper()} {c.get('pair')} layak dibuka sekarang menurut data pada state: bukti berangka mendukung dan layak setelah biaya."}
         for i, c in enumerate(kandidat)}
    jawab = tanya("KANDIDAT (data cepat, belum dirapatkan tim):\n" + konteks + "\n" + "\n".join(baris) + _rapor(), q)
    if not jawab:
        return 0
    batas, min_e, t, n = _f("JEV_BATAS_ABU", 0.3), _f("JEV_MIN_ENTRY", 0.68), round(time.time(), 1), 0
    try:
        with open(path or os.path.join(os.path.dirname(_LOG), "jev_scan.jsonl"), "a", encoding="utf-8") as f:
            for i, c in enumerate(kandidat):
                v = _nilai(jawab, f"masuk_{i}", "noul")
                if v is None:
                    continue
                f.write(json.dumps({"ts": t, "pair": c.get("pair"), "arah": _arah(c), "jev": round(v, 3), "harga": c.get("price"), "skenario": c.get("skenario"), "tren": _tren(c.get("pair")),
                                    "putusan": "setuju" if v >= min_e else "abu" if v >= batas else "tolak"}, ensure_ascii=False) + "\n")
                n += 1
    except OSError:
        log.debug("[JEV] catat scan gagal", exc_info=True)
    return n


def _berisiko(p: dict) -> bool:
    from core.brain import v2_tier as _vt
    dsl = _vt._dsl_pct(p)
    return _vt._num(p.get("pnl_pct")) <= _f("TIER_SEHAT_PNL_MIN", -1.0) or (dsl is not None and dsl < _f("TIER_SEHAT_DSL_MIN", 3.0))


def _pergantian_arah() -> bool:
    try:
        from core.brain import pergantian_arah as _pa
        return bool(_pa.status().get("arah"))
    except Exception:                                              # noqa: BLE001
        return False


def _catat(baris: list[dict]) -> None:
    if not baris or os.environ.get("KETUA_REKAM", "on").strip().lower() == "off":
        return
    try:
        t = round(time.time(), 1)
        with open(_LOG, "a", encoding="utf-8") as f:
            for b in baris:
                f.write(json.dumps({"ts": t, **b}, ensure_ascii=False) + "\n")
    except OSError:
        log.debug("[JEV] catat gagal", exc_info=True)


def _catatan_qwen(abu: list[dict], putus: list[str], risiko: list[dict]) -> str:
    return ("\n\nPEMBAGIAN DUA KETUA: Jev sudah memutuskan kandidat " + (", ".join(putus) or "-") + "; jangan menilainya lagi. Tugasmu: kandidat "
            + (", ".join(str(c.get("pair")) for c in abu) or "-") + " dan posisi " + (", ".join(str(p.get("pair")) for p in risiko) or "-")
            + ", ditambah karantina dan penyetelan bila perlu. Kandidat dan posisi lain bukan tugasmu.")


def ketua_ganda(system: str, prompt: str, kandidat: list[dict], posisi: list[dict], tanya_qwen, urai_json) -> str | None:
    """Keputusan gabungan Jev dan Qwen dalam bentuk JSON Ketua. None bila Jev gagal (rantai turun ke Qwen penuh)."""
    kandidat, posisi = [c for c in kandidat or [] if c.get("pair")], [p for p in posisi or [] if p.get("pair")]
    if not kandidat and not posisi:
        return json.dumps({"entries": [], "exits": [], "holds": [], "analysis": "Tidak ada kandidat dan posisi untuk dinilai"})
    jawab = tanya(_state(system, prompt) + _rapor(), susun_pertanyaan(kandidat, posisi))
    if not jawab:
        return None
    dasar = susun_keputusan(jawab, kandidat, posisi)
    if dasar is None:
        return None
    d = json.loads(dasar)
    batas, min_e, ganti = _f("JEV_BATAS_ABU", 0.3), _f("JEV_MIN_ENTRY", 0.6), _pergantian_arah()
    nilai_e = {str(c.get("pair")): float(jawab[f"masuk_{i}"]["noul"]) for i, c in enumerate(kandidat)}
    nilai_x = {str(p.get("pair")): float(jawab[f"tutup_{i}"]["noul"]) for i, p in enumerate(posisi)}
    abu = [c for c in kandidat if batas <= nilai_e[str(c.get("pair"))] < min_e or (ganti and nilai_e[str(c.get("pair"))] >= min_e)]
    nama_abu = {str(c.get("pair")) for c in abu}
    risiko = [p for p in posisi if _berisiko(p)]
    nama_risiko = {str(p.get("pair")) for p in risiko}
    entries = [dict(e, ketua_oleh="jev") for e in d["entries"] if e["pair"] not in nama_abu]
    exits = [dict(x, ketua_oleh="jev") for x in d["exits"] if x["pair"] not in nama_risiko]
    holds = [dict(h, ketua_oleh="jev") for h in d["holds"] if h["pair"] not in nama_risiko]
    q = None
    if abu or risiko or time.time() - _QWEN_TERAKHIR["ts"] >= _f("JEV_QWEN_TINJAU_S", 14400):
        try:
            teks = tanya_qwen(prompt + _catatan_qwen(abu, [e["pair"] for e in entries], risiko), system)
            q = urai_json(teks) if teks else None
        except Exception:                                          # noqa: BLE001
            log.warning("[JEV] Qwen gagal, keputusan Jev dipakai", exc_info=True)
    if isinstance(q, dict):
        _QWEN_TERAKHIR["ts"] = time.time()
        entries += [dict(e, ketua_oleh="qwen") for e in q.get("entries") or [] if isinstance(e, dict) and str(e.get("pair")) in nama_abu]
        ambil_x = {str(x.get("pair")) for x in q.get("exits") or [] if isinstance(x, dict)} & nama_risiko
        exits += [dict(x, ketua_oleh="qwen") for x in q.get("exits") or [] if isinstance(x, dict) and str(x.get("pair")) in ambil_x]
        holds += [{"pair": n, "ketua_oleh": "qwen", "reason": next((str(h.get("reason", "")) for h in q.get("holds") or [] if isinstance(h, dict) and str(h.get("pair")) == n), "Qwen tidak meminta exit")}
                  for n in sorted(nama_risiko - ambil_x)]
        for k in ("quarantine", "release", "suggest_pair", "adjust_config", "pemantauan", "setel_python"):
            if q.get(k):
                d[k] = q[k]
    else:                                                          # Qwen tidak tersedia: abu-abu ditolak, posisi berisiko memakai nilai Jev
        exits += [dict(x, ketua_oleh="jev") for x in d["exits"] if x["pair"] in nama_risiko]
        holds += [dict(h, ketua_oleh="jev") for h in d["holds"] if h["pair"] in nama_risiko]
    setuju = {str(e.get("pair")): e.get("ketua_oleh") for e in entries}
    keluar = {str(x.get("pair")): x.get("ketua_oleh") for x in exits}
    _catat([{"jenis": "entry", "pair": n, "arah": _arah(c), "jev": round(nilai_e[n], 3), "rute": "qwen" if n in nama_abu else "jev",
             "qwen_jawab": isinstance(q, dict), "pergantian": ganti, "putusan": "setuju" if n in setuju else "tolak"}
            for c in kandidat for n in [str(c.get("pair"))]]
           + [{"jenis": "posisi", "pair": n, "arah": _arah(p), "jev": round(nilai_x[n], 3), "rute": "qwen" if n in nama_risiko else "jev",
               "qwen_jawab": isinstance(q, dict), "putusan": "exit" if n in keluar else "hold"}
              for p in posisi for n in [str(p.get("pair"))]])
    d.update(entries=entries, exits=exits, holds=holds, partial_exits=[])
    d["analysis"] = str(d.get("analysis", "")) + (" | Qwen: " + str(q.get("analysis", ""))[:400] if isinstance(q, dict) else "")
    return json.dumps(d, ensure_ascii=False)


def putusan_terakhir(n: int = 12, log_path: str | None = None, runs_path: str | None = None) -> list[dict]:
    """Putusan terbaru untuk dashboard: nilai Jev, siapa yang memutuskan, hasil, dan pendapat auditor/juri dari run yang sama (hanya baca)."""
    def ekor(p: str, maks: int) -> list[dict]:
        try:
            with open(p, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - maks))
                baris = f.read().decode("utf-8", "replace").splitlines()[1:]
        except OSError:
            return []
        out = []
        for b in baris:
            try:
                out.append(json.loads(b))
            except ValueError:
                pass
        return out
    rows = ekor(log_path or _LOG, 64 * 1024)[-n:]
    runs = ekor(runs_path or os.path.join(os.path.dirname(_LOG), "v2_runs.jsonl"), 2 * 1024 * 1024) if rows else []
    hasil = []
    for x in reversed(rows):
        ts, pair = float(x.get("ts") or 0), str(x.get("pair"))
        run = next((r for r in runs if ts <= float(r.get("ts") or 0) <= ts + 900 and r.get("jalur") != "hold"), None) if x.get("jenis") == "entry" else None
        juri = ((run or {}).get("jury") or {}).get(pair)
        auditor = ""
        if run and x.get("putusan") == "setuju":
            auditor = "tidak setuju" if pair in (run.get("auditor_tidak_setuju") or []) else "tidak keberatan"
        hasil.append({"ts": ts, "jenis": x.get("jenis"), "pair": pair, "arah": x.get("arah"), "jev": x.get("jev"), "oleh": x.get("rute"),
                      "putusan": x.get("putusan"), "juri": juri, "auditor": auditor})
    return hasil
