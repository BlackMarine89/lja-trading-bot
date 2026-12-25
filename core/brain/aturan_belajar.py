"""aturan_belajar.py - Ketua "mengubah Python" dengan belajar dari pengalaman, lewat ATURAN yang aman (bukan menyunting kode sumber).

Mengapa bukan menulis kode bebas: kode buatan LLM yang dijalankan di bot bisa membuka posisi, menghapus berkas, atau membocorkan kunci. Maka Ketua
menulis ATURAN dalam bahasa kondisi JSON yang ditafsirkan Python (tanpa eval/exec), memakai fitur yang diizinkan, dengan aksi yang hanya bisa MENGETATKAN:
  VETO_ENTRY   : kandidat yang cocok dibuang sebelum dinilai tim (mengurangi risiko)
  TINJAU       : posisi yang cocok tidak boleh diputus "sehat oleh Python"; wajib ditinjau tim/Ketua (menambah perhatian)
  CATATAN      : kandidat/posisi yang cocok diberi catatan di prompt (saran)
  GAYA         : mengganti gaya trading kandidat yang cocok (INTRADAY/SWING_PENDEK/SWING_PANJANG)
Aturan tidak bisa membuat entry, melonggarkan gerbang, mengubah ukuran, menyentuh lantai keselamatan, atau menimpa SL/TP.

Siklus belajar: (1) tambang pola dari pengalaman (bayangan + trade) -> kandidat aturan; (2) Ketua meninjau dan boleh menulis aturan sendiri;
(3) uji historis (bukti statistik: n, rata-rata, batas CI90); (4) status 'uji' (hanya mencatat apa yang akan dilakukan) -> 'aktif' bila bukti kuat;
(5) pantau: bila kandidat yang diveto ternyata untung (counterfactual) aturan dinonaktifkan otomatis; (6) semua tercatat; aturan kedaluwarsa 14 hari kecuali bukti baru.
Laju: maksimal 5 aturan aktif dan 1 aturan baru per hari.
"""
from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from pathlib import Path

log = logging.getLogger("aturan_belajar")

_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("ATURAN_BERKAS", str(_REPO / "data/brain/aturan_belajar.json")))
KLAIM = Path(os.environ.get("ATURAN_KLAIM", str(_REPO / "data/brain/aturan_klaim")))
BUKU = Path(os.environ.get("ATURAN_BUKU", str(_REPO / "data/brain/aturan_buku.jsonl")))

AKSI = ("VETO_ENTRY", "TINJAU", "CATATAN", "GAYA")
FITUR_KANDIDAT = {"rsi": float, "vol_ratio": float, "atr_pct": float, "change_24h": float, "net_rr": float, "sl_pct": float, "target_pct": float,
                  "adx4": float, "efisiensi": float, "atr4": float, "selaras": int, "jam_wib": int, "setup": str, "gaya": str, "arah": str,
                  "skenario": str, "pola": str, "bias_searah": int, "adx1": float, "vol1": float, "rsi_slope": float}
FITUR_POSISI = {"pnl_pct": float, "hold_min": float, "peak_pct": float, "retrace": float, "dsl": float, "gaya": str, "arah": str, "pqs": float}
OPS = (">", ">=", "<", "<=", "==", "!=", "in")
MAKS_AKTIF = 5
JEDA_BARU_S = 24 * 3600
KEDALUWARSA_S = 14 * 86400
UJI_MIN_S = 6 * 3600          # minimal di status 'uji' sebelum boleh aktif
MIN_N = 15
GAYA_SAH = ("INTRADAY", "SWING_PENDEK", "SWING_PANJANG")


def aktif() -> bool:
    return os.environ.get("ATURAN_MODE", "on").strip().lower() in ("on", "1", "true")


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _baca() -> dict:
    try:
        return json.loads(BERKAS.read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return {"aturan": [], "terakhir_baru": 0.0, "versi": 0}


def _simpan(d: dict) -> None:
    BERKAS.parent.mkdir(parents=True, exist_ok=True)
    # nama sementara unik: bot (beberapa thread) & dashboard bisa menyimpan bersamaan
    tmp = BERKAS.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, BERKAS)


