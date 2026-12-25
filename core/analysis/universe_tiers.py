"""
Universe Tiers — ranking kualitas pair (likuid + bergerak + bernarasi).

Dibangun atas temuan audit universe (18 Sep 2026):
  - Bybit punya 395 pair USDT; hanya 81 likuid (>= $1jt turnover 24h)
  - 8 pair synthetic lolos ke universe (stablecoin ATR 0,03%, wrapped)
  - Bot mengevaluasi 225 pair, padahal 73 pair berkualitas sudah cukup
    -> penghematan 68% beban scan

Sesuai prinsip modal pemilik:
  - likuiditas minimum $2jt (bukan $1jt) supaya slippage aman pada order
    $7.500/posisi (4 slot x 25%)
  - ATR minimum 2,0% supaya biaya 0,2% relatif kecil terhadap rentang

Refresh otomatis: 3 hari (UNIVERSE_TIER_TTL_DAYS).
"""

from __future__ import annotations

import json
import statistics
import time
import urllib.request
from pathlib import Path

import config
from core.exchange import wilayah

_REPO = Path(__file__).resolve().parents[2]
_STATE = _REPO / "data" / "ops" / "universe_tiers.json"

TTL_DAYS = 3.0
MIN_TURNOVER = 2_000_000.0     # disesuaikan modal kecil-menengah
MIN_ATR_PCT = 2.0

_SYNTHETIC = frozenset((
    "USDC", "USD1", "USDE", "PYUSD", "RLUSD", "DAI", "FDUSD", "TUSD",
    "USDD", "USDP", "BUSD", "EURT", "EURS", "USDF", "USDY",
    "STETH", "WSTETH", "RETH", "CBETH", "WBTC", "WETH", "WBNB", "BTCB",
    "XAUT", "PAXG",
))


def _get(url: str, timeout: float = 25.0):
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(r, timeout=timeout) as x:
        return json.loads(x.read())


def _is_synthetic(pair: str) -> bool:
    base = str(pair or "").upper().split("/")[0].split("USDT")[0].strip()
    return base in _SYNTHETIC


def _atr_pct(sym: str, limit: int = 40) -> float:
    try:
        d = _get(wilayah.rest("/v5/market/kline") + f"?category=spot&symbol={sym}&interval=D&limit={limit}")
        k = [{"h": float(x[2]), "l": float(x[3]), "c": float(x[4])}
             for x in reversed(d["result"]["list"])]
        if len(k) < 20:
            return 0.0
        trs = [max(k[j]["h"] - k[j]["l"],
                   abs(k[j]["h"] - k[j - 1]["c"]),
                   abs(k[j]["l"] - k[j - 1]["c"])) for j in range(1, len(k))]
        return 100.0 * statistics.median(trs[-14:]) / k[-1]["c"] if trs else 0.0
    except Exception:
        return 0.0


def _load() -> dict:
    try:
        if _STATE.exists():
            j = json.loads(_STATE.read_text())
            if isinstance(j, dict):
                return j
    except Exception:
        pass
    return {}


def _age_days(state: dict) -> float:
    try:
        return (time.time() - float(state.get("generated_ts") or 0)) / 86400.0
    except Exception:
        return 9e9


