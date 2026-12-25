#!/usr/bin/env python3
"""
Bot Health Check + Auto-Fix (dijalankan tiap 4 jam)
====================================================
Pemeriksaan:
1. Bot alive? (heartbeat, uptime, errors)
2. LLM Brain aktif? (panggilan terakhir, respons)
3. Equity/PnL sinkron? (residu < $5)
4. Memory system jalan? (decisions, outcomes)
5. Posisi dipantau? (open positions vs LLM holds)
6. Data bersih? (no stale files, no duplicates)

Auto-fix:
- Restart bot kalau mati > 5 menit
- Restart dashboard kalau API error
- Clean stale cache files
- Sync realized_stats kalau drift

Output: markdown summary untuk cron delivery
"""
import json
import os
import sys
import time
import subprocess
import urllib.request

REPO = os.path.expanduser("~/trading-system/JarvistradingBybit")
os.chdir(REPO)

def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}

def _bot_process_alive():
    """Check if main.py process is running."""
    try:
        r = subprocess.run(["pgrep", "-f", "JarvistradingBybit/main.py"],
                           capture_output=True, text=True, timeout=5)
        return len(r.stdout.strip().split()) > 0
    except Exception:
        return False

def check_heartbeat():
    """Check if bot is alive."""
    hb = read_json("data/live/heartbeat.json")
    proc_alive = _bot_process_alive()

    if not hb and not proc_alive:
        return {"status": "DEAD", "fix": "restart"}
    if not hb and proc_alive:
        return {"status": "STARTING", "note": "process alive, no heartbeat yet"}

    now = time.time()
    ts = float(hb.get("ts", 0))
    age = now - ts if ts > 0 else 999
    health = hb.get("health_ok", False)
    cycle = hb.get("cycle", 0)
    equity = hb.get("equity_quote", 0)

    if age > 300 and not proc_alive:
        return {"status": "STALE", "age_s": round(age), "fix": "restart"}
    if age > 300 and proc_alive:
        return {"status": "SLOW", "age_s": round(age), "note": "process alive, heartbeat stale"}
    if not health:
        return {"status": "UNHEALTHY", "cycle": cycle, "fix": "restart"}

    return {
        "status": "OK",
        "cycle": cycle,
        "equity": round(float(equity), 2),
        "age_s": round(age),
        "positions": hb.get("open_positions", 0)
    }

def check_brain():
    """Check LLM Brain status."""
    try:
        resp = urllib.request.urlopen("http://localhost:8600/api/brain_status", timeout=5)
        d = json.loads(resp.read())
        
        total_ok = d.get("llm_stats", {}).get("total_ok", 0)
        last_line = d.get("llm_stats", {}).get("last_line", "")
        cloud = d.get("cloud", {}).get("status", "?")
        local = d.get("local", {}).get("status", "?")
        dec_age = d.get("decisions", {}).get("age_s", 999)
        
        if cloud != "AKTIF" and local != "AKTIF":
            return {"status": "BOTH_DOWN", "fix": "restart_llm"}
        
        return {
            "status": "OK",
            "total_calls": total_ok,
            "cloud": cloud,
            "local": local,
            "last_decision": last_line,
            "decision_age_s": dec_age
        }
    except Exception as e:
        return {"status": "API_ERROR", "error": str(e)[:60], "fix": "restart_dashboard"}

def check_equity_sync():
    """Check if equity components add up."""
    rt = read_json("data/live/runtime_state.json")
    cap = read_json("capital.json")
    
    equity = float(rt.get("current_equity", 0) or cap.get("last_known_equity", 0) or 0)
    initial = float(cap.get("initial_capital", 10000))
    unrealized = float(rt.get("total_unrealized_pnl_quote", 0) or 0)
    realized = float(rt.get("total_realized_pnl_quote", 0) or 0)
    
    # Cockpit formula: realized = equity - initial - unrealized
    expected = initial + realized + unrealized
    gap = abs(equity - expected)
    
    pnl_pct = (equity - initial) / initial * 100 if initial else 0
    
    if gap > 5:
        return {"status": "DRIFT", "gap": round(gap, 2), "equity": round(equity, 2), "pnl_pct": round(pnl_pct, 2), "fix": "sync_equity"}
    
    return {
        "status": "OK",
        "equity": round(equity, 2),
        "pnl_pct": round(pnl_pct, 2),
        "gap": round(gap, 2)
    }

