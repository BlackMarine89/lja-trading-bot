"""Rapat Keputusan: diskusi DUA ARAH antar LLM sebelum Ketua memutuskan kasus penting (entry yang layak, posisi yang tim tidak sepakat).

Alur (hanya kasus tingkat 'ketua' dari v2_tier; kasus rutin diputuskan tim/Python tanpa rapat):
  Ronde 1  pernyataan awal  : diambil dari hasil panel (analis, konteks, penantang, risk, keuangan / panel posisi) — tanpa panggilan baru.
  Ronde 2  tanggapan silang : tiap peserta membaca papan rapat + ingatan pribadinya, lalu menanggapi rekan SECARA LANGSUNG (menyebut nama),
                              boleh mengubah pendapat.
  Ronde 3  adu argumen      : bila masih ada yang masuk vs tolak, dua pihak yang paling berseberangan saling membalas.
  Ketua    memutuskan       : membaca notulen (tally sikap, perbedaan, kata terakhir tiap pihak).
Semua tercatat sebagai pembelajaran:
  - tiap tanggapan -> peristiwa kantor 'rapat_diskusi' (tampil di Percakapan Tim) + ingatan pribadi pembicara dan lawan bicara;
  - notulen + keputusan Ketua -> data/brain/v2_rapat_keputusan.jsonl dan ingatan semua peserta;
  - setelah hasil harga 4 jam / 24 jam diketahui -> pelajaran (benar/salah, siapa yang benar) ke ingatan peserta dan Ketua (tinjau_hasil).
Tidak mengubah angka/batas Python; hanya menambah bahan pertimbangan Ketua dan memori tim.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]
LOG = Path(os.environ.get("RAPAT_KEPUTUSAN_LOG", str(_REPO / "data/brain/v2_rapat_keputusan.jsonl")))
STATE = Path(os.environ.get("RAPAT_KEPUTUSAN_STATE", str(_REPO / "data/brain/v2_rapat_state.json")))
LABELS = Path(os.environ.get("V2_LABELS_PATH", str(_REPO / "data/brain/v2_labels.json")))
BIAYA_ROUNDTRIP_PCT = 1.3                                              # biaya pulang-pergi: entry baru benar hanya bila harga naik melebihi ini


def aktif() -> bool:
    return os.environ.get("TIER_RAPAT_MODE", "on").strip().lower() not in ("0", "off", "false", "no")


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


def _num(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _o2():
    from core.brain import orchestrator_v2 as o2
    return o2


def _vo():
    from core.brain import v2_office as vo
    return vo


# ── ronde 1: pernyataan awal dari hasil panel ───────────────────────────
def _label_stage(stage: str) -> str:
    return {"analis_pasar": "Analis Pasar", "analis_konteks": "Analis Konteks", "penantang": "Penantang", "risk_reviewer": "Risk",
            "keuangan": "Keuangan", "panel_posisi": "Panel Posisi"}.get(stage, stage)


def _sikap_dari_skor(v: float | None, tinggi: float = 0.6, rendah: float = 0.4) -> str:
    if v is None:
        return "ragu"
    return "masuk" if v >= tinggi else ("tolak" if v <= rendah else "ragu")


def pernyataan_entry(pair: str, raw: dict) -> list[dict]:
    o2 = _o2()
    out: list[dict] = []
    for x in ((raw.get("s1") or {}).get("scores") or {}).get(pair, []):
        out.append({"stage": "analis_pasar", "model": x["model"], "sikap": _sikap_dari_skor(x["score"]),
                    "teks": f"skor beli {x['score']:.2f}: {x.get('reason', '')}"})
    s2 = raw.get("s2") or {}
    if s2.get("contexts") and getattr(o2, "ANALIS_KONTEKS", None):
        c = s2["contexts"][0]
        out.append({"stage": "analis_konteks", "model": o2.ANALIS_KONTEKS[0]["name"], "sikap": _sikap_dari_skor(c.get("score"), 0.55, 0.4),
                    "teks": f"konteks {c.get('label', '?')} ({(c.get('score') or 0):.2f}): {'; '.join(c.get('reasons') or [])[:110]}"
                            + (f" | risiko: {'; '.join(c.get('risk_events') or [])[:90]}" if c.get("risk_events") else "")})
    for v in ((raw.get("s3") or {}).get("votes") or {}).get(pair, []):
        out.append({"stage": "penantang", "model": v["model"], "sikap": "tolak" if v["cancel"] >= 0.6 else ("ragu" if v["cancel"] >= 0.4 else "masuk"),
                    "teks": f"skor batal {v['cancel']:.2f}: {'; '.join(v.get('reasons') or [])[:130]}"})
    for rv in ((raw.get("s4") or {}).get("reviews") or {}).get(pair, []):
        out.append({"stage": "risk_reviewer", "model": rv["model"], "sikap": "tolak" if (rv.get("risk") or 0) >= 0.6 else ("ragu" if (rv.get("risk") or 0) >= 0.4 else "masuk"),
                    "teks": f"risiko {(rv.get('risk') or 0):.2f}, rugi maks {rv.get('max_loss')}%: {'; '.join(rv.get('warnings') or [])[:110]}"})
    fin = ((raw.get("s6") or {}).get("fin") or {}).get(pair)
    if fin and getattr(o2, "KEUANGAN", None):
        for i, al in enumerate(fin.get("alasan") or []):
            m = o2.KEUANGAN[min(i, len(o2.KEUANGAN) - 1)]["name"]
            rr = (fin.get("realistis") or [None])[min(i, max(0, len(fin.get("realistis") or [None]) - 1))]
            out.append({"stage": "keuangan", "model": m, "sikap": "tolak" if pair and fin.get("veto") and i < len(fin["veto"]) else _sikap_dari_skor(rr, 0.55, 0.45),
                        "teks": f"target realistis {('%.2f' % rr) if rr is not None else 'n/a'}: {al}"})
    return out


def pernyataan_posisi(pair: str, raw: dict) -> list[dict]:
    o2 = _o2()
    d = (((raw.get("posisi") or {}).get("per_pair")) or {}).get(pair) or {}
    out: list[dict] = []
    for h in d.get("hint") or []:
        model = h.split(":", 1)[0].strip()
        tok = h.split(":", 1)[-1].strip().split(" ")[0].upper()
        out.append({"stage": "panel_posisi", "model": model, "sikap": "tolak" if tok.startswith("EXIT") else ("masuk" if tok.startswith("HOLD") else "ragu"),
                    "teks": h.split(":", 1)[-1].strip()[:150]})
    for inv in d.get("invalid") or []:
        out.append({"stage": "panel_posisi", "model": o2.PANEL_POSISI_PENANTANG["name"], "sikap": "tolak", "teks": "tesis BATAL: " + inv})
    for ns in d.get("near_sl") or []:
        out.append({"stage": "panel_posisi", "model": (o2.PANEL_POSISI_RISK or o2.PANEL_POSISI_PENANTANG)["name"], "sikap": "tolak", "teks": "dekat SL: " + ns})
    return out


def _papan(pair: str, jenis: str, ps: list[dict], fakta: str) -> str:
    baris = [f"- {_label_stage(p['stage'])} · {p['model']} [{p['sikap']}]: {p['teks']}" for p in ps]
    return (f"KASUS: {'ENTRY' if jenis == 'entry' else 'POSISI TERBUKA'} {pair}\nFAKTA PYTHON: {fakta}\nPERNYATAAN AWAL:\n" + "\n".join(baris))


SYSTEM = ("Kamu anggota tim trading AI yang sedang rapat keputusan. Tanggapi rekan secara langsung dan jujur, hanya berdasarkan data di papan rapat. "
          "Ubah pendapat bila argumen rekan kuat; pertahankan bila lemah. Jangan mengarang data. Balas HANYA JSON.")


def _p_ronde2(kasus: dict, p: dict, ingatan: str) -> str:
    rekan = [x["model"] for x in kasus["peserta"] if x["model"] != p["model"]]
    return (kasus["papan"] + f"\n\nKAMU: {p['model']} ({_label_stage(p['stage'])}); pendapat awalmu [{p['sikap']}].\n"
            + (f"INGATANMU (kasus serupa / pelajaran lalu):\n{ingatan}\n" if ingatan else "")
            + f"REKAN: {', '.join(rekan) or '-'}\n"
              "TUGAS: tanggapi 1-3 rekan secara langsung (sebut nama modelnya): setujui atau bantah dengan bukti dari papan. Lalu tentukan sikap akhirmu.\n"
              'Balas JSON: {"sikap":"masuk|tolak|ragu","tanggapan":[{"kepada":"nama_model","isi":"maks 25 kata"}],'
              '"ubah_pendapat":true,"alasan":"maks 25 kata","pertanyaan_ketua":""}'
            if kasus["jenis"] == "entry" else
            kasus["papan"] + f"\n\nKAMU: {p['model']} ({_label_stage(p['stage'])}); pendapat awalmu [{p['sikap']}] (masuk=HOLD, tolak=EXIT).\n"
            + (f"INGATANMU:\n{ingatan}\n" if ingatan else "") + f"REKAN: {', '.join(rekan) or '-'}\n"
              "TUGAS: tanggapi 1-3 rekan langsung (sebut nama modelnya) lalu tentukan sikap akhir: masuk=tetap HOLD, tolak=EXIT, ragu.\n"
              'Balas JSON: {"sikap":"masuk|tolak|ragu","tanggapan":[{"kepada":"nama_model","isi":"maks 25 kata"}],'
              '"ubah_pendapat":true,"alasan":"maks 25 kata","pertanyaan_ketua":""}')


def _ingatan(p: dict, pair: str) -> str:
    try:
        return _vo().blok_ingatan(f"{p['stage']}|{p['model']}", pair, 3)[:500]
    except Exception:                                                  # noqa: BLE001
        return ""


# ── jalankan rapat ──────────────────────────────────────────────────────
def jalankan(run_id: str, raw: dict, tp: dict, ent: dict, positions: list[dict], fakta_entry: dict[str, str], cepat: bool = False) -> dict | None:
    """Kembalikan notulen {'kasus': [...], 'teks': str, 'rapat_id': str} atau None bila tidak ada kasus / rapat dimatikan.
    cepat=True (jalur HOLD): keputusan atas posisi tidak boleh terlambat -> satu ronde saja dengan batas waktu pendek (TIER_RAPAT_HOLD_TIMEOUT_S, bawaan 20 dtk)."""
    if not aktif():
        return None
    o2 = _o2()
    try:
        if o2._lokal():                                                # satu model lokal: tidak mungkin diskusi nyata
            return None
    except Exception:                                                  # noqa: BLE001
        pass
    n_max = int(_f("TIER_RAPAT_MAX_KASUS", 3))
    daftar = [("entry", p) for p, t in ent.items() if t.get("tier") == "ketua"] + [("posisi", p) for p, t in tp.items() if t.get("tier") == "ketua"]
    daftar = daftar[:n_max]
    if not daftar:
        return None
    t0 = time.time()
    rapat_id = f"{int(t0)}-{run_id[-4:]}"
    kasus_l: list[dict] = []
    for jenis, pair in daftar:
        ps = pernyataan_entry(pair, raw) if jenis == "entry" else pernyataan_posisi(pair, raw)
        ps = [p for p in ps if p.get("model")][:7]
        if len(ps) < 2:
            continue
        fakta = (fakta_entry.get(pair) if jenis == "entry" else None) or ""
        if jenis == "posisi":
            pos = next((x for x in positions if str(x.get("pair")) == pair), {})
            fakta = (f"pnl={pos.get('pnl_pct')}% hold={pos.get('hold_min')}m puncak={pos.get('peak_pct')}% turun_dari_puncak={pos.get('retrace_from_peak')}% "
                     f"harga={pos.get('current_price')} SL={pos.get('stop_loss')} alasan_masuk={str(pos.get('entry_reason', ''))[:80]}")
        kasus_l.append({"jenis": jenis, "pair": pair, "peserta": ps, "fakta": fakta, "papan": _papan(pair, jenis, ps, fakta), "pernyataan": [dict(x) for x in ps],
                        "alasan_eskalasi": (ent if jenis == "entry" else tp).get(pair, {}).get("alasan", ""), "transkrip": []})
    if not kasus_l:
        return None
    absen: list[dict] = []                                             # anggota yang tidak menjawab: tercatat jelas, bukan hilang diam-diam
    for kunci in ("s1", "s2", "s3", "s4", "s6", "posisi"):
        for r_ in (raw.get(kunci) or {}).get("results") or []:
            if not r_.get("ok") and not str(r_.get("error", "")).startswith("dibatalkan"):
                absen.append({"stage": r_.get("stage_home") or kunci, "model": r_.get("model"), "alasan": str(r_.get("error", ""))[:60]})
    vo = _vo()
    try:
        from core.brain import v2_live as live
    except Exception:                                                  # noqa: BLE001
        live = None
    ketua_key = f"ketua|{o2.KETUA['name']}"
    peserta_keys = sorted({f"{p['stage']}|{p['model']}" for k in kasus_l for p in k['peserta']})
    try:                                                               # semua divisi sudah siap -> berkumpul di ruang rapat (animasi kantor)
        vo.catat_peristiwa("rapat_mulai", ketua_key, None, "Rapat keputusan dimulai", "", "keputusan", "info", None,
                           {"peserta": peserta_keys, "delay_s": 0, "ui": True})
    except Exception:                                                  # noqa: BLE001
        log.debug("[RAPAT] rapat_mulai gagal", exc_info=True)
    # ronde 2: tanggapan silang (paralel, semua peserta semua kasus)
    jobs: list[tuple[int, dict, str]] = []
    for ki, k in enumerate(kasus_l):
        for p in k["peserta"]:
            jobs.append((ki, p, _p_ronde2(k, p, _ingatan(p, k["pair"]))))
    t_rapat = _f("TIER_RAPAT_HOLD_TIMEOUT_S", 20) if cepat else _f("TIER_RAPAT_TIMEOUT_S", 55)
    res2 = vo._tanya_banyak([(p["model"], pr) for _, p, pr in jobs], SYSTEM, t_rapat)
    for (ki, p, _), r in zip(jobs, res2):
        k = kasus_l[ki]
        j = r.get("json") or {}
        if not (r.get("ok") and j):
            p["sikap_akhir"] = p["sikap"]
            continue
        sk = str(j.get("sikap", p["sikap"])).lower()
        p["sikap_akhir"] = sk if sk in ("masuk", "tolak", "ragu") else p["sikap"]
        p["berubah"] = bool(j.get("ubah_pendapat")) or p["sikap_akhir"] != p["sikap"]
        p["alasan"] = " ".join(str(j.get("alasan", "")).split())[:160]
        if j.get("pertanyaan_ketua"):
            p["pertanyaan_ketua"] = " ".join(str(j["pertanyaan_ketua"]).split())[:140]
        for t in (j.get("tanggapan") or [])[:3]:
            if isinstance(t, dict) and t.get("kepada") and t.get("isi"):
                k["transkrip"].append({"ronde": 2, "dari": p["model"], "dari_stage": p["stage"], "kepada": str(t["kepada"])[:40],
                                       "isi": " ".join(str(t["isi"]).split())[:200]})
    # ronde 3: adu argumen antara dua pihak paling berseberangan
    duel: list[tuple[int, dict, dict, str]] = []
    for ki, k in enumerate(kasus_l):
        m = [p for p in k["peserta"] if p.get("sikap_akhir") == "masuk"]
        t = [p for p in k["peserta"] if p.get("sikap_akhir") == "tolak"]
        if m and t:
            a, b = m[0], t[0]
            for x, y in ((a, b), (b, a)):
                diarahkan = [tr for tr in k["transkrip"] if tr["dari"] == y["model"] and (tr["kepada"] in x["model"] or x["model"] in tr["kepada"])]
                argumen = (diarahkan[0]["isi"] if diarahkan else y.get("alasan") or "")
                duel.append((ki, x, y, k["papan"] + f"\n\nKAMU: {x['model']} (sikap [{x['sikap_akhir']}]). {y['model']} [{y['sikap_akhir']}] berkata: \"{argumen}\".\n"
                             "Jawab LANGSUNG kepadanya dalam 1-2 kalimat berbasis data papan; boleh mengubah sikap. "
                             'Balas JSON: {"balasan":"...","sikap_akhir":"masuk|tolak|ragu"}'))
    if duel and not cepat:
        res3 = vo._tanya_banyak([(x["model"], pr) for _, x, _, pr in duel], SYSTEM, _f("TIER_RAPAT_TIMEOUT_S", 55))
        for (ki, x, y, _), r in zip(duel, res3):
            j = r.get("json") or {}
            if r.get("ok") and j.get("balasan"):
                kasus_l[ki]["transkrip"].append({"ronde": 3, "dari": x["model"], "dari_stage": x["stage"], "kepada": y["model"],
                                                 "isi": " ".join(str(j["balasan"]).split())[:240]})
                sk = str(j.get("sikap_akhir", x["sikap_akhir"])).lower()
                if sk in ("masuk", "tolak", "ragu"):
                    x["berubah"] = x.get("berubah") or sk != x["sikap_akhir"]
                    x["sikap_akhir"] = sk
    # notulen + pencatatan pembelajaran
    teks_k: list[str] = []
    for k in kasus_l:
        tally = {s: sum(1 for p in k["peserta"] if p.get("sikap_akhir", p["sikap"]) == s) for s in ("masuk", "tolak", "ragu")}
        k["tally"], k["bulat"] = tally, (tally["masuk"] == 0 or tally["tolak"] == 0)
        k["berubah"] = [p["model"] for p in k["peserta"] if p.get("berubah")]
        for tr in k["transkrip"]:                                         # catat sebagai peristiwa kantor + ingatan dua arah
            a = next((p for p in k["peserta"] if p["model"] == tr["dari"]), None)
            b = next((p for p in k["peserta"] if tr["kepada"] in p["model"] or p["model"] in tr["kepada"]), None)
            ak = f"{a['stage']}|{a['model']}" if a else None
            lk = f"{b['stage']}|{b['model']}" if b else None
            try:
                vo.catat_peristiwa("rapat_diskusi", ak, lk, f"[Rapat {k['pair']}] {tr['isi']}", "", f"rapat {k['pair']}",
                                   data={"rapat_id": rapat_id, "ronde": tr["ronde"], "pair": k["pair"], "jenis": k["jenis"]})
            except Exception:                                          # noqa: BLE001
                log.debug("[RAPAT] catat peristiwa gagal", exc_info=True)
            if live is not None and a:
                live.event(a["stage"], a["model"], "pesan", teks=f"[Rapat {k['pair']} → {tr['kepada']}] {tr['isi'][:150]}")
        ring = "; ".join(f"{p['model']}[{p.get('sikap_akhir', p['sikap'])}]" + ("*" if p.get("berubah") else "") for p in k["peserta"])
        beda = [f"{p['model']}: {p.get('alasan') or p['teks'][:80]}" for p in k["peserta"] if p.get("sikap_akhir") == "tolak"][:3]
        tanya = [f"{p['model']} bertanya: {p['pertanyaan_ketua']}" for p in k["peserta"] if p.get("pertanyaan_ketua")][:2]
        teks_k.append(f"- {k['pair']} ({'entry' if k['jenis'] == 'entry' else 'posisi'}): masuk/HOLD {tally['masuk']}, tolak/EXIT {tally['tolak']}, ragu {tally['ragu']}"
                      f"{' — SEPAKAT' if k['bulat'] else ' — BERBEDA PENDAPAT'}; {ring}"
                      + (f"; yang berubah pikiran(*): {', '.join(k['berubah'])}" if k["berubah"] else "")
                      + (f"; alasan penolak: {' | '.join(beda)}" if beda else "") + (f"; {' | '.join(tanya)}" if tanya else ""))
        for tr in k["transkrip"][-3:]:
            teks_k.append(f"    · {tr['dari']} → {tr['kepada']}: {tr['isi'][:140]}")
    t_anim = 5
    for k in kasus_l:
        for tr in k["transkrip"]:
            a_ = next((p for p in k["peserta"] if p["model"] == tr["dari"]), None)
            if a_:
                try:
                    vo.catat_peristiwa("rapat_bicara", f"{a_['stage']}|{a_['model']}", None, f"{k['pair']} → {tr['kepada']}: {tr['isi']}"[:200], "", "keputusan", "info", None,
                                       {"delay_s": t_anim, "ui": True})
                except Exception:                                      # noqa: BLE001
                    pass
                t_anim += 7
    teks = ("\nNOTULEN RAPAT KEPUTUSAN (diskusi dua arah antar anggota tim sebelum kamu memutuskan; pertimbangkan, tetapi kamu yang memutuskan):\n"
            + "\n".join(teks_k) + "\n"
            + (("Tidak hadir / gagal menjawab: " + "; ".join(f"{x['model']} ({x['stage']}: {x['alasan']})" for x in absen[:6]) + "\n") if absen else ""))
    return {"rapat_id": rapat_id, "ts": t0, "run_id": run_id, "kasus": kasus_l, "teks": teks[:2800], "ms": int((time.time() - t0) * 1000),
            "tidak_hadir": absen, "t_anim": t_anim}


def selesaikan(notulen: dict | None, keputusan: dict, ts_run: float) -> None:
    """Setelah Ketua memutuskan: tulis arsip rapat + ingatan semua peserta + Ketua."""
    if not notulen:
        return
    try:
        o2, vo = _o2(), _vo()
        ent = {str(e.get("pair")): e for e in keputusan.get("entries", [])}
        ex = {str(x.get("pair")): x for x in keputusan.get("exits", [])}
        ho = {str(h.get("pair")): h for h in keputusan.get("holds", [])}
        ketua_key = f"ketua|{o2.KETUA['name']}"
        for k in notulen["kasus"]:
            pair = k["pair"]
            if k["jenis"] == "entry":
                kep = "ENTRY" if pair in ent else "SKIP"
                alasan = str((ent.get(pair) or {}).get("reason", "") or keputusan.get("analysis", ""))[:240]
            else:
                kep = "EXIT" if pair in ex else "HOLD"
                alasan = str((ex.get(pair) or ho.get(pair) or {}).get("reason", "") or keputusan.get("analysis", ""))[:240]
            k["keputusan"], k["alasan_ketua"] = kep, alasan
            for p in k["peserta"]:
                sk = p.get("sikap_akhir", p["sikap"])
                sama = (sk == "masuk" and kep in ("ENTRY", "HOLD")) or (sk == "tolak" and kep in ("SKIP", "EXIT"))
                vo.ingat(f"{p['stage']}|{p['model']}", "rapat_keputusan",
                         f"Rapat {pair}: sikap akhir saya [{sk}]{' (berubah pikiran)' if p.get('berubah') else ''}; Ketua memutuskan {kep} "
                         f"({'sejalan' if sama else 'berbeda dengan saya'}): {alasan[:120]}. Hasil harga menyusul.", 5)
            vo.ingat(ketua_key, "rapat_keputusan",
                     f"Rapat {pair}: tim {k['tally']['masuk']} masuk/{k['tally']['tolak']} tolak; saya memutuskan {kep}: {alasan[:120]}. Hasil harga menyusul.", 5)
        try:
            ring = "; ".join(f"{k['pair']}: {k.get('keputusan')}" for k in notulen["kasus"])
            vo.catat_peristiwa("rapat_selesai", ketua_key, None, f"Rapat keputusan selesai — Ketua memutuskan {ring}"[:200], "", "keputusan", "info", None,
                               {"delay_s": int(notulen.get("t_anim", 8)) + 6, "ui": True})
        except Exception:                                              # noqa: BLE001
            log.debug("[RAPAT] rapat_selesai gagal", exc_info=True)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"rapat_id": notulen["rapat_id"], "ts": notulen["ts"], "ts_run": ts_run, "run_id": notulen["run_id"], "ms": notulen["ms"], "tidak_hadir": notulen.get("tidak_hadir"),
                                "kasus": [{"jenis": k["jenis"], "pair": k["pair"], "fakta": k["fakta"], "alasan_eskalasi": k["alasan_eskalasi"],
                                           "peserta": [{x: p.get(x) for x in ("stage", "model", "sikap", "sikap_akhir", "berubah", "teks", "alasan", "pertanyaan_ketua")} for p in k["peserta"]],
                                           "transkrip": k["transkrip"], "tally": k["tally"], "bulat": k["bulat"],
                                           "keputusan": k.get("keputusan"), "alasan_ketua": k.get("alasan_ketua")} for k in notulen["kasus"]]},
                               ensure_ascii=False) + "\n")
    except Exception:                                                  # noqa: BLE001
        log.warning("[RAPAT] selesaikan gagal", exc_info=True)


# ── pembelajaran dari hasil ─────────────────────────────────────────────
def _baca_jsonl(p: Path) -> list[dict]:
    out = []
    try:
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return out


def _benar(jenis: str, keputusan: str, f: float) -> bool:
    if jenis == "entry":
        return (keputusan == "ENTRY") == (f > BIAYA_ROUNDTRIP_PCT)
    return (keputusan == "HOLD") == (f >= 0)                            # HOLD benar bila harga tidak turun; EXIT benar bila harga turun


def tinjau_hasil() -> int:
    """Tulis pelajaran (benar/salah) ke ingatan peserta dan Ketua setelah label harga 4 jam/24 jam tersedia. Mengembalikan jumlah pelajaran baru."""
    rows = _baca_jsonl(LOG)
    if not rows:
        return 0
    try:
        labels = json.loads(LABELS.read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        return 0
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        st = {}
    n = 0
    vo, o2 = _vo(), _o2()
    for r in rows:
        for k in r.get("kasus", []):
            for h in ("f4", "f24"):
                kunci = f"{r['rapat_id']}|{k['pair']}|{h}"
                if st.get(kunci):
                    continue
                lb = labels.get(f"{r['ts_run']:.0f}|{'P:' if k['jenis'] == 'posisi' else ''}{k['pair']}") or {}
                f = _num(lb.get(h))
                if f is None or not k.get("keputusan"):
                    continue
                ok = _benar(k["jenis"], k["keputusan"], f)
                horizon = "4 jam" if h == "f4" else "24 jam"
                arti = ("harga naik" if f > 0 else "harga turun")
                benar_dgn = [p["model"] for p in k.get("peserta", []) if _benar(k["jenis"], "ENTRY" if p.get("sikap_akhir") == "masuk" and k["jenis"] == "entry" else
                             ("SKIP" if k["jenis"] == "entry" else ("HOLD" if p.get("sikap_akhir") == "masuk" else "EXIT")), f)]
                pel = (f"Hasil rapat {k['pair']} ({horizon} kemudian): keputusan Ketua {k['keputusan']} — {'BENAR' if ok else 'SALAH'} ({arti} {f:+.2f}%"
                       f"{', biaya pulang-pergi ~1,3%' if k['jenis'] == 'entry' else ''}). Yang sikapnya tepat: {', '.join(benar_dgn) or 'tidak ada'}.")
                for p in k.get("peserta", []):
                    sk = p.get("sikap_akhir") or p.get("sikap")
                    pas = p["model"] in benar_dgn
                    vo.ingat(f"{p['stage']}|{p['model']}", "rapat_hasil", pel + f" Sikap saya [{sk}] {'tepat' if pas else 'keliru'}.", 7 if not pas else 5)
                vo.ingat(f"ketua|{o2.KETUA['name']}", "rapat_hasil", pel, 8 if not ok else 6)
                try:
                    vo.catat_peristiwa("rapat_hasil", f"ketua|{o2.KETUA['name']}", None, pel, "", f"hasil rapat {k['pair']}",
                                       data={"rapat_id": r["rapat_id"], "pair": k["pair"], "horizon": h, "ok": ok, "f": f})
                except Exception:                                      # noqa: BLE001
                    pass
                st[kunci] = {"ts": time.time(), "ok": ok, "f": f}
                n += 1
    if n:
        try:
            STATE.parent.mkdir(parents=True, exist_ok=True)
            STATE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return n


def terbaru(n: int = 12) -> list[dict]:
    """Rapat terbaru beserta hasil harga yang sudah ada (untuk dashboard)."""
    rows = _baca_jsonl(LOG)[-n:]
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        st = {}
    out = []
    for r in reversed(rows):
        for k in r.get("kasus", []):
            k["hasil"] = {h: st.get(f"{r['rapat_id']}|{k['pair']}|{h}") for h in ("f4", "f24")}
        out.append(r)
    return out
