"""v2_otonom.py - Otonomi penuh karyawan v3.2: karyawan memutuskan sendiri perubahan parameter/gerbang, belajar, dan menarik kembali bila terbukti buruk.

Alur: usulan (rapat atau data) -> pembuktian data -> putusan dewan (otomatis) -> terapkan -> pantau KPI -> lulus / rollback otomatis.

LANTAI KESELAMATAN (tidak ada di PARAM, jadi tidak bisa diubah karyawan): mode live/paper, kunci API, batas rugi harian/drawdown,
risiko per trade, jumlah posisi maksimum, SL mutlak (>12% selalu ditolak), saklar bekukan. Semua perubahan tercatat di buku perubahan.
Saklar: OTONOM_MODE=off | berkas data/ops/otonom_beku | otonom.bekukan() | otonom.kembalikan_semua().
"""
from __future__ import annotations

import json
import logging
import os
import random
import time
from pathlib import Path

log = logging.getLogger("jarvis.otonom")

_REPO = Path(__file__).resolve().parents[2]
BUKU = Path(os.environ.get("OTONOM_BUKU", str(_REPO / "data/brain/v2_otonom_buku.jsonl")))
STATE = Path(os.environ.get("OTONOM_STATE", str(_REPO / "data/brain/v2_otonom_state.json")))
BEKU = Path(os.environ.get("OTONOM_BEKU", str(_REPO / "data/ops/otonom_beku")))
TRADES = Path(os.environ.get("OTONOM_TRADES", str(_REPO / "data/trades.jsonl")))
GATE_LOG = Path(os.environ.get("OTONOM_GATE_LOG", str(_REPO / "data/analytics/cost_gate_log.jsonl")))

LANGKAH_MAKS = 0.20          # satu perubahan maksimal 20% dari nilai sekarang
JEDA_PERUBAHAN_S = 24 * 3600  # 1 perubahan baru per hari
AKTIF_MAKS = 2               # maksimal 2 perubahan sedang diamati
AMATI_JAM = 48
AMATI_MIN_TRADE = 8
AMATI_MAKS_JAM = 120
BEKU_PARAM_S = 7 * 86400     # parameter yang di-rollback dibekukan 7 hari
RT_COST_PCT = 1.3            # biaya pulang-pergi (fee+slip+pajak) untuk hitung counterfactual


def aktif() -> bool:
    return os.environ.get("OTONOM_MODE", "off").strip().lower() in ("on", "1", "true", "full") and not BEKU.exists()


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return {"pantau": {}, "beku_param": {}, "terakhir_ubah": 0.0}


def _simpan(s: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s), encoding="utf-8")
    os.replace(tmp, STATE)


def buku(event: str, **kw) -> None:
    try:
        BUKU.parent.mkdir(parents=True, exist_ok=True)
        with BUKU.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "event": event, **kw}, ensure_ascii=False) + "\n")
    except Exception:                                              # noqa: BLE001
        log.debug("[OTONOM] buku gagal", exc_info=True)


def baca_buku(n: int = 30) -> list[dict]:
    try:
        return [json.loads(x) for x in BUKU.read_text(encoding="utf-8").splitlines()[-n:] if x.strip()]
    except Exception:                                              # noqa: BLE001
        return []


def _notif(teks: str) -> None:
    try:
        from core.ops.telegram_notifier import send_telegram_message
        send_telegram_message(teks)
    except Exception:                                              # noqa: BLE001
        pass


# ───────────────────────── KPI & pembuktian ─────────────────────────

def _trades(t0: float, t1: float) -> list[dict]:
    out = []
    try:
        for ln in TRADES.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                t = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if t0 <= _f(t.get("closed_at")) < t1:
                out.append(t)
    except OSError:
        pass
    return out


def kpi(trades: list[dict]) -> dict:
    p = [_f(t.get("pnl_quote")) for t in trades]
    n = len(p)
    kalah = -sum(x for x in p if x < 0)
    return {"n": n, "net": round(sum(p), 3), "rata": round(sum(p) / n, 3) if n else 0.0,
            "wr": round(sum(1 for x in p if x > 0) / n, 3) if n else 0.0,
            "pf": round(sum(x for x in p if x > 0) / kalah, 3) if kalah > 0 else (99.0 if n and sum(p) > 0 else 0.0)}


def _bootstrap_batas_bawah(x: list[float], b: int = 300, seed: int = 11) -> float:
    rng = random.Random(seed)
    m = sorted(sum(rng.choice(x) for _ in x) / len(x) for _ in range(b))
    return m[int(0.10 * b)]