def buku(event: str, **kw) -> None:
    try:
        BUKU.parent.mkdir(parents=True, exist_ok=True)
        with BUKU.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "event": event, **kw}, ensure_ascii=False) + "\n")
    except Exception:                                              # noqa: BLE001
        pass


# ───────────────────────── bahasa kondisi (tanpa eval) ─────────────────────────

def validasi_kondisi(k, fitur: dict, kedalaman: int = 0) -> str | None:
    """None bila sah; selain itu alasan penolakan. Bentuk: {"all":[...]} | {"any":[...]} | {"not":k} | {"f":nama,"op":op,"v":nilai}."""
    if kedalaman > 3 or not isinstance(k, dict):
        return "kondisi terlalu dalam/bukan objek"
    if "all" in k or "any" in k:
        L = k.get("all", k.get("any"))
        if not isinstance(L, list) or not (1 <= len(L) <= 5):
            return "all/any harus berisi 1-5 kondisi"
        for x in L:
            e = validasi_kondisi(x, fitur, kedalaman + 1)
            if e:
                return e
        return None
    if "not" in k:
        return validasi_kondisi(k["not"], fitur, kedalaman + 1)
    nama, op, v = k.get("f"), k.get("op"), k.get("v")
    if nama not in fitur:
        return f"fitur tidak diizinkan: {nama}"
    if op not in OPS:
        return f"operator tidak sah: {op}"
    tipe = fitur[nama]
    if op == "in":
        if not isinstance(v, list) or not v or len(v) > 8:
            return "operator in butuh daftar 1-8 nilai"
        return None if all(isinstance(x, (str,) if tipe is str else (int, float)) for x in v) else "tipe nilai salah"
    if tipe is str:
        return None if (op in ("==", "!=") and isinstance(v, str)) else "fitur teks hanya ==/!= dengan teks"
    return None if isinstance(v, (int, float)) and not isinstance(v, bool) else "nilai harus angka"


def cocok(k: dict, f: dict) -> bool:
    """Evaluasi kondisi terhadap dict fitur; fitur yang tidak ada -> kondisi itu salah (aturan tidak berlaku)."""
    if "all" in k:
        return all(cocok(x, f) for x in k["all"])
    if "any" in k:
        return any(cocok(x, f) for x in k["any"])
    if "not" in k:
        return not cocok(k["not"], f)
    v0 = f.get(k["f"])
    if v0 is None:
        return False
    op, v = k["op"], k["v"]
    try:
        if op == "in":
            return v0 in v
        if isinstance(v, str):
            return (v0 == v) if op == "==" else (v0 != v)
        v0 = float(v0)
        return {">": v0 > v, ">=": v0 >= v, "<": v0 < v, "<=": v0 <= v, "==": v0 == v, "!=": v0 != v}[op]
    except (TypeError, ValueError):
        return False


def _menyebut(k: dict, nama: str) -> bool:
    if "all" in k or "any" in k:
        return any(_menyebut(x, nama) for x in k.get("all", k.get("any", [])))
    if "not" in k:
        return _menyebut(k["not"], nama)
    return k.get("f") == nama


def _arah_tetap(k: dict) -> str | None:
    """Arah yang dikunci kondisi (syarat 'arah ==' tunggal atau di dalam 'all' teratas); None bila tidak dikunci."""
    syarat = k.get("all", []) if "all" in k else [k]
    for x in syarat:
        if isinstance(x, dict) and x.get("f") == "arah" and x.get("op") == "==" and isinstance(x.get("v"), str):
            return x["v"]
    return None


def berlaku_untuk(a: dict, f: dict) -> bool:
    """Aturan tanpa syarat 'arah' ditulis dari pengalaman LONG: tidak boleh memveto kandidat SHORT (mis. 'RSI>75 & volume lemah' justru setup short yang sah).
    Untuk menyasar short, aturan harus menyebut arah secara eksplisit."""
    if a.get("aksi") == "VETO_ENTRY" and not _menyebut(a.get("kondisi") or {}, "arah"):
        return f.get("arah", "long") == "long"
    return True


def teks_kondisi(k: dict) -> str:
    if "all" in k:
        return " DAN ".join("(" + teks_kondisi(x) + ")" for x in k["all"])
    if "any" in k:
        return " ATAU ".join("(" + teks_kondisi(x) + ")" for x in k["any"])
    if "not" in k:
        return "TIDAK (" + teks_kondisi(k["not"]) + ")"
    return f"{k['f']} {k['op']} {k['v']}"