def check_memory():
    """Check memory system health."""
    dec_path = "data/brain/memory_decisions.jsonl"
    out_path = "data/brain/memory_outcomes.jsonl"
    scores_path = "data/brain/memory_scores.json"
    
    dec_count = sum(1 for _ in open(dec_path)) if os.path.exists(dec_path) else 0
    out_count = sum(1 for _ in open(out_path)) if os.path.exists(out_path) else 0
    scores = read_json(scores_path)
    
    dec_mtime = os.path.getmtime(dec_path) if os.path.exists(dec_path) else 0
    dec_age = time.time() - dec_mtime if dec_mtime else 999
    
    if dec_age > 600:  # 10 minutes stale
        return {"status": "STALE", "age_s": round(dec_age), "decisions": dec_count, "fix": "check_llm"}
    
    return {
        "status": "OK",
        "decisions": dec_count,
        "outcomes": out_count,
        "pairs_scored": len(scores),
        "age_s": round(dec_age)
    }

def check_errors():
    """Check for errors in current session."""
    error_count = 0
    traceback_count = 0
    recent_errors = []
    
    if os.path.exists("logs/trading_bot.log"):
        lines = open("logs/trading_bot.log").readlines()[-500:]
        for l in lines:
            if "ERROR" in l:
                error_count += 1
                recent_errors.append(l.strip()[-80:])
            if "Traceback" in l:
                traceback_count += 1
    
    status = "OK" if error_count == 0 else ("WARN" if error_count < 5 else "ALERT")
    return {
        "status": status,
        "errors": error_count,
        "tracebacks": traceback_count,
        "recent": recent_errors[-3:] if recent_errors else []
    }

def check_data_integrity():
    """Check data files integrity."""
    issues = []
    
    # trades.jsonl
    trades_path = "data/trades.jsonl"
    if os.path.exists(trades_path):
        lines = [l for l in open(trades_path) if l.strip()]
        if len(lines) == 0:
            issues.append("trades.jsonl empty")
        else:
            issues.append(f"trades.jsonl: {len(lines)} trades")
    
    # Check for .bak files accumulating
    bak_count = 0
    for root, dirs, files in os.walk("."):
        if ".git" in root or "_hermes_tests" in root or ".venv" in root:
            continue
        for f in files:
            if ".bak_" in f:
                bak_count += 1
    if bak_count > 20:
        issues.append(f"{bak_count} .bak files accumulating")
    
    # Check disk usage
    try:
        stat = os.statvfs(".")
        used_pct = round((1 - stat.f_bavail / stat.f_blocks) * 100)
        if used_pct > 85:
            issues.append(f"disk {used_pct}% full")
    except Exception:
        pass
    
    return {
        "status": "OK" if not any("empty" in i or "full" in i or "accumulating" in i for i in issues) else "WARN",
        "details": issues
    }