def _indeks_label(labels: dict) -> dict:
    idx: dict[str, list] = {}
    for k, v in labels.items():
        t, _, pair = k.partition("|")
        try:
            idx.setdefault(pair, []).append((float(t), v))
        except ValueError:
            continue
    return idx


def _label_dekat(idx: dict, pair: str, ts: float, toleransi: float = 120.0):
    c = idx.get(pair)
    if not c:
        return None
    t, v = min(c, key=lambda x: abs(x[0] - ts))
    return v if abs(t - ts) <= toleransi else None


def _muat_gate_log(hari: float = 14.0) -> list[dict]:
    out, t0 = [], time.time() - hari * 86400
    try:
        for ln in GATE_LOG.read_text(encoding="utf-8").splitlines():
            try:
                g = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if _f(g.get("ts")) >= t0:
                out.append(g)
    except OSError:
        pass
    return out


def _muat_label() -> dict:
    try:
        from core.brain import llm_team_stats as lts
        return json.loads(open(lts.LABELS_PATH, encoding="utf-8").read())
    except Exception:                                              # noqa: BLE001
        return {}


def bukti_net_rr(thr_baru: float, thr_lama: float, gate_log: list[dict] | None = None, labels: dict | None = None, bayangan: list[dict] | None = None) -> dict:
    """Bukti dua arah dari trade bayangan (v2_bayangan) pada pita net_rr antara kedua ambang:
    turun (thr_baru < thr_lama): pita [thr_baru, thr_lama) harus untung bersih (batas bawah CI90 > 0);
    naik: pita [thr_lama, thr_baru) yang kini lolos harus rugi bersih (batas atas CI90 < 0).
    Tanpa data bayangan, jatuh ke counterfactual label harga 24 jam (hanya untuk penurunan)."""
    from core.brain import v2_bayangan as vb
    naik = thr_baru > thr_lama
    lo, hi = (thr_lama, thr_baru) if naik else (thr_baru, thr_lama)
    xs = vb.pita(lo, hi, bayangan)
    if len(xs) >= 20:
        rata = sum(xs) / len(xs)
        if naik:
            ba = vb.batas_atas(xs)
            return {"ok": ba < 0, "alasan": f"bayangan n={len(xs)} rata_net={rata:.2f}% batas_atas_CI90={ba:.2f}%", "n": len(xs), "rata": round(rata, 3)}
        bb = vb.batas_bawah(xs)
        return {"ok": bb > 0, "alasan": f"bayangan n={len(xs)} rata_net={rata:.2f}% batas_bawah_CI90={bb:.2f}%", "n": len(xs), "rata": round(rata, 3), "bb": round(bb, 3)}
    if naik:
        return {"ok": False, "alasan": f"kenaikan_ambang_tanpa_bukti(bayangan n={len(xs)}<20)", "n": len(xs)}
    gl = gate_log if gate_log is not None else _muat_gate_log()
    lb = labels if labels is not None else _muat_label()
    idx = _indeks_label(lb)
    ys, seen = [], set()
    for g in gl:
        r = g.get("net_rr")
        if r is None or g.get("lolos") or not (thr_baru <= _f(r) < thr_lama):
            continue
        v = _label_dekat(idx, g.get("pair", ""), _f(g.get("ts")))
        if not v or v.get("f24") is None:
            continue
        kunci = (g.get("pair"), round(_f(g.get("ts")) / 3600))
        if kunci in seen:
            continue
        seen.add(kunci)
        try:
            from core.brain.v2_bayangan import biaya_putaran as _bp
            _rt = _bp()
        except Exception:                                          # noqa: BLE001
            _rt = RT_COST_PCT
        ys.append(_f(v["f24"]) - _rt)
    if len(ys) < 20:
        return {"ok": False, "alasan": f"sampel_kurang(bayangan {len(xs)}, label {len(ys)} < 20)", "n": max(len(xs), len(ys))}
    rata, bb = sum(ys) / len(ys), _bootstrap_batas_bawah(ys)
    return {"ok": bb > 0, "alasan": f"label24j rata_net={rata:.2f}% batas_bawah_CI90={bb:.2f}%", "n": len(ys), "rata": round(rata, 3), "bb": round(bb, 3)}


def bukti(nama: str, lama: float, baru: float) -> dict:
    """Pembuktian per parameter. Parameter tanpa mesin counterfactual boleh jalan lewat canary berpengaman (rollback KPI)."""
    if nama == "cost_min_net_rr":
        return bukti_net_rr(baru, lama)
    return {"ok": True, "alasan": "tanpa_counterfactual->canary_dengan_rollback_KPI", "canary": True}


