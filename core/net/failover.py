"""Jaringan cadangan lewat VPS untuk panggilan REST ke bursa (Bybit/Binance).

Jaringan Mac tetap jalur UTAMA. Bila jalur langsung ke bursa memburuk (sering time-out / respons lambat) DAN proxy VPS terbukti lebih sehat,
panggilan REST ke host bursa dialihkan lewat proxy HTTP (CONNECT) di VPS. Setelah jalur langsung pulih stabil, kembali otomatis ke Mac.
Hanya host bursa yang dialihkan; LLM, dashboard, websocket, dan lalu lintas lain tidak tersentuh. Nonaktif bila NET_BACKUP_PROXY_URL kosong.

  NET_BACKUP_PROXY_URL      mis. http://100.64.0.10:3128 (proxy di VPS, hanya dapat dijangkau lewat Tailscale)
  NET_BACKUP_HOSTS          daftar host dipisah koma (bawaan: bursa Bybit & Binance)
  NET_PROBE_INTERVAL_S      jeda pemeriksaan (bawaan 30)
  NET_SLOW_S                respons langsung lebih lambat dari ini dianggap buruk (bawaan 4.0)
  NET_RECOVER_S             respons langsung di bawah ini dianggap sehat untuk kembali (bawaan 2.5)
  NET_MIN_PROXY_S           lama minimum memakai proxy sebelum boleh kembali (bawaan 300)
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from urllib.parse import urlparse
from core.exchange import wilayah

log = logging.getLogger(__name__)
STATE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "ops", "net_backup_state.json")
_DEFAULT_HOSTS = "api.bybit.com,api.bybit.id,api.bytick.com,api2.bybit.com,api.binance.com,api1.binance.com,api2.binance.com,api3.binance.com,api4.binance.com,data-api.binance.vision"
_ST = {"proxy_on": False, "since": 0.0, "direct": deque(maxlen=3), "pernah_pindah": 0, "terakhir": None}
_LOCK = threading.Lock()
_PASANG = {"ok": False, "asli": None}


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


def proxy_url() -> str:
    return os.environ.get("NET_BACKUP_PROXY_URL", "").strip()


def aktif() -> bool:
    return bool(proxy_url()) and os.environ.get("NET_BACKUP_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")


def hosts() -> set[str]:
    return {h.strip().lower() for h in os.environ.get("NET_BACKUP_HOSTS", _DEFAULT_HOSTS).split(",") if h.strip()}


def proxy_aktif() -> bool:
    return _ST["proxy_on"]


def _tulis_status(alasan: str) -> None:
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "proxy_on": _ST["proxy_on"], "since": _ST["since"], "alasan": alasan, "pindah": _ST["pernah_pindah"],
                       "direct_s": list(_ST["direct"])}, f)
    except OSError:
        pass


def _probe(lewat_proxy: bool, timeout: float = 8.0) -> float | None:
    """Detik respons penuh /v5/market/time (None = gagal/time-out). Memakai fungsi request ASLI (tidak lewat pengalihan)."""
    import requests
    asli = _PASANG["asli"] or requests.Session.request
    px = proxy_url()
    t0 = time.time()
    try:
        with requests.Session() as s:
            r = asli(s, "GET", wilayah.rest("/v5/market/time"), timeout=timeout, proxies=({"http": px, "https": px} if lewat_proxy else {"http": None, "https": None}))
            if r.status_code != 200:
                return None
        return time.time() - t0
    except Exception:                                                  # noqa: BLE001
        return None


def evaluasi(direct_s: float | None, proxy_s: float | None = None, now: float | None = None) -> str | None:
    """Satu langkah keputusan dari hasil pemeriksaan. Mengembalikan 'pindah'/'kembali'/None. (dipisah supaya mudah diuji)"""
    now = now or time.time()
    slow, pulih, minp = _f("NET_SLOW_S", 4.0), _f("NET_RECOVER_S", 2.5), _f("NET_MIN_PROXY_S", 300.0)
    with _LOCK:
        _ST["direct"].append(direct_s)
        buruk = [d is None or d > slow for d in _ST["direct"]]
        if not _ST["proxy_on"]:
            if len(buruk) >= 3 and sum(buruk) >= 2 and proxy_s is not None and proxy_s <= slow:
                _ST.update(proxy_on=True, since=now, pernah_pindah=_ST["pernah_pindah"] + 1)
                log.warning("[NET_BACKUP] jalur Mac memburuk (%s) -> panggilan bursa lewat proxy VPS (%.2fs)", ["%.1f" % d if d else "x" for d in _ST["direct"]], proxy_s)
                return "pindah"
        else:
            sehat = len(_ST["direct"]) >= 3 and all(d is not None and d <= pulih for d in _ST["direct"])
            if sehat and now - _ST["since"] >= minp:
                _ST.update(proxy_on=False, since=now)
                log.warning("[NET_BACKUP] jalur Mac pulih stabil -> kembali ke jaringan Mac")
                return "kembali"
    return None


def _loop() -> None:
    while True:
        try:
            if aktif():
                d = _probe(False)
                px = _probe(True) if (_ST["proxy_on"] or d is None or d > _f("NET_SLOW_S", 4.0)) else None
                hasil = evaluasi(d, px)
                _tulis_status(hasil or "periksa")
        except Exception:                                              # noqa: BLE001
            log.debug("[NET_BACKUP] pemeriksaan gagal", exc_info=True)
        time.sleep(max(5.0, _f("NET_PROBE_INTERVAL_S", 30.0)))


def pasang() -> bool:
    """Pasang pengalihan pada requests.Session.request dan mulai pemeriksa latar belakang. Aman dipanggil berulang; tanpa efek bila nonaktif."""
    try:                                                               # dipanggil sangat awal di main.py (sebelum config): muat .env lebih dulu agar NET_BACKUP_* terbaca
        from dotenv import load_dotenv
        load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"), override=False)
    except Exception:                                                  # noqa: BLE001
        pass
    if _PASANG["ok"] or not aktif():
        return False
    import requests
    asli = requests.Session.request
    _PASANG["asli"] = asli
    daftar = hosts()

    def request(self, method, url, *a, **kw):
        if _ST["proxy_on"] and not kw.get("proxies"):
            try:
                if (urlparse(url).hostname or "").lower() in daftar:
                    px = proxy_url()
                    kw["proxies"] = {"http": px, "https": px}
            except Exception:                                          # noqa: BLE001
                pass
        return asli(self, method, url, *a, **kw)

    requests.Session.request = request
    _PASANG["ok"] = True
    threading.Thread(target=_loop, name="net_backup", daemon=True).start()
    log.info("[NET_BACKUP] aktif: cadangan proxy %s untuk %d host bursa (utama tetap jaringan Mac)", proxy_url(), len(daftar))
    return True