def scan_universe_quality(*, force: bool = False, max_pairs: int = 200) -> dict:
    """Scan Bybit, hitung tier. Pakai cache kalau belum 3 hari. Never raise."""
    st = _load()
    if not force and st and _age_days(st) < TTL_DAYS:
        return st
    out = {"generated_ts": time.time(), "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "ttl_days": TTL_DAYS, "min_turnover": MIN_TURNOVER,
           "min_atr_pct": MIN_ATR_PCT, "tiers": {}, "detail": [], "error": ""}
    try:
        tk = _get(wilayah.rest("/v5/market/tickers?category=spot"))
        rows = []
        for t in tk["result"]["list"]:
            s = t["symbol"]
            if not s.endswith("USDT"):
                continue
            pair = s[:-4] + "/USDT"
            base = s[:-4]
            if base in _SYNTHETIC:
                continue
            try:
                to = float(t.get("turnover24h") or 0)
                last = float(t["lastPrice"])
            except Exception:
                continue
            if last <= 0 or to < MIN_TURNOVER:
                continue
            rows.append({"pair": pair, "sym": s, "liq": to})
        rows.sort(key=lambda r: -r["liq"])
        rows = rows[:max_pairs]
        for r in rows:
            r["atr"] = _atr_pct(r["sym"])
        # tier berdasarkan likuiditas & ATR (disesuaikan modal kecil-menengah)
        for r in rows:
            L, A = r["liq"], r["atr"]
            if A < MIN_ATR_PCT:
                r["tier"] = 4
            elif L >= 10_000_000 and A >= 4.0:
                r["tier"] = 1
            elif L >= 3_000_000 and A >= 3.0:
                r["tier"] = 2
            else:
                r["tier"] = 3
        out["detail"] = [{k: r[k] for k in ("pair", "liq", "atr", "tier")} for r in rows]
        for t in (1, 2, 3, 4):
            out["tiers"][str(t)] = sorted(
                r["pair"] for r in rows if r["tier"] == t)
        out["count"] = {str(t): len(out["tiers"][str(t)]) for t in (1, 2, 3, 4)}
        out["tradable"] = sorted(
            r["pair"] for r in rows if r["tier"] <= 3)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        if st:
            return st          # pakai cache lama kalau scan gagal
    try:
        _STATE.parent.mkdir(parents=True, exist_ok=True)
        _STATE.write_text(json.dumps(out, indent=1, default=str))
    except Exception:
        pass
    return out


def get_tier(pair: str) -> int:
    """Tier pair (1..4). 0 kalau tidak ada di daftar."""
    st = _load()
    if not st:
        return 0
    for r in (st.get("detail") or []):
        if r.get("pair") == pair:
            try:
                return int(r.get("tier") or 0)
            except Exception:
                return 0
    return 0


def tradable_pairs() -> list:
    st = _load()
    if not st:
        st = scan_universe_quality()
    return list(st.get("tradable") or [])


def status() -> dict:
    st = _load()
    return {
        "age_days": round(_age_days(st), 2) if st else None,
        "generated_at": st.get("generated_at"),
        "count": st.get("count"),
        "tradable_n": len(st.get("tradable") or []),
        "ttl_days": TTL_DAYS,
        "min_turnover": MIN_TURNOVER,
        "min_atr_pct": MIN_ATR_PCT,
        "error": st.get("error") or "",
    }


if __name__ == "__main__":
    import sys as _s
    force = "--force" in _s.argv
    st = scan_universe_quality(force=force)
    print(f"generated : {st.get('generated_at')}")
    print(f"count     : {st.get('count')}")
    print(f"tradable  : {len(st.get('tradable') or [])}")
    print(f"error     : {st.get('error') or '-'}")
    print()
    for t in (1, 2, 3, 4):
        pairlist = st.get("tiers", {}).get(str(t), [])
        print(f"TIER {t} ({len(pairlist)}): {pairlist[:18]}")


def tier_filter_active(*, max_age_days: float = None) -> bool:
    """True kalau file tier SEGAR dan layak dipakai menyaring scan.

    FAIL-OPEN: error / file tidak ada / basi -> False (bot scan seperti biasa).
    """
    try:
        if not getattr(config, "UNIVERSE_TIER_ENABLED", True):
            return False
        st = _load()
        if not st:
            return False
        if st.get("error"):
            return False
        lim = float(max_age_days if max_age_days is not None else TTL_DAYS)
        if _age_days(st) > lim:
            return False
        return len(st.get("tradable") or []) > 0
    except Exception:
        return False


def pair_in_tiers(pair: str, *, max_age_days: float = None) -> bool:
    """True kalau pair ada di daftar tradable dan file tier masih segar.

    FAIL-OPEN: kalau tier tidak aktif -> selalu True (jangan blokir).
    """
    try:
        if not tier_filter_active(max_age_days=max_age_days):
            return True
        st = _load()
        trad = set(st.get("tradable") or [])
        if not trad:
            return True
        return pair in trad
    except Exception:
        return True
