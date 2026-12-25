#!/usr/bin/env python3
"""Uji Ketua offline (18 Okt 2026): putar ulang prompt Ketua yang terekam (data/brain/ketua_rekam.jsonl) ke model lain, tanpa trading.

    .venv/bin/python scripts/uji_ketua.py --model kimi-k3 --model glm-5.3 --n 30
    .venv/bin/python scripts/uji_ketua.py --model qwen3.8-max@dashscope --n 30     # bila DASHSCOPE_API_KEY ada (berbayar)

Model tanpa akhiran dipanggil lewat Ollama cloud (langganan yang sudah ada = gratis tambahan). Akhiran:
  @dashscope  -> Alibaba Model Studio (OpenAI-compatible, DASHSCOPE_API_KEY, DASHSCOPE_BASE_URL)
  @xai        -> xAI (XAI_API_KEY)
Ukuran per model:
  json_ok      : jawaban bisa dipakai (JSON valid)
  halusinasi   : persen angka desimal di 'analysis'/'reason' yang TIDAK ada di prompt (proksi mengarang angka)
  entry/siklus : rata-rata jumlah entry (berani vs takut)
  ikut_bukti   : dari entry yang setup-nya berlabel bukti, persen yang TERBUKTI MENANG (bukan TERBUKTI KALAH)
  setuju_ketua : persen siklus dengan keputusan entry sama dengan Ketua asli
  detik        : rata-rata latensi
Hasil ditulis ke data/brain/uji_ketua_hasil.json dan dicetak sebagai tabel.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

AKAR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AKAR))


def _muat_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(AKAR / ".env", override=True)
    except Exception:
        pass


KUOTA = AKAR / "data/brain/llm_kuota_berbayar.json"


def _kuota_baca() -> dict:
    try:
        return json.loads(KUOTA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _kuota_tambah(penyedia: str, n: int) -> int:
    d = _kuota_baca()
    d[penyedia] = int(d.get(penyedia, 0)) + int(n)
    KUOTA.write_text(json.dumps(d, indent=1), encoding="utf-8")
    return d[penyedia]


def _batas(penyedia: str) -> int:
    """REM TOKEN berbayar (18 Okt 2026, permintaan Pemilik: jangan sampai ditagih setelah kuota gratis habis).
    Bawaan: dashscope 800.000 token (di bawah kuota gratis 1 juta), xai 0 (mati sampai Pemilik menyetel). Atur lewat .env:
    BATAS_TOKEN_DASHSCOPE / BATAS_TOKEN_XAI. Penghitung tersimpan di data/brain/llm_kuota_berbayar.json dan TIDAK direset otomatis."""
    bawaan = {"dashscope": 800_000, "xai": 0}
    try:
        return int(os.environ.get(f"BATAS_TOKEN_{penyedia.upper()}", bawaan.get(penyedia, 0)))
    except ValueError:
        return bawaan.get(penyedia, 0)


def _panggil(model: str, system: str, prompt: str, timeout: int = 120) -> tuple[str | None, float]:
    t0 = time.time()
    if model.endswith("@dashscope") or model.endswith("@xai"):
        nama, penyedia = model.rsplit("@", 1)
        terpakai, batas = int(_kuota_baca().get(penyedia, 0)), _batas(penyedia)
        perkiraan = (len(system) + len(prompt)) // 3 + 1500             # perkiraan konservatif token panggilan ini (masuk + keluar)
        if terpakai + perkiraan > batas:
            raise SystemExit(f"REM TOKEN: {penyedia} sudah {terpakai:,} token, batas {batas:,}. Uji dihentikan agar tidak ditagih.")
        if penyedia == "dashscope":
            base = (os.environ.get("DASHSCOPE_BASE_URL") or os.environ.get("QWEN_CLOUD_URL")
                    or "https://dashscope-intl.aliyuncs.com/compatible-mode/v1").rstrip("/")
            key = os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("QWEN_CLOUD_API_KEY") or ""
        else:
            base = os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1").rstrip("/")
            key = os.environ.get("XAI_API_KEY", "")
        if not key:
            return None, 0.0
        body = {"model": nama, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}], "temperature": 0.2}
        req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            d = json.load(urllib.request.urlopen(req, timeout=timeout))
            u = d.get("usage") or {}
            dipakai = int(u.get("total_tokens") or (u.get("prompt_tokens", 0) + u.get("completion_tokens", 0)) or perkiraan)
            total = _kuota_tambah(penyedia, dipakai)
            print(f"  [{penyedia}] +{dipakai:,} token (total {total:,} / batas {batas:,})", file=sys.stderr)
            return d["choices"][0]["message"]["content"], time.time() - t0
        except Exception as e:                                     # noqa: BLE001
            _kuota_tambah(penyedia, perkiraan)                     # gagal pun dihitung (bisa saja sudah ditagih) — lebih aman berlebih
            print(f"  ! {model}: {e}", file=sys.stderr)
            return None, time.time() - t0
    from core.brain import orchestrator as o
    try:
        r = o._call_llm(o.OLLAMA_CLOUD_URL, model, prompt, system, timeout=timeout, api_key=o.OLLAMA_CLOUD_KEY, think=False)
    except Exception as e:                                         # noqa: BLE001
        print(f"  ! {model}: {e}", file=sys.stderr)
        r = None
    return r, time.time() - t0


_ANGKA = re.compile(r"(?<![\w.])-?\d+\.\d+(?![\w.])")


def _halusinasi(teks: str, prompt: str) -> tuple[int, int]:
    """(angka desimal dikutip, yang tidak ada di prompt)."""
    angka = _ANGKA.findall(teks or "")
    ada = set(_ANGKA.findall(prompt))
    return len(angka), sum(1 for a in angka if a not in ada and a.lstrip("-") not in ada)


def _label_bukti(prompt: str) -> dict[str, str]:
    """pair -> 'MENANG'/'KALAH' dari baris kandidat yang membawa BUKTI SENDIRI."""
    out: dict[str, str] = {}
    pair = None
    for ln in prompt.splitlines():
        m = re.match(r"\s*-\s*([A-Z0-9]+/USDT)", ln)
        if m:
            pair = m.group(1)
        if pair and "BUKTI SENDIRI (TERBUKTI MENANG" in ln:
            out[pair] = "MENANG"
        elif pair and "BUKTI SENDIRI (TERBUKTI KALAH" in ln:
            out[pair] = "KALAH"
    return out


def _entries(js: dict | None) -> list[str]:
    if not isinstance(js, dict):
        return []
    return [str(e.get("pair")) for e in (js.get("entries") or []) if isinstance(e, dict) and e.get("pair") and e.get("approve", True) is not False]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", action="append", required=True)
    ap.add_argument("--n", type=int, default=30, help="jumlah rekaman terbaru yang diputar ulang")
    ap.add_argument("--hanya-entry", action="store_true", help="hanya siklus yang punya kandidat entry")
    a = ap.parse_args()
    _muat_env()
    from core.brain.orchestrator import ekstrak_json
    rek = [json.loads(x) for x in (AKAR / "data/brain/ketua_rekam.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    if a.hanya_entry:
        rek = [r for r in rek if "/USDT" in r["prompt"] and "BUKTI SENDIRI" in r["prompt"]]
    rek = rek[-a.n:]
    if not rek:
        print("Belum ada rekaman Ketua.")
        return 1
    hasil = {}
    for model in ["(Ketua asli)"] + a.model:
        st = {"n": 0, "json_ok": 0, "angka": 0, "angka_salah": 0, "entry": 0, "bukti_menang": 0, "bukti_kalah": 0, "setuju": 0, "detik": 0.0}
        for r in rek:
            if model == "(Ketua asli)":
                jaw, dt = r["jawaban"], 0.0
            else:
                jaw, dt = _panggil(model, r["system"], r["prompt"])
            js = ekstrak_json(jaw) if jaw else None
            st["n"] += 1
            st["detik"] += dt
            if js is None:
                continue
            st["json_ok"] += 1
            teks = json.dumps(js, ensure_ascii=False)
            n_a, n_s = _halusinasi(teks, r["prompt"])
            st["angka"] += n_a
            st["angka_salah"] += n_s
            ent = _entries(js)
            st["entry"] += len(ent)
            lab = _label_bukti(r["prompt"])
            st["bukti_menang"] += sum(1 for p in ent if lab.get(p) == "MENANG")
            st["bukti_kalah"] += sum(1 for p in ent if lab.get(p) == "KALAH")
            asli = set(_entries(ekstrak_json(r["jawaban"])))
            st["setuju"] += 1 if set(ent) == asli else 0
        n = max(1, st["n"])
        lb = st["bukti_menang"] + st["bukti_kalah"]
        hasil[model] = {"n": st["n"], "json_ok_pct": round(100 * st["json_ok"] / n), "halusinasi_pct": round(100 * st["angka_salah"] / st["angka"]) if st["angka"] else None,
                        "entry_per_siklus": round(st["entry"] / n, 2), "ikut_bukti_pct": round(100 * st["bukti_menang"] / lb) if lb else None,
                        "setuju_ketua_pct": round(100 * st["setuju"] / n), "detik": round(st["detik"] / n, 1)}
        print(f"{model:28s} {hasil[model]}")
    (AKAR / "data/brain/uji_ketua_hasil.json").write_text(json.dumps({"ts": time.time(), "n_rekaman": len(rek), "hasil": hasil}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
