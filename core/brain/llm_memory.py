"""
LLM Memory — Sistem Pembelajaran Lokal
========================================
Menyimpan setiap keputusan LLM dan hasilnya.
LLM membaca memory sebelum membuat keputusan baru.
Belajar dari: trade profit/rugi, pair yang sering rugi, kondisi pasar saat menang/kalah.

File penyimpanan:
  data/brain/memory_decisions.jsonl  — setiap keputusan LLM
  data/brain/memory_outcomes.jsonl   — hasil setiap trade
  data/brain/memory_scores.json      — skor agregat per pair/strategi
"""

import json, os, time, logging
from pathlib import Path

log = logging.getLogger("llm_memory")

BRAIN_DIR = Path(os.getcwd()) / "data" / "brain"
DECISIONS_FILE = BRAIN_DIR / "memory_decisions.jsonl"
OUTCOMES_FILE = BRAIN_DIR / "memory_outcomes.jsonl"
SCORES_FILE = BRAIN_DIR / "memory_scores.json"


def _ensure_dir():
    BRAIN_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path, default=None):
    if default is None:
        default = {}
    try:
        if os.path.exists(path):
            return json.loads(open(path).read())
    except Exception:
        pass
    return default


def _save_json(path, data):
    _ensure_dir()
    tmp = str(path) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(tmp, str(path))


def _append_jsonl(path, record):
    _ensure_dir()
    with open(path, "a") as f:
        f.write(json.dumps(record, default=str) + "\n")


# === RECORD DECISIONS ===

def record_decision(decision: dict, context: dict):
    """Simpan setiap keputusan LLM beserta konteksnya."""
    record = {
        "ts": time.time(),
        "ts_str": time.strftime("%Y-%m-%d %H:%M:%S"),
        "entries": decision.get("entries", []),
        "exits": decision.get("exits", []),
        "holds": decision.get("holds", []),
        "analysis": decision.get("analysis", ""),
        "equity": context.get("equity", 0),
        "fng": context.get("fng", {}).get("fng_value"),
        "n_positions": len(context.get("positions", [])),
        "n_market": len(context.get("market", [])),
    }
    _append_jsonl(DECISIONS_FILE, record)


def record_outcome(pair: str, entry_price: float, exit_price: float,
                   pnl_pct: float, pnl_quote: float, hold_seconds: int,
                   exit_reason: str, entry_ts: float = 0):
    """Simpan hasil trade untuk feedback loop."""
    record = {
        "ts": time.time(),
        "ts_str": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pair": pair,
        "entry_price": entry_price,
        "exit_price": exit_price,
        "pnl_pct": round(pnl_pct, 4),
        "pnl_quote": round(pnl_quote, 2),
        "hold_seconds": hold_seconds,
        "exit_reason": exit_reason,
        "entry_ts": entry_ts,
    }
    _append_jsonl(OUTCOMES_FILE, record)
    # Update scores
    _update_scores(pair, pnl_pct, pnl_quote, hold_seconds, exit_reason)
    log.info("[MEMORY] Outcome: %s pnl=%.2f%% reason=%s", pair, pnl_pct, exit_reason)