# ───────────────────────── fitur kandidat & posisi ─────────────────────────

def fitur_kandidat(s: dict, biaya: dict | None, jam: int | None = None) -> dict:
    """Satukan data kandidat (shortlist) dan hasil gerbang biaya menjadi dict fitur yang diizinkan."""
    b = biaya or {}
    gf = b.get("gaya_fitur") or {}
    arah = "short" if str(s.get("arah") or b.get("arah") or "").lower() == "short" else "long"
    selaras = None
    if gf.get("align") is not None:
        selaras = 1 if ((gf["align"] == -1) if arah == "short" else (gf["align"] == 1)) else (-1 if gf["align"] != 0 else 0)
    f = {"rsi": s.get("rsi"), "vol_ratio": s.get("vol_ratio"), "atr_pct": s.get("atr_pct"), "change_24h": s.get("change_24h"),
         "net_rr": b.get("net_rr"), "sl_pct": b.get("sl_pct"), "target_pct": b.get("target_pct"), "adx4": gf.get("adx"),
         "efisiensi": gf.get("efisiensi"), "atr4": gf.get("atr_pct"), "selaras": selaras,
         "jam_wib": jam if jam is not None else time.localtime().tm_hour, "setup": s.get("setup"), "gaya": b.get("gaya"), "arah": arah,
         "skenario": s.get("skenario"), "bias_searah": s.get("bias_searah"), "pola": (s.get("skenario_fitur") or {}).get("pola_utama"), "adx1": (s.get("skenario_fitur") or {}).get("adx"), "vol1": (s.get("skenario_fitur") or {}).get("vol"),
         "rsi_slope": (s.get("skenario_fitur") or {}).get("rsi_slope")}
    return {k: v for k, v in f.items() if v is not None}


def fitur_posisi(p: dict) -> dict:
    f = {"pnl_pct": p.get("pnl_pct"), "hold_min": p.get("hold_min"), "peak_pct": p.get("peak_pct"), "retrace": p.get("retrace_from_peak"),
         "pqs": p.get("pqs"), "gaya": p.get("gaya"), "arah": str(p.get("direction") or "long").lower()}
    try:
        cur, sl = float(p.get("current_price") or 0), float(p.get("stop_loss") or 0)
        if cur > 0 and sl > 0:
            f["dsl"] = (sl / cur - 1) * 100 if f["arah"] == "short" else (cur / sl - 1) * 100
    except (TypeError, ValueError):
        pass
    return {k: v for k, v in f.items() if v is not None}


# ───────────────────────── penerapan di jalur keputusan ─────────────────────────

def _aturan(status: tuple[str, ...]) -> list[dict]:
    return [a for a in _baca()["aturan"] if a.get("status") in status]


def dilewati_pergantian(a: dict) -> bool:
    """5 Nov 2026 (Pemilik: "kenapa bot tidak mau entry long"): aturan ber-kolom kecuali_pergantian tidak berlaku selama pergantian arah ke arah itu
    aktif (core/brain/pergantian_arah) — mis. #13 "jangan mengejar long" saat pasar naik serempak dan kandidat long 24 jam terbukti lebih baik."""
    arah = a.get("kecuali_pergantian")
    if not arah:
        return False
    try:
        from core.brain import pergantian_arah as _pa
        return _pa.status().get("arah") == arah
    except Exception:                                              # noqa: BLE001
        return False


