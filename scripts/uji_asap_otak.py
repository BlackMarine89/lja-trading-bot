#!/usr/bin/env python3
"""
Uji asap lapisan otak — jalur penuh, tanpa menjalankan bot.

    python3 scripts/uji_asap_otak.py

KENAPA SKRIP TERPISAH, BUKAN CUKUP UNIT TEST
════════════════════════════════════════════════════════════════════════
Unit test memverifikasi tiap bagian dengan tetangganya dipalsukan. Yang
tidak bisa dijawabnya: apakah bagian-bagian itu benar-benar tersambung di
kode NYATA, dengan config NYATA, dan berkas NYATA.

Cacat integrasi adalah yang paling mahal di proyek ini — bendera
peluncuran bot yang "berhasil" tapi tidak pernah menjalankan bot, gerbang
stochastic yang menolak tanpa jejak, `asym_initial_sl` yang ditulis tapi
tidak pernah dibaca. Semuanya lolos unit test.

Skrip ini menjalankan keputusan palsu melewati SELURUH rantai —
router, source, contract, guardrails, sizing — lalu memeriksa hasil
akhirnya masuk akal.

Tidak menyentuh bot yang sedang berjalan: memakai berkas sementara dan
mengembalikan config ke semula setelah selesai.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _REPO)

OK, GAGAL = "  [OK]  ", "  [X]   "
_masalah: list[str] = []


def cek(nama: str, kondisi: bool, detail: str = "") -> bool:
    print((OK if kondisi else GAGAL) + nama + (f"  — {detail}" if detail else ""))
    if not kondisi:
        _masalah.append(f"{nama}: {detail}" if detail else nama)
    return kondisi


def _dec(pair, cid, **kw):
    d = {"action": "enter", "pair": pair, "candidate_id": cid,
         "confidence": 0.7, "decided_at": time.time(),
         "stop_pct": 0.03, "target_pct": 0.06}
    d.update(kw)
    return d


def main() -> int:
    import config
    from core.brain import contract as C
    from core.brain import gate as GATE
    from core.brain import guardrails as G
    from core.brain import router as R
    from core.brain import shadow as SH
    from core.brain import sizing as SZ
    from core.brain import source as SRC

    print("=" * 64)
    print("  UJI ASAP LAPISAN OTAK")
    print("=" * 64)

    tmp = tempfile.mkdtemp(prefix="uji_otak_")
    dec_path = os.path.join(tmp, "dec.jsonl")
    simpan = {
        "auth": getattr(config, "BRAIN_AUTHORITY", "rule"),
        "src_dec": SRC._DECISIONS, "src_use": SRC._DIPAKAI,
        "r_dec": R._DECISIONS, "sh": SH._PATH, "cache": dict(SRC._cache),
    }
    SRC._DECISIONS = R._DECISIONS = dec_path
    SRC._DIPAKAI = os.path.join(tmp, "used.json")
    SH._PATH = os.path.join(tmp, "shadow.jsonl")
    SRC._cache = {"mtime": 0.0, "rows": []}
    open(dec_path, "w").close()

    def tulis(*recs):
        with open(dec_path, "a", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")
        os.utime(dec_path, None)
        SRC._cache = {"mtime": 0.0, "rows": []}

    def periksa(**kw):
        d = dict(pair="ZRO/USDT", ekuitas=10000.0, eksposur_terpakai=0.0,
                 jumlah_posisi=0, pair_sudah_dipegang=False)
        d.update(kw)
        return GATE.periksa(**d)

    try:
        # ── 1. batas terbaca dan masuk akal ──────────────────────────
        print("\n1. Batas pagar\n" + "-" * 64)
        b = G.ringkas_batas()
        cek("maks_size_pct <= langit-langit",
            b["maks_size_pct"] <= b["langit_langit_mutlak"]["size_pct"],
            f"{b['maks_size_pct']} vs {b['langit_langit_mutlak']['size_pct']}")
        cek("eksposur penuh <= 95%",
            b["maks_posisi"] * b["maks_size_pct"] <= 0.95,
            f"{b['maks_posisi']} x {b['maks_size_pct']:.0%} = "
            f"{b['maks_posisi'] * b['maks_size_pct']:.0%}")

        # ── 2. mode rule tidak mengubah apa pun ──────────────────────
        print("\n2. Mode 'rule' — perilaku lama utuh\n" + "-" * 64)
        config.BRAIN_AUTHORITY = "rule"
        z = periksa()
        cek("mengizinkan", z.boleh, z.alasan)
        cek("TIDAK menyentuh sizing", z.size_pct == 0.0, f"size_pct={z.size_pct}")

        # ── 3. mode hermes tanpa keputusan ───────────────────────────
        print("\n3. Mode 'hermes' — tanpa keputusan\n" + "-" * 64)
        config.BRAIN_AUTHORITY = "hermes"
        z = periksa()
        cek("menolak (fail-closed)", not z.boleh, z.alasan)

        # ── 4. keputusan sah menembus seluruh rantai ─────────────────
        print("\n4. Keputusan sah — rantai penuh\n" + "-" * 64)
        tulis(_dec("ZRO/USDT", "smoke-1"))
        z = periksa()
        cek("diizinkan", z.boleh, z.alasan)
        cek("size_pct dari pagar", 0 < z.size_pct <= b["maks_size_pct"],
            f"{z.size_pct}")
        cek("target/stop ikut terbawa",
            z.target_pct == 0.06 and z.stop_pct == 0.03,
            f"t={z.target_pct} s={z.stop_pct}")

        h = SZ.terapkan(qty_lokal=100.0, size_pct=z.size_pct,
                        ekuitas=10000.0, harga=10.0)
        cek("sizing menghasilkan qty > 0", h.qty > 0, h.alasan)
        cek("qty tidak melebihi lokal", h.qty <= 100.0,
            f"{h.qty:.4f} vs 100")

        # ── 5. usulan ekstrem dijepit ────────────────────────────────
        print("\n5. Usulan ekstrem\n" + "-" * 64)
        tulis(_dec("ETH/USDT", "smoke-2", size_pct=0.95))
        z2 = periksa(pair="ETH/USDT")
        cek("tetap diizinkan (dijepit, bukan ditolak)", z2.boleh, z2.alasan)
        cek("dijepit ke batas", z2.size_pct <= b["maks_size_pct"],
            f"0.95 -> {z2.size_pct}")
        cek("penjepitan tercatat", bool(z2.dijepit), str(z2.dijepit))

        # ── 6. keputusan cacat ditolak kontraknya ────────────────────
        print("\n6. Keputusan cacat\n" + "-" * 64)
        for nama, kw in [("stop ngawur", {"stop_pct": 99}),
                         ("R:R <= 1", {"target_pct": 0.01, "stop_pct": 0.03}),
                         ("NaN", {"stop_pct": float("nan")})]:
            try:
                C.parse(_dec("X/USDT", "bad", **kw))
                cek(f"{nama} ditolak", False, "malah diterima")
            except C.Tolak as e:
                cek(f"{nama} ditolak", True, str(e)[:44])

        # ── 7. batas keras menolak ───────────────────────────────────
        print("\n7. Batas keras\n" + "-" * 64)
        tulis(_dec("SOL/USDT", "smoke-3"))
        cek("eksposur penuh -> tolak",
            not periksa(pair="SOL/USDT", eksposur_terpakai=9500.0).boleh)
        cek("posisi penuh -> tolak",
            not periksa(pair="SOL/USDT", jumlah_posisi=99).boleh)
        cek("rugi harian -> tolak",
            not periksa(pair="SOL/USDT", rugi_hari_ini=-9000.0).boleh)

        # ── 8. otak diam ─────────────────────────────────────────────
        print("\n8. Otak diam\n" + "-" * 64)
        os.utime(dec_path, (time.time() - 99999, time.time() - 99999))
        SRC._cache = {"mtime": 0.0, "rows": []}
        cek("entry berhenti", not periksa().boleh)
        cek("exit TETAP dikelola", R.boleh_kelola_exit() is True)

        # ── 9. bayangan tercatat ─────────────────────────────────────
        print("\n9. Pencatatan bayangan\n" + "-" * 64)
        ada = os.path.isfile(SH._PATH) and os.path.getsize(SH._PATH) > 0
        cek("berkas bayangan terisi", ada, SH._PATH)
        if ada:
            baris = [json.loads(x) for x in
                     open(SH._PATH, encoding="utf-8").read().splitlines() if x.strip()]
            cek("field yang_terjadi terisi",
                all(r.get("yang_terjadi") for r in baris),
                f"{len(baris)} baris")

        # ── 10. main.py benar-benar memanggil gerbang ────────────────
        print("\n10. Terpasang di main.py\n" + "-" * 64)
        src_main = open(os.path.join(_REPO, "main.py"), encoding="utf-8").read()
        cek("gerbang dipanggil", "_brain_gate.periksa(" in src_main)
        cek("sizing diterapkan", "_brain_sizing.terapkan(" in src_main)
        cek("id ditandai setelah posisi dibuka", "tandai_dipakai(" in src_main)
        i_gate = src_main.find("_brain_gate.periksa(")
        i_size = src_main.find("_brain_sizing.terapkan(")
        cek("gerbang mendahului sizing", 0 < i_gate < i_size,
            f"gate@{i_gate} size@{i_size}")

    finally:
        config.BRAIN_AUTHORITY = simpan["auth"]
        SRC._DECISIONS, SRC._DIPAKAI = simpan["src_dec"], simpan["src_use"]
        R._DECISIONS, SH._PATH = simpan["r_dec"], simpan["sh"]
        SRC._cache = simpan["cache"]
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 64)
    if _masalah:
        print(f"  {len(_masalah)} MASALAH:")
        for i, m in enumerate(_masalah, 1):
            print(f"   {i}. {m}")
        print("=" * 64)
        return 1
    print("  SEMUA LOLOS — rantai otak tersambung utuh.")
    print(f"  BRAIN_AUTHORITY saat ini: {getattr(config, 'BRAIN_AUTHORITY', '?')}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
