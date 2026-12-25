import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "dashboard" / "static" / "office_life.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node tidak terpasang")

RUNNER = r"""
const vm = require('vm'), fs = require('fs');
const win = {};
const ctx = { window: win, OF: {}, OF_SPOT_SETS: {}, console, Date, Math, ofLog() {}, ofMakeLook() { return {}; }, OF_SKIN: ['#fff', '#fff', '#fff', '#fff'], ofSprite() {}, ofTree() {}, ofBubble() {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const f = (h) => Math.round(h * 60);
const out = {};
for (const [tgl, k] of [['2026-10-09', 'okt'], ['2026-12-21', 'des'], ['2026-06-21', 'jun']]) {
  const j = win.ofJadwalSholat(Date.parse(tgl + 'T05:00:00+07:00')); out[k] = Object.fromEntries(Object.entries(j).map(([n, v]) => [n, f(v)]));
}
out.sets = Object.fromEntries(Object.entries(ctx.OF_SPOT_SETS).map(([n, v]) => [n, v.length]));
out.mushola_g = [...new Set(ctx.OF_SPOT_SETS.mushola.map((s) => s.g))].sort();
console.log(JSON.stringify(out));
"""


def test_jadwal_sholat_sukabumi_dan_titik_berkumpul():
    r = subprocess.run(["node", "-e", RUNNER, str(JS)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout.strip().splitlines()[-1])
    jam = lambda h, m: h * 60 + m                                                       # noqa: E731
    o = d["okt"]                                                                         # 9 Okt: Kemenag Sukabumi sekitar Subuh 04:19, Dzuhur 11:42, Ashar 14:55, Maghrib 17:52, Isya 19:00
    assert jam(4, 8) <= o["subuh"] <= jam(4, 30) and jam(11, 35) <= o["dzuhur"] <= jam(11, 50)
    assert jam(14, 35) <= o["ashar"] <= jam(15, 5) and jam(17, 44) <= o["maghrib"] <= jam(17, 58) and jam(18, 50) <= o["isya"] <= jam(19, 10)
    assert d["des"]["ashar"] > d["okt"]["ashar"] and d["des"]["maghrib"] > d["jun"]["maghrib"]          # musim: Desember senja lebih lambat dari Juni
    assert d["sets"]["mushola"] >= 20 and d["sets"]["warteg"] == 16 and d["sets"]["olahraga"] >= 8 and d["sets"]["santai"] >= 12
    assert d["mushola_g"] == ["L", "P"]                                                  # area laki-laki & perempuan terpisah
