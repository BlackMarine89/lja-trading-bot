"""
Permukaan API untuk Hermes (asisten LLM di Telegram) — 2026-09-16.

MODEL KEAMANAN (dibaca sebelum mengubah apa pun di file ini)
────────────────────────────────────────────────────────────────────────
Hermes berjalan di VPS milik pihak lain. Karena itu batas akses ditegakkan
oleh KODE, bukan oleh konfigurasi — salah setel .env di kemudian hari tidak
boleh membuka lebih banyak dari yang dimaksud.

Tiga lapis:

  1. Gerbang asal (dashboard/server.py). Permintaan dari LUAR localhost
     hanya boleh menyentuh prefiks /api/hermes/. Seluruh dashboard lain
     tetap localhost-only, apa pun isi .env.

  2. Token terpisah. HERMES_API_TOKEN berbeda dari DASHBOARD_OPS_TOKEN.
     Token Hermes TIDAK PERNAH diterima oleh /api/trigger/* — jadi secara
     struktural ia tidak bisa menyentuh order, config, atau start/stop.

  3. Allowlist endpoint. Hanya rute yang terdaftar di _ROUTES di bawah ini
     yang ada. Tidak ada rute dinamis, tidak ada proxy ke endpoint lain,
     tidak ada pembacaan file berdasarkan parameter permintaan.

YANG TIDAK BOLEH DITAMBAHKAN KE FILE INI
  • apa pun yang menulis ke state trading (order, posisi, config, .env)
  • eksekusi kode/skrip yang isinya datang dari permintaan
  • pembacaan path yang berasal dari parameter permintaan (path traversal)
  • kredensial dalam bentuk apa pun di respons

Usulan hipotesis (POST /api/hermes/hypothesis) menerima SPESIFIKASI
DEKLARATIF, bukan kode: nama fitur dari daftar tetap, operator dari daftar
tetap, ambang berupa angka. Bot yang menjalankan validasinya. Hermes tidak
pernah menentukan apa yang benar — ia hanya mengusulkan apa yang diuji.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Callable

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PREFIX = "/api/hermes/"

# Batas laju sederhana per-token (permintaan per menit).
_RATE_WINDOW_S = 60.0
_RATE_MAX = int(os.getenv("HERMES_API_RATE_PER_MIN", "30") or 30)
_hits: list[float] = []


def _p(*parts: str) -> str:
    return os.path.join(_REPO, *parts)


def _load(path: str, default: Any = None) -> Any:
    try:
        with open(_p(*path.split("/"))) as fh:
            return json.load(fh)
    except Exception:
        return default


def token_ok(header_value: str | None) -> bool:
    """Token Hermes. Kosong = permukaan Hermes MATI (default aman)."""
    expected = str(os.getenv("HERMES_API_TOKEN", "") or "").strip()
    if not expected:
        return False
    got = str(header_value or "").strip()
    # perbandingan waktu-tetap
    if len(got) != len(expected):
        return False
    diff = 0
    for a, b in zip(got, expected):
        diff |= ord(a) ^ ord(b)
    return diff == 0


def rate_ok() -> bool:
    now = time.time()
    _hits[:] = [t for t in _hits if now - t < _RATE_WINDOW_S]
    if len(_hits) >= _RATE_MAX:
        return False
    _hits.append(now)
    return True


# ── ringkasan kondisi bot (sekali panggil) ──────────────────────────────
def _brief() -> dict[str, Any]:
    rs = _load("data/live/runtime_state.json", {}) or {}
    st = rs.get("realized_stats") or {}
    wallet = _load("data/paper_wallet_state.json", {}) or {}
    hb = _load("data/live/heartbeat.json", {}) or {}
    cp = (_load("data/live/closed_positions.json", {}) or {}).get("closed_positions") or []

    epoch = 0.0
    try:
        for line in open(_p(".env")):
            if line.startswith("LIVE_PNL_STATS_EPOCH_TS="):
                epoch = float(line.split("=", 1)[1].strip())
                break
    except Exception:
        pass

    post = [p for p in cp if float(p.get("timestamp") or 0) >= epoch]
    pnl = [float(p.get("pnl") or 0) for p in post]
    wins = [x for x in pnl if x > 0]
    losses = [x for x in pnl if x < 0]

    age = time.time() - float(hb.get("updated_at") or 0)
    return {
        "generated_at": int(time.time()),
        "bot": {
            "running": age < 300,
            "heartbeat_age_s": round(age, 1),
            "mode": "paper",
            "cycle": hb.get("cycle"),
        },
        "equity": {
            "equity_quote": round(float(rs.get("equity_quote") or 0), 2),
            "cash_quote": round(float(wallet.get("cash_quote") or 0), 2),
            "starting_balance": round(float(wallet.get("starting_balance") or 0), 2),
        },
        "performance_since_reset": {
            "trades": len(pnl),
            "net_pnl_quote": round(sum(pnl), 2),
            "win_rate_pct": round(len(wins) / len(pnl) * 100, 1) if pnl else None,
            "profit_factor": round(sum(wins) / abs(sum(losses)), 2) if losses else None,
            "avg_win_quote": round(sum(wins) / len(wins), 2) if wins else None,
            "avg_loss_quote": round(sum(losses) / len(losses), 2) if losses else None,
        },
        "stats_reported_by_bot": {
            "total_trades": st.get("total_trades"),
            "total_realized_pnl_quote": st.get("total_realized_pnl_quote"),
            "win_rate": st.get("win_rate"),
        },
        "known_context": {
            "edge_status": "strategi bawaan belum terbukti menguntungkan",
            "leakage_incidents": 3,
            "source_of_truth_pnl": "closed_positions.json + paper_wallet_state.json",
        },
    }


# ── kenapa tidak masuk posisi ───────────────────────────────────────────
def _why_no_entry() -> dict[str, Any]:
    from collections import Counter

    cutoff = time.time() - 24 * 3600
    aborts: Counter = Counter()
    guards: Counter = Counter()
    n = 0
    try:
        path = _p("data", "analytics", "entry_funnel_aborts.jsonl")
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 8_000_000))
            fh.readline()
            for line in fh:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if float(r.get("ts") or r.get("timestamp") or 0) < cutoff:
                    continue
                n += 1
                aborts[str(r.get("abort_class") or r.get("reason") or "unknown")[:60]] += 1
    except Exception:
        pass
    try:
        for line in open(_p("data", "analytics", "entry_guard_blocks.jsonl")):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if float(r.get("ts") or 0) >= cutoff:
                guards[str(r.get("guard") or r.get("reason"))[:60]] += 1
    except Exception:
        pass

    rs = _load("data/live/runtime_state.json", {}) or {}
    return {
        "window": "24 jam terakhir",
        "candidates_aborted": n,
        "abort_reasons": dict(aborts.most_common(10)),
        "guard_blocks": dict(guards.most_common(10)),
        "open_positions": len(rs.get("open_positions") or []),
        "note": (
            "abort_class=entry_guard biasanya berarti gate konfirmasi candle. "
            "Gate itu HIPOTESIS YANG BELUM DIVONIS — jangan simpulkan ia benar "
            "hanya karena ia paling sering menyaring."
        ),
    }


# ── riwayat ringkas untuk analisa ───────────────────────────────────────
def _recent_trades(limit: int = 50) -> dict[str, Any]:
    cp = (_load("data/live/closed_positions.json", {}) or {}).get("closed_positions") or []
    limit = max(1, min(int(limit or 50), 200))
    out = []
    for p in cp[-limit:]:
        out.append({
            "ts": int(float(p.get("timestamp") or 0)),
            "pair": p.get("pair"),
            "pnl_quote": round(float(p.get("pnl") or 0), 2),
            "pnl_pct": round(float(p.get("pnl_pct") or 0), 4),
            "exit_reason": p.get("exit_reason"),
            "hold_seconds": p.get("hold_seconds"),
            "mfe": p.get("mfe"),
            # Di closed_positions.json kuncinya `market_regime`, bukan `regime`
            # (ditemukan Hermes 2026-09-16: ia melaporkan regime=None untuk 50
            # trade terakhir — bug pembacaan saya, bukan data yang hilang).
            # `regime`/`btc_bias` disimpan juga sebagai fallback kalau suatu saat
            # penulis ledger ikut mengisinya.
            "regime": p.get("market_regime") or p.get("regime"),
            "btc_bias": p.get("btc_bias") or p.get("btc_trend"),
            "strategy": p.get("strategy"),
            "final_score": p.get("final_score"),
        })
    return {"count": len(out), "trades": out}


# ── pemantauan perekam tesis (22 Sep 2026) ──────────────────────────────
def _thesis() -> dict[str, Any]:
    """
    Kondisi perekam imbalance orderbook.

    Rute ini sengaja mengirim VONIS, bukan cuma angka. Alasannya konkret:
    tanpa bingkai, angka mentah di sini mudah dibaca berlebihan — dan
    riwayat kolaborasi ini punya 7 kesalahan numerik yang lahir persis
    begitu. Jadi setiap bagian membawa `artinya` sendiri.

    Pertanyaan yang dijawab, berurutan:
      1. Perekamnya HIDUP? (file tumbuh, ada baris baru)
      2. Datanya BERVARIASI? (funding gugur di sini: 19 nilai, 85% baseline)
      3. Sudah CUKUP untuk divonis? (bukan 'ada edge'/'tidak ada' — tiga
         kemungkinan, dan yang ketiga paling sering benar di awal)
    """
    path = _p("data", "analytics", "thesis_features.jsonl")
    out: dict[str, Any] = {
        "generated_at": int(time.time()),
        "tentang": (
            "Perekam imbalance orderbook (bid_vol/ask_vol 10 level teratas). "
            "BUKAN gerbang — nol pengaruh ke keputusan entry. Ia hanya "
            "mengumpulkan data supaya bisa divonis nanti."
        ),
        "funding_sudah_dicabut": {
            "status": "THESIS_GATE_ENABLED=0 sejak 22 Sep 2026",
            "alasan": (
                "Diukur dari 1.016 keputusan nyata: 19 nilai unik, 84,8% "
                "persis di baseline bursa, hanya 4 pair pernah negatif, "
                "0 penolakan seumur hidup. Funding maksimum teramati "
                "+0,010%/8j sedangkan ambangnya +0,050%/8j — mustahil "
                "menolak apa pun."
            ),
            "jangan": (
                "Jangan usulkan menurunkan ambang funding. Di 0,005% ia "
                "mengunci bot ke 4 pair dari 25 dan bot membisu lagi."
            ),
        },
    }

    if not os.path.isfile(path):
        out["perekam"] = {
            "hidup": False,
            "baris": 0,
            "artinya": (
                "File belum ada. Normal kalau bot baru restart dan belum ada "
                "kandidat yang lolos gerbang teknikal. Kalau masih kosong "
                ">6 jam sementara why_no_entry menunjukkan kandidat mengalir, "
                "itu BARU tanda ada yang salah."
            ),
        }
        return out

    rows: list[dict] = []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 4_000_000))
            fh.readline()
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass

    ts = [float(r.get("ts") or 0) for r in rows if r.get("ts")]
    umur = round(time.time() - max(ts), 1) if ts else None
    valid = [r for r in rows if r.get("ob_imbalance") is not None]
    v = [float(r["ob_imbalance"]) for r in valid]

    out["perekam"] = {
        "hidup": bool(umur is not None and umur < 3600),
        "baris": len(rows),
        "baris_terakhir_detik_lalu": umur,
        "punya_orderbook_valid": len(valid),
        "gagal_ambil_orderbook": len(rows) - len(valid),
        "pair_unik": len({r.get("pair") for r in rows}),
        "artinya": (
            "Baris None pada ob_imbalance berarti fetch orderbook GAGAL, "
            "bukan imbalance nol. Jangan pernah perlakukan None sebagai 0."
        ),
    }

    # Satu baris = satu pengamatan per pair per 45 detik (dedupe di perekam).
    out["dedupe"] = {
        "ttl_detik": 45,
        "kenapa": (
            "91,3% evaluasi kandidat adalah pair yang sama dalam <60 detik. "
            "Tanpa dedupe, n akan tampak besar padahal pengamatan "
            "independennya sedikit — pseudo-replikasi. Jadi angka `baris` "
            "di sini SUDAH bersih dan boleh dipakai sebagai n."
        ),
    }

    if len(v) >= 20:
        try:
            import statistics

            q = statistics.quantiles(v, n=10)
            unik = len({round(x, 4) for x in v})
            rentang = q[8] - q[0]
            out["variasi"] = {
                "nilai_unik": unik,
                "p10": round(q[0], 4),
                "median": round(statistics.median(v), 4),
                "p90": round(q[8], 4),
                "pct_tekanan_beli_gt_1_2": round(
                    sum(1 for x in v if x > 1.2) / len(v) * 100, 1),
                "pct_seimbang_0_8_sd_1_2": round(
                    sum(1 for x in v if 0.8 <= x <= 1.2) / len(v) * 100, 1),
                "pct_tekanan_jual_lt_0_8": round(
                    sum(1 for x in v if x < 0.8) / len(v) * 100, 1),
                "vonis_tahap_1": (
                    "DATAR — tidak bisa memisahkan apa pun, sama seperti funding"
                    if (unik < 20 or rentang < 0.1)
                    else "BERVARIASI — layak lanjut ke uji hubungan dengan hasil"
                ),
            }
        except Exception:
            pass
    else:
        out["variasi"] = {
            "vonis_tahap_1": "BELUM CUKUP",
            "butuh_minimal": 20,
            "sekarang": len(v),
            "artinya": "Belum cukup data BUKAN berarti tidak ada edge.",
        }

    out["cara_memvonis"] = {
        "perintah": "python3 scripts/analyze_thesis_features.py",
        "catatan": (
            "Hanya pemilik yang bisa menjalankannya (butuh akses shell). "
            "Skrip itu membedakan TIGA vonis: ada hubungan / tidak ada / "
            "BELUM CUKUP DATA. Yang ketiga paling sering benar di awal dan "
            "paling sering disalahartikan sebagai yang kedua."
        ),
    }
    out["batas_wewenang"] = (
        "Jangan usulkan menjadikan imbalance orderbook sebagai gerbang "
        "sebelum skrip vonis di atas dijalankan dan lolos. Dua gerbang "
        "terakhir dipasang sebelum diukur: stochastic RSI<40 membungkam bot "
        "29 jam, gerbang funding nol fungsi dari 1.016 keputusan."
    )
    return out


def _hasil_saya(limit: int = 60) -> dict[str, Any]:
    """
    Hasil dari keputusan HERMES SENDIRI — bukan jalur utama.

    KENAPA ENDPOINT INI TERPISAH DARI `recent_trades`
    ════════════════════════════════════════════════════════════════════
    `recent_trades` mengembalikan `closed_positions.json`, yaitu trade
    JALUR UTAMA (strategy=ASYM_GUARD). Kalau Hermes memakainya sebagai
    umpan balik, ia belajar dari keputusan yang BUKAN miliknya.

    Itu lebih buruk daripada tidak belajar: ia akan menyesuaikan diri
    terhadap sebab-akibat yang tidak pernah ia timbulkan, dan hasilnya
    tampak seperti pembelajaran padahal kebisingan.

    Endpoint ini menjawab satu pertanyaan yang benar: "apa yang terjadi
    pada keputusan yang SAYA ambil?"

    Dikelompokkan supaya bisa langsung ditindaklanjuti — per pair dan per
    tingkat keyakinan — bukan sekadar daftar mentah yang harus dihitung
    ulang oleh LLM setiap kali (dan salah hitung setiap kali).
    """
    import statistics as _st
    from collections import defaultdict

    rows: list[dict] = []
    for nama in ("hermes_brain_trades.jsonl",
                 "hermes_brain_trades.jsonl.bak_reset_20260923_190800"):
        p = _p("data", "experiments", nama)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            continue

    # dedupe: backup bisa memuat trade yang sama
    unik: dict[Any, dict] = {}
    for r in rows:
        unik[r.get("candidate_id") or (r.get("pair"), r.get("ts"))] = r
    rows = sorted(unik.values(), key=lambda r: float(r.get("ts") or 0))

    if not rows:
        return {"count": 0, "catatan": "belum ada trade dari keputusan Anda"}

    def _pct(r) -> float:
        try:
            return float(r.get("pnl_pct") or 0)
        except (TypeError, ValueError):
            return 0.0

    semua = [_pct(r) for r in rows]
    menang = [x for x in semua if x > 0]
    kalah = [x for x in semua if x <= 0]

    # ── per pair ─────────────────────────────────────────────────────
    per_pair: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        per_pair[str(r.get("pair") or "?")].append(_pct(r))
    pair_stat = sorted(
        (
            {
                "pair": k,
                "n": len(v),
                "menang": sum(1 for x in v if x > 0),
                "total_pct": round(sum(v), 3),
                "rata2_pct": round(_st.mean(v), 3),
            }
            for k, v in per_pair.items()
        ),
        key=lambda d: d["total_pct"],
    )

    # ── per tingkat keyakinan ────────────────────────────────────────
    per_conf: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        c = r.get("confidence")
        try:
            c = float(c)
        except (TypeError, ValueError):
            continue
        kunci = "rendah <0,55" if c < 0.55 else ("sedang 0,55-0,70" if c < 0.70 else "tinggi >=0,70")
        per_conf[kunci].append(_pct(r))
    conf_stat = {
        k: {
            "n": len(v),
            "menang_pct": round(sum(1 for x in v if x > 0) / len(v) * 100, 1),
            "rata2_pct": round(_st.mean(v), 3),
        }
        for k, v in sorted(per_conf.items())
    }

    pf = (sum(menang) / abs(sum(kalah))) if kalah else None
    return {
        "count": len(rows),
        "ringkasan": {
            "total_pct": round(sum(semua), 3),
            "menang": len(menang),
            "kalah": len(kalah),
            "win_rate_pct": round(len(menang) / len(semua) * 100, 1),
            "rata2_menang_pct": round(_st.mean(menang), 3) if menang else None,
            "rata2_kalah_pct": round(_st.mean(kalah), 3) if kalah else None,
            "profit_factor": round(pf, 2) if pf else None,
        },
        "per_pair_terburuk_dulu": pair_stat[:10],
        "per_keyakinan": conf_stat,
        "terakhir": [
            {
                "pair": r.get("pair"),
                "pnl_pct": round(_pct(r), 3),
                "reason": r.get("reason"),
                "confidence": r.get("confidence"),
                "hold_menit": round(float(r.get("hold_s") or 0) / 60, 1),
            }
            for r in rows[-min(int(limit or 60), 60):]
        ],
        "cara_membaca": (
            "Ini hasil dari keputusan ANDA, bukan jalur utama. "
            "per_keyakinan menjawab: apakah confidence Anda berarti? "
            "Kalau win rate di 'tinggi' tidak lebih baik dari 'rendah', "
            "angka confidence Anda belum membawa informasi."
        ),
    }




def _connection_status() -> dict[str, Any]:
    """Status infrastruktur koneksi: data flow, latency, health."""
    import os
    from pathlib import Path
    import time as _time

    out: dict[str, Any] = {}
    now = _time.time()

    # Brain authority
    try:
        out["brain_authority"] = os.getenv("BRAIN_AUTHORITY", "rule")
    except Exception:
        out["brain_authority"] = "unknown"

    # Heartbeat — data flow indicator
    try:
        hb_p = Path(_p("data", "live", "heartbeat.json"))
        if hb_p.is_file():
            hb = json.loads(hb_p.read_text())
            hb_age = now - float(hb.get("updated_at", 0) or 0)
            out["heartbeat"] = {
                "cycle": hb.get("cycle"),
                "age_s": round(hb_age, 1),
                "cycle_duration_s": hb.get("cycle_duration_s"),
                "health_ok": hb.get("health_ok"),
                "uptime_s": hb.get("bot_uptime_s", 0),
            }
        else:
            out["heartbeat"] = {"error": "file tidak ada"}
    except Exception as e:
        out["heartbeat"] = {"error": str(e)}

    # Otak = Master LLM (orchestrator). 5 Okt 2026: dulu membaca data/hermes_decisions.json
    # (otak lama, sudah tidak ada) sehingga selalu 'STALE'. Kini dari state orchestrator.
    try:
        st = None
        for _nm in ("orchestrator_v2_state.json", "orchestrator_state.json"):
            _pp = Path(_p("data", "brain", _nm))
            if _pp.is_file():
                try:
                    _c = json.loads(_pp.read_text())
                except Exception:
                    continue
                if st is None or float(_c.get("ts") or 0) > float(st.get("ts") or 0):
                    st = _c
        st_p = st
        if st is not None:
            cd = None
            try:
                cd = float(os.getenv("LLM_EXIT_COOLDOWN_S") or 0) or None
            except ValueError:
                cd = None
            if cd is None:
                try:
                    for ln in open(_p(".env"), encoding="utf-8"):
                        if ln.startswith("LLM_EXIT_COOLDOWN_S="):
                            cd = float(ln.split("=", 1)[1].strip().strip('"').strip("'") or 0) or None
                            break
                except Exception:
                    cd = None
            batas = 2 * (cd or 600.0) + 120.0     # selaras dengan /api/orchestrator_status
            dec_age = now - float(st.get("ts", 0) or 0)
            out["decision"] = {
                "age_s": round(dec_age, 1),
                "version": st.get("model"),
                "ttl_s": round(batas - dec_age, 1),
                "fresh": dec_age < batas,
            }
        else:
            out["decision"] = {"error": "orchestrator_state.json tidak ada"}
    except Exception as e:
        out["decision"] = {"error": str(e)}

    # WebSocket — connection health
    try:
        rt_p = Path(_p("data", "live", "runtime_state.json"))
        if rt_p.is_file():
            rt = json.loads(rt_p.read_text())
            ws = rt.get("ws_health", {})
            api = rt.get("api_health", {})
            _bw = ws.get("bybit") or {}
            out["websocket"] = {
                "connected": ws.get("public_ws_connected", False),
                "topics": ws.get("public_ws_active_topics", 0),
                "tickers": ws.get("tickers") or _bw.get("public_ws_ticker_count", 0),
                "klines": ws.get("klines") or _bw.get("public_ws_kline_count", 0),
                "reconnects": ws.get("public_ws_reconnects") or ws.get("ws_reconnects")
                              or _bw.get("public_ws_reconnects", 0),
            }
            out["api"] = {
                "healthy": api.get("healthy"),
                "degraded": api.get("degraded"),
            }
        else:
            out["websocket"] = {"error": "file tidak ada"}
            out["api"] = {"error": "file tidak ada"}
    except Exception as e:
        out["websocket"] = {"error": str(e)}
        out["api"] = {"error": str(e)}

    # SSH VPS->Mac dan skrip decision engine VPS: tidak dipakai lagi (otak = Master LLM lokal).
    # Dulu setiap refresh panel memanggil `ssh ... echo pong` (sampai 10 dtk) dan melapor
    # latensi/ok=false; kini ditandai nonaktif tanpa subprocess.
    out["ssh"] = {"disabled": True, "ok": None}
    out["decision_engine"] = {"retired": True}

    # Data throughput estimate
    try:
        trades_p = Path(_p("data", "trades.jsonl"))
        if trades_p.is_file():
            trade_count = sum(1 for l in trades_p.read_text().strip().split("\n") if l.strip())
            out["data"] = {"trades_total": trade_count}
    except Exception:
        out["data"] = {}

    try:
        out.update(_llm_koneksi())
    except Exception as e:
        out["llm_error"] = str(e)[:100]
    return out


_LLM_CACHE: dict[str, Any] = {"t": 0.0, "v": None}


def _http_ms(url: str, timeout: float = 1.5):
    """(terjangkau, ms, json|None). Status HTTP apa pun (mis. 401) dihitung terjangkau; hanya galat jaringan = tidak."""
    import time as _t
    import urllib.request
    import urllib.error
    t0 = _t.time()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            raw = r.read(200000)
        try:
            return True, round((_t.time() - t0) * 1000), json.loads(raw)
        except Exception:
            return True, round((_t.time() - t0) * 1000), None
    except urllib.error.HTTPError:
        return True, round((_t.time() - t0) * 1000), None
    except Exception:
        return False, None, None


def _ollama_ps(base: str) -> dict[str, Any]:
    ok, ms, js = _http_ms(base.rstrip("/") + "/api/ps")
    mods = []
    for m in (js or {}).get("models", []) or []:
        mods.append({"name": m.get("name"), "vram_gb": round((m.get("size_vram") or 0) / 1e9, 1), "size_gb": round((m.get("size") or 0) / 1e9, 1)})
    return {"ok": ok, "ms": ms, "models": mods}


def _llm_koneksi() -> dict[str, Any]:
    """Status jalur LLM, PC Lucky, dan jaringan cadangan. Cache 15 dtk; semua panggilan berbatas waktu pendek."""
    import os
    import time as _t
    from pathlib import Path
    now = _t.time()
    if _LLM_CACHE["v"] is not None and now - _LLM_CACHE["t"] < 15:
        return _LLM_CACHE["v"]
    out: dict[str, Any] = {}

    def _env(k: str, d: str = "") -> str:
        v = os.getenv(k)
        if v:
            return v
        try:
            for ln in open(_p(".env"), encoding="utf-8"):
                if ln.startswith(k + "="):
                    return ln.split("=", 1)[1].split("#")[0].strip().strip('"').strip("'")
        except Exception:
            pass
        return d

    # PC Lucky (terowongan SSH -> Ollama GPU)
    lu = _env("ORCH_V2_LUCKY_URL", "http://127.0.0.1:11435")
    ps = _ollama_ps(lu)
    out["lucky"] = {"aktif": _env("ORCH_V2_LUCKY", "off").lower() in ("on", "1", "true"), "url": lu, "terowongan": ps["ok"], "ms": ps["ms"],
                    "model_kerja": _env("ORCH_V2_LUCKY_MODEL", "qwen3:8b"), "model_besar": _env("ORCH_V2_LUCKY_MODEL_BESAR", "qwen3:14b"),
                    "ctx": _env("ORCH_V2_LUCKY_CTX", "8192"), "termuat": ps["models"]}
    # Ollama lokal Mac
    out["mac_ollama"] = _ollama_ps("http://127.0.0.1:11434")
    out["mac_ollama"]["mode"] = _env("ORCH_V2_LOKAL", "auto")
    # VPS Hermes (sumber kedua, tanpa mengirim kunci)
    vu = _env("VPS_LLM_URL")
    if vu:
        ok, ms, _js = _http_ms(vu.rstrip("/") + "/models")
        out["vps"] = {"terjangkau": ok, "ms": ms, "model": _env("VPS_LLM_MODEL")}
    # QwenCloud Token Plan (Ketua utama sejak 18 Okt 2026) — tanpa mengirim kunci; kuota dari penghitung bot
    if _env("QWEN_CLOUD_URL") and _env("QWEN_CLOUD_API_KEY"):
        def _jb(nama):
            try:
                d = json.load(open(_p("data", "brain", nama), encoding="utf-8"))
                return d if d.get("hari") == _t.strftime("%Y-%m-%d") else {"panggilan": 0, "token": 0}
            except Exception:
                return {"panggilan": 0, "token": 0}
        kq = _jb("qwen_ketua_kuota.json")
        out["qwen"] = {"aktif": _env("KETUA_QWEN", "on").lower() not in ("off", "0", "false"), "model": _env("QWEN_CLOUD_MODEL", "qwen3.8-max"),
                       "ketua_panggilan": int(kq.get("panggilan", 0)), "ketua_batas": int(_env("KETUA_QWEN_MAKS_HARI", "40") or 40),
                       "ketua_token": int(kq.get("token", 0)), "detik": kq.get("detik_terakhir"), "jeda": float(kq.get("jeda_sampai", 0) or 0) > now,
                       "tim_panggilan": int(_jb("qwen_tim_kuota.json").get("panggilan", 0)), "tim_batas": int(_env("QWEN_TIM_MAKS_HARI", "15") or 15)}
    # Cloud Ollama Pro: dari log (429 = kuota) 6 jam terakhir
    try:
        lp = Path(_p("logs", "trading_bot.log"))
        size = lp.stat().st_size
        with open(lp, "rb") as f:
            f.seek(max(0, size - 3_000_000))
            tail = f.read().decode("utf-8", "replace").splitlines()
        hits = [ln for ln in tail if "[ORCH_V2] cloud HTTP" in ln]
        import re as _re
        waktu = []
        for ln in hits:
            m = _re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", ln)
            if m:
                waktu.append(_t.mktime(_t.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")))
        out["cloud"] = {"kena_429_6j": sum(1 for w in waktu if now - w < 6 * 3600), "terakhir_s": round(now - max(waktu)) if waktu else None}
    except Exception as e:
        out["cloud"] = {"error": str(e)[:80]}
    # Siklus orkestra terbaru: model dan ok%
    try:
        rp = Path(_p("data", "brain", "v2_runs.jsonl"))
        size = rp.stat().st_size
        with open(rp, "rb") as f:
            f.seek(max(0, size - 400_000))
            rows = [json.loads(x) for x in f.read().decode("utf-8", "replace").splitlines()[1:] if x.strip().startswith("{")]
        rows = [r for r in rows if now - r.get("ts", 0) < 6 * 3600]
        okm: dict[str, list[int]] = {}
        for r in rows:
            for m in r.get("per_model", []) or []:
                k = f"{m.get('stage')}|{m.get('model')}"
                a = okm.setdefault(k, [0, 0])
                a[1] += 1
                a[0] += 1 if m.get("ok") else 0
        last = rows[-1] if rows else {}
        out["orkestra"] = {"siklus_6j": len(rows), "entry": sum(1 for r in rows if r.get("jalur") == "entry"), "hold": sum(1 for r in rows if r.get("jalur") == "hold"),
                           "tanpa_kandidat": sum(1 for r in rows if not r.get("n_cand")), "terakhir_s": round(now - last.get("ts", now)) if last else None,
                           "ketua_terakhir": (last.get("ketua") or {}).get("model"), "oleh": last.get("oleh"),
                           "model": sorted(([k, a[0], a[1]] for k, a in okm.items()), key=lambda x: x[0])}
    except Exception as e:
        out["orkestra"] = {"error": str(e)[:80]}
    # Jaringan Mac <-> bursa (failover VPS)
    try:
        ns = json.loads(Path(_p("data", "ops", "net_backup_state.json")).read_text())
        d = ns.get("direct_s") or []
        out["jaringan"] = {"proxy_on": ns.get("proxy_on"), "pindah": ns.get("pindah"), "umur_s": round(now - ns.get("ts", now)),
                           "langsung_ms": round(1000 * sum(d) / len(d)) if d else None, "proxy": bool(_env("NET_BACKUP_PROXY_URL"))}
    except Exception as e:
        out["jaringan"] = {"error": str(e)[:80]}
    # Otonomi
    try:
        from core.brain import v2_otonom as _ot
        st = _ot.status()
        out["otonom"] = {"aktif": _env("OTONOM_MODE", "off").lower() in ("on", "1", "true", "full") and not st["beku"], "beku": st["beku"], "diamati": sum(1 for v in st["pantau"].values() if v.get("status") == "amati")}
    except Exception as e:
        out["otonom"] = {"error": str(e)[:80]}
    try:
        from core.brain import v2_rekan as _rk
        st = _rk.status()
        st["aktif"] = _env("REKAN_MODE", "off").lower() in ("on", "1", "true")
        out["rekan"] = st
    except Exception as e:
        out["rekan"] = {"error": str(e)[:80]}
    try:
        out["bayangan"] = json.loads(Path(_p("data", "brain", "v2_bayangan_ringkas.json")).read_text())
    except Exception:
        out["bayangan"] = None
    _LLM_CACHE.update(t=now, v=out)
    return out


_ROUTES: dict[str, Callable[..., dict[str, Any]]] = {
    "brief": _brief,
    "why_no_entry": _why_no_entry,
    "recent_trades": _recent_trades,
    "thesis": _thesis,
    "hasil_saya": _hasil_saya,
    "status_otak": lambda: _status_otak(),
    "connection_status": lambda: _connection_status(),
}


def _status_otak() -> dict[str, Any]:
    """
    Apakah Hermes sedang memegang kendali, dan apa batasnya?

    Hermes perlu tahu ini tentang dirinya sendiri. Tanpa endpoint ini ia
    bisa mengirim keputusan selama berjam-jam sementara wewenangnya masih
    di rule engine — dan tidak ada yang memberitahunya. Itu bentuk
    kegagalan senyap yang berulang di repo ini: sistem mencatat status,
    bukan kenyataan.
    """
    out: dict[str, Any] = {}
    try:
        from core.brain import guardrails as G
        from core.brain import router as R
        from core.brain import shadow as SH
        from core.brain import source as S

        out["router"] = R.status()
        out["pagar"] = G.ringkas_batas()
        out["pagar"]["maks_stop_pct"] = G.maks_stop_pct()
        out["pagar"]["min_rr"] = G.min_rr()
        out["keputusan"] = S.ringkas()
        out["bayangan"] = SH.ringkas()
    except Exception as e:                                # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"

    # Penolakan terakhir — jawaban pertama saat bot tiba-tiba jarang masuk.
    try:
        p = _p("data", "analytics", "brain_rejects.jsonl")
        if os.path.isfile(p):
            baris = []
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        baris.append(json.loads(line))
                    except Exception:
                        continue
            from collections import Counter

            out["penolakan"] = {
                "total": len(baris),
                "alasan_tersering": dict(
                    Counter(str(b.get("alasan", "?"))[:70] for b in baris[-400:]).most_common(6)
                ),
            }
    except Exception:
        pass

    out["cara_membaca"] = (
        "router.wewenang='hermes' berarti keputusan ANDA yang dipakai. "
        "'rule' berarti keputusan Anda DICATAT tapi tidak dieksekusi. "
        "Kalau boleh_buka_posisi=false, alasannya ada di router.alasan — "
        "periksa itu sebelum menyimpulkan bot bermasalah."
    )
    return out


_ACCESS_LOG = os.path.join(_REPO, "data", "hermes_access.jsonl")


def _log_access(path: str, method: str, code: int, client: str = "") -> None:
    """
    Catat SETIAP permintaan Hermes.

    Alasannya bukan debugging: tanpa ini, satu-satunya bukti bahwa Hermes
    benar-benar memakai jembatan adalah laporan Hermes tentang dirinya
    sendiri. Baris di file ini ditulis oleh bot, di disk pemilik bot — itu
    bukti yang tidak bergantung pada kejujuran pihak lain.

    Juga berguna sebaliknya: kalau ada permintaan yang TIDAK Anda kenali,
    di sinilah ia terlihat.
    """
    try:
        with open(_ACCESS_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": round(time.time(), 1),
                "method": method,
                "route": path[len(PREFIX):].strip("/")[:60] or "-",
                "status": code,
                "client": client[:45],
            }) + "\n")
    except Exception:
        pass


def handle(path: str, method: str, headers: Any, body: bytes | None = None,
           client: str = "") -> tuple[int, bytes, str] | None:
    """
    Tangani /api/hermes/*. Mengembalikan None bila bukan rute Hermes.

    Dipanggil dari dashboard/server.py SETELAH gerbang asal-permintaan.
    """
    if not path.startswith(PREFIX):
        return None

    def _json(code: int, obj: Any) -> tuple[int, bytes, str]:
        _log_access(path, method, code, client)
        return code, json.dumps(obj, default=str).encode("utf-8"), "application/json"

    if not token_ok(headers.get("X-Hermes-Token") if headers else None):
        return _json(403, {"ok": False, "error": "forbidden — token Hermes tidak valid"})
    if not rate_ok():
        return _json(429, {"ok": False, "error": f"batas laju {_RATE_MAX}/menit terlampaui"})

    name = path[len(PREFIX):].strip("/").split("/")[0]

    # Jalur TULIS keputusan (28 Sep 2026). Berdiri DI ATAS gerbang asal,
    # token, dan batas laju yang sudah diperiksa di atas — bukan di
    # sampingnya. Isi kirimannya divalidasi core/brain/contract.py, dan
    # pagar menilai ulang saat keputusan dibaca di gerbang entry.
    if method == "POST" and name == "keputusan":
        from dashboard.hermes_keputusan import submit as _kirim
        try:
            payload = json.loads((body or b"{}").decode("utf-8"))
        except Exception:
            return _json(400, {"ok": False, "error": "body bukan JSON valid"})
        return _json(200, _kirim(payload))

    if method == "POST" and name == "hypothesis":
        from dashboard.hermes_hypothesis import submit
        try:
            payload = json.loads((body or b"{}").decode("utf-8"))
        except Exception:
            return _json(400, {"ok": False, "error": "body bukan JSON valid"})
        return _json(200, submit(payload))

    if method == "GET" and name == "hypothesis":
        from dashboard.hermes_hypothesis import status
        parts = path[len(PREFIX):].strip("/").split("/")
        return _json(200, status(parts[1] if len(parts) > 1 else ""))

    if method != "GET":
        return _json(405, {"ok": False,
                           "error": "hanya GET (kecuali /keputusan dan /hypothesis)"})

    fn = _ROUTES.get(name)
    if fn is None:
        return _json(404, {"ok": False, "error": "rute tidak dikenal",
                           "available": sorted(_ROUTES) + ["hypothesis"]})
    try:
        return _json(200, {"ok": True, "data": fn()})
    except Exception as exc:
        return _json(500, {"ok": False, "error": f"{type(exc).__name__}"})
