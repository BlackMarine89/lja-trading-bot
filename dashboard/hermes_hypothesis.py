"""
Antrean usulan hipotesis dari Hermes — 2026-09-16.

PEMBAGIAN PERAN (inilah alasan file ini ada)
────────────────────────────────────────────────────────────────────────
Hermes mengusulkan APA YANG DIUJI. Bot memutuskan APA YANG BENAR.

Hermes tidak pernah mengirim kode. Ia mengirim spesifikasi DEKLARATIF:
nama fitur dari daftar tetap, operator dari daftar tetap, ambang berupa
angka. File ini memvalidasi spesifikasi itu, lalu menyerahkannya ke
`scripts/hypothesis_mill.py` — mesin vonis yang sama yang sudah menolak
banyak hipotesis sebelumnya (train/test + fee + koreksi FDR + lintas regime).

Pembagian ini disengaja. LLM kuat menghasilkan kandidat dari konteks luas,
tapi juga sangat pandai membuat penjelasan meyakinkan untuk hasil acak —
itu persis mode kegagalan yang tiga kali menggigit proyek ini. Jadi LLM
tidak pernah diberi wewenang memvonis.

FITUR YANG DILARANG
`_LEAKED` disalin dari hypothesis_mill. Fitur-fitur itu diturunkan dari
harga SETELAH entry; memakainya menghasilkan "edge" palsu (pernah +1,3%
dengan p=0,00000). Penolakan terjadi di sini, sebelum antrean, supaya
usulan yang bocor tidak pernah sempat menghabiskan waktu komputasi.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from typing import Any

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_QUEUE_DIR = os.path.join(_REPO, "data", "hermes_hypotheses")

# ── daftar putih ────────────────────────────────────────────────────────
# Hanya fitur yang nilainya DIKETAHUI SEBELUM entry.
_NUMERIC = ("final_edge", "predictive_confidence", "structure_penalty")
_CATEGORICAL = ("expansion_state", "veto_reason", "horizon_s")
_LEAKED = ("mfe_frac", "would_have_rallied", "missed_score", "high_px", "low_px",
           "evaluated_at")
_OPS = (">=", ">", "<=", "<", "==")

_MAX_CONDITIONS = 4
_MAX_PENDING = 5
_TIMEOUT_S = 900

assert not (set(_NUMERIC) & set(_LEAKED)), "fitur bocor masuk daftar putih"
assert not (set(_CATEGORICAL) & set(_LEAKED)), "fitur bocor masuk daftar putih"


def _path(job_id: str) -> str:
    safe = "".join(c for c in job_id if c.isalnum() or c in "-_")[:40]
    return os.path.join(_QUEUE_DIR, f"{safe}.json")


def _validate(payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    if not isinstance(payload, dict):
        return False, "payload harus objek JSON", {}

    name = str(payload.get("name") or "")[:120]
    conds = payload.get("conditions")
    if not isinstance(conds, list) or not conds:
        return False, "conditions harus daftar tidak kosong", {}
    if len(conds) > _MAX_CONDITIONS:
        return False, f"maksimal {_MAX_CONDITIONS} kondisi per hipotesis", {}

    clean: list[dict[str, Any]] = []
    for c in conds:
        if not isinstance(c, dict):
            return False, "setiap kondisi harus objek", {}
        feat = str(c.get("feature") or "")
        op = str(c.get("op") or "")
        val = c.get("value")

        if feat in _LEAKED:
            return False, (
                f"'{feat}' adalah kebocoran target — nilainya diturunkan dari harga "
                "SETELAH entry. Ditolak sebelum diuji."
            ), {}
        if feat not in _NUMERIC and feat not in _CATEGORICAL:
            return False, (
                f"fitur '{feat}' tidak ada di daftar putih. "
                f"Tersedia: {sorted(_NUMERIC + _CATEGORICAL)}"
            ), {}
        if op not in _OPS:
            return False, f"operator '{op}' tidak diizinkan. Tersedia: {list(_OPS)}", {}
        if feat in _NUMERIC:
            try:
                val = float(val)
            except (TypeError, ValueError):
                return False, f"'{feat}' butuh ambang berupa angka", {}
        else:
            val = str(val)[:40]
        clean.append({"feature": feat, "op": op, "value": val})

    side = str(payload.get("side") or "long").lower()
    if side not in ("long", "short", "both"):
        return False, "side harus long / short / both", {}

    return True, "", {
        "name": name or "hipotesis tanpa nama",
        "conditions": clean,
        "side": side,
        "rationale": str(payload.get("rationale") or "")[:600],
    }


def _pending_count() -> int:
    try:
        n = 0
        for f in os.listdir(_QUEUE_DIR):
            if not f.endswith(".json"):
                continue
            try:
                if json.load(open(os.path.join(_QUEUE_DIR, f))).get("state") in (
                    "queued", "running"
                ):
                    n += 1
            except Exception:
                continue
        return n
    except Exception:
        return 0


def _run(job_id: str) -> None:
    p = _path(job_id)
    try:
        job = json.load(open(p))
        job["state"] = "running"
        job["started_at"] = time.time()
        json.dump(job, open(p, "w"), indent=1)

        proc = subprocess.run(
            ["python3", os.path.join(_REPO, "scripts", "hypothesis_mill.py"),
             "--rules-file", p, "--side", job["spec"]["side"]],
            cwd=_REPO, capture_output=True, text=True, timeout=_TIMEOUT_S,
        )
        job["state"] = "done"
        job["finished_at"] = time.time()
        job["exit_code"] = proc.returncode
        job["verdict"] = (proc.stdout or "")[-8000:]
        if proc.returncode != 0:
            job["stderr"] = (proc.stderr or "")[-2000:]
    except subprocess.TimeoutExpired:
        job = json.load(open(p))
        job["state"] = "timeout"
        job["verdict"] = f"melewati batas {_TIMEOUT_S}s"
    except Exception as exc:
        try:
            job = json.load(open(p))
        except Exception:
            return
        job["state"] = "error"
        job["verdict"] = f"{type(exc).__name__}: {exc}"
    try:
        json.dump(job, open(p, "w"), indent=1)
    except Exception:
        pass


def submit(payload: dict[str, Any]) -> dict[str, Any]:
    os.makedirs(_QUEUE_DIR, exist_ok=True)
    ok, err, spec = _validate(payload)
    if not ok:
        return {"ok": False, "error": err}
    if _pending_count() >= _MAX_PENDING:
        return {"ok": False, "error": f"antrean penuh ({_MAX_PENDING}); tunggu hasil sebelumnya"}

    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "state": "queued",
        "submitted_at": time.time(),
        "spec": spec,
    }
    json.dump(job, open(_path(job_id), "w"), indent=1)
    threading.Thread(target=_run, args=(job_id,), daemon=True).start()
    return {
        "ok": True,
        "job_id": job_id,
        "state": "queued",
        "note": (
            "Vonis dijalankan oleh hypothesis_mill (train/test + fee + FDR + "
            "lintas regime). Ambil hasilnya di GET /api/hermes/hypothesis/<job_id>. "
            "Hipotesis yang tidak lolos adalah hasil yang sah — jangan diusulkan "
            "ulang dengan ambang yang digeser sedikit; itu p-hacking."
        ),
    }


def status(job_id: str) -> dict[str, Any]:
    if not job_id:
        try:
            jobs = sorted(os.listdir(_QUEUE_DIR))[-20:]
        except Exception:
            jobs = []
        return {"ok": True, "jobs": [j.replace(".json", "") for j in jobs]}
    p = _path(job_id)
    if not os.path.isfile(p):
        return {"ok": False, "error": "job_id tidak ditemukan"}
    try:
        return {"ok": True, "job": json.load(open(p))}
    except Exception:
        return {"ok": False, "error": "job rusak"}