def _update_scores(pair: str, pnl_pct: float, pnl_quote: float,
                   hold_seconds: int, exit_reason: str):
    """Update skor agregat per pair."""
    scores = _load_json(SCORES_FILE, {})

    if pair not in scores:
        scores[pair] = {
            "trades": 0, "wins": 0, "losses": 0,
            "total_pnl_pct": 0, "total_pnl_quote": 0,
            "avg_hold_s": 0, "last_trade_ts": 0,
            "streak": 0, "streak_type": "none",
            "best_trade_pct": 0, "worst_trade_pct": 0,
            "exit_reasons": {},
        }

    s = scores[pair]
    s["trades"] += 1
    s["total_pnl_pct"] = round(s["total_pnl_pct"] + pnl_pct, 4)
    s["total_pnl_quote"] = round(s["total_pnl_quote"] + pnl_quote, 2)
    s["last_trade_ts"] = time.time()
    s["avg_hold_s"] = round((s["avg_hold_s"] * (s["trades"] - 1) + hold_seconds) / s["trades"])

    if pnl_pct > 0:
        s["wins"] += 1
        s["streak"] = max(1, s["streak"] + 1) if s["streak_type"] == "win" else 1
        s["streak_type"] = "win"
        s["best_trade_pct"] = max(s["best_trade_pct"], pnl_pct)
    else:
        s["losses"] += 1
        s["streak"] = min(-1, s["streak"] - 1) if s["streak_type"] == "loss" else -1
        s["streak_type"] = "loss"
        s["worst_trade_pct"] = min(s["worst_trade_pct"], pnl_pct)

    # Track exit reasons
    reasons = s.get("exit_reasons", {})
    reasons[exit_reason] = reasons.get(exit_reason, 0) + 1
    s["exit_reasons"] = reasons

    _save_json(SCORES_FILE, scores)


# === QUERY MEMORY (untuk prompt LLM) ===

def get_memory_summary(max_trades: int = 20, max_decisions: int = 10) -> str:
    """Read only last N lines of memory_decisions to avoid 33MB I/O per cycle."""
    """Rangkum memory untuk dimasukkan ke prompt LLM."""
    parts = []

    # 1. Skor per pair
    scores = _load_json(SCORES_FILE, {})
    if scores:
        # Sort by trades descending
        sorted_pairs = sorted(scores.items(), key=lambda x: x[1]["trades"], reverse=True)
        pair_lines = []
        for pair, s in sorted_pairs[:15]:
            wr = s["wins"] / s["trades"] * 100 if s["trades"] > 0 else 0
            avg = s["total_pnl_pct"] / s["trades"] if s["trades"] > 0 else 0
            streak = f" ({s['streak_type']} streak:{abs(s['streak'])})" if abs(s["streak"]) >= 2 else ""
            emoji = "+" if s["total_pnl_pct"] > 0 else "-" if s["total_pnl_pct"] < 0 else "="
            pair_lines.append(
                f"  {pair}: {s['trades']}trade WR={wr:.0f}% avg={avg:+.2f}% total={s['total_pnl_pct']:+.1f}%{streak} [{emoji}]"
            )
        parts.append("SKOR PER PAIR (dari pengalaman):\n" + "\n".join(pair_lines))

        # Highlight best & worst
        best = max(scores.items(), key=lambda x: x[1]["total_pnl_pct"])
        worst = min(scores.items(), key=lambda x: x[1]["total_pnl_pct"])
        if best[1]["total_pnl_pct"] > 0:
            parts.append(f"PAIR TERBAIK: {best[0]} ({best[1]['total_pnl_pct']:+.1f}% dari {best[1]['trades']} trade)")
        if worst[1]["total_pnl_pct"] < 0:
            parts.append(f"PAIR TERBURUK: {worst[0]} ({worst[1]['total_pnl_pct']:+.1f}% dari {worst[1]['trades']} trade)")

    # 2. Trade terakhir
    outcomes = []
    if os.path.exists(OUTCOMES_FILE):
        try:
            for line in open(OUTCOMES_FILE):
                if line.strip():
                    outcomes.append(json.loads(line))
        except Exception:
            pass
    if outcomes:
        recent = outcomes[-max_trades:]
        win = sum(1 for o in recent if o.get("pnl_pct", 0) > 0)
        total = len(recent)
        avg_pnl = sum(o.get("pnl_pct", 0) for o in recent) / total if total > 0 else 0
        parts.append(f"RIWAYAT TERAKHIR ({total} trade): WR={win}/{total} ({win/total*100:.0f}%) avg={avg_pnl:+.2f}%")
        for o in recent[-5:]:
            emoji = "+" if o.get("pnl_pct", 0) > 0 else "-"
            parts.append(f"  {o.get('ts_str','?')} {o.get('pair','?')} {emoji}{abs(o.get('pnl_pct',0)):.2f}% {o.get('exit_reason','?')}")

    # 3. Keputusan terakhir
    decisions = []
    if os.path.exists(DECISIONS_FILE):
        try:
            for line in open(DECISIONS_FILE):
                if line.strip():
                    decisions.append(json.loads(line))
        except Exception:
            pass
    if decisions:
        recent_d = decisions[-max_decisions:]
        parts.append(f"KEPUTUSAN TERAKHIR ({len(recent_d)}):")
        for d in recent_d[-3:]:
            n_e = len(d.get("entries", []))
            n_x = len(d.get("exits", []))
            n_h = len(d.get("holds", []))
            parts.append(f"  {d.get('ts_str','?')} E={n_e} X={n_x} H={n_h} | {d.get('analysis','')[:60]}")

    # 4. Kesimpulan
    if scores:
        total_trades = sum(s["trades"] for s in scores.values())
        total_pnl = sum(s["total_pnl_pct"] for s in scores.values())
        if total_trades > 0:
            parts.append(f"TOTAL: {total_trades} trade, PnL={total_pnl:+.1f}%")
            if total_pnl < 0:
                parts.append("PERINGATAN: Total rugi. HINDARI pair berulang yang rugi. Tunggu sinyal LEBIH KUAT.")
            elif total_pnl > 0:
                parts.append("POSITIF: Pertahankan disiplin. Jangan overconfidence.")

    return "\n".join(parts) if parts else "(belum ada pengalaman trading)"


