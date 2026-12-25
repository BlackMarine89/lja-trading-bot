"""
V2 Memory — ingatan tim orkestra: setiap keputusan (ENTRY / HOLD / EXIT, termasuk veto dan penolakan)
disimpan per pair, supaya siklus berikutnya bisa MEMBANDINGKAN dengan keputusan sebelumnya.

Mengapa ada (6 Okt 2026): LLM tidak punya ingatan; tiap panggilan mulai dari nol. Tanpa catatan ini tim
bisa menilai pair yang sama berulang kali tanpa tahu apa yang diputuskan 10 menit atau 3 jam lalu, kenapa,
dan apa yang terjadi pada harga sesudahnya (plin-plan tanpa alasan baru, atau mengulang kesalahan).

Penyimpanan: SQLite (data/brain/v2_memory.db) — dapat dikueri per pair/fungsi/waktu, aman untuk satu penulis
(thread worker) dan banyak pembaca (dashboard). Satu-satunya sumber kebenaran ada di Mac.

Tiga fungsi orkestra:
  entry : menilai kandidat baru   -> aksi ENTRY | SKIP (tidak dipilih) | VETO | DIBUANG_AUDIT
  hold  : meninjau posisi terbuka -> aksi HOLD
  exit  : menutup posisi          -> aksi EXIT
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time

log = logging.getLogger("v2_memory")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.path.join(_REPO, "data", "brain", "v2_memory.db")
_lock = threading.Lock()
_inited: set[str] = set()

FUNGSI = ("entry", "hold", "exit")


def _conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    if DB_PATH not in _inited:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("""CREATE TABLE IF NOT EXISTS keputusan(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, run_id TEXT, fungsi TEXT NOT NULL,
            pair TEXT NOT NULL, aksi TEXT NOT NULL, keyakinan REAL, harga REAL, alasan TEXT, panel TEXT)""")
        c.execute("CREATE INDEX IF NOT EXISTS ix_pair_ts ON keputusan(pair, ts DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_fungsi_ts ON keputusan(fungsi, ts DESC)")
        c.commit()
        _inited.add(DB_PATH)
    return c


def catat(run_id: str, ts: float, rows: list[dict]) -> int:
    """Simpan keputusan satu siklus. rows: {fungsi, pair, aksi, keyakinan?, harga?, alasan?, panel?}. Tidak melempar."""
    if not rows:
        return 0
    try:
        with _lock:
            c = _conn()
            try:
                c.executemany(
                    "INSERT INTO keputusan(ts,run_id,fungsi,pair,aksi,keyakinan,harga,alasan,panel) VALUES(?,?,?,?,?,?,?,?,?)",
                    [(ts, run_id, r["fungsi"], str(r["pair"]), r["aksi"], r.get("keyakinan"), r.get("harga"),
                      (str(r.get("alasan") or "")[:600]) or None,
                      json.dumps(r.get("panel"), ensure_ascii=False, default=str) if r.get("panel") else None)
                     for r in rows])
                c.commit()
            finally:
                c.close()
        return len(rows)
    except Exception:  # noqa: BLE001
        log.debug("[V2_MEMORY] catat gagal", exc_info=True)
        return 0


def riwayat(pair: str, limit: int = 4, fungsi: str | None = None, sebelum: float | None = None) -> list[dict]:
    """Keputusan terakhir untuk satu pair (terbaru dulu)."""
    try:
        c = _conn()
        try:
            q = "SELECT * FROM keputusan WHERE pair=?"
            a: list = [pair]
            if fungsi:
                q += " AND fungsi=?"
                a.append(fungsi)
            if sebelum is not None:
                q += " AND ts<?"
                a.append(sebelum)
            q += " ORDER BY ts DESC, id DESC LIMIT ?"
            a.append(limit)
            rows = [dict(r) for r in c.execute(q, a).fetchall()]
        finally:
            c.close()
        for r in rows:
            r["panel"] = json.loads(r["panel"]) if r.get("panel") else None
        return rows
    except Exception:  # noqa: BLE001
        return []


def _umur(ts: float, sekarang: float) -> str:
    d = max(0.0, sekarang - ts)
    if d < 90:
        return "baru saja"
    if d < 5400:
        return f"{int(d // 60)} mnt lalu"
    if d < 172800:
        return f"{d / 3600:.1f} jam lalu"
    return f"{d / 86400:.1f} hari lalu"


def konteks_prompt(pairs: list[str], harga_sekarang: dict, posisi: list[dict] | None = None,
                   per_pair: int = 3, sekarang: float | None = None) -> str:
    """Teks untuk prompt Ketua: apa yang diputuskan sebelumnya untuk pair/posisi ini, dan apa yang terjadi pada harga.

    Hanya fakta tercatat: aksi, umur, alasan singkat, harga saat itu vs sekarang. Instruksi: boleh berubah pikiran
    asalkan ada alasan BARU (bukan sekadar mengulang atau membalik tanpa sebab).
    """
    sekarang = sekarang or time.time()
    baris: list[str] = []

    def satu(pair: str, judul: str) -> None:
        rs = riwayat(pair, limit=per_pair)
        if not rs:
            return
        now_p = harga_sekarang.get(pair)
        out = []
        for r in rs:
            gerak = ""
            if r.get("harga") and now_p:
                gerak = f", harga {r['harga']:.6g}→{now_p:.6g} ({(now_p / r['harga'] - 1) * 100:+.2f}%)"
            out.append(f"{r['fungsi']}/{r['aksi']} {_umur(r['ts'], sekarang)}{gerak}: {str(r.get('alasan') or '')[:110]}")
        baris.append(f"- {judul} {pair}: " + " | ".join(out))

    for p in posisi or []:
        satu(str(p.get("pair")), "POSISI")
    for pair in pairs:
        if not posisi or pair not in {str(p.get("pair")) for p in posisi}:
            satu(pair, "KANDIDAT")
    if not baris:
        return ""
    return ("\nRIWAYAT KEPUTUSAN TIM SEBELUMNYA (ingatan; bandingkan dengan keadaan sekarang): \n" + "\n".join(baris[:14]) +
            "\nBoleh berubah pikiran, tetapi sebut ALASAN BARU (apa yang berubah sejak keputusan terakhir); "
            "jangan membalik keputusan tanpa sebab dan jangan mengulang alasan yang sudah terbukti keliru.\n")


def ringkas(limit: int = 40) -> dict:
    """Untuk dashboard: hitungan per fungsi/aksi, keputusan terbaru, dan pair yang sering berubah keputusan."""
    try:
        c = _conn()
        try:
            total = c.execute("SELECT COUNT(*) n FROM keputusan").fetchone()["n"]
            per = {f"{r['fungsi']}/{r['aksi']}": r["n"] for r in c.execute(
                "SELECT fungsi, aksi, COUNT(*) n FROM keputusan GROUP BY fungsi, aksi").fetchall()}
            terbaru = [dict(r) for r in c.execute(
                "SELECT ts, run_id, fungsi, pair, aksi, keyakinan, harga, alasan FROM keputusan "
                "ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()]
            pairs = c.execute("SELECT COUNT(DISTINCT pair) n FROM keputusan").fetchone()["n"]
            runs = c.execute("SELECT COUNT(DISTINCT run_id) n FROM keputusan").fetchone()["n"]
            t0 = c.execute("SELECT MIN(ts) m FROM keputusan").fetchone()["m"]
        finally:
            c.close()
        return {"total": total, "per": per, "terbaru": terbaru, "pair_unik": pairs, "siklus": runs, "sejak": t0}
    except Exception:  # noqa: BLE001
        return {"total": 0, "per": {}, "terbaru": [], "pair_unik": 0, "siklus": 0, "sejak": None}
