"""
V2 Inspeksi — Auditor memeriksa SISTEM dan PEKERJAAN setiap karyawan (unit LLM) secara berkala (default tiap 3 jam), tanpa LLM,
hanya baca. Menghasilkan laporan (data/brain/inspeksi_terakhir.json), catatan_auditor untuk Ketua, dan peringatan Telegram untuk
temuan KRITIS (dibatasi satu kali per jenis per 6 jam). Tidak mengubah apa pun.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time

log = logging.getLogger("v2_inspeksi")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LAPORAN_PATH = os.path.join(_REPO, "data", "brain", "inspeksi_terakhir.json")
STATE_PATH = os.path.join(_REPO, "data", "brain", "inspeksi_state.json")
UNIT = ("analis_pasar", "analis_konteks", "penantang", "risk_reviewer", "juri", "ketua", "panel_posisi", "auditor")


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _j(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return None


def _jsonl(path, n=100000):
    try:
        return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()][-n:]
    except Exception:                                              # noqa: BLE001
        return []


def _ps(pid: int) -> dict:
    try:
        out = subprocess.run(["ps", "-o", "etime=,rss=,%cpu=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.split()
        return {"etime": out[0], "rss_mb": round(_f(out[1]) / 1024), "cpu": _f(out[2])}
    except Exception:                                              # noqa: BLE001
        return {}


def _bot_pid() -> int | None:
    """PID proses bot. Bila inspeksi berjalan DI DALAM proses bot, bot jelas hidup (pgrep dari dalam bisa gagal/terlambat -> positif palsu)."""
    try:
        main = os.path.abspath(getattr(sys.modules.get("__main__"), "__file__", "") or "")
        if os.path.basename(main) == "main.py" and os.path.dirname(main) == _REPO:
            return os.getpid()
    except Exception:                                              # noqa: BLE001
        pass
    for pola in ("JarvistradingBybit/main.py", "main.py"):
        try:
            out = subprocess.run(["/usr/bin/pgrep", "-f", pola], capture_output=True, text=True, timeout=5).stdout.split()
            for x in out:
                try:
                    if os.path.realpath(f"/proc/{x}/cwd") == _REPO or pola.startswith("Jarvis"):
                        return int(x)
                except OSError:
                    if pola.startswith("Jarvis"):
                        return int(x)
        except Exception:                                          # noqa: BLE001
            continue
    return None


def inspeksi(repo: str | None = None, kpi: dict | None = None, now: float | None = None, env: dict | None = None,
             cek_proses: bool = True) -> dict:
    """Periksa sistem. Setiap temuan: {id, tingkat: kritis|perhatian|info, judul, detail, saran}."""
    repo = repo or _REPO
    env = env if env is not None else os.environ
    now = now or time.time()
    D = os.path.join(repo, "data")
    F: list[dict] = []

    def add(id_, tingkat, judul, detail="", saran=""):
        F.append({"id": id_, "tingkat": tingkat, "judul": judul, "detail": detail, "saran": saran})

    # 1. akuntansi: dompet vs catatan trade vs kas
    T = _jsonl(os.path.join(D, "trades.jsonl"))
    # 21 Okt 2026: dompet PAPER hanya dibandingkan dengan trade paper. Trade live (akun Bybit) dicocokkan dengan angka Bybit oleh
    # core/exchange/bybit_rekonsiliasi (riwayat/ledger/audit harian) — dulu trade live memicu selisih palsu tiap inspeksi.
    T = [t for t in T if str(t.get("trading_mode") or "paper").strip().lower() != "live"]
    W = _j(os.path.join(D, "paper_wallet_state.json")) or {}
    P = _j(os.path.join(D, "paper_positions.json"))
    P = list(P.values()) if isinstance(P, dict) else list(P or [])
    if T and W:
        # JALAN TENGAH (8 Okt 2026): riwayat trade dipertahankan utuh sebagai pelajaran, tetapi akuntansi dompet dibandingkan hanya dengan trade
        # SEJAK baseline reset (data/paper_baseline.json). Riwayat sebelum baseline dilaporkan terpisah sebagai info, bukan selisih.
        t0 = 0.0
        try:
            t0 = _f((_j(os.path.join(D, "paper_baseline.json")) or {}).get("ts"))
        except Exception:                                          # noqa: BLE001
            t0 = 0.0
        T_all = T
        if t0 > 0:
            T = [t for t in T_all if _f(t.get("closed_at")) <= 0 or _f(t.get("closed_at")) >= t0]
            lama = [t for t in T_all if t not in T]
            if lama:
                add("riwayat_pra_baseline", "info", f"Riwayat sebelum baseline: {len(lama)} trade, total {sum(_f(t.get('pnl_quote')) for t in lama):+.2f} USDT",
                    "Dipertahankan sebagai pelajaran bot; tidak dihitung dalam PnL/dompet sejak reset.", "")
        s_trades = sum(_f(t.get("pnl_quote")) for t in T)
        sel = _f(W.get("realized_pnl")) - s_trades
        if abs(sel) > 0.5:
            add("akuntansi_realized", "kritis" if abs(sel) > 3 else "perhatian", f"Dompet vs catatan trade tidak cocok: selisih {sel:+.2f} USDT",
                f"realized_pnl dompet {_f(W.get('realized_pnl')):.2f} vs jumlah pnl_quote di trades.jsonl {s_trades:.2f} ({len(T)} trade{' sejak baseline' if t0 > 0 else ''})",
                "Periksa pencatatan PnL saat posisi ditutup (dasar hitung bersih mesin vs hitung ulang fee-saja) dan koreksi catatan.")
        inv = sum(_f(p.get("entry_price")) * _f(p.get("qty")) for p in P)
        kas_hit = _f(W.get("starting_balance"), 10000.0) + _f(W.get("realized_pnl")) - inv
        if abs(kas_hit - _f(W.get("cash_quote"))) > 1.0:
            add("akuntansi_kas", "perhatian", f"Kas dompet tidak cocok dengan hitungan: {_f(W.get('cash_quote')):.2f} vs {kas_hit:.2f}",
                "kas = modal awal + realized − modal posisi terbuka", "Periksa mutasi kas/posisi terakhir.")
    # 2. posisi: kapasitas, umur, stop
    if P:
        eq = _f(W.get("starting_balance"), 10000.0) + _f(W.get("realized_pnl"))
        used = sum(_f(p.get("entry_price")) * _f(p.get("qty")) for p in P)
        cap = _f((env or {}).get("PORTFOLIO_USAGE_CAP", 0.9), 0.9)
        if eq > 0 and used / eq > cap + 0.02:
            add("kapasitas_lewat", "perhatian", f"Modal terpakai {used / eq * 100:.0f}% melampaui batas {cap * 100:.0f}%", f"{len(P)} posisi, biaya {used:,.0f} USDT")
        tua = [p for p in P if (now - _f(p.get("opened_at"), now)) > 8 * 3600]
        if tua:
            add("posisi_tua", "info", f"{len(tua)} posisi terbuka > 8 jam", ", ".join(f"{p.get('pair')} {int((now - _f(p.get('opened_at'), now)) / 3600)}j" for p in tua[:6]),
                "Pastikan setiap posisi lama punya alasan tahan yang masih valid.")
        tanpa_sl = [p.get("pair") for p in P if not _f(p.get("stop_loss"))]
        if tanpa_sl:
            add("tanpa_sl", "kritis", f"Posisi tanpa stop-loss: {', '.join(map(str, tanpa_sl))}", "", "Segera periksa; semua posisi wajib punya SL.")
    # 3. kesegaran keluaran orkestra
    runs = _jsonl(os.path.join(D, "brain", "v2_runs.jsonl"), 300)
    entry_runs = [r for r in runs if r.get("jalur", "entry") == "entry"]
    hold_runs = [r for r in runs if r.get("jalur") == "hold"]
    if hold_runs and P and now - _f(hold_runs[-1].get("ts")) > 900:
        add("hold_macet", "kritis", f"Jalur HOLD tidak berjalan {int((now - _f(hold_runs[-1]['ts'])) / 60)} menit", f"ada {len(P)} posisi terbuka", "Periksa worker hold/log ORCH_WORKER.")
    if entry_runs:
        umur = now - _f(entry_runs[-1].get("ts"))
        kapasitas_penuh = len(P) >= int(_f((env or {}).get("MAX_OPEN_POSITIONS", 8), 8))
        if umur > 3600 and not kapasitas_penuh:
            add("entry_macet", "perhatian", f"Siklus entry terakhir {int(umur / 60)} menit lalu", "kapasitas belum penuh", "Periksa penjadwal entry dan log.")
        dur = [r["pipeline_ms"] / 1000 for r in entry_runs[-6:] if r.get("pipeline_ms")]
        if dur and sum(dur) / len(dur) > 240:
            add("pipeline_lambat", "perhatian", f"Siklus entry rata-rata {sum(dur) / len(dur):.0f} dtk", f"6 terakhir: {[round(x) for x in dur]}", "Periksa kuorum/timeout model atau beban cloud.")
    # 4. pekerjaan karyawan (unit LLM)
    kpi = kpi if kpi is not None else {}
    rapor: dict[str, dict] = {}
    for st_, u in kpi.items():
        if st_ not in UNIT or (u.get("calls") or 0) < 10:
            continue
        ok = u.get("ok_pct")
        rapor[st_] = {"ok_pct": ok, "p50_s": u.get("p50_s"), "cancel_pct": u.get("cancel_pct"), "skill_rho": u.get("skill_rho")}
        if ok is not None and ok < 70:
            add(f"unit_valid_{st_}", "perhatian", f"Unit {st_}: hanya {ok}% jawaban valid", "model yang sering gagal: " + ", ".join(
                f"{m['model']} {m['ok_pct']}%" for m in u.get("models", []) if m.get("ok_pct") is not None and m["ok_pct"] < 70) or "-",
                "Ganti/atur ulang model atau naikkan timeout/token.")
        if (u.get("cancel_pct") or 0) >= 25:
            add(f"unit_batal_{st_}", "info", f"Unit {st_}: {u['cancel_pct']}% panggilan dibatalkan kuorum", "model lambat tidak ikut berkontribusi", "Naikkan grace atau ganti model lambat.")
        if u.get("skill_rho") is not None and u["skill_rho"] < -0.2:
            add(f"unit_skill_{st_}", "info", f"Unit {st_}: skor berlawanan arah dengan hasil (ρ={u['skill_rho']})", "korelasi skor vs return 4 jam negatif",
                "Tinjau prompt/peran unit; bobot suaranya sebaiknya diturunkan.")
    # 5. sumber daya & sistem
    try:
        st_disk = os.statvfs(repo)
        bebas = st_disk.f_bavail * st_disk.f_frsize / 1e9
        if bebas < 10:
            add("disk", "kritis" if bebas < 3 else "perhatian", f"Disk bebas {bebas:.1f} GB", "", "Bersihkan log/data lama.")
    except Exception:                                              # noqa: BLE001
        pass
    if cek_proses:
        pid = _bot_pid()
        if pid is None:
            add("bot_mati", "kritis", "Proses bot tidak ditemukan", "", "Periksa launchd/supervisor.")
        else:
            ps = _ps(pid)
            S = _j(STATE_PATH) or {}
            rss = ps.get("rss_mb")
            if rss:
                prev = S.get("rss")
                if prev and rss - prev["mb"] > 150 and now - prev["ts"] < 12 * 3600:
                    add("memori_naik", "perhatian", f"Memori bot naik {rss - prev['mb']} MB dalam {int((now - prev['ts']) / 3600)} jam (sekarang {rss} MB)", "", "Pantau kebocoran memori; restart terjadwal bila terus naik.")
                if not prev or now - prev["ts"] > 6 * 3600:
                    S["rss"] = {"mb": rss, "ts": now}
                    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
                    try:
                        json.dump(S, open(STATE_PATH, "w"))
                    except OSError:
                        pass
        try:
            import urllib.request
            urllib.request.urlopen("http://127.0.0.1:8600/", timeout=4).read(1)
        except Exception:                                          # noqa: BLE001
            add("dashboard_mati", "perhatian", "Dashboard :8600 tidak menjawab", "", "Periksa server dashboard.")
        try:
            out = subprocess.run(["pgrep", "-fl", "caffeinate"], capture_output=True, text=True, timeout=5).stdout
            if not any("-w" in l and "grep" not in l for l in out.splitlines()):
                add("anti_tidur", "info", "Mac belum dicegah tidur oleh proses khusus (caffeinate)", "", "Jalankan caffeinate -i -s -w <PID bot>.")
        except Exception:                                          # noqa: BLE001
            pass
    # 6. galat di log
    try:
        import glob
        berkas = sorted(glob.glob(os.path.join(repo, "logs", "trading_bot.log*")), key=os.path.getmtime)[-3:]
        pola: dict[str, int] = {}
        for fp in berkas:
            if os.path.getmtime(fp) < now - 3 * 3600:
                continue
            for ln in open(fp, encoding="utf-8", errors="replace"):
                if ("| ERROR" in ln or "Traceback" in ln or "CRITICAL" in ln) and "websocket" not in ln:
                    k = ln.split("|", 3)[-1].strip()[:70]
                    pola[k] = pola.get(k, 0) + 1
        if pola:
            teratas = sorted(pola.items(), key=lambda x: -x[1])[:3]
            add("galat_log", "perhatian", f"{sum(pola.values())} galat (selain websocket) dalam log 3 jam terakhir", "; ".join(f"{k} ×{v}" for k, v in teratas), "Periksa log.")
    except Exception:                                              # noqa: BLE001
        pass
    urut = {"kritis": 0, "perhatian": 1, "info": 2}
    F.sort(key=lambda x: urut[x["tingkat"]])
    ringkas = f"{sum(1 for x in F if x['tingkat'] == 'kritis')} kritis, {sum(1 for x in F if x['tingkat'] == 'perhatian')} perhatian, {sum(1 for x in F if x['tingkat'] == 'info')} info"
    return {"ts": now, "temuan": F, "rapor_unit": rapor, "ringkas": ringkas, "status": "KRITIS" if any(x["tingkat"] == "kritis" for x in F) else
            ("PERHATIAN" if any(x["tingkat"] == "perhatian" for x in F) else "SEHAT")}


def jalankan(kpi: dict | None = None, kirim_telegram: bool = True) -> dict:
    """Jalankan inspeksi, simpan laporan, catat ke catatan_auditor, dan kirim peringatan Telegram untuk temuan kritis."""
    if kpi is None:
        try:
            from core.brain import v2_office as vo
            kpi = vo.kpi_unit(86400)
        except Exception:                                          # noqa: BLE001
            kpi = {}
    lap = inspeksi(kpi=kpi)
    try:
        os.makedirs(os.path.dirname(LAPORAN_PATH), exist_ok=True)
        json.dump(lap, open(LAPORAN_PATH, "w", encoding="utf-8"), ensure_ascii=False)
    except OSError:
        pass
    try:
        from core.brain import v2_auditor as va
        jam = int(lap["ts"] // 10800)
        notes = [{"jenis": "inspeksi", "tingkat": "perhatian" if x["tingkat"] in ("kritis", "perhatian") else "info", "kunci": f"insp|{x['id']}|{jam}",
                  "catatan": f"[INSPEKSI {x['tingkat'].upper()}] {x['judul']}" + (f" — {x['detail']}" if x["detail"] else "") + (f" Saran: {x['saran']}" if x["saran"] else "")}
                 for x in lap["temuan"] if x["tingkat"] != "info"][:6]
        if notes:
            va.simpan(f"inspeksi{int(lap['ts'])}", lap["ts"], "audit", notes)
    except Exception:                                              # noqa: BLE001
        log.debug("[INSPEKSI] catat gagal", exc_info=True)
    if kirim_telegram:
        try:
            S = _j(STATE_PATH) or {}
            terkirim = S.get("telegram", {})
            now = lap["ts"]
            baru = [x for x in lap["temuan"] if x["tingkat"] == "kritis" and now - terkirim.get(x["id"], 0) > 6 * 3600]
            if baru:
                from core.ops.telegram_notifier import send_telegram_message
                send_telegram_message("🩺 <b>Inspeksi Auditor — temuan KRITIS</b>\n" + "\n".join(f"• {x['judul']}" + (f" ({x['detail']})" if x["detail"] else "") for x in baru[:5]))
                for x in baru:
                    terkirim[x["id"]] = now
                S["telegram"] = terkirim
                json.dump(S, open(STATE_PATH, "w"))
        except Exception:                                          # noqa: BLE001
            log.debug("[INSPEKSI] telegram gagal", exc_info=True)
    return lap


def baca() -> dict:
    return _j(LAPORAN_PATH) or {}
