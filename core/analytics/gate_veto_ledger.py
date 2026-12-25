#!/usr/bin/env python3
"""Ledger penolakan gate (PATCH-27, 2026-09-18).

TUJUAN: menjawab pertanyaan "gate ini membuang trade bagus?" dengan data.

Untuk SETIAP penolakan gate, catat harga saat ditolak. Lalu missed_edge_tracker
(observe_price/finalize_due) yang SUDAH ADA mengisi high_px/low_px/mfe_frac pada
horizon 900/1800/3600 detik.

MURNI OBSERVASI:
  - Tidak mengubah keputusan apa pun (write-only)
  - Fail-open: error apa pun ditelan, bot tidak boleh terganggu
  - Bisa dimatikan lewat env GATE_VETO_LEDGER_ENABLED=0
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
_LEDGER = _REPO / "data" / "analytics" / "gate_veto_ledger.jsonl"

# Batas ukuran: putar kalau > 40 MB (dipangkas juga oleh scripts/trim_data_logs.py)
_MAX_BYTES = 40 * 1024 * 1024
_SEEN: dict = {}          # (pair, gate) -> ts terakhir, cegah banjir
_DEDUP_S = 60.0           # satu catatan per (pair,gate) per 60 detik


def _enabled() -> bool:
    v = os.getenv("GATE_VETO_LEDGER_ENABLED", "1").strip().lower()
    return v in ("1", "true", "yes", "on")


def _rotate_if_big() -> None:
    try:
        if _LEDGER.exists() and _LEDGER.stat().st_size > _MAX_BYTES:
            bak = _LEDGER.with_suffix(".jsonl.1")
            if bak.exists():
                bak.unlink()
            _LEDGER.rename(bak)
    except Exception:
        pass


def record(
    *,
    pair: str,
    gate: str,
    reason: str = "",
    price: float = 0.0,
    regime: str = "",
    btc_bias: str = "",
    extra: dict | None = None,
) -> None:
    """Catat satu penolakan gate. Fail-open: error ditelan."""
    try:
        if not _enabled() or not pair or not gate:
            return
        if price is None or float(price) <= 0:
            return
        key = (str(pair), str(gate))
        now = time.time()
        last = _SEEN.get(key)
        if last is not None and (now - last) < _DEDUP_S:
            return                      # sudah dicatat baru-baru ini
        _SEEN[key] = now
        if len(_SEEN) > 5000:           # jaga memori
            _SEEN.clear()
            _SEEN[key] = now

        rec: dict[str, Any] = {
            "ts": now,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "pair": str(pair),
            "gate": str(gate),
            "reason": str(reason)[:180],
            "price": float(price),
            "regime": str(regime or ""),
            "btc_bias": str(btc_bias or ""),
        }
        if extra:
            for k, v in list(extra.items())[:8]:
                rec[str(k)] = v if isinstance(v, (int, float, str, bool)) else str(v)[:80]

        _rotate_if_big()
        _LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with _LEDGER.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

        # serahkan ke pelacak nasib harga yang SUDAH ADA
        try:
            from core.analytics.missed_edge_tracker import record_defensive_veto
            record_defensive_veto(
                pair=str(pair),
                veto_reason=f"{gate}|{str(reason)[:100]}",
                price=float(price),
            )
        except Exception:
            pass
    except Exception:
        pass


def stats(limit: int = 20000) -> dict:
    """Ringkas: berapa penolakan per gate dalam ekor file."""
    try:
        if not _LEDGER.exists():
            return {"error": "tidak ada file"}
        lines = _LEDGER.read_text(errors="replace").splitlines()[-limit:]
        per: dict = {}
        for l in lines:
            try:
                r = json.loads(l)
            except Exception:
                continue
            g = r.get("gate") or "?"
            d = per.setdefault(g, {"n": 0, "first": r.get("timestamp"), "last": None})
            d["n"] += 1
            d["last"] = r.get("timestamp")
        return {"total": sum(v["n"] for v in per.values()),
                "gates": dict(sorted(per.items(), key=lambda x: -x[1]["n"]))}
    except Exception as exc:
        return {"error": str(exc)}