def auto_fix(checks):
    """Apply automatic fixes."""
    fixes = []
    
    # Fix 1: Restart bot if dead/stale
    hb = checks.get("heartbeat", {})
    if hb.get("fix") == "restart":
        fixes.append("🔴 Bot mati/stale — restarting...")
        os.system("pkill -9 -f 'JarvistradingBybit/main.py' 2>/dev/null")
        time.sleep(3)
        os.system("rm -f data/live/heartbeat.json")
        # Use nohup to not block
        os.system("nohup bash scripts/install_trading_bot_service.sh > /dev/null 2>&1 &")
        fixes.append("✅ Bot restart triggered (PID via launchd)")
    
    # Fix 2: Restart dashboard if API error
    brain = checks.get("brain", {})
    if brain.get("fix") == "restart_dashboard":
        fixes.append("🟡 Dashboard API error — restarting...")
        os.system("bash scripts/restart_html_dashboard_service.sh > /dev/null 2>&1")
        fixes.append("✅ Dashboard restart triggered")
    
    # Fix 3: Clean old .bak files (>1 day old)
    di = checks.get("data_integrity", {})
    if di.get("status") == "WARN":
        for issue in di.get("details", []):
            if ".bak files" in issue:
                fixes.append("🟡 Cleaning old .bak files...")
                count = 0
                for root, dirs, files in os.walk("."):
                    if ".git" in root or "_hermes_tests" in root:
                        continue
                    for f in files:
                        if ".bak_" in f:
                            fp = os.path.join(root, f)
                            if os.path.getmtime(fp) < time.time() - 86400:
                                os.remove(fp)
                                count += 1
                fixes.append(f"✅ Cleaned {count} .bak files")
    
    return fixes

def main():
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    
    checks = {
        "heartbeat": check_heartbeat(),
        "brain": check_brain(),
        "equity": check_equity_sync(),
        "memory": check_memory(),
        "errors": check_errors(),
        "data_integrity": check_data_integrity()
    }
    
    # Auto-fix
    fixes = auto_fix(checks)
    
    # Determine overall status
    statuses = [c.get("status", "?") for c in checks.values()]
    if "DEAD" in statuses or ("STALE" in statuses and "STARTING" not in statuses):
        overall = "🔴 ALERT"
    elif "UNHEALTHY" in statuses or "ALERT" in statuses:
        overall = "🟡 WARN"
    elif "DRIFT" in statuses:
        overall = "🟡 DRIFT"
    elif "STARTING" in statuses or "SLOW" in statuses:
        overall = "🟡 STARTING"
    else:
        overall = "🟢 SEHAT"
    
    # Build report
    report = f"# 🤖 Pemeriksaan Bot Jarvis\n"
    report += f"**{ts} WIB · Status: {overall}**\n\n"
    
    # Heartbeat
    hb = checks["heartbeat"]
    if hb["status"] == "OK":
        report += f"**💓 Bot:** cycle {hb['cycle']} · equity ${hb['equity']} · {hb['positions']} posisi · {hb['age_s']}s lalu\n"
    else:
        report += f"**💓 Bot:** {hb['status']} — {hb}\n"
    
    # Brain
    br = checks["brain"]
    if br["status"] == "OK":
        report += f"**🧠 LLM:** {br['total_calls']} calls · cloud {br['cloud']} · local {br['local']} · {br['last_decision']}\n"
    else:
        report += f"**🧠 LLM:** {br['status']}\n"
    
    # Equity
    eq = checks["equity"]
    if eq["status"] == "OK":
        report += f"**💰 Equity:** ${eq['equity']} ({eq['pnl_pct']:+.2f}%) · gap ${eq['gap']}\n"
    else:
        report += f"**💰 Equity:** ${eq.get('equity', '?')} ({eq.get('pnl_pct', '?')}%) · gap ${eq.get('gap', '?')} ⚠️\n"
    
    # Memory
    mem = checks["memory"]
    report += f"**📝 Memory:** {mem['decisions']} decisions · {mem['outcomes']} outcomes · {mem['pairs_scored']} pairs\n"
    
    # Errors
    err = checks["errors"]
    if err["errors"] > 0:
        report += f"**⚠️ Errors:** {err['errors']} errors · {err['tracebacks']} tracebacks\n"
        for e in err.get("recent", []):
            report += f"  · {e}\n"
    else:
        report += f"**✅ Errors:** 0\n"
    
    # Data
    di = checks["data_integrity"]
    for d in di.get("details", []):
        report += f"**📊 Data:** {d}\n"
    
    # Fixes
    if fixes:
        report += f"\n**🔧 Auto-Fix:**\n"
        for f in fixes:
            report += f"  {f}\n"
    
    print(report)

if __name__ == "__main__":
    main()
