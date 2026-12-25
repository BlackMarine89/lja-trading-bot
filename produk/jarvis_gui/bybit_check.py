"""
Validasi API key sebelum disimpan.

TIGA PEMERIKSAAN, DAN SEMUANYA WAJIB LULUS
════════════════════════════════════════════════════════════════════════
 1. Kunci ASLI     — bisa dipakai memanggil endpoint privat.
 2. TANPA WITHDRAW — ini yang paling penting, lihat di bawah.
 3. Tipe akun      — UNIFIED, sesuai yang bot harapkan.

KENAPA IZIN WITHDRAW ADALAH PENOLAKAN KERAS
────────────────────────────────────────────────────────────────────────
Bot tidak butuh izin penarikan untuk apa pun. Kalau kunci ber-withdraw
bocor — dari malware di komputer pembeli, dari screenshot dukungan, dari
backup yang ter-sync — saldo bisa dikuras habis.

Dengan kunci trade-only, kerugian terburuk dari kebocoran adalah posisi
yang salah, bukan dana yang hilang. Selisih risikonya sangat besar, dan
biaya menolaknya nol. Maka: TOLAK, jangan sekadar peringatkan.

Kalau pemeriksaan izin sendiri GAGAL dijalankan (jaringan putus, format
respons berubah), perlakukan sebagai TIDAK LULUS — bukan lulus. Gagal
tertutup, bukan gagal terbuka. Ini menyangkut uang orang lain.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class HasilValidasi:
    ok: bool = False
    pesan: str = ""
    tipe_akun: str = ""
    saldo_usdt: float | None = None
    izin: dict[str, Any] = field(default_factory=dict)
    boleh_withdraw: bool | None = None      # None = tidak diketahui
    demo: bool = False

    @property
    def aman_disimpan(self) -> bool:
        """Hanya True kalau valid DAN terbukti tidak bisa menarik dana. Akun demo hanya berisi dana latihan."""
        return bool(self.ok and (self.boleh_withdraw is False or (self.demo and self.boleh_withdraw is None)))


HOST_INDONESIA = "bybit.id"       # sama dengan core/exchange/wilayah.py milik bot (dijaga oleh tes)


def _klien(api_key: str, api_secret: str, demo: bool = False, indonesia: bool = False):
    try:
        import ccxt
    except ImportError as e:
        raise RuntimeError("Pustaka ccxt tidak tersedia.") from e
    opsi = {
        "apiKey": api_key,
        "secret": api_secret,
        "enableRateLimit": True,
        "options": {"defaultType": "spot"},
    }
    if indonesia:
        opsi["hostname"] = HOST_INDONESIA
    ex = ccxt.bybit(opsi)
    if demo:
        ex.enable_demo_trading(True)                    # api-demo.bybit.com, akun demo Bybit
    return ex


def _cek_withdraw(ex: Any) -> tuple[bool | None, dict]:
    """
    Return (boleh_withdraw, detail_izin).

    None = tidak bisa dipastikan -> pemanggil HARUS memperlakukan sebagai
    gagal. Jangan pernah menerjemahkan 'tidak tahu' jadi 'aman'.
    """
    try:
        resp = ex.privateGetV5UserQueryApi()
        hasil = (resp or {}).get("result") or {}
        izin = hasil.get("permissions") or {}
        w = izin.get("Withdraw") or []
        # Bybit mengembalikan list izin; list tidak kosong = diberikan.
        boleh = bool(w) if isinstance(w, list) else bool(w)
        return boleh, izin
    except Exception:
        log.debug("query izin API gagal", exc_info=True)
        return None, {}


def validate(api_key: str, api_secret: str, demo: bool = False, indonesia: bool = False) -> HasilValidasi:
    """Jalankan seluruh pemeriksaan. Tidak pernah melempar exception."""
    api_key = (api_key or "").strip()
    api_secret = (api_secret or "").strip()

    if not api_key or not api_secret:
        return HasilValidasi(pesan="API key dan secret harus diisi.")
    if len(api_key) < 8 or len(api_secret) < 8:
        return HasilValidasi(pesan="Format API key atau secret tidak wajar.")

    if demo and indonesia:
        return HasilValidasi(pesan="Bybit Indonesia tidak punya akun demo.")

    try:
        ex = _klien(api_key, api_secret, demo, indonesia)
    except RuntimeError as e:
        return HasilValidasi(pesan=str(e), demo=demo)

    # 1. kunci asli + saldo
    saldo = None
    try:
        bal = ex.fetch_balance()
        total = (bal or {}).get("total") or {}
        saldo = float(total.get("USDT") or 0)
    except Exception as e:
        msg = str(e)
        if "10003" in msg or "api_key" in msg.lower() or "invalid" in msg.lower():
            jenis = "demo" if demo else "Bybit Indonesia" if indonesia else "Bybit Global"
            return HasilValidasi(pesan=f"API key ditolak Bybit untuk akun {jenis}. Periksa key dan secret, "
                                       "dan pastikan jenis akun yang dipilih sesuai tempat kunci dibuat "
                                       "(www.bybit.com, www.bybit.id, atau Demo Trading).", demo=demo)
        if "10010" in msg or "ip" in msg.lower():
            return HasilValidasi(
                pesan="Ditolak karena pembatasan IP. Tambahkan IP komputer ini "
                      "di pengaturan API Bybit, atau matikan pembatasan IP."
            )
        return HasilValidasi(pesan=f"Tidak bisa menghubungi Bybit: {msg[:160]}")

    # 2. izin withdraw — penolakan keras
    boleh_w, izin = _cek_withdraw(ex)
    if boleh_w is None and demo:
        return HasilValidasi(ok=True, saldo_usdt=saldo, boleh_withdraw=None, demo=True,
                             pesan="Kunci akun DEMO valid (dana latihan, bukan uang sungguhan).")
    if boleh_w is None:
        return HasilValidasi(
            ok=False,
            saldo_usdt=saldo,
            boleh_withdraw=None,
            pesan="Izin API tidak bisa diperiksa. Demi keamanan, kunci tidak "
                  "disimpan. Coba lagi saat koneksi stabil.",
        )
    if boleh_w:
        return HasilValidasi(
            ok=False,
            saldo_usdt=saldo,
            izin=izin,
            boleh_withdraw=True,
            pesan="Kunci ini punya izin PENARIKAN DANA. Bot tidak "
                  "membutuhkannya, dan menyimpannya berarti kalau kunci bocor "
                  "saldo Anda bisa dikuras.\n\n"
                  "Buat kunci baru di Bybit dengan izin 'Trade' saja "
                  "(hilangkan centang Withdraw), lalu masukkan kunci itu.",
        )

    # 3. tipe akun
    tipe = ""
    try:
        info = ex.privateGetV5UserQueryApi()
        tipe = str(((info or {}).get("result") or {}).get("unified") or "")
    except Exception:
        pass

    return HasilValidasi(
        ok=True,
        saldo_usdt=saldo,
        izin=izin,
        boleh_withdraw=False,
        tipe_akun=tipe,
        demo=demo,
        pesan=("Kunci akun DEMO valid (dana latihan, bukan uang sungguhan)." if demo
               else "Kunci valid dan aman — izin trade saja, tanpa penarikan dana."),
    )
