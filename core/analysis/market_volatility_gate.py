"""Gate volatilitas PASAR (bukan per-pair).

DEFINISI:
  ATR pasar = rata-rata (high-low)/close semua pair di universe
  Ambang    = p75 ROLLING dari 250 hari terakhir (bebas look-ahead)

FAIL-OPEN: kalau data tidak cukup / hitungan gagal -> JANGAN blokir.
Tidak mengubah keputusan per-pair; ini gate level-pasar.
"""
from __future__ import annotations

import json
import logging
import statistics
import time as _t
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_N_PAIR: Dict[str, int] = {"n": 0}
_CACHE_TTL_S = 600.0          # 10 menit
_ROLLING_WINDOW = 250          # hari
_P75 = 0.75

# Daftar baku: pair likuid yang selalu ada (jaring pengaman terakhir).
# Dipakai HANYA kalau config tidak memberi daftar pair.
_DAFTAR_BAKU = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "ADA/USDT", "SUI/USDT",
    "LINK/USDT", "AVAX/USDT", "DOT/USDT", "NEAR/USDT", "LTC/USDT", "ATOM/USDT",
    "UNI/USDT", "ARB/USDT", "OP/USDT", "INJ/USDT", "TIA/USDT", "APT/USDT",
]


def _daftar_pair(pairs=None):
    """Resolusi sumber pair: argumen -> config -> daftar baku."""
    if pairs:
        return list(pairs)
    try:
        import config
        for nama in ("TRADE_PAIRS", "FALLBACK_PAIRS", "PAIRS", "SYMBOLS",
                     "UNIVERSE", "WATCHLIST"):
            v = getattr(config, nama, None)
            if isinstance(v, (list, tuple, set)) and len(v) >= 5:
                return list(v)
    except Exception:
        pass
    return list(_DAFTAR_BAKU)


def _cfg(name: str, default: Any) -> Any:
    try:
        import config
        return getattr(config, name, default)
    except Exception:
        return default


def _cache_path() -> Path:
    try:
        import config
        root = Path(getattr(config, "DATA_DIR", "data"))
        if not root.is_absolute():
            root = Path(__file__).resolve().parent.parent.parent / root
        return root / "analysis" / "market_volatility_cache.json"
    except Exception:
        return Path("data/analysis/market_volatility_cache.json")


def hitung_atr_pasar(pairs: Optional[List[str]] = None,
                     limit: int = 400) -> Optional[Tuple[float, float]]:
    """Kembalikan (atr_pasar_sekarang, ambang_p75_rolling) atau None."""
    try:
        import data as md
    except Exception:
        return None

    pairs = _daftar_pair(pairs)
    if not pairs:
        return None

    # ATR pasar per hari (dari candle 1d)
    per_day: List[float] = []
    _N_PAIR["n"] = 0
    try:
        for p in pairs:
            df = md.fetch_ohlcv(p, timeframe="1d", limit=limit)
            if df is None or len(df) < _ROLLING_WINDOW:
                continue
            _N_PAIR["n"] += 1
            h, l, c = df["high"], df["low"], df["close"]
            for k in range(len(df)):
                if k >= len(per_day):
                    per_day.append(0.0)
                    _n = 1
                else:
                    _n = None
                px = float(c.iloc[k])
                if px <= 0:
                    continue
                per_day[k] += (float(h.iloc[k]) - float(l.iloc[k])) / px * 100
        # rata-rata per hari (bagi jumlah pair yang valid di hari itu)
        n_pairs = _N_PAIR["n"]
        if n_pairs <= 0 or not per_day:
            return None
        per_day = [x / n_pairs for x in per_day]
    except Exception as e:
        log.debug(f"[MKT_VOL] hitung gagal: {e}")
        return None

    if len(per_day) < _ROLLING_WINDOW + 1:
        return None

    now = per_day[-1]
    hist = sorted(per_day[-(_ROLLING_WINDOW + 1):-1])
    if not hist:
        return None
    amb = hist[int(len(hist) * _P75)]
    return float(now), float(amb)


def volatilitas_pasar_ekstrem(pairs: Optional[List[str]] = None) -> Tuple[bool, str]:
    """True kalau volatilitas pasar > p75 rolling. Gagal -> (False, alasan)."""
    if not bool(_cfg("MARKET_VOLATILITY_GATE_ENABLED", False)):
        return False, "gate mati"

    now_ts = _t.time()
    if _CACHE["data"] and (now_ts - _CACHE["ts"]) < _CACHE_TTL_S:
        now, amb = _CACHE["data"]
    else:
        h = hitung_atr_pasar(pairs)
        if not h:
            return False, "data kurang (fail-open)"
        now, amb = h
        _CACHE["data"] = (now, amb)
        _CACHE["ts"] = now_ts

    try:
        # simpan cache ke disk untuk audit
        try:
            cp = _cache_path()
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({
                "ts": now_ts, "atr_pasar": now, "ambang_p75": amb,
                "rasio": now / amb if amb else None,
            }, indent=2), encoding="utf-8")
        except Exception:
            pass

        ekstrem = now > amb
        return ekstrem, (f"atr_pasar={now:.2f}% vs p75={amb:.2f}%"
                         if ekstrem else f"normal (atr={now:.2f}% <= p75={amb:.2f}%)")
    except Exception as e:
        log.debug(f"[MKT_VOL] banding gagal: {e}")
        return False, "banding gagal (fail-open)"