def terapkan_kandidat(cand: list[dict], biaya: dict[str, dict]) -> tuple[list[dict], list[dict], dict[str, list[str]]]:
    """Kembalikan (kandidat_lolos, dibuang[{pair,id,alasan}], catatan{pair:[teks]}). Status 'uji' hanya mencatat (tidak membuang)."""
    if not aktif() or not cand:
        return list(cand), [], {}
    rules = [a for a in _aturan(("uji", "aktif")) if not dilewati_pergantian(a)]
    if not rules:
        return list(cand), [], {}
    d = _baca()
    lolos, dibuang, catatan = [], [], {}
    ubah = False
    for s in cand:
        pair = str(s.get("pair"))
        f = fitur_kandidat(s, biaya.get(pair))
        veto = None
        for a in rules:
            try:
                if not berlaku_untuk(a, f) or not cocok(a["kondisi"], f):
                    continue
            except Exception:                                      # noqa: BLE001
                continue
            if a["aksi"] == "VETO_ENTRY":
                a.setdefault("stat", {})["cocok"] = a.get("stat", {}).get("cocok", 0) + 1
                ubah = True
                if a["status"] == "aktif":
                    veto = veto or a
                else:
                    buku("uji_cocok", id=a["id"], pair=pair, fitur=f)
            elif a["aksi"] == "CATATAN" and a["status"] == "aktif":
                catatan.setdefault(pair, []).append(f"aturan #{a['id']}: {a.get('alasan', '')[:120]}")
            elif a["aksi"] == "GAYA" and a["status"] == "aktif" and a.get("gaya") in GAYA_SAH:
                b = biaya.get(pair)
                if isinstance(b, dict):
                    b["gaya"], b["gaya_alasan"] = a["gaya"], f"aturan #{a['id']}"
        if veto:
            dibuang.append({"pair": pair, "id": veto["id"], "alasan": f"aturan #{veto['id']}: {veto.get('alasan', '')[:120]} [{teks_kondisi(veto['kondisi'])}]"})
            veto["stat"]["diveto"] = veto["stat"].get("diveto", 0) + 1
            buku("veto", id=veto["id"], pair=pair, fitur=f)
        else:
            lolos.append(s)
    if ubah or dibuang:
        _simpan(d)
    return lolos, dibuang, catatan


def posisi_tinjau(p: dict) -> tuple[bool, str]:
    """True + alasan bila aturan TINJAU aktif mengharuskan posisi ini ditinjau (tidak boleh 'sehat oleh Python')."""
    if not aktif():
        return False, ""
    f = fitur_posisi(p)
    for a in _aturan(("aktif",)):
        if a["aksi"] == "TINJAU":
            try:
                if cocok(a["kondisi"], f):
                    return True, f"aturan #{a['id']}: {a.get('alasan', '')[:100]}"
            except Exception:                                      # noqa: BLE001
                continue
    return False, ""


def blok_prompt() -> str:
    rs = [a for a in _aturan(("aktif",)) if not dilewati_pergantian(a)]
    if not rs:
        return ""
    return ("\nATURAN YANG TELAH DIPELAJARI TIM (disusun dari pengalaman, sudah diuji; ditegakkan Python):\n" +
            "\n".join(f"- #{a['id']} [{a['aksi']}] {a.get('alasan', '')[:110]} — jika {teks_kondisi(a['kondisi'])}" for a in rs[:6]) + "\n")


# ───────────────────────── bukti statistik ─────────────────────────

def _ci(x: list[float], b: int = 300, seed: int = 5) -> tuple[float, float]:
    rng = random.Random(seed)
    m = sorted(sum(rng.choice(x) for _ in x) / len(x) for _ in range(b))
    return m[int(0.10 * b)], m[int(0.90 * b) - 1]


def sampel_bayangan(hari: float = 21.0) -> list[dict]:
    """Hasil simulasi bayangan yang memiliki fitur (dari catatan gerbang sesudah fitur dicatat)."""
    try:
        from core.brain import v2_bayangan as vb
        return [d for d in vb.hasil(hari) if d.get("fitur")]
    except Exception:                                              # noqa: BLE001
        return []


def _stat(x: list[float]) -> tuple[float, float]:
    n = len(x)
    m = sum(x) / n
    v = sum((a - m) ** 2 for a in x) / (n - 1) if n > 1 else 0.0
    return m, v


def uji(kondisi: dict, aksi: str, sampel: list[dict] | None = None) -> dict:
    """Uji historis aturan pada sampel bayangan. VETO terbukti bila: kelompok cocok rugi bersih (batas atas CI90 < 0), jauh lebih buruk dari sisanya
    (selisih z <= -2,58 ~ p<0,005 satu sisi), dan POLA SAMA di kedua separuh waktu (separuh lama & baru) -> melindungi dari kebetulan/penyesuaian-berlebih."""
    S = sampel if sampel is not None else sampel_bayangan()
    S = sorted(S, key=lambda d: d.get("ts", 0))
    if aksi == "VETO_ENTRY":
        # 18 Okt 2026 (Review #3): bandingkan hanya dengan kandidat SEARAH yang memang bisa diveto aturan ini (arah eksplisit, atau long bila
        # aturan tidak menyebut arah — lihat berlaku_untuk). Sebelumnya veto short dibandingkan dengan sisa yang didominasi long rugi, sehingga
        # #14 (short mengejar, z -7 searah) gagal uji stabilitas dan turun ke 'uji'.
        arah = _arah_tetap(kondisi) or (None if _menyebut(kondisi, "arah") else "long")
        if arah:
            S = [d for d in S if (d.get("arah") or (d.get("fitur") or {}).get("arah") or "long") == arah]
    cocok_x, sisa, tag = [], [], []
    for d in S:
        f = dict(d["fitur"])
        f.setdefault("net_rr", d.get("net_rr"))
        f.setdefault("gaya", d.get("gaya"))
        f.setdefault("arah", d.get("arah", "long"))
        c = cocok(kondisi, f)
        (cocok_x if c else sisa).append(float(d.get("net", 0)))
        tag.append(c)
    out = {"n_total": len(S), "n_cocok": len(cocok_x), "n_sisa": len(sisa)}
    if len(cocok_x) < MIN_N or len(sisa) < MIN_N:
        return {**out, "ok": False, "alasan": f"sampel kurang (cocok {len(cocok_x)}, sisa {len(sisa)}; butuh >= {MIN_N})"}
    rata, v1 = _stat(cocok_x)
    rata_sisa, v0 = _stat(sisa)
    lo, hi = _ci(cocok_x)
    se = (v1 / len(cocok_x) + v0 / len(sisa)) ** 0.5
    z = (rata - rata_sisa) / se if se > 0 else 0.0
    out.update(rata_cocok=round(rata, 2), ci90=[round(lo, 2), round(hi, 2)], rata_sisa=round(rata_sisa, 2), z=round(z, 2))
    if aksi != "VETO_ENTRY":
        return {**out, "ok": True, "alasan": "aksi non-veto: cukup sampel"}
    h = len(S) // 2                                                    # stabilitas waktu: pola harus ada di separuh lama DAN separuh baru
    stabil = True
    for a, b in ((0, h), (h, len(S))):
        c_ = [float(S[i].get("net", 0)) for i in range(a, b) if tag[i]]
        s_ = [float(S[i].get("net", 0)) for i in range(a, b) if not tag[i]]
        if len(c_) < MIN_N // 2 or len(s_) < MIN_N // 2 or not (sum(c_) / len(c_) < 0 and sum(c_) / len(c_) < sum(s_) / len(s_)):
            stabil = False
    out["stabil_waktu"] = stabil
    ok = hi < 0 and rata < rata_sisa and z <= -2.58 and stabil
    return {**out, "ok": ok, "alasan": "rugi bersih, jauh lebih buruk dari sisanya, stabil di dua separuh waktu" if ok else "bukti tidak cukup (rugi/z/stabilitas)"}


def tambang(sampel: list[dict] | None = None, maks: int = 3) -> list[dict]:
    """Cari pola (batang keputusan satu fitur) yang membuat hasil bayangan rugi; kembalikan kandidat aturan VETO terbukti statistik."""
    S = sampel if sampel is not None else sampel_bayangan()
    if len(S) < 60:
        return []
    hasil = []
    angka = ["rsi", "vol_ratio", "atr_pct", "change_24h", "adx4", "efisiensi", "atr4", "net_rr"]
    for fn in angka:
        vals = sorted({round(float(d["fitur"][fn]), 1) for d in S if d["fitur"].get(fn) is not None})
        if len(vals) < 8:
            continue
        for q in (0.25, 0.5, 0.75):
            th = vals[int(q * (len(vals) - 1))]
            for op in ("<=", ">="):
                kond = {"f": fn, "op": op, "v": th}
                u = uji(kond, "VETO_ENTRY", S)
                if u["ok"]:
                    hasil.append({"kondisi": kond, "aksi": "VETO_ENTRY", "bukti": u, "skor": u["rata_sisa"] - u["rata_cocok"]})
    for fn in ("setup", "gaya"):                                   # 'arah' saja TIDAK ditambang: memveto satu arah penuh = mematikan separuh strategi (lihat terlalu_umum)
        for v in {d["fitur"].get(fn) or d.get(fn) for d in S if (d["fitur"].get(fn) or d.get(fn))}:
            kond = {"f": fn, "op": "==", "v": v}
            u = uji(kond, "VETO_ENTRY", S)
            if u["ok"]:
                hasil.append({"kondisi": kond, "aksi": "VETO_ENTRY", "bukti": u, "skor": u["rata_sisa"] - u["rata_cocok"]})
    hasil.sort(key=lambda x: -x["skor"])
    return hasil[:maks]