def _langkah_aman(lama: float, baru: float, nama: str) -> float:
    from core.brain import v2_office as vo
    p = vo.PARAM[nama]
    skala = abs(lama) if abs(lama) > 1e-9 else (p["max"] - p["min"])
    maks = LANGKAH_MAKS * skala
    d = max(-maks, min(maks, baru - lama))
    return vo._jepit(nama, lama + d)


# ───────────────────────── dewan & penerapan ─────────────────────────

def putuskan_menunggu(sekarang: float | None = None) -> list[int]:
    """Dewan otomatis memutus usulan 'menunggu': syarat laju, batas langkah, bukti data. Menyetujui lewat putuskan_usulan."""
    from core.brain import v2_office as vo
    now = sekarang or time.time()
    s = _state()
    diputus: list[int] = []
    pantau_aktif = [k for k, v in s["pantau"].items() if v.get("status") == "amati"]
    for u in vo._q("SELECT * FROM usulan WHERE status='menunggu' ORDER BY ts"):
        nama = u["param"]
        if nama not in vo.PARAM or not vo.tersedia(nama):
            vo.putuskan_usulan(u["id"], "tolak")
            buku("tolak", uid=u["id"], param=nama, alasan="param_tak_dikenal")
            continue
        mufakat = str(u["judul"] or "").startswith("MUFAKAT")       # 30 Okt 2026 (Pemilik): usulan mufakat rapat tanpa jeda 24 jam
        if (not mufakat and now - s.get("terakhir_ubah", 0) < JEDA_PERUBAHAN_S) or len(pantau_aktif) >= AKTIF_MAKS:
            continue                                               # belum giliran; tetap menunggu
        if s["beku_param"].get(nama, 0) > now:
            vo.putuskan_usulan(u["id"], "tolak")
            buku("tolak", uid=u["id"], param=nama, alasan="param_dibekukan_pasca_rollback")
            continue
        lama = _f(vo.nilai_sekarang(nama))
        baru = _langkah_aman(lama, _f(u["nilai_baru"]), nama)
        if abs(baru - lama) < 1e-9:
            vo.putuskan_usulan(u["id"], "tolak")
            continue
        b = bukti(nama, lama, baru)
        if not b["ok"]:
            vo.putuskan_usulan(u["id"], "tolak")
            buku("tolak", uid=u["id"], param=nama, lama=lama, baru=baru, bukti=b)
            vo.catat_peristiwa("usulan_terapkan", None, None, f"Dewan menolak usulan #{u['id']} ({nama}): {b['alasan']}", "", nama, "info", u["id"])
            continue
        vo._w("UPDATE usulan SET nilai_baru=? WHERE id=?", (baru, u["id"]))
        vo.putuskan_usulan(u["id"], "setuju")
        base = kpi(_trades(now - AMATI_JAM * 3600, now))
        s["pantau"][str(u["id"])] = {"param": nama, "lama": lama, "baru": baru, "ts": now, "status": "amati", "baseline": base, "bukti": b}
        s["terakhir_ubah"] = now
        pantau_aktif.append(str(u["id"]))
        _simpan(s)
        buku("setuju", uid=u["id"], param=nama, lama=lama, baru=baru, bukti=b, baseline=base, judul=u["judul"])
        vo.ingat(None, "otonom", f"Dewan menyetujui {nama} {lama}->{baru}", 5)
        _notif(f"🤖 <b>Otonom</b>: {vo.PARAM[nama]['label']} {lama} → {baru}\n{u['judul']}\nBukti: {b['alasan']}\nDiamati {AMATI_JAM} jam; rollback otomatis bila KPI memburuk.")
        diputus.append(u["id"])
    return diputus


