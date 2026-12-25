"""Kontrafaktual exit (24 Okt 2026, uji pra-daftar HERMES_EXIT vs exit mekanis): bila posisi TIDAK ditutup oleh exit itu, dikelola SL asli +
trailing asli (execution.lantai_trailing) + TP selama 48 jam (candle 15 mnt publik Binance). Cetak rata selisih, CI90 bootstrap, dua paruh.

    .venv/bin/python scripts/analisa_kontra_exit.py
"""
import json,os,sys,statistics as st
import ccxt
sys.path.insert(0,os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); os.environ.update(TRAIL_IMPAS_PICU_PCT="1.0", TRAIL_IMPAS_KEEP="0.8")
from execution import lantai_trailing
T=[json.loads(l) for l in open("data/trades.jsonl") if l.strip()]
L=[t for t in T if t.get("trading_mode")=="live" and t.get("trade_outcome_class")!="system_failure" and float(t.get("closed_at") or 0)>=1792403280]
ex=ccxt.binance({"enableRateLimit":True})
def sim(t):
    e=float(t["entry_price"]); short=t.get("direction")=="short"; c0=float(t["closed_at"])
    sl=abs(float(t.get("sl_pct") or 0)) or 0.04; tp=abs(float(t.get("tp_pct") or 0)) or 2*sl
    c=ex.fetch_ohlcv(t["pair"],"15m",since=int(float(t["opened_at"])*1000),limit=1000)
    pk=0.0; arah="short" if short else "long"; tp_px=e*(1-tp) if short else e*(1+tp)
    for k in c:
        if k[0]/1000 > float(t["opened_at"])+48*3600: break
        hi,lo,cl=k[2],k[3],k[4]
        buruk=(hi/e-1) if short else (1-lo/e); baik=(1-lo/e) if short else (hi/e-1)
        if buruk>=sl: return -sl*100
        fl=lantai_trailing(pk,e,tp_px,None,arah)
        if fl is not None and -buruk<=fl: return fl*100
        pk=max(pk,baik)
        if baik>=tp: return tp*100
    return ((e-c[-1][4])/e if short else (c[-1][4]/e-1))*100
for nama in ("HERMES_EXIT","TESIS BATAL","HARD STOP LOSS"):
    X=[t for t in L if str(t.get("exit_reason","")).startswith(nama)]
    if not X: continue
    nyata=[float(t.get("pnl_pct_gross") or t.get("pnl_pct") or 0) for t in X]
    kf=[]
    for t in X:
        try: kf.append(sim(t))
        except Exception as e: kf.append(None)
    pas=[(a,b) for a,b in zip(nyata,kf) if b is not None]
    import random
    _d=[b-a for a,b in pas]
    if len(_d)>=4:
        random.seed(1); _bs=sorted(st.mean(random.choices(_d,k=len(_d))) for _ in range(5000)); _h=len(_d)//2
        print(f"{nama:15} SELISIH tahan-nyata {st.mean(_d):+.2f} poin | CI90 [{_bs[250]:+.2f}, {_bs[4750]:+.2f}] | paruh lama {st.mean(_d[:_h]):+.2f} baru {st.mean(_d[_h:]):+.2f}")
    print(f"{nama:15} n={len(X)} | kotor nyata rata {st.mean(a for a,_ in pas):+.2f}% | bila dibiarkan (SL+trailing, 48j) {st.mean(b for _,b in pas):+.2f}% | lebih baik ditahan: {sum(1 for a,b in pas if b>a)}/{len(pas)}")
    for t,(a,b) in zip(X,pas): print(f"    {t['pair']:11} {t.get('direction'):5} nyata {a:+.2f}%  dibiarkan {b:+.2f}%")