# ───────────────────────── usulan, putusan, pantau ─────────────────────────

def terlalu_umum(k: dict) -> bool:
    """VETO dengan satu syarat 'arah' saja (mis. arah == long) memblokir seluruh arah itu. 17 Okt 2026: aturan #3 'arah == long' aktif dan memveto
    SEMUA long berhari-hari walau uji ulangnya sudah gagal. Pilihan porsi long/short adalah tugas kecenderungan pasar, bukan aturan veto."""
    return isinstance(k, dict) and k.get("f") == "arah"


def ajukan(daftar: list[dict], sumber: str = "ketua") -> list[int]:
    """Terima usulan aturan (maks 2 sekali masuk). Sahkan skema; simpan sebagai status 'uji'."""
    if not aktif() or not isinstance(daftar, list):
        return []
    d = _baca()
    now = time.time()
    ids = []
    for u in daftar[:2]:
        if not isinstance(u, dict) or u.get("aksi") not in AKSI:
            continue
        fitur = FITUR_POSISI if u["aksi"] == "TINJAU" else FITUR_KANDIDAT
        e = validasi_kondisi(u.get("kondisi"), fitur)
        if e:
            buku("tolak_skema", alasan=e, usulan=u)
            continue
        if u["aksi"] == "GAYA" and u.get("gaya") not in GAYA_SAH:
            continue
        if u["aksi"] == "VETO_ENTRY" and terlalu_umum(u.get("kondisi")):
            buku("tolak_skema", alasan="terlalu umum (veto satu arah penuh)", usulan=u)
            continue
        if any(a.get("kondisi") == u["kondisi"] and a.get("aksi") == u["aksi"] and a.get("status") in ("uji", "aktif") for a in d["aturan"]):
            continue
        aid = (max([a["id"] for a in d["aturan"]]) + 1) if d["aturan"] else 1
        d["aturan"].append({"id": aid, "aksi": u["aksi"], "kondisi": u["kondisi"], "alasan": str(u.get("alasan") or "")[:200], "gaya": u.get("gaya"),
                            "sumber": sumber, "status": "uji", "dibuat": now, "stat": {}, "bukti": u.get("bukti")})
        ids.append(aid)
        buku("usul", id=aid, aksi=u["aksi"], kondisi=u["kondisi"], sumber=sumber, alasan=u.get("alasan"))
    if ids:
        d["versi"] = d.get("versi", 0) + 1
        _simpan(d)
    return ids


