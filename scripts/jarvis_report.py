#!/usr/bin/env python3
"""Laporan terpadu bot Jarvis — health + evaluasi + LLM + kesiapan live."""
import json, time, os, subprocess
from datetime import datetime

os.chdir(os.path.expanduser("~/trading-system/JarvistradingBybit"))

lines = []

def p(s=""):
    lines.append(s)

p("=== LAPORAN BOT JARVIS ===")
p("Waktu: %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
p()

# 1. HEALTH CHECK
p("--- 1. HEALTH ---")
try:
    hb = json.load(open("data/live/heartbeat.json"))
    ts = hb.get("ts", 0)
    age = time.time() - ts if ts else 999
    p("Cycle: %s" % hb.get("cycle", "?"))
    p("Health: %s" % hb.get("health_ok", "?"))
    p("Heartbeat: %.0fs lalu" % age)
    p("Equity: %.2f USDT" % hb.get("equity_quote", 0))
    p("Positions: %s" % hb.get("open_positions", "?"))
except Exception as e:
    p("ERROR: %s" % e)

try:
    c = json.load(open("capital.json"))
    eq = c.get("last_known_equity", 0)
    init = c.get("initial_capital", 10000)
    pnl = eq - init
    pnl_pct = pnl / init * 100 if init else 0
    p("Capital: %.2f -> %.2f (%+.2f, %.2f%%)" % (init, eq, pnl, pnl_pct))
except:
    pass

try:
    r = subprocess.run(["grep", "-c", "ERROR", "logs/trading_bot.log"], capture_output=True, text=True)
    err_count = int(r.stdout.strip()) if r.stdout.strip().isdigit() else 0
    p("Errors: %d" % err_count)
except:
    err_count = 0
    p("Errors: ?")
p()

# 2. EVALUASI BOT
p("--- 2. EVALUASI ---")
n = wr = pf = net = rr = avg_w = avg_l = 0
reasons = {}
try:
    trades = [json.loads(l) for l in open("data/trades.jsonl") if l.strip()]
    n = len(trades)
    wins = [t for t in trades if t.get("pnl_quote", 0) > 0]
    losses_list = [t for t in trades if t.get("pnl_quote", 0) < 0]
    wins_n = len(wins)
    losses_n = len(losses_list)
    net = sum(t.get("pnl_quote", 0) for t in trades)
    wr = wins_n / n * 100 if n else 0
    gw = sum(t.get("pnl_quote", 0) for t in wins)
    gl = abs(sum(t.get("pnl_quote", 0) for t in losses_list))
    pf = gw / gl if gl else 99
    avg_w = gw / wins_n if wins_n else 0
    avg_l = gl / losses_n if losses_n else 0
    rr = avg_w / avg_l if avg_l else 0

    p("Trades: %d" % n)
    p("WR: %.1f%%" % wr)
    p("PF: %.2f" % pf)
    p("Net: %+.2f USDT" % net)
    p("R:R: %.2f" % rr)
    p("Avg win: +%.2f | Avg loss: -%.2f" % (avg_w, avg_l))

    from collections import Counter
    reasons = Counter(t.get("exit_reason", "?") for t in trades)
    p("Exit reasons:")
    for r, c in reasons.most_common(5):
        p("  %s: %d" % (r, c))
except Exception as e:
    p("ERROR: %s" % e)
p()

# 3. KONDISI LLM
p("--- 3. LLM ---")
try:
    r = subprocess.run(["grep", "ORCH.*Pipeline", "logs/trading_bot.log"], capture_output=True, text=True)
    lines_grep = r.stdout.strip().split("\n") if r.stdout.strip() else []
    if lines_grep:
        p("Last orch: ...%s" % lines_grep[-1][-100:])
    else:
        p("Last orch: ?")

    r3 = subprocess.run(["grep", "BRAIN_APPLIED", "logs/trading_bot.log"], capture_output=True, text=True)
    brain_lines = r3.stdout.strip().split("\n") if r3.stdout.strip() else []
    if brain_lines:
        p("Last brain: ...%s" % brain_lines[-1][-80:])
except Exception as e:
    p("ERROR: %s" % e)

try:
    systems = {
        "memory_scores": os.path.exists("data/brain/memory_scores.json"),
        "lessons": os.path.exists("data/brain/lessons.json"),
        "exit_review": os.path.exists("data/brain/exit_review_pending.json"),
        "exit_queue": os.path.exists("data/brain/exit_review_queue.json"),
        "quarantine": os.path.exists("data/brain/quarantine.json"),
        "discovery": os.path.exists("data/brain/new_pair_discovery.json"),
        "analytics": os.path.exists("data/brain/trade_analytics.json"),
    }
    active = sum(1 for v in systems.values() if v)
    p("Learning systems: %d/%d aktif" % (active, len(systems)))
    for name, ok in systems.items():
        p("  %s %s" % ("OK" if ok else "X", name))
except Exception as e:
    p("ERROR: %s" % e)
p()

# 4. KESIAPAN LIVE
p("--- 4. KESIAPAN LIVE ---")
criteria = []
criteria.append(("WR >= 45%% (%.1f%%)" % wr, wr >= 45))
criteria.append(("PF >= 1.15 (%.2f)" % pf, pf >= 1.15))
criteria.append(("Net > 0 (%+.2f)" % net, net > 0))
criteria.append(("R:R >= 1.0 (%.2f)" % rr, rr >= 1.0))
criteria.append(("N >= 100 (%d)" % n, n >= 100))
criteria.append(("Errors < 10 (%d)" % err_count, err_count < 10))
criteria.append(("Equity > 0", pnl > 0 if 'pnl' in dir() else False))

passed = sum(1 for _, ok in criteria if ok)
total = len(criteria)

for name, ok in criteria:
    p("  %s %s" % ("OK" if ok else "X", name))

p()
if passed == total:
    p("VERDICT: SIAP LIVE (%d/%d)" % (passed, total))
elif passed >= total - 1:
    p("VERDICT: HAMPIR SIAP (%d/%d)" % (passed, total))
elif passed >= 4:
    p("VERDICT: BUTUH PERBAIKAN (%d/%d)" % (passed, total))
else:
    p("VERDICT: BELUM SIAP (%d/%d)" % (passed, total))

print("\n".join(lines))