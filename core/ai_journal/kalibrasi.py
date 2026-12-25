"""
KALIBRASI — apakah keyakinan sebuah skor jujur?

═══════════════════════════════════════════════════════════════════════
PERTANYAAN YANG DIJAWAB
═══════════════════════════════════════════════════════════════════════
Bukan "seberapa sering skor ini benar" (itu akurasi, dan mudah dipalsukan
dengan selalu menebak kelas mayoritas), melainkan:

    Saat skor bilang 0,70 — apakah benar sekitar 70% yang berhasil?

Skor yang terkalibrasi bisa dipakai untuk mengatur ukuran posisi dan untuk
memutuskan kapan TIDAK masuk. Skor yang tidak terkalibrasi tidak bisa
dipakai untuk apa pun, sehebat apa pun peringkatnya.

═══════════════════════════════════════════════════════════════════════
DEFINISI TARGET — BACA INI SEBELUM MEMPERCAYAI ANGKANYA
═══════════════════════════════════════════════════════════════════════
"Berhasil" di sini = forward return pada horizon H lebih besar dari nol
(sesudah biaya, kalau biayanya diketahui).

Itu BUKAN hal yang sama dengan "target tercapai sebelum stop kena".
Prompt LLM di ai_journal_scorer.py menjanjikan yang kedua. Kita tidak bisa
mengukurnya: label kita memakai lilin 1 jam, dan di dalam satu lilin tidak
ada cara tahu apakah high datang sebelum low.

Menghadapi ketidakcocokan itu ada dua jalan jujur:
  (a) ubah promptnya supaya meminta hal yang bisa kita ukur, atau
  (b) ambil data lilin yang jauh lebih halus.
Yang TIDAK jujur adalah mengukur (a) lalu melaporkannya seolah (b).
Modul ini memilih melaporkan apa adanya, dan menamai targetnya di setiap
keluaran supaya tidak ada yang salah baca.

═══════════════════════════════════════════════════════════════════════
PSEUDO-REPLIKASI
═══════════════════════════════════════════════════════════════════════
Hanya satu wakil per dedup_key yang dihitung. Jurnal memuat 30.635 baris
kandidat yang hanya berisi 1.174 pengamatan unik — rasio 26:1. Menghitung
semuanya membuat n menggelembung 26x, interval kepercayaan menyempit palsu,
dan setiap kesimpulan tampak jauh lebih kuat dari buktinya.
"""
from __future__ import annotations

import json
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional

_REPO = Path(__file__).resolve().parent.parent.parent
JOURNAL = _REPO / "data" / "ai_journal" / "candidates.jsonl"

# Ambang "berhasil". Default 0 (impas). Biaya bolak-balik bisa diselipkan
# lewat env supaya ambangnya realistis, bukan optimistis.
AMBANG_PCT = float(os.getenv("KALIBRASI_AMBANG_PCT", "0.0"))

# Jumlah ember reliability. Terlalu banyak ember pada n kecil menghasilkan
# ember berisi 2-3 sampel yang tidak berarti apa-apa.
N_EMBER = int(os.getenv("KALIBRASI_N_EMBER", "5"))

# Ember dengan sampel di bawah ini dilaporkan tapi ditandai tidak layak
# disimpulkan.
MIN_PER_EMBER = int(os.getenv("KALIBRASI_MIN_EMBER", "20"))

# Di bawah ini, skill dan Brier dilaporkan tapi ditandai TIDAK LAYAK
# disimpulkan. Pada n=6, interval kepercayaan proporsi kira-kira
# [0,19-0,81]: angka skill apa pun yang keluar di situ adalah derau yang
# kebetulan berbentuk angka. Alat ukur yang diam soal ini lebih berbahaya
# daripada tidak ada alat ukur, karena ia memberi keyakinan gratis.
MIN_N_KESIMPULAN = int(os.getenv("KALIBRASI_MIN_N", "100"))

# Biaya bolak-balik (maker+taker+slippage) dalam persen. Ekspektasi yang
# dilaporkan tanpa biaya selalu terlihat lebih cerah dari kenyataan.
BIAYA_BOLAK_BALIK_PCT = float(os.getenv("KALIBRASI_BIAYA_PCT", "0.2"))


