#!/usr/bin/env python3
"""
Pemangkas log data (2026-08-22) — folder data/ tumbuh ke 4 GB tanpa rotasi,
membuat dashboard & disk berat.

Log append-only di bawah ini hanya berguna untuk analisis terkini; ekornya
dipertahankan, kepalanya dibuang. File TIDAK dihapus, hanya dipotong.

    python3 scripts/trim_data_logs.py            # tampilkan rencana (dry-run)
    python3 scripts/trim_data_logs.py --apply    # jalankan

Aman dijalankan saat bot hidup: penulisan bot bersifat append, dan pemangkasan
memakai tulis-ke-sementara lalu os.replace (atomik). Baris yang ditulis bot
tepat saat proses berjalan bisa hilang — itu dapat diterima untuk log analitik,
TIDAK dipakai untuk file transaksi (ledger/closed_positions sengaja dikecualikan).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# path relatif -> jumlah baris terakhir yang dipertahankan
TARGETS: dict[str, int] = {
    # PATCH-32: log terstruktur (logs/structured/*.log) tumbuh tanpa batas.
    # trade.log sudah 4,4 MB dan naik terus. Batasi per file.
    "logs/structured/trade.log": 40_000,
    "logs/structured/system.log": 40_000,
    "logs/structured/shadow.log": 40_000,
    "logs/structured/startup.log": 20_000,
    "logs/structured/reconciliation.log": 20_000,
    "logs/structured/health.log": 20_000,
    "logs/structured/error.log": 20_000,
    "logs/structured/execution.log": 40_000,

    "data/events/confirmed.jsonl": 20_000,
    "data/experiments/experiment_log.jsonl": 20_000,
    "data/ml/missed_opportunities.jsonl": 20_000,
    "data/ops/news_intelligence_items.jsonl": 10_000,
    "data/ml_feature_snapshots.jsonl": 20_000,
    "data/ops/sector_strength_snapshot.jsonl": 10_000,
    "data/analytics/missed_edge.jsonl": 60_000,
    "data/ops/portfolio_decision.jsonl": 20_000,
    "data/ops/sector_rotation_entry.jsonl": 10_000,
    "data/ops/sector_rotation_decision.jsonl": 10_000,
    "data/analytics/entry_funnel_aborts.jsonl": 30_000,
    "data/analytics/sector_rotation_events.jsonl": 10_000,
    "data/analytics/cross_sectional_alpha_forensics.jsonl": 10_000,
    "data/analytics/hard_stop_forensics.jsonl": 10_000,
    # Jurnal AI fase 1 (2026-09-16). Rotasi bawaan modulnya SENGAJA dimatikan
    # lewat AI_JOURNAL_MAX_BYTES=0 — diukur: rotasi internal membuang 1.850 dari
    # 2.001 baris dan menambah 4.163 syscall stat() di jalur commit. Jadi
    # pemangkasan file ini murni tanggung jawab skrip ini.
    # 60.000 baris ~ 25 hari pada ~2.342 kandidat/hari.
    "data/ai_journal/candidates.jsonl": 60_000,
    "data/equity_curve.csv": 50_000,          # header dijaga
}

# JANGAN pernah dipangkas — catatan transaksi & pembelajaran kanonik
PROTECTED = {
    "data/live/closed_positions.json",
    "data/live/trade_ledger.jsonl",
    "data/ml/win_lessons.jsonl",
    "data/ml/lose_lessons.jsonl",
    "data/analytics/entry_context_log.jsonl",
    "data/experiments/short_lane_trades.jsonl",
}


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def tail_lines(path: Path, keep: int, has_header: bool) -> tuple[list[bytes], bytes | None]:
    with path.open("rb") as fh:
        header = fh.readline() if has_header else None
        rest = fh.read()
    lines = rest.splitlines()
    return (lines[-keep:] if len(lines) > keep else lines), header


def trim(rel: str, keep: int, apply: bool) -> tuple[int, int]:
    path = REPO / rel
    if rel in PROTECTED:
        return 0, 0
    if not path.is_file():
        return 0, 0
    before = path.stat().st_size
    has_header = path.suffix == ".csv"
    try:
        lines, header = tail_lines(path, keep, has_header)
    except OSError as exc:
        print(f"  ! gagal baca {rel}: {exc}")
        return 0, 0
    payload = (header or b"") + b"\n".join(lines) + (b"\n" if lines else b"")
    after = len(payload)
    if after >= before:
        return before, before          # sudah kecil, tak ada yang dipangkas
    if apply:
        tmp = path.with_suffix(path.suffix + ".trim")
        with tmp.open("wb") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    return before, after


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="benar-benar pangkas")
    args = ap.parse_args()

    print("PEMANGKASAN LOG DATA" + ("" if args.apply else "  (dry-run — tambahkan --apply)"))
    print("=" * 68)
    tot_b = tot_a = 0
    for rel, keep in TARGETS.items():
        b, a = trim(rel, keep, args.apply)
        if not b:
            continue
        tot_b += b
        tot_a += a
        if a < b:
            print(f"  {rel:52s} {human(b):>9s} -> {human(a):>9s}")
    print("-" * 68)
    print(f"  {'TOTAL':52s} {human(tot_b):>9s} -> {human(tot_a):>9s}"
          f"   (hemat {human(tot_b - tot_a)})")
    if not args.apply:
        print("\nDry-run. Jalankan ulang dengan --apply untuk memangkas.")
    print(f"\nDikecualikan (tidak pernah dipangkas): {len(PROTECTED)} file transaksi/pembelajaran.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
