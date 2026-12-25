#!/usr/bin/env python3
"""
Entry feature-edge study: which entry-time features actually separate winners
from losers in the bot's OWN trades. For numeric features computes single-
feature AUC (P[feature ranks a winner above a loser]); 0.50 = no edge, >0.55 =
useful, <0.45 = inverted (feature points the wrong way). For categoricals,
win-rate per value. Writes data/analytics/entry_feature_edge.json for the
dashboard. Read-only on trade data.

    .venv/bin/python scripts/entry_feature_edge.py
"""
import json, os, statistics as st, datetime

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(_REPO, "data", "ml_trade_learning.jsonl")
OUT = os.path.join(_REPO, "data", "analytics", "entry_feature_edge.json")

rows = [json.loads(l) for l in open(SRC) if l.strip()]
trades = [r for r in rows if r.get("outcome") in ("win", "loss")]

NUMERIC = ["final_score_open", "trap_at_entry", "exec_quality_at_entry",
           "spread_at_entry", "ml_confidence_open"]
CATEG = ["regime", "strategy", "asset_class", "direction_bias", "continuation_exhausted"]

def auc(feature):
    pos = [r[feature] for r in trades if r.get("outcome")=="win"  and isinstance(r.get(feature),(int,float))]
    neg = [r[feature] for r in trades if r.get("outcome")=="loss" and isinstance(r.get(feature),(int,float))]
    pos = [v for v in pos if v not in (None,)]; neg=[v for v in neg if v not in (None,)]
    # drop all-zero (unpopulated) features
    if not pos or not neg or (set(pos)|set(neg))=={0,0.0}: return None
    wins=0; ties=0
    for p in pos:
        for n in neg:
            if p>n: wins+=1
            elif p==n: ties+=1
    tot=len(pos)*len(neg)
    return dict(auc=(wins+0.5*ties)/tot, n_win=len(pos), n_loss=len(neg),
                win_med=st.median(pos), loss_med=st.median(neg))

def cat_breakdown(feature):
    buckets={}
    for r in trades:
        v=str(r.get(feature) or "")
        if v=="" : continue
        buckets.setdefault(v,[]).append(1 if r["outcome"]=="win" else 0)
    out=[]
    for v,ws in buckets.items():
        if len(ws)<3: continue
        out.append(dict(value=v, n=len(ws), win_rate=round(sum(ws)/len(ws)*100,1)))
    return sorted(out, key=lambda x:-x["win_rate"])

numeric=[]
for f in NUMERIC:
    a=auc(f)
    if a:
        a["feature"]=f
        a["edge"]="useful" if a["auc"]>=0.55 else ("inverted" if a["auc"]<=0.45 else "none")
        numeric.append(a)
numeric.sort(key=lambda x:-abs(x["auc"]-0.5))

categorical={f:cat_breakdown(f) for f in CATEG}

base_win=sum(1 for r in trades if r["outcome"]=="win")/len(trades)*100
result=dict(generated_at=datetime.datetime.now().isoformat(timespec="seconds"),
            n_trades=len(trades), base_win_rate=round(base_win,1),
            numeric=numeric, categorical=categorical)
json.dump(result, open(OUT,"w"), indent=2)

# console summary
print(f"trades(win/loss)={len(trades)}  base win-rate={base_win:.1f}%\n")
print("NUMERIC features — single-feature AUC (0.50=no edge, >0.55 useful, <0.45 inverted):")
for a in numeric:
    print(f"  {a['feature']:22} AUC={a['auc']:.3f} [{a['edge']:8}]  win_med={a['win_med']:.3f} loss_med={a['loss_med']:.3f}")
print("\nCATEGORICAL — win-rate by value:")
for f,vs in categorical.items():
    if vs: print(f"  {f}: " + " | ".join(f"{x['value']}={x['win_rate']}%(n{x['n']})" for x in vs))
print(f"\nwrote {OUT}")