def get_pair_memory(pair: str) -> dict:
    """Ambil memory spesifik untuk satu pair."""
    scores = _load_json(SCORES_FILE, {})
    return scores.get(pair, {})


def get_all_scores() -> dict:
    """Ambil semua skor."""
    return _load_json(SCORES_FILE, {})


def get_decision_count() -> int:
    """Hitung total keputusan tercatat."""
    if not os.path.exists(DECISIONS_FILE):
        return 0
    try:
        return sum(1 for line in open(DECISIONS_FILE) if line.strip())
    except Exception:
        return 0


def get_outcome_count() -> int:
    """Hitung total outcome tercatat."""
    if not os.path.exists(OUTCOMES_FILE):
        return 0
    try:
        return sum(1 for line in open(OUTCOMES_FILE) if line.strip())
    except Exception:
        return 0


def get_pair_history_context(pair: str, max_trades: int = 5) -> str:
    """Get recent trade history for a pair — helps LLM learn from past."""
    import json
    from pathlib import Path

    trades_file = Path("data/trades.jsonl")
    if not trades_file.exists():
        return ""

    try:
        trades = []
        for line in trades_file.open():
            line = line.strip()
            if not line:
                continue
            t = json.loads(line)
            if t.get("pair") == pair:
                trades.append(t)

        if not trades:
            return ""

        recent = trades[-max_trades:]
        wins = sum(1 for t in recent if t.get("pnl_quote", 0) > 0)
        losses = sum(1 for t in recent if t.get("pnl_quote", 0) < 0)
        total_pnl = sum(t.get("pnl_quote", 0) for t in recent)

        lines = []
        lines.append(f"  History {pair}: {len(recent)} trade terakhir: {wins}W/{losses}L, total={total_pnl:+.2f} USDT")

        for t in recent:
            pnl = t.get("pnl_quote", 0)
            hold = t.get("hold_seconds", 0) / 60
            exit_r = t.get("exit_reason", "?")
            symbol = "+" if pnl > 0 else ""
            lines.append(f"    {symbol}{pnl:.2f} ({hold:.0f}m) {exit_r}")

        if losses >= 2 and wins == 0:
            lines.append(f"  WARNING: {pair} = REPEAT LOSER ({losses}x berturut) — HINDARI entry baru!")
        elif losses > wins and len(recent) >= 3:
            lines.append(f"  CAUTION: {pair} lebih banyak rugi ({losses}L vs {wins}W) — hati-hati entry")

        return "\n".join(lines)
    except Exception:
        return ""