def pantau(sekarang: float | None = None) -> list[tuple[int, str]]:
    """Evaluasi perubahan yang sedang diamati: lulus atau rollback otomatis."""
    from core.brain import v2_office as vo
    now = sekarang or time.time()
    s = _state()
    hasil: list[tuple[int, str]] = []
    for uid, p in list(s["pantau"].items()):
        if p.get("status") != "amati":
            continue
        row = vo._q("SELECT status FROM usulan WHERE id=?", (int(uid),), one=True)
        if not row or row["status"] != "diterapkan":
            continue                                               # belum/tidak diterapkan (mis. diterapkan pemilik) - tunggu
        ts_t = _f(vo._q("SELECT ts_terap FROM usulan WHERE id=?", (int(uid),), one=True)["ts_terap"]) or p["ts"]
        sesudah = kpi(_trades(ts_t, now))
        umur_j = (now - ts_t) / 3600
        base = p["baseline"]
        buruk = False
        if sesudah["n"] >= 5 and sesudah["wr"] == 0.0:
            buruk = True
        elif sesudah["n"] >= AMATI_MIN_TRADE and sesudah["rata"] < base["rata"] - max(0.5, abs(base["rata"]) * 0.5) and sesudah["pf"] < max(base["pf"], 1.0) * 0.8:
            buruk = True
        if buruk:
            vo.putuskan_usulan(int(uid), "kembalikan")
            p.update(status="rollback", selesai=now, sesudah=sesudah)
            s["beku_param"][p["param"]] = now + BEKU_PARAM_S
            buku("rollback", uid=int(uid), param=p["param"], lama=p["lama"], baru=p["baru"], baseline=base, sesudah=sesudah)
            vo.ingat(None, "otonom", f"{p['param']} {p['lama']}->{p['baru']} DIKEMBALIKAN: KPI memburuk", 7)
            _notif(f"↩️ <b>Otonom rollback</b>: {p['param']} kembali ke {p['lama']} (rata/trade {base['rata']} → {sesudah['rata']}, n={sesudah['n']}). Parameter dibekukan 7 hari.")
            hasil.append((int(uid), "rollback"))
        elif (umur_j >= AMATI_JAM and sesudah["n"] >= AMATI_MIN_TRADE) or umur_j >= AMATI_MAKS_JAM:
            p.update(status="lulus", selesai=now, sesudah=sesudah)
            buku("lulus", uid=int(uid), param=p["param"], baseline=base, sesudah=sesudah)
            vo.ingat(None, "otonom", f"{p['param']} {p['lama']}->{p['baru']} dipertahankan (n={sesudah['n']}, rata {sesudah['rata']})", 5)
            hasil.append((int(uid), "lulus"))
    _simpan(s)
    return hasil


# ───────────────────────── usulan dari data ─────────────────────────

def usulan_dari_data() -> int:
    """Karyawan mengusulkan sendiri dari bukti trade bayangan: net RR diturunkan (kandidat tertolak terbukti untung) atau dinaikkan (yang lolos tipis rugi)."""
    from core.brain import v2_office as vo
    if not vo.tersedia("cost_min_net_rr"):
        return 0
    if vo._q("SELECT id FROM usulan WHERE param='cost_min_net_rr' AND status IN ('menunggu','disetujui')", one=True):
        return 0
    lama = _f(vo.nilai_sekarang("cost_min_net_rr"))
    p = vo.PARAM["cost_min_net_rr"]
    for baru in (round(lama - 0.25, 2), round(lama + 0.25, 2)):
        if not (p["min"] <= baru <= p["max"]):
            continue
        b = bukti_net_rr(baru, lama)
        if b["ok"]:
            arah = "Turunkan" if baru < lama else "Naikkan"
            vo._w("INSERT INTO usulan(rapat_id,ts,param,nilai_lama,nilai_baru,judul,alasan,risiko,status) VALUES(?,?,?,?,?,?,?,?,?)",
                  (0, time.time(), "cost_min_net_rr", lama, baru, f"{arah} net RR minimum {lama} -> {baru}",
                   f"Trade bayangan: {b['alasan']}", "gerbang lebih longgar bisa menambah trade rugi" if baru < lama else "gerbang lebih ketat mengurangi trade", "menunggu"))
            return 1
    return 0


# ───────────────────────── saklar ─────────────────────────

def bekukan(alasan: str = "manual") -> None:
    BEKU.parent.mkdir(parents=True, exist_ok=True)
    BEKU.write_text(alasan, encoding="utf-8")
    buku("beku", alasan=alasan)


def lepas_beku() -> None:
    try:
        BEKU.unlink()
    except OSError:
        pass
    buku("lepas_beku")


def kembalikan_semua() -> int:
    """Kembalikan semua perubahan otonom yang masih diterapkan ke nilai asal + bekukan otonomi."""
    from core.brain import v2_office as vo
    bekukan("kembalikan_semua")
    n = 0
    s = _state()
    for uid, p in s["pantau"].items():
        if p.get("status") in ("amati", "lulus") and vo.putuskan_usulan(int(uid), "kembalikan").get("ok"):
            p["status"] = "dikembalikan_manual"
            n += 1
    _simpan(s)
    buku("kembalikan_semua", n=n)
    return n



