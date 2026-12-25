#!/usr/bin/env python3
"""
Koreksi catatan trade yang PnL-nya tertulis fee-saja (bug pencatatan 6-7 Okt 2026) dengan PnL BERSIH mesin biaya penuh yang tercatat
di log ([PAPER COST] ... net_pnl=...). Mencocokkan per pair + waktu tutup (±15 dtk). Trade yang sudah dikoreksi (pnl_corrected) dilewati.
Cadangan: data/backup_pnl_fix_20261007/. Jalankan: python3 scripts/koreksi_pnl_dari_log_20261007.py [--dry]
"""
import csv, glob, json, os, re, shutil, sys, time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(REPO, "data")
BAK = os.path.join(D, "backup_pnl_fix_20261007")
DRY = "--dry" in sys.argv
RX = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d).*\[PAPER COST\] (\S+) fee=([0-9.]+) slippage=([0-9.]+) spread=([0-9.]+) total_drag=([0-9.]+) USDT \| net_pnl=([+\-0-9.]+)")


def baca_log():
    out = []
    for fp in glob.glob(os.path.join(REPO, "logs", "trading_bot.log*")):
        for ln in open(fp, encoding="utf-8", errors="replace"):
            m = RX.match(ln)
            if m:
                ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
                out.append({"ts": ts, "pair": m.group(2), "fee": float(m.group(3)), "slip": float(m.group(4)), "spr": float(m.group(5)), "drag": float(m.group(6)), "net": float(m.group(7))})
    return out


def ubah(r, L):
    notional = float(r.get("notional") or 900.0)
    net = round(L["net"], 2)
    fee_ex = float(r.get("fee_exit_quote") or 0)
    return {
        "pnl_quote": net, "pnl_pct": round(net / notional * 100, 4), "realized_pnl_quote": net, "realized_pnl_pct": round(net / notional * 100, 4),
        "pnl_gross_quote": round(L["net"] + L["drag"], 4), "pnl_pct_gross": round((L["net"] + L["drag"]) / notional * 100, 4),
        "fee_total_quote": round(L["fee"], 4), "fee_paid_quote": round(L["fee"], 4), "fee_entry_quote": round(max(0.0, L["fee"] - fee_ex), 4),
        "slippage_cost_quote": round(L["slip"], 4), "spread_cost_quote": round(L["spr"], 4), "total_execution_drag_quote": round(L["drag"], 4),
        "pnl_basis": "paper_cost_full",
        "pnl_corrected": {"from_pnl_quote": r.get("pnl_quote"), "from_pnl_pct": r.get("pnl_pct"), "estimasi": False, "sumber": "log [PAPER COST]", "tanggal": "2026-10-07"},
    }


def main():
    L = baca_log()
    p = os.path.join(D, "trades.jsonl")
    rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
    n0 = len(rows)
    ch = {}
    for r in rows:
        if r.get("pnl_corrected"):
            continue
        cand = [x for x in L if x["pair"] == r["pair"] and abs(x["ts"] - float(r["closed_at"])) <= 15]
        if not cand:
            print(f"(lewati) {r['pair']} tidak ada baris log"); continue
        x = min(cand, key=lambda c: abs(c["ts"] - float(r["closed_at"])))
        if abs(float(r["pnl_quote"]) - round(x["net"], 2)) > 0.005:
            ch[r["trade_id"]] = ubah(r, x)
            print(f"{r['pair']:12s} {r['pnl_quote']:>8} -> {ch[r['trade_id']]['pnl_quote']:>8}")
    if DRY or not ch:
        print("dry/tanpa perubahan:", len(ch)); return
    os.makedirs(BAK, exist_ok=True)
    for f in ("trades.jsonl", "trade_history.json", "trade_history.csv", "ml_trade_learning.jsonl", "trade_exit_events.json"):
        if os.path.exists(os.path.join(D, f)):
            shutil.copy2(os.path.join(D, f), os.path.join(BAK, f))
    # baca ulang tepat sebelum menulis agar baris yang ditambahkan bot sesaat lalu tidak hilang
    rows2 = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
    for r in rows2:
        if r.get("trade_id") in ch:
            r.update(ch[r["trade_id"]])
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows2:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, p)
    byid = {r["trade_id"]: r for r in rows2}
    q = os.path.join(D, "trade_history.json")
    if os.path.exists(q):
        h = json.load(open(q, encoding="utf-8")); n = 0
        for t in h.get("trades", []):
            if t.get("trade_id") in ch:
                t.update({k: v for k, v in ch[t["trade_id"]].items() if k in t or k in ("pnl_basis", "pnl_corrected")}); n += 1
        json.dump(h, open(q + ".tmp", "w", encoding="utf-8"), ensure_ascii=False); os.replace(q + ".tmp", q); print("trade_history.json:", n)
    q = os.path.join(D, "trade_history.csv")
    if os.path.exists(q):
        with open(q, newline="", encoding="utf-8") as f:
            rd = csv.DictReader(f); cols = rd.fieldnames; data = list(rd)
        n = 0
        for r in data:
            if r.get("trade_id") in ch:
                for k, v in ch[r["trade_id"]].items():
                    if k in r and not isinstance(v, dict):
                        r[k] = v
                n += 1
        with open(q + ".tmp", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(data)
        os.replace(q + ".tmp", q); print("trade_history.csv:", n)
    q = os.path.join(D, "ml_trade_learning.jsonl")
    if os.path.exists(q):
        out, n = [], 0
        for l in open(q, encoding="utf-8"):
            if not l.strip():
                continue
            m = json.loads(l)
            for tid, c in ch.items():
                t = byid[tid]
                if m.get("pair") == t["pair"] and abs(float(m.get("ts_close", 0)) - float(t["closed_at"])) < 5:
                    m["pnl_quote"], m["pnl_pct"] = c["pnl_quote"], c["pnl_pct"]; n += 1
            out.append(json.dumps(m, ensure_ascii=False))
        open(q + ".tmp", "w", encoding="utf-8").write("\n".join(out) + "\n"); os.replace(q + ".tmp", q); print("ml_trade_learning.jsonl:", n)
    q = os.path.join(D, "trade_exit_events.json")
    if os.path.exists(q):
        d = json.load(open(q, encoding="utf-8")); n = 0
        for e in d.get("events", []):
            c = ch.get(e.get("event_id")) or ch.get(e.get("close_uuid"))
            if c:
                e["realized_pnl_quote"], e["pnl_pct"] = c["pnl_quote"], c["pnl_pct"]; n += 1
        json.dump(d, open(q + ".tmp", "w", encoding="utf-8"), ensure_ascii=False); os.replace(q + ".tmp", q); print("trade_exit_events.json:", n)
    print(f"selesai: {len(ch)} trade dikoreksi; total baris sebelum/sesudah {n0}/{len(rows2)}; cadangan di {BAK}")


if __name__ == "__main__":
    main()