def putuskan(sekarang: float | None = None) -> list[int]:
    """Aturan 'uji' -> 'aktif' bila lewat masa uji dan bukti statistik kuat (VETO) / valid (lainnya); laju 1 aturan baru per hari, maksimal 5 aktif."""
    now = sekarang or time.time()
    d = _baca()
    diaktifkan = []
    for a in d["aturan"]:
        if a["status"] != "uji" or now - a["dibuat"] < UJI_MIN_S:
            continue
        if len([x for x in d["aturan"] if x["status"] == "aktif"]) >= MAKS_AKTIF or now - d.get("terakhir_baru", 0) < JEDA_BARU_S:
            continue
        u = uji(a["kondisi"], a["aksi"])
        a["bukti"] = u
        if a["aksi"] == "VETO_ENTRY" and terlalu_umum(a["kondisi"]):
            a["status"], a["alasan_nonaktif"] = "ditolak", "terlalu umum (veto satu arah penuh)"
            buku("tolak", id=a["id"], bukti=u)
            continue
        if a["aksi"] == "VETO_ENTRY" and not u["ok"]:
            a["status"], a["alasan_nonaktif"] = "ditolak", u["alasan"]
            buku("tolak", id=a["id"], bukti=u)
            continue
        if a["aksi"] != "VETO_ENTRY" and u["n_total"] < 30:
            continue
        a["status"], a["aktif_sejak"] = "aktif", now
        d["terakhir_baru"] = now
        diaktifkan.append(a["id"])
        buku("aktif", id=a["id"], aksi=a["aksi"], kondisi=a["kondisi"], bukti=u)
        try:
            from core.ops.telegram_notifier import send_telegram_message
            send_telegram_message(f"📐 <b>Aturan baru aktif #{a['id']}</b> [{a['aksi']}]\n{a.get('alasan', '')}\nJika {teks_kondisi(a['kondisi'])}\nBukti: {u.get('alasan')} (n={u.get('n_cocok')}, rata {u.get('rata_cocok')}%)")
        except Exception:                                          # noqa: BLE001
            pass
    if diaktifkan:
        d["versi"] = d.get("versi", 0) + 1
    _simpan(d)
    return diaktifkan


def pantau(sekarang: float | None = None) -> list[tuple[int, str]]:
    """Aturan aktif dievaluasi ulang: VETO yang kini tidak lagi terbukti (counterfactual membaik) dinonaktifkan; yang kedaluwarsa tanpa bukti baru dimatikan."""
    now = sekarang or time.time()
    d = _baca()
    out = []
    for a in d["aturan"]:
        if a["status"] != "aktif":
            continue
        u = uji(a["kondisi"], a["aksi"]) if a["aksi"] == "VETO_ENTRY" else {"ok": True}
        if a["aksi"] == "VETO_ENTRY" and terlalu_umum(a["kondisi"]):
            a["status"], a["alasan_nonaktif"] = "nonaktif", "terlalu umum (veto satu arah penuh)"
            out.append((a["id"], "nonaktif"))
            buku("nonaktif", id=a["id"], bukti=u)
        elif a["aksi"] == "VETO_ENTRY" and u.get("n_cocok", 0) >= MIN_N and u.get("rata_cocok", -1) > 0:
            a["status"], a["alasan_nonaktif"] = "nonaktif", f"kandidat yang diveto ternyata untung (rata {u['rata_cocok']}%)"
            out.append((a["id"], "nonaktif"))
            buku("nonaktif", id=a["id"], bukti=u)
        elif a["aksi"] == "VETO_ENTRY" and now < float(a.get("kunci_sampai") or 0):
            # 19 Okt 2026 (Review #8): aturan yang diaktifkan review dengan bukti trade nyata dikunci sementara dari turun-uji karena
            # bayangan belum memodelkan tangga/lantai; tetap dinonaktifkan bila kandidat yang diveto ternyata untung (cabang di atas).
            a["bukti"] = u
        elif a["aksi"] == "VETO_ENTRY" and u.get("n_cocok", 0) >= MIN_N and not u.get("ok"):
            # 17 Okt 2026: bukti berbalik (uji ulang gagal) -> kembali ke masa uji; hanya aktif lagi bila lolos uji di putuskan()
            a["status"], a["alasan_nonaktif"], a["dibuat"] = "uji", f"uji ulang gagal: {u.get('alasan')}", now
            out.append((a["id"], "uji"))
            buku("turun_uji", id=a["id"], bukti=u)
        elif now - a.get("aktif_sejak", now) > KEDALUWARSA_S and not (a["aksi"] == "VETO_ENTRY" and u.get("ok")):
            a["status"], a["alasan_nonaktif"] = "kedaluwarsa", "tanpa bukti baru > 14 hari"
            out.append((a["id"], "kedaluwarsa"))
            buku("kedaluwarsa", id=a["id"])
        elif a["aksi"] == "VETO_ENTRY":
            a["bukti"] = u
    if out:
        d["versi"] = d.get("versi", 0) + 1
    _simpan(d)
    return out


