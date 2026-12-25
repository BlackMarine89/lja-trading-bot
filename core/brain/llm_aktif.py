"""LLM yang SEDANG dipakai tiap peran (25 Okt 2026, Pemilik: "dashboard harus bisa menunjukkan llm yang sedang digunakan di tab brain,
otomatis update kalau llm-nya berganti").

Nama di roster (mis. gpt-oss:120b) belum tentu mesin yang menjawab: Ollama Pro habis -> VPS / NVIDIA / Gemini / lokal. Jalur sebenarnya
dicatat orchestrator_v2 di per_model[].via (v2_runs.jsonl). Di sini diambil panggilan TERBARU per (tugas, model) dan dibandingkan
dengan panggilan sebelumnya untuk menandai pergantian mesin.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
RUNS = _REPO / "data" / "brain" / "v2_runs.jsonl"
URUTAN = ["ketua", "analis_pasar", "analis_konteks", "penantang", "risk_reviewer", "keuangan", "panel_posisi", "auditor", "juri"]
LABEL = {"ketua": "Ketua", "analis_pasar": "Analis Pasar", "analis_konteks": "Analis Konteks", "penantang": "Penantang",
         "risk_reviewer": "Risk Reviewer", "keuangan": "Keuangan", "panel_posisi": "Panel Posisi", "auditor": "Auditor / Pengawas", "juri": "Juri"}
_KETUA = [(r"Qwen", "Qwen Cloud"), (r"Gemini", "Gemini"), (r"VPS", "VPS"), (r"NVIDIA", "NVIDIA"), (r"MiMo", "MiMo"), (r"lokal", "Lokal"),
          (r"cadangan \(", "Ollama Pro"), (r"^Ketua \(", "Ollama Pro"), (r"Cloud (Pro|Fast)|Fallback", "Ollama Pro"), (r"Local", "Lokal")]


def jalur(via: str, model: str, stage: str) -> tuple[str, str]:
    """(penyedia, mesin) dari kolom via; '' bila belum tercatat (run lama)."""
    v = str(via or "")
    if stage == "ketua":
        m = re.search(r"\(([^)]+)\)", model)
        for pola, nama in _KETUA:
            if re.search(pola, model):
                return nama, (m.group(1) if m else model)
        return "", model
    if not v:
        return "", ""
    jenis, _, mesin = v.partition(":")
    return {"vps": "VPS", "nvidia": "NVIDIA", "gemini": "Gemini", "ollama": "Ollama Pro", "qwen": "Qwen Cloud",
            "mimo": "MiMo", "lokal": "Lokal", "lucky": "Lokal (PC Lucky)"}.get(jenis, jenis), (mesin or model)


def _baris_terakhir(maks_byte: int = 3_000_000) -> list[dict]:
    try:
        with open(RUNS, "rb") as f:
            f.seek(max(0, os.path.getsize(RUNS) - maks_byte))
            data = f.read().decode("utf-8", errors="replace").splitlines()[1:]
    except OSError:
        return []
    out = []
    for ln in data:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def laporan(jam: float = 6.0) -> dict:
    """{'peran': [{tugas, label, model, penyedia, mesin, ok, ms, ts, sebelumnya, berganti_ts}], 'penyedia_1jam': {...}}."""
    now = time.time()
    runs = [r for r in _baris_terakhir() if float(r.get("ts") or 0) >= now - jam * 3600]
    terbaru: dict[tuple, dict] = {}
    riwayat: dict[tuple, list] = {}
    hitung: dict[str, int] = {}
    for r in runs:                                                     # urut lama -> baru
        ts = float(r.get("ts") or 0)
        for m in r.get("per_model") or []:
            st, nm = str(m.get("stage") or ""), str(m.get("model") or "")
            if not st or not nm:
                continue
            k = (st, nm if st != "ketua" else "ketua")
            pen, mesin = jalur(m.get("via", ""), nm, st)
            rec = {"tugas": st, "label": LABEL.get(st, st), "model": nm, "penyedia": pen, "mesin": mesin, "ok": bool(m.get("ok")),
                   "ms": m.get("ms"), "ts": ts, "galat": str(m.get("error") or "")[:80]}
            terbaru[k] = rec
            if m.get("ok") and pen:
                riwayat.setdefault(k, []).append((ts, pen, mesin))
                if ts >= now - 3600:
                    hitung[pen] = hitung.get(pen, 0) + 1
    peran = []
    for k, rec in terbaru.items():
        h = riwayat.get(k) or []
        if h:
            cur = (h[-1][1], h[-1][2])
            for ts_, p_, m_ in reversed(h[:-1]):
                if (p_, m_) != cur:
                    rec["sebelumnya"] = f"{p_} · {m_}"
                    nxt = [x for x in h if x[0] > ts_]
                    rec["berganti_ts"] = nxt[0][0] if nxt else None
                    break
        peran.append(rec)
    akhir_tugas: dict[str, float] = {}
    for x in peran:
        akhir_tugas[x["tugas"]] = max(akhir_tugas.get(x["tugas"], 0.0), x["ts"])
    peran = [x for x in peran if x["ts"] >= akhir_tugas[x["tugas"]] - 2 * 3600]      # anggota yang sudah tidak dipanggil (roster berubah) disembunyikan
    peran.sort(key=lambda x: (URUTAN.index(x["tugas"]) if x["tugas"] in URUTAN else 99, -x["ts"]))
    return {"ok": True, "ts": now, "jam": jam, "peran": peran, "penyedia_1jam": hitung,
            "lokal_1jam": sum(v for p, v in hitung.items() if p.startswith("Lokal"))}