# ── util statistik ───────────────────────────────────────────────────
def wilson(sukses: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Interval kepercayaan proporsi. Wilson, bukan normal: pada n kecil
    dan p dekat 0/1 interval normal memberi batas di luar [0,1]."""
    if n <= 0:
        return (0.0, 1.0)
    p = sukses / n
    d = 1.0 + z * z / n
    tengah = (p + z * z / (2 * n)) / d
    lebar = (z / d) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (max(0.0, tengah - lebar), min(1.0, tengah + lebar))


def brier(pasangan: Iterable[tuple[float, int]]) -> Optional[float]:
    """Rerata (prediksi - hasil)^2. Makin kecil makin baik. None kalau kosong."""
    n = 0
    total = 0.0
    for p, y in pasangan:
        total += (p - y) ** 2
        n += 1
    return (total / n) if n else None


# ── pemuatan data ────────────────────────────────────────────────────
def _muat(path: Path = JOURNAL) -> tuple[dict[str, dict], dict[str, dict], dict[str, dict]]:
    """Kembalikan (kandidat_per_id, label_per_id, outcome_per_id)."""
    kandidat: dict[str, dict] = {}
    label: dict[str, dict] = defaultdict(dict)
    outcome: dict[str, dict] = {}
    llm: dict[str, dict] = {}
    if not path.is_file():
        return kandidat, dict(label), outcome
    with path.open(encoding="utf-8", errors="replace") as fh:
        for baris in fh:
            baris = baris.strip()
            if not baris:
                continue
            try:
                d = json.loads(baris)
            except Exception:
                continue
            cid = str(d.get("candidate_id") or "")
            if not cid:
                continue
            k = d.get("kind")
            if k == "candidate":
                kandidat[cid] = d
            elif k == "label":
                try:
                    hz = int(d.get("horizon_s") or 0)
                except Exception:
                    continue
                if hz:
                    label[cid][hz] = d
            elif k == "outcome":
                outcome[cid] = d
            elif k == "llm_score":
                llm[cid] = d

    # Tempelkan skor LLM ke kandidatnya. Ia datang asinkron beberapa detik
    # sesudah kandidat dicatat, jadi rekamannya terpisah — penggabungan
    # dilakukan di sini, bukan di jalur commit.
    for cid, d in llm.items():
        if cid in kandidat:
            kandidat[cid]["_llm"] = d
    return kandidat, dict(label), outcome


def _wakil_ids(kandidat: dict[str, dict]) -> set[str]:
    """Satu id per dedup_key — lihat catatan pseudo-replikasi di atas."""
    terpilih: dict[str, tuple[float, str]] = {}
    for cid, d in kandidat.items():
        kunci = str(d.get("dedup_key") or "")
        if not kunci:
            try:
                ember = int(float(d.get("ts") or 0.0) // 900)
            except Exception:
                ember = 0
            kunci = f"{d.get('pair')}|{d.get('direction')}|{ember}"
        try:
            ts = float(d.get("ts") or 0.0)
        except Exception:
            ts = 0.0
        lama = terpilih.get(kunci)
        if lama is None or ts < lama[0]:
            terpilih[kunci] = (ts, cid)
    return {cid for _, cid in terpilih.values()}


# ── ekstraksi skor ───────────────────────────────────────────────────
def _skor_deterministik(d: dict) -> Optional[float]:
    """final_edge_score rule engine — yang dipakai Hermes sekarang."""
    f = d.get("features") or {}
    v = f.get("final_edge_score")
    if v is None:
        v = (d.get("bot_scores") or {}).get("final_edge_score")
    try:
        x = float(v)
    except Exception:
        return None
    return x if 0.0 <= x <= 1.0 else None


def _skor_llm(d: dict) -> Optional[float]:
    """
    Skor LLM. Dua sumber:
      * d["ai"]["score"]  — kalau suatu saat ditulis inline
      * d["_llm"]         — disisipkan _muat() dari rekaman kind='llm_score'
    Rekaman terpisah adalah jalur normal: skor LLM datang asinkron,
    beberapa detik sesudah kandidatnya dicatat, dan jurnal append-only.
    """
    v = (d.get("ai") or {}).get("score")
    if v is None:
        v = (d.get("_llm") or {}).get("score")
    try:
        x = float(v)
    except Exception:
        return None
    return x if 0.0 <= x <= 1.0 else None


PENILAI = {
    "rule_engine_edge": _skor_deterministik,
    "llm": _skor_llm,
}


# ── laporan ──────────────────────────────────────────────────────────
PATH_JALUR = _REPO / "data" / "analytics" / "kandidat_path.jsonl"


def _laporan_jalur(*, horizon_s: int, penilai: str, path: Path,
                   pita: Optional[tuple[float, float]] = None) -> dict[str, Any]:
    """
    Kalibrasi terhadap pertanyaan yang sesungguhnya: target kena sebelum stop?

    Ini target yang dijanjikan prompt LLM. Kasus 'ambigu' (target dan stop di
    dalam satu lilin) DIBUANG, tidak ditebak — lihat label_path_kandidat.py.
    Jumlah yang dibuang dilaporkan, karena kalau ia besar maka sisa sampelnya
    bias ke arah pasar yang tenang.
    """
    kandidat, _label, _outcome = _muat(path)
    if not kandidat:
        return {"error": "jurnal kosong atau tidak terbaca", "path": str(path)}
    ambil = PENILAI.get(penilai)
    if ambil is None:
        return {"error": f"penilai tak dikenal: {penilai}", "tersedia": sorted(PENILAI)}
    if not PATH_JALUR.is_file():
        return {"error": "belum ada label jalur — jalankan "
                         "scripts/label_path_kandidat.py --run",
                "path": str(PATH_JALUR)}

    jalur: dict[str, dict] = {}
    with PATH_JALUR.open(encoding="utf-8", errors="replace") as fh:
        for baris in fh:
            baris = baris.strip()
            if not baris:
                continue
            try:
                d = json.loads(baris)
            except Exception:
                continue
            if int(d.get("horizon_s") or 0) != horizon_s:
                continue
            # Pita harus cocok. Mencampur hasil pita 3/6 dengan 3/3 akan
            # meleburkan uji kontrol ke dalam data yang hendak dikontrolnya.
            if pita is not None:
                try:
                    if (round(float(d.get("stop_pct")), 4),
                            round(float(d.get("target_pct")), 4)) != pita:
                        continue
                except Exception:
                    continue
            cid = str(d.get("candidate_id") or "")
            if cid:
                jalur[cid] = d

    wakil = _wakil_ids(kandidat)
    pasangan: list[tuple[float, int]] = []
    ambigu = belum = tanpa_skor = tanpa_jalur = 0
    for cid in wakil:
        p = ambil(kandidat[cid])
        if p is None:
            tanpa_skor += 1
            continue
        j = jalur.get(cid)
        if not j:
            tanpa_jalur += 1
            continue
        h = str(j.get("hasil") or "")
        if h == "ambigu":
            ambigu += 1
            continue
        if h == "belum":
            belum += 1
            continue
        pasangan.append((p, 1 if h == "target" else 0))

    n = len(pasangan)
    hasil: dict[str, Any] = {
        "penilai": penilai,
        "horizon_s": horizon_s,
        "target": (
            "target tercapai SEBELUM stop (ini yang dijanjikan prompt LLM); "
            "kasus ambigu dibuang, bukan ditebak"
            + (f" · pita {pita[0]}%/{pita[1]}%" if pita else " · semua pita")
        ),
        "pita": list(pita) if pita else None,
        "kandidat_baris": len(kandidat),
        "pengamatan_unik": len(wakil),
        "rasio_replikasi": round(len(kandidat) / max(1, len(wakil)), 1),
        "n_terpakai": n,
        "tanpa_skor": tanpa_skor,
        "tanpa_label": tanpa_jalur,
        "dibuang_ambigu": ambigu,
        "belum_resolve": belum,
    }
    if ambigu and (ambigu / max(1, ambigu + n)) > 0.2:
        hasil["peringatan_ambigu"] = (
            f"{ambigu} dari {ambigu + n} kasus ambigu (>20%). Sisa sampel "
            "condong ke pasar tenang — perkecil interval lilin sebelum "
            "menyimpulkan apa pun."
        )
    if n == 0:
        hasil["catatan"] = "Tidak ada pasangan skor+label jalur."
        return hasil

    base = sum(y for _, y in pasangan) / n
    b = brier(pasangan)
    b_base = brier([(base, y) for _, y in pasangan])
    hasil["cukup_untuk_menyimpulkan"] = n >= MIN_N_KESIMPULAN
    if n < MIN_N_KESIMPULAN:
        lo_b, hi_b = wilson(sum(y for _, y in pasangan), n)
        hasil["peringatan_n"] = (
            f"n={n} di bawah {MIN_N_KESIMPULAN}. Base rate saja punya CI95 "
            f"[{lo_b:.2f}-{hi_b:.2f}] — skill di bawah ini adalah derau yang "
            f"kebetulan berbentuk angka, BUKAN vonis atas skornya."
        )
    hasil["base_rate"] = round(base, 4)
    hasil["brier"] = round(b, 5) if b is not None else None
    hasil["brier_baseline"] = round(b_base, 5) if b_base is not None else None
    if b is not None and b_base and b_base > 0:
        hasil["skill"] = round(1.0 - (b / b_base), 4)
        hasil["arti_skill"] = (
            "skill > 0 berarti skor lebih baik dari sekadar menebak base rate; "
            "<= 0 berarti tidak membawa informasi."
        )

    ember: list[dict[str, Any]] = []
    lebar = 1.0 / N_EMBER
    for i in range(N_EMBER):
        lo, hi = i * lebar, (i + 1) * lebar
        isi = [(p, y) for p, y in pasangan
               if (lo <= p < hi or (i == N_EMBER - 1 and p == 1.0))]
        if not isi:
            continue
        m = len(isi)
        sukses = sum(y for _, y in isi)
        rerata_p = sum(p for p, _ in isi) / m
        lo_ci, hi_ci = wilson(sukses, m)
        ember.append({
            "rentang": f"{lo:.2f}-{hi:.2f}", "n": m,
            "rerata_prediksi": round(rerata_p, 4),
            "realisasi": round(sukses / m, 4),
            "ci95": [round(lo_ci, 4), round(hi_ci, 4)],
            "terkalibrasi": lo_ci <= rerata_p <= hi_ci,
            "cukup_sampel": m >= MIN_PER_EMBER,
        })
    hasil["reliability"] = ember
    layak = [e for e in ember if e["cukup_sampel"]]
    hasil["ember_layak"] = len(layak)
    hasil["ember_terkalibrasi"] = sum(1 for e in layak if e["terkalibrasi"])

    if pita:
        stop_pct, target_pct = pita
        ev = base * target_pct - (1.0 - base) * stop_pct
        hasil["ekspektasi_pct_per_trade"] = round(ev, 4)
        hasil["ekspektasi_setelah_biaya_pct"] = round(ev - BIAYA_BOLAK_BALIK_PCT, 4)
        hasil["arti_ekspektasi"] = (
            f"({base:.3f} x {target_pct}%) - ({1-base:.3f} x {stop_pct}%) "
            f"= {ev:+.3f}% per trade, sebelum biaya. Win rate yang lebih "
            f"tinggi dengan ekspektasi lebih rendah adalah pilihan yang "
            f"lebih buruk."
        )

    hasil["peringatan_arah_pasar"] = (
        "Ekspektasi di atas dihitung atas SEMUA kandidat, termasuk yang "
        "ditolak bot. Kalau sembarang kandidat pun untung, penjelasan paling "
        "mungkin adalah arah pasar selama jendela sampel — bukan edge. "
        "Matikan dugaan itu (bandingkan dengan return beli-dan-tahan pada "
        "jendela yang sama) sebelum menyimpulkan apa pun."
    )
    hasil["catatan"] = (
        f"Hanya ember dengan n >= {MIN_PER_EMBER} yang layak disimpulkan."
    )
    return hasil


def laporan(
    *, horizon_s: int = 14400, penilai: str = "rule_engine_edge",
    ambang_pct: float = AMBANG_PCT, path: Path = JOURNAL,
    target: str = "horizon",
    pita: Optional[tuple[float, float]] = None,
) -> dict[str, Any]:
    if target == "jalur":
        return _laporan_jalur(horizon_s=horizon_s, penilai=penilai, path=path,
                              pita=pita)

    kandidat, label, _outcome = _muat(path)
    if not kandidat:
        return {"error": "jurnal kosong atau tidak terbaca", "path": str(path)}

    ambil = PENILAI.get(penilai)
    if ambil is None:
        return {"error": f"penilai tak dikenal: {penilai}",
                "tersedia": sorted(PENILAI)}

    wakil = _wakil_ids(kandidat)
    pasangan: list[tuple[float, int]] = []
    tanpa_skor = 0
    tanpa_label = 0

    for cid in wakil:
        d = kandidat[cid]
        p = ambil(d)
        if p is None:
            tanpa_skor += 1
            continue
        lab = (label.get(cid) or {}).get(horizon_s)
        if not lab:
            tanpa_label += 1
            continue
        try:
            fwd = float(lab.get("fwd_return_pct"))
        except Exception:
            tanpa_label += 1
            continue
        pasangan.append((p, 1 if fwd > ambang_pct else 0))

    n = len(pasangan)
    hasil: dict[str, Any] = {
        "penilai": penilai,
        "horizon_s": horizon_s,
        "target": (
            f"forward return pada {horizon_s//3600} jam > {ambang_pct}% "
            f"(BUKAN 'target sebelum stop' — lihat docstring modul)"
        ),
        "kandidat_baris": len(kandidat),
        "pengamatan_unik": len(wakil),
        "rasio_replikasi": round(len(kandidat) / max(1, len(wakil)), 1),
        "n_terpakai": n,
        "tanpa_skor": tanpa_skor,
        "tanpa_label": tanpa_label,
    }
    if n == 0:
        hasil["catatan"] = (
            "Tidak ada pasangan skor+label. Jalankan scripts/label_kandidat.py "
            "--run, atau pilih horizon yang sudah matang."
        )
        return hasil

    base = sum(y for _, y in pasangan) / n
    b = brier(pasangan)
    # Baseline: selalu menebak base rate. Skor yang tidak mengalahkan ini
    # tidak membawa informasi apa pun, seberapa pun tinggi akurasinya.
    b_base = brier([(base, y) for _, y in pasangan])

    hasil["cukup_untuk_menyimpulkan"] = n >= MIN_N_KESIMPULAN
    if n < MIN_N_KESIMPULAN:
        lo_b, hi_b = wilson(sum(y for _, y in pasangan), n)
        hasil["peringatan_n"] = (
            f"n={n} di bawah {MIN_N_KESIMPULAN}. Base rate saja punya CI95 "
            f"[{lo_b:.2f}-{hi_b:.2f}] — skill di bawah ini adalah derau yang "
            f"kebetulan berbentuk angka, BUKAN vonis atas skornya."
        )
    hasil["base_rate"] = round(base, 4)
    hasil["brier"] = round(b, 5) if b is not None else None
    hasil["brier_baseline"] = round(b_base, 5) if b_base is not None else None
    if b is not None and b_base and b_base > 0:
        hasil["skill"] = round(1.0 - (b / b_base), 4)
        hasil["arti_skill"] = (
            "skill > 0 berarti skor lebih baik dari sekadar menebak base rate; "
            "<= 0 berarti tidak membawa informasi."
        )

    # reliability
    ember: list[dict[str, Any]] = []
    lebar = 1.0 / N_EMBER
    for i in range(N_EMBER):
        lo, hi = i * lebar, (i + 1) * lebar
        isi = [(p, y) for p, y in pasangan if (lo <= p < hi or (i == N_EMBER - 1 and p == 1.0))]
        if not isi:
            continue
        m = len(isi)
        sukses = sum(y for _, y in isi)
        rerata_p = sum(p for p, _ in isi) / m
        lo_ci, hi_ci = wilson(sukses, m)
        ember.append({
            "rentang": f"{lo:.2f}-{hi:.2f}",
            "n": m,
            "rerata_prediksi": round(rerata_p, 4),
            "realisasi": round(sukses / m, 4),
            "ci95": [round(lo_ci, 4), round(hi_ci, 4)],
            "terkalibrasi": lo_ci <= rerata_p <= hi_ci,
            "cukup_sampel": m >= MIN_PER_EMBER,
        })
    hasil["reliability"] = ember
    layak = [e for e in ember if e["cukup_sampel"]]
    hasil["ember_layak"] = len(layak)
    hasil["ember_terkalibrasi"] = sum(1 for e in layak if e["terkalibrasi"])
    hasil["catatan"] = (
        "Hanya ember dengan n >= "
        f"{MIN_PER_EMBER} yang layak disimpulkan. Ember bersampel kecil "
        "tetap ditampilkan agar tidak ada yang tersembunyi, bukan agar dibaca."
    )
    return hasil
