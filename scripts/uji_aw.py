#!/usr/bin/env python3
"""UJI PATCH AW: jalankan _cooldown_seconds_for_reason pada SEMUA exit reason
yang benar-benar ada di data + seluruh konstanta kanonik exit_layers.py."""
import os, sys, collections, json
REPO = os.path.expanduser("~/trading-system/JarvistradingBybit")
sys.path.insert(0, REPO)
os.chdir(REPO)

from core.execution.live_min_notional_gate import _cooldown_seconds_for_reason as cd

# 1. Semua exit reason NYATA dari data
nyata = collections.Counter()
for l in open("data/trades.jsonl"):
    if not l.strip(): continue
    nyata[str(json.loads(l).get("exit_reason"))] += 1

print("=== EXIT REASON NYATA (%d unik) ===" % len(nyata))
stop_k, nonstop_k = [], []
for reason, n in nyata.most_common():
    c = cd(reason)
    tag = "COOLDOWN-STOP" if c >= 7200 else ("cooldown" if c > 0 else "NOL")
    (stop_k if c >= 7200 else nonstop_k).append(reason)
    print("  %-30s n=%-3d -> %7.0f s  [%s]" % (reason[:30], n, c, tag))

# 2. Seluruh konstanta kanonik dari exit_layers.py
print("\n=== KONSTANTA KANONIK exit_layers.py ===")
kode = {}
try:
    import importlib.util
    spec = importlib.util.spec_from_file_location("el", os.path.join(REPO, "core/execution/exit_layers.py"))
    el = importlib.util.module_from_spec(spec); spec.loader.exec_module(el)
    for k in dir(el):
        v = getattr(el, k)
        if k.isupper() and isinstance(v, str):
            kode[k] = v
except Exception as e:
    print("  (gagal muat modul:", type(e).__name__, ")")
wajib_stop = ["HARD_STOP_LOSS","INITIAL_STOP","CATASTROPHE_STOP","STOP_LOSS","TIME_STOP",
              "TRAIL_STOP","TREND_STALL_EXIT","ENTRY_QUALITY_ABORT","MAX_HOLD_LOSER"]
gagal = []
for k in wajib_stop:
    c = cd(k)
    ok = c >= 7200
    if not ok: gagal.append(k)
    print("  %-24s -> %7.0f s  %s" % (k, c, "OK" if ok else "<< GAGAL"))
# yang TIDAK boleh dapat cooldown stop
lolos = []
for k in ["TAKE_PROFIT","PROFIT_LOCK","PROFIT_WATCH","TRAILING_STOP","BE_STOP","SPIKE_GIVEBACK"]:
    c = cd(k)
    if c >= 7200: lolos.append(k)
    print("  %-24s -> %7.0f s  %s" % (k, c, "benar(bukan stop)" if c < 7200 else "<< SALAH"))

print("\nRINGKASAN: exit-stop dapat cooldown 7200s:", len(wajib_stop)-len(gagal), "/", len(wajib_stop))
if gagal: print("  GAGAL:", gagal)
if lolos: print("  SALAH-KENA:", lolos)
print("VONIS:", "LULUS" if not gagal and not lolos else "TIDAK LULUS")
