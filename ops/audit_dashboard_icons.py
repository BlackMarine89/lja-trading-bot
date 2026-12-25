#!/usr/bin/env python3
"""Audit dashboard pair icons — report missing / broken icons."""

from __future__ import annotations

import json
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)


def _collect_pairs() -> set[str]:
    pairs: set[str] = set()
    from pathlib import Path

    for fp in [
        Path("data/live/runtime_state.json"),
        Path("data/runtime_state.json"),
    ]:
        if not fp.is_file():
            continue
        st = json.loads(fp.read_text(encoding="utf-8"))
        for row in st.get("positions") or []:
            if isinstance(row, dict) and row.get("pair"):
                pairs.add(str(row["pair"]))
        sc = st.get("scanner") or st.get("scanner_layer") or {}
        if isinstance(sc, dict):
            for k in ("watchlist", "pairs", "ranked_pairs"):
                for x in sc.get(k) or []:
                    if isinstance(x, str):
                        pairs.add(x)
                    elif isinstance(x, dict) and x.get("pair"):
                        pairs.add(str(x["pair"]))
    th = Path("data/trade_history.json")
    if th.is_file():
        raw = json.loads(th.read_text(encoding="utf-8"))
        trades = raw if isinstance(raw, list) else (raw.get("trades") or [])
        for t in trades:
            if isinstance(t, dict) and t.get("pair"):
                pairs.add(str(t["pair"]))
    return pairs


def main() -> int:
    from dashboard.data_bridge import _pair_to_token_symbol, fetch_token_icon_bytes

    pairs = sorted(_collect_pairs())
    missing: list[str] = []
    ok: list[str] = []
    for pair in pairs:
        tok = _pair_to_token_symbol(pair)
        if fetch_token_icon_bytes(tok):
            ok.append(pair)
        else:
            missing.append(pair)

    print(f"=== Dashboard icon audit ({len(pairs)} pairs) ===")
    print(f"OK: {len(ok)}  Missing: {len(missing)}")
    if missing:
        print("\nMissing icons (will show letter fallback in UI):")
        for p in missing:
            print(f"  {p}")
    else:
        print("\nAll pairs have resolvable icons.")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