_PUSAT = {"thread": None, "pulih": False}


def _pusat_latar(pst) -> None:
    """Sekali per proses: pulihkan berkas belajar yang hilang dari SSD; lalu sinkron di thread latar (salinan pertama bisa ratusan MB)."""
    import threading
    t = _PUSAT.get("thread")
    if t is not None and t.is_alive():
        return

    def _jalan():
        if not _PUSAT["pulih"]:
            _PUSAT["pulih"] = True
            pst.pulihkan()
        pst.sinkron()
    _PUSAT["thread"] = threading.Thread(target=_jalan, name="pusat-memori", daemon=True)
    _PUSAT["thread"].start()

def tick(sekarang: float | None = None) -> list[str]:
    """Dipanggil scheduler kantor. Tidak melempar."""
    did: list[str] = []
    if not aktif():
        return did
    try:
        try:
            from core.brain import v2_bayangan as _vb
            st_ = _state()
            if (sekarang is None or abs(sekarang - time.time()) < 15) and time.time() - st_.get("bayangan_ts", 0) >= 1800:        # tiap 30 menit (sekarang=waktu nyata dari scheduler; uji memakai waktu rekaan -> dilewati)
                st_["bayangan_ts"] = time.time()
                _simpan(st_)
                if _vb.proses():
                    did.append("bayangan")
                try:                                                    # 22 Okt 2026: label ulang dengan aturan exit NYATA (core/brain/label_exit_nyata)
                    import threading as _thl
                    from core.brain import label_exit_nyata as _lxn
                    _thl.Thread(target=_lxn.proses, name="label_exit_nyata", daemon=True).start()
                except Exception:                                      # noqa: BLE001
                    log.debug("[OTONOM] label exit nyata gagal", exc_info=True)
                try:                                                    # 29 Okt 2026 (Pemilik, opsi b): ingatan bersama Mac+PC disinkronkan bot sendiri
                    from core.brain import ingatan_bersama as _ibs
                    if _ibs.sinkron_latar():
                        did.append("sinkron_ingatan")
                except Exception:                                      # noqa: BLE001
                    log.debug("[OTONOM] sinkron ingatan gagal", exc_info=True)
                try:
                    from core.brain import gaya_adaptif as _gad
                    _gad.perbarui_bukti()                               # penalti pemilihan gaya dari hasil nyata + bayangan
                except Exception:                                      # noqa: BLE001
                    log.debug("[OTONOM] bukti gaya gagal", exc_info=True)
                try:
                    from core.memori import pusat as _pst
                    _pusat_latar(_pst)                                  # pusat data pembelajaran di SSD (thread latar, tidak menahan siklus)
                except Exception:                                      # noqa: BLE001
                    log.debug("[OTONOM] pusat memori gagal", exc_info=True)
                try:
                    from core.brain import kurva_belajar as _kbl
                    _kbl.hitung()                                       # kurva belajar: apakah keputusan membaik dari hari ke hari
                except Exception:                                      # noqa: BLE001
                    log.debug("[OTONOM] kurva belajar gagal", exc_info=True)
        except Exception:                                          # noqa: BLE001
            log.debug("[OTONOM] bayangan gagal", exc_info=True)
        try:
            from core.brain import aturan_belajar as _abl
            did += _abl.tick(sekarang)                                 # aturan yang dipelajari: putuskan uji->aktif, pantau counterfactual
        except Exception:                                          # noqa: BLE001
            log.debug("[OTONOM] aturan gagal", exc_info=True)
        try:
            from core.brain import v2_struktur as _vst
            did += _vst.tick(sekarang)                             # Ketua mengatur struktur tim (dewan memeriksa bukti & laju)
        except Exception:                                          # noqa: BLE001
            log.debug("[OTONOM] struktur gagal", exc_info=True)
        if pantau(sekarang):
            did.append("otonom_pantau")
        if usulan_dari_data():
            did.append("otonom_usulan")
        if putuskan_menunggu(sekarang):
            did.append("otonom_putus")
    except Exception:                                              # noqa: BLE001
        log.error("[OTONOM] tick gagal", exc_info=True)
    return did


def status() -> dict:
    s = _state()
    return {"aktif": aktif(), "beku": BEKU.exists(), "mode": os.environ.get("OTONOM_MODE", "off"),
            "pantau": s["pantau"], "beku_param": {k: v for k, v in s["beku_param"].items() if v > time.time()},
            "terakhir_ubah": s.get("terakhir_ubah"), "buku": baca_buku(15)}