def status() -> dict:
    d = _baca()
    return {"aktif": aktif(), "versi": d.get("versi", 0), "aturan": [{k: a.get(k) for k in ("id", "aksi", "status", "alasan", "sumber", "kondisi", "stat", "bukti", "alasan_nonaktif")} for a in d["aturan"][-12:]]}


# ───────────────────────── Ketua meninjau & menulis aturan ─────────────────────────

def blok_untuk_ketua(sampel: list[dict] | None = None) -> str:
    S = sampel if sampel is not None else sampel_bayangan()
    L = [f"AKSI yang diizinkan: {', '.join(AKSI)} (hanya mengetatkan/menambah perhatian). FITUR KANDIDAT: {', '.join(FITUR_KANDIDAT)}. FITUR POSISI (untuk TINJAU): {', '.join(FITUR_POSISI)}.",
         f"Bentuk kondisi: {{\"all\":[{{\"f\":\"rsi\",\"op\":\">\",\"v\":70}}, ...]}} (all/any/not, operator {', '.join(OPS)}).",
         f"Sampel pengalaman bayangan berfitur: {len(S)}."]
    for t in tambang(S):
        L.append(f"POLA TERTAMBANG: jika {teks_kondisi(t['kondisi'])} -> rata hasil bersih {t['bukti']['rata_cocok']}% (CI90 {t['bukti']['ci90']}, n={t['bukti']['n_cocok']}) vs sisanya {t['bukti']['rata_sisa']}%")
    rs = status()["aturan"]
    if rs:
        L.append("ATURAN SAAT INI: " + "; ".join(f"#{a['id']} {a['aksi']} {a['status']}: {teks_kondisi(a['kondisi'])}" for a in rs))
    return "\n".join(L)


def tinjau_ketua(tanya=None) -> list[int]:
    """Ketua menulis aturan dari pengalaman (kandidat tambang + pengamatan sendiri). Hasil masuk status 'uji'. Tidak melempar."""
    if not aktif():
        return []
    try:
        if tanya is None:                                          # klaim berkas: satu tinjauan per 10 jam walau banyak proses/utas
            try:
                if time.time() - KLAIM.stat().st_mtime < 10 * 3600:
                    return []
            except OSError:
                pass
            KLAIM.parent.mkdir(parents=True, exist_ok=True)
            KLAIM.write_text(str(time.time()), encoding="utf-8")
        from core.brain import v2_office as vo
        o2 = vo._o2()
        tanya = tanya or vo._tanya_banyak
        # kandidat tambang otomatis langsung diajukan (tetap lewat masa uji + uji statistik ulang saat putusan)
        S = sampel_bayangan()
        ids = ajukan([{"aksi": t["aksi"], "kondisi": t["kondisi"], "alasan": "pola tertambang dari pengalaman: " + teks_kondisi(t["kondisi"]), "bukti": t["bukti"]} for t in tambang(S, 1)], "tambang")
        prompt = (blok_untuk_ketua(S) + "\n\nKamu Ketua. Pelajari pola di atas dan pengalaman timmu; tulis maksimal 2 aturan baru yang masuk akal secara trading (bukan kebetulan statistik). "
                  'Balas HANYA JSON: {"penilaian":"2 kalimat","aturan":[{"aksi":"VETO_ENTRY|TINJAU|CATATAN|GAYA","kondisi":{...},"alasan":"...","gaya":"hanya untuk aksi GAYA"}]}')
        r = tanya([(o2.KETUA["name"], prompt)], "Kamu Ketua perusahaan trading AI yang belajar dari pengalaman. Balas HANYA JSON.", 90)[0]
        j = (r.get("json") or {}) if r.get("ok") else {}
        ids += ajukan(j.get("aturan") or [], "ketua")
        buku("tinjau", penilaian=str(j.get("penilaian") or "")[:300], n_usulan=len(ids))
        return ids
    except Exception:                                              # noqa: BLE001
        log.debug("[ATURAN] tinjau gagal", exc_info=True)
        return []


def tick(sekarang: float | None = None) -> list[str]:
    did: list[str] = []
    if not aktif():
        return did
    try:
        if putuskan(sekarang):
            did.append("aturan_aktif")
        if pantau(sekarang):
            did.append("aturan_pantau")
    except Exception:                                              # noqa: BLE001
        log.error("[ATURAN] tick gagal", exc_info=True)
    return did
