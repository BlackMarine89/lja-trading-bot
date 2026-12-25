"""
Pilihan pengguna: tanpa AI, atau dengan AI (Ollama Cloud / Ollama di PC ini).

Yang dipilih disimpan di ai.json (bukan rahasia); kunci AI di Windows Credential Manager.
Dengan AI, AI menjadi satu-satunya yang membuka posisi: mesin aturan tidak ikut membuka posisi, dan bila AI
tidak menjawab tidak ada posisi baru. Stop loss dan pengelolaan posisi tetap dikerjakan bot di kedua pilihan.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import keystore

PILIHAN = ("tanpa", "cloud", "lokal")
URL = {"cloud": "https://ollama.com", "lokal": "http://127.0.0.1:11434"}
MODEL_BAWAAN = {"cloud": "deepseek-v4.1-flash", "lokal": "qwen3:8b"}
_AKUN_AI = "ai_api_key"

# Penyedia AI lain yang dikenal bot dikosongkan, supaya hanya layanan pilihan pengguna yang dihubungi.
_KOSONGKAN = ("VPS_LLM_URL", "VPS_LLM_API_KEY", "GEMINI_API_KEY", "NVIDIA_API_KEY", "MIMO_API_KEY", "JEV_API_KEY",
              "QWEN_CLOUD_API_KEY", "ORCH_V2_KETUA_CADANGAN", "KETUA_MIMO_MODEL")

# Batas ukuran posisi saat AI yang memilih porsi (bawaan bot: 20% per posisi, 90% modal, rugi 2% per posisi).
BATAS_AI = {"SIZE_MIN_PCT": "0.02", "SIZE_MAX_PCT": "0.10", "PORTFOLIO_USAGE_CAP": "0.50", "RISK_PER_TRADE_MAX_PCT": "0.01"}


def _berkas():
    return keystore._META_DIR / "ai.json"


def baca() -> dict:
    """{'pilihan', 'model'}; pilihan '' = pengguna belum pernah memilih."""
    try:
        d = json.loads(_berkas().read_text(encoding="utf-8"))
        if d.get("pilihan") in PILIHAN:
            return {"pilihan": d["pilihan"], "model": str(d.get("model") or "")}
    except Exception:                                              # noqa: BLE001
        pass
    return {"pilihan": "", "model": ""}


def ada_kunci() -> bool:
    try:
        return bool(keystore._keyring().get_password(keystore.SERVICE, _AKUN_AI))
    except Exception:                                              # noqa: BLE001
        return False


def simpan(pilihan: str, model: str = "", kunci: str = "") -> None:
    if pilihan not in PILIHAN:
        raise ValueError(f"Pilihan AI tidak dikenal: {pilihan}")
    if kunci.strip():
        try:
            keystore._keyring().set_password(keystore.SERVICE, _AKUN_AI, kunci.strip())
        except Exception as e:
            raise keystore.KeystoreError(f"Gagal menyimpan ke Credential Manager: {e}") from e
    if pilihan == "cloud" and not ada_kunci():
        raise keystore.KeystoreError("Kunci AI belum diisi.")
    p = _berkas()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pilihan": pilihan, "model": model.strip()}), encoding="utf-8")
    tmp.replace(p)


def hapus_kunci() -> None:
    try:
        keystore._keyring().delete_password(keystore.SERVICE, _AKUN_AI)
    except Exception:                                              # noqa: BLE001
        pass
    if baca()["pilihan"] == "cloud":
        simpan("tanpa")


def nama_pilihan() -> str:
    d = baca()
    return {"cloud": f"Ollama Cloud, {d['model']}", "lokal": f"Ollama di PC ini, {d['model']}"}.get(d["pilihan"], "Tanpa AI")


def env_untuk_bot() -> dict[str, str]:
    d = baca()
    env = {k: "" for k in _KOSONGKAN}
    env.update({"OFFICE_DISABLE": "1", "ORCH_V2_LOKAL": "0", "ORCH_V2_LUCKY": "off"})
    if d["pilihan"] not in ("cloud", "lokal"):
        env.update({"AI_MODE": "off", "BRAIN_AUTHORITY": "rule", "BRAIN_REQUIRE_HERMES": "0", "OLLAMA_PRO_API_KEY": ""})
        return env
    kunci = "lokal"                                                # Ollama di PC tidak memakai kunci
    if d["pilihan"] == "cloud":
        try:
            kunci = keystore._keyring().get_password(keystore.SERVICE, _AKUN_AI) or ""
        except Exception as e:
            raise keystore.KeystoreError(f"Gagal membaca kunci AI: {e}") from e
        if not kunci:
            raise keystore.KeystoreError("Mode Dengan AI dipilih, tetapi kunci AI belum ada. Buka Pengaturan → Pengaturan AI.")
    model = d["model"] or MODEL_BAWAAN[d["pilihan"]]
    env.update({
        "AI_MODE": "on", "BRAIN_AUTHORITY": "hermes", "BRAIN_REQUIRE_HERMES": "1",
        "ORCH_MASTER": "v1",                                       # satu model; panel banyak model hanya untuk setelan ahli
        "OLLAMA_PRO_BASE_URL": URL[d["pilihan"]], "OLLAMA_PRO_API_KEY": kunci,
        "OLLAMA_PRO_MODEL": model, "OLLAMA_FAST_MODEL": model, "OLLAMA_FALLBACK_MODEL": "",
        "LLM_PRO_TIMEOUT_S": "180" if d["pilihan"] == "lokal" else "60",
        "LLM_HOLD_INTERVAL_S": "600", "ORCH_HOLD_MAX_AGE_S": "1200",   # tinjau posisi tiap 10 menit, hemat pemakaian
        "LLM_HOLD_EVENT_GAP_S": "300",
        **BATAS_AI,
    })
    if d["pilihan"] == "lokal":
        env["LLM_NUM_CTX"] = "12288"                               # konteks bawaan Ollama bisa memotong data pasar
    return env


def uji(pilihan: str, model: str, kunci: str = "", timeout: float = 90) -> tuple[bool, str]:
    """Kirim satu pertanyaan pendek ke model. Tidak mengirim data trading."""
    if pilihan == "cloud" and not kunci:
        try:
            kunci = keystore._keyring().get_password(keystore.SERVICE, _AKUN_AI) or ""
        except Exception:                                          # noqa: BLE001
            kunci = ""
        if not kunci:
            return False, "Isi kunci AI terlebih dahulu."
    isi = {"model": model, "stream": False, "think": False, "options": {"num_predict": 40},
           "messages": [{"role": "user", "content": 'Balas hanya dengan JSON: {"ok": true}'}]}
    kepala = {"Content-Type": "application/json"}
    if pilihan == "cloud":
        kepala["Authorization"] = "Bearer " + kunci
    req = urllib.request.Request(URL[pilihan] + "/api/chat", data=json.dumps(isi).encode(), headers=kepala, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            teks = ((json.loads(r.read()).get("message") or {}).get("content") or "").strip()
    except urllib.error.HTTPError as e:
        return False, {401: "Kunci AI ditolak.", 402: "Kuota atau saldo layanan AI habis.", 403: "Akun ini tidak boleh memakai model tersebut.",
                       404: f"Model {model} tidak ditemukan.", 429: "Batas pemakaian AI tercapai. Coba lagi nanti."}.get(
                           e.code, f"Layanan AI menolak permintaan (HTTP {e.code}).")
    except (OSError, ValueError):
        return False, ("Ollama tidak ditemukan di PC ini. Pastikan aplikasinya terpasang dan berjalan." if pilihan == "lokal"
                       else "Layanan AI tidak bisa dihubungi. Periksa koneksi internet.")
    return (True, "AI menjawab dengan baik.") if teks else (False, "Model tidak memberi jawaban. Coba model lain.")
