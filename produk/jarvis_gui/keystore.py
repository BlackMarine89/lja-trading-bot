"""
Penyimpanan kredensial — Windows Credential Manager.

PRINSIP YANG TIDAK BOLEH DILANGGAR
════════════════════════════════════════════════════════════════════════
API key pembeli TIDAK PERNAH ditulis ke disk dalam bentuk teks biasa.
Tidak ke .env, tidak ke file config, tidak ke log, tidak ke crash dump.

Alurnya:

    Credential Manager  ->  variabel lingkungan  ->  proses bot
                            (hanya di memori)

`config.py` bot membaca `os.getenv("BYBIT_API_KEY")`, jadi menyuntikkan
lewat env var sudah cukup — tidak perlu mengubah satu baris pun di bot,
dan tidak perlu menulis file.

KENAPA BUKAN .env
────────────────────────────────────────────────────────────────────────
.env adalah teks biasa yang ikut ter-backup, ikut ter-sync ke cloud,
terbaca aplikasi lain, dan muncul di screenshot saat user minta bantuan.
Repo ini sendiri punya .env berisi 553 baris termasuk kunci — itu cara
kerja untuk pengembangan pribadi, BUKAN untuk produk yang dijual.

KEWAJIBAN IZIN KUNCI
────────────────────────────────────────────────────────────────────────
Kunci yang dipakai HARUS tanpa izin penarikan dana. Modul ini menyimpan
hasil pemeriksaan izin, dan `validate_permissions()` di `bybit_check.py`
yang menolak kunci ber-withdraw sebelum apa pun disimpan.

Alasannya sederhana: kalau kunci bocor dari sisi pembeli, kerugian
maksimalnya adalah posisi yang salah — bukan saldo yang hilang.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SERVICE = "LJATradingBot"
_AKUN_KEY = "bybit_api_key"
_AKUN_SECRET = "bybit_api_secret"
# 10 Nov 2026: akun DEMO Bybit punya slot sendiri, supaya kunci latihan dan kunci uang sungguhan tidak pernah tertukar.
_SLOT = {"asli": (_AKUN_KEY, _AKUN_SECRET), "demo": ("bybit_demo_api_key", "bybit_demo_api_secret"),
         "indonesia": ("bybit_id_api_key", "bybit_id_api_secret")}
JENIS_AKUN = ("demo", "asli", "indonesia")
JENIS_UANG_ASLI = ("asli", "indonesia")
NAMA_AKUN = {
    "demo": "Akun demo (dana latihan)",
    "asli": "Akun asli Bybit Global (UANG SUNGGUHAN)",
    "indonesia": "Akun asli Bybit Indonesia (UANG SUNGGUHAN)",
}

# Metadata NON-rahasia saja. Tidak pernah memuat kunci maupun secret.
_META_DIR = Path(os.getenv("APPDATA") or Path.home() / ".config") / "LJATradingBot"
_META_PATH = _META_DIR / "account.json"


class KeystoreError(RuntimeError):
    """Gagal menyimpan/membaca kredensial."""


def _keyring():
    try:
        import keyring
    except ImportError as e:  # pragma: no cover - tergantung lingkungan
        raise KeystoreError(
            "Modul 'keyring' tidak tersedia. Instal ulang aplikasi — "
            "penyimpanan kredensial aman adalah komponen wajib."
        ) from e
    return keyring


def jenis_aktif() -> str:
    """'demo' / 'asli' (Bybit Global) / 'indonesia' bila pengguna sudah memilih di aplikasi; '' = pemasangan lama (setelan akun dari .env, tidak disentuh)."""
    j = str(baca_meta().get("jenis_akun") or "")
    return j if j in JENIS_AKUN else ""


def simpan_kredensial(api_key: str, api_secret: str, jenis: str = "") -> None:
    """
    Simpan ke Credential Manager.

    Memanggil ini BERARTI kunci sudah lolos validasi izin. Jangan panggil
    sebelum `bybit_check.validate_permissions()` mengembalikan izin aman.
    """
    api_key = (api_key or "").strip()
    api_secret = (api_secret or "").strip()
    if not api_key or not api_secret:
        raise KeystoreError("API key dan secret tidak boleh kosong.")

    if jenis and jenis not in JENIS_AKUN:
        raise KeystoreError(f"Jenis akun tidak dikenal: {jenis}")
    akun_k, akun_s = _SLOT[jenis or "asli"]
    kr = _keyring()
    try:
        kr.set_password(SERVICE, akun_k, api_key)
        kr.set_password(SERVICE, akun_s, api_secret)
    except Exception as e:
        raise KeystoreError(f"Gagal menyimpan ke Credential Manager: {e}") from e

    # Hanya 4 digit terakhir, untuk ditampilkan di UI supaya pembeli bisa
    # memastikan kunci mana yang terpasang. Ini bukan rahasia.
    meta = {"key_last4": api_key[-4:], "tersimpan": True}
    if jenis:
        meta["jenis_akun"] = jenis
    _tulis_meta(meta)


def baca_kredensial(jenis: str | None = None) -> tuple[str, str]:
    """Return (api_key, api_secret) akun aktif (atau `jenis`). String kosong kalau belum ada."""
    akun_k, akun_s = _SLOT[(jenis if jenis is not None else jenis_aktif()) or "asli"]
    kr = _keyring()
    try:
        k = kr.get_password(SERVICE, akun_k) or ""
        s = kr.get_password(SERVICE, akun_s) or ""
    except Exception as e:
        raise KeystoreError(f"Gagal membaca Credential Manager: {e}") from e
    return k.strip(), s.strip()


def ada_kredensial() -> bool:
    try:
        k, s = baca_kredensial()
        return bool(k and s)
    except KeystoreError:
        return False


def hapus_kredensial() -> None:
    """Pembeli berhak mencabut kuncinya kapan saja, tanpa uninstall."""
    kr = _keyring()
    for akun in [a for slot in _SLOT.values() for a in slot]:
        try:
            kr.delete_password(SERVICE, akun)
        except Exception:
            pass          # tidak ada = sudah sesuai tujuan
    _tulis_meta({"key_last4": "", "tersimpan": False, "jenis_akun": ""})


def env_untuk_bot() -> dict[str, str]:
    """
    Variabel lingkungan untuk subprocess bot.

    Dipakai SEKALI saat meluncurkan proses lalu dilepas. Pemanggil tidak
    boleh menyimpan hasilnya, mencatatnya ke log, atau menaruhnya di
    objek yang ikut ter-serialisasi.
    """
    jenis = jenis_aktif()
    k, s = baca_kredensial()
    if not (k and s):
        raise KeystoreError("Belum ada kredensial tersimpan.")
    if jenis == "demo":
        # config.py bot: BYBIT_DEMO=1 -> BYBIT_DEMO_API_KEY/BYBIT_DEMO_SECRET dipakai, kunci akun asli tidak.
        return {"BYBIT_DEMO": "1", "BYBIT_WILAYAH": "global", "BYBIT_DEMO_API_KEY": k, "BYBIT_DEMO_SECRET": s}
    env = {"BYBIT_API_KEY": k, "BYBIT_SECRET_KEY": s, "BYBIT_API_SECRET": s}   # config.py membaca BYBIT_SECRET_KEY
    if jenis in JENIS_UANG_ASLI:
        env["BYBIT_DEMO"] = "0"
        env["BYBIT_WILAYAH"] = "indonesia" if jenis == "indonesia" else "global"
    return env


# ── metadata non-rahasia ─────────────────────────────────────────────
def _tulis_meta(patch: dict[str, Any]) -> None:
    try:
        _META_DIR.mkdir(parents=True, exist_ok=True)
        data = baca_meta()
        data.update(patch)
        tmp = _META_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(_META_PATH)
    except Exception:
        log.debug("gagal menulis metadata akun", exc_info=True)


def baca_meta() -> dict[str, Any]:
    try:
        if _META_PATH.is_file():
            d = json.loads(_META_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                # Penjaga: kalau versi lama pernah menulis rahasia ke sini,
                # buang saat dibaca sehingga tidak pernah ikut tersebar.
                for terlarang in ("api_key", "api_secret", "secret", "key"):
                    d.pop(terlarang, None)
                return d
    except Exception:
        log.debug("gagal membaca metadata akun", exc_info=True)
    return {}


def redaksi(teks: str) -> str:
    """
    Buang kredensial dari teks sebelum ditampilkan atau dicatat.

    Dipakai pada SEMUA keluaran log bot yang muncul di layar. Bot ini
    berjalan di komputer pembeli dan mereka akan mengirim screenshot saat
    minta dukungan — log yang memuat kunci berarti kunci bocor lewat
    dukungan pelanggan.
    """
    if not teks:
        return teks
    rahasia_semua: list[str] = []
    for jenis in JENIS_AKUN:
        try:
            k, s = baca_kredensial(jenis)
        except (KeystoreError, TypeError):
            try:
                k, s = baca_kredensial()
            except KeystoreError:
                continue
        rahasia_semua += [s, k]
    try:                                           # kunci AI (ai_setelan.py)
        rahasia_semua.append(_keyring().get_password(SERVICE, "ai_api_key") or "")
    except Exception:
        pass
    for rahasia in sorted(set(rahasia_semua), key=len, reverse=True):          # yang panjang dulu
        if rahasia and len(rahasia) >= 6:
            teks = teks.replace(rahasia, "***DIREDAKSI***")
    return teks
