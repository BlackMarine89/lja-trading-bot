"""
Gerbang risiko orchestrator: menutup ENTRY, bukan membungkam EXIT.

═══════════════════════════════════════════════════════════════════════
BUKTI YANG MEMICU TES INI
═══════════════════════════════════════════════════════════════════════
/api/orchestrator_status, 30 Sep 2026 08:24:19

    entries=0  exits=0  holds=6
    analysis="Risk gate: COOLDOWN aktif"
    filter_calls=0  master_calls=0

Enam posisi terbuka, nol panggilan LLM. Gerbang risiko `return` sebelum
STAGE 3, jadi master decision tidak pernah jalan dan `exits` dijamin
kosong selama cooldown aktif.

Itu fail-OPEN berkostum fail-safe: posisi dibiarkan terbuka persis saat
keadaan sedang buruk dan tidak ada yang mengawasi. Pola kerugian 28 Sep
mekanismenya di sini.

Tes ini menjaga DUA sisi sekaligus, dan sisi kedua sama pentingnya:
    1. saat gerbang menutup, exit MASIH dinilai LLM
    2. saat gerbang menutup, TIDAK ADA entry yang lolos
Memperbaiki (1) dengan cara yang melanggar (2) berarti membongkar
guardrail — itu lebih buruk daripada cacat aslinya.
"""
from __future__ import annotations

import pytest

from core.brain import orchestrator as O


@pytest.fixture(autouse=True)
def _bersihkan_cache(monkeypatch, tmp_path):
    """
    Cache antar-tes dan penulisan state tidak boleh saling bocor.

    Cache orchestrator dipakai bersama seluruh modul (_cache/_cache_ts),
    jadi tanpa pembersihan ini tes kedua bisa membaca keputusan tes
    pertama dan lulus tanpa memanggil apa pun.
    """
    O._cache.clear()
    O._cache_ts.clear()
    monkeypatch.setattr(O, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(O, "_STATE_FILE", str(tmp_path / "s.json"))
    yield
    O._cache.clear()
    O._cache_ts.clear()


def _konteks(*, cooldown=False, n_pos=2, n_market=3):
    return {
        "market_data": [
            {"pair": f"C{i}/USDT", "price": 100.0 + i, "rsi": 55,
             "vol_ratio": 2.0, "atr_pct": 3.0}
            for i in range(n_market)
        ],
        "open_pairs": set(),
        "positions": [
            {"pair": f"P{i}/USDT", "pnl_pct": -2.0, "hold_min": 120,
             "entry_price": 100.0, "current_price": 98.0,
             "stop_loss": 94.0, "take_profit": 110.0}
            for i in range(n_pos)
        ],
        "news_items": [],
        "fng": {"value": 50, "label": "Neutral"},
        "memory_scores": {},
        "risk_state": {"consec_losses": 0, "in_cooldown": cooldown,
                       "daily_dd_pct": 0.0},
        "equity": 10000.0,
        "regime": "neutral",
    }


def _pasang_master(monkeypatch, hasil):
    """Ganti master decision; kembalikan pencatat berapa kali ia dipanggil."""
    dipanggil = []

    def _fake(shortlist, sentiment, risk, positions, equity, **kw):
        dipanggil.append({"shortlist": list(shortlist),
                          "positions": list(positions),
                          "gerbang": kw.get("gerbang_entry_tutup", ""),
                          "n_ditahan": kw.get("n_shortlist_ditahan", 0)})
        return hasil

    monkeypatch.setattr(O, "evaluate_master_decision", _fake)

    # Subagent lain di-stub supaya tes tidak menyentuh jaringan sama sekali.
    # filter_shortlist_pairs murni Python tapi menghitung RSI dari OHLCV
    # live, jadi ia juga distub: tes ini tentang gerbang risiko, bukan
    # tentang kualitas shortlist.
    monkeypatch.setattr(O, "get_sentiment_subagent",
                        lambda *a, **k: {"label": "Neutral", "score": 0})
    monkeypatch.setattr(
        O, "filter_shortlist_pairs",
        lambda md, op, rg=None: [
            {"pair": m.get("pair", ""), "price": m.get("price", 100.0),
             "atr_pct": m.get("atr_pct", 3.0)} for m in md
        ],
    )
    return dipanggil


# ── sisi 1: exit tidak boleh dibungkam ───────────────────────────────
def test_cooldown_tetap_memanggil_master_saat_ada_posisi(monkeypatch):
    dipanggil = _pasang_master(monkeypatch, {
        "entries": [], "exits": [{"pair": "P0/USDT", "reason": "rugi"}],
        "holds": [], "analysis": "tutup P0",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=2))

    assert len(dipanggil) == 1, (
        "Master tidak dipanggil saat cooldown. LLM tidak punya kesempatan "
        "memutuskan exit atas 2 posisi terbuka — cacat 30 Sep terulang."
    )
    assert out["exits"], (
        "exits kosong padahal LLM memerintahkan exit. Gerbang risiko "
        "membungkam jalur exit."
    )


def test_exit_dari_llm_tidak_dibuang_oleh_gerbang(monkeypatch):
    _pasang_master(monkeypatch, {
        "entries": [], "exits": [{"pair": "P0/USDT"}, {"pair": "P1/USDT"}],
        "holds": [], "analysis": "",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=2))
    assert len(out["exits"]) == 2


@pytest.mark.parametrize("sebab", [
    {"in_cooldown": True, "consec_losses": 0, "daily_dd_pct": 0.0},
    {"in_cooldown": False, "consec_losses": 5, "daily_dd_pct": 0.0},
    {"in_cooldown": False, "consec_losses": 0, "daily_dd_pct": 9.0},
])
def test_semua_sebab_blokir_tetap_membuka_jalur_exit(monkeypatch, sebab):
    """Tiga cabang gerbang harus berperilaku sama soal exit."""
    dipanggil = _pasang_master(monkeypatch, {
        "entries": [], "exits": [{"pair": "P0/USDT"}], "holds": [],
        "analysis": "",
    })
    ctx = _konteks(n_pos=1)
    ctx["risk_state"] = sebab
    out = O.run_orchestrator(ctx)
    assert len(dipanggil) == 1, f"master dilewati untuk sebab {sebab}"
    assert out["exits"], f"exit dibungkam untuk sebab {sebab}"


# ── sisi 2: entry tetap harus tertutup rapat ─────────────────────────
def test_entry_tidak_pernah_lolos_saat_gerbang_menutup(monkeypatch):
    """
    Ini yang menjaga perbaikan tidak berubah jadi pembongkaran guardrail.
    LLM di sini SENGAJA mengusulkan entry saat cooldown aktif.
    """
    _pasang_master(monkeypatch, {
        "entries": [{"pair": "C0/USDT", "size_pct": 5}],
        "exits": [], "holds": [], "analysis": "masuk C0",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=1))
    assert out["entries"] == [], (
        "Entry lolos saat cooldown aktif. Perbaikan jalur exit tidak boleh "
        "membongkar gerbang risiko — risiko baru harus tetap ditolak."
    )
    assert out["risk_ok"] is False
    assert out["entries_diblokir"] is True


def test_shortlist_dikosongkan_agar_llm_tak_dimintai_entry(monkeypatch):
    dipanggil = _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    O.run_orchestrator(_konteks(cooldown=True, n_pos=1, n_market=5))
    assert dipanggil[0]["shortlist"] == [], (
        "LLM masih diminta menilai entry yang pasti dibuang — token "
        "terbuang dan prompt jadi membingungkan."
    )
    assert dipanggil[0]["positions"], "posisi tidak ikut dikirim ke LLM"


# ── hemat: tanpa posisi, tidak perlu panggil LLM sama sekali ─────────
def test_tanpa_posisi_master_tidak_dipanggil(monkeypatch):
    dipanggil = _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=0))
    assert dipanggil == [], (
        "Master dipanggil padahal tidak ada posisi dan entry diblokir — "
        "biaya LLM tanpa keputusan yang mungkin."
    )
    assert out["exits"] == [] and out["entries"] == []


# ── jalan normal tidak boleh berubah ─────────────────────────────────
def test_tanpa_blokir_entry_tetap_lolos(monkeypatch):
    _pasang_master(monkeypatch, {
        "entries": [{"pair": "C0/USDT", "size_pct": 5}],
        "exits": [], "holds": [], "analysis": "ok",
    })
    out = O.run_orchestrator(_konteks(cooldown=False, n_pos=1))
    assert len(out["entries"]) == 1, "gerbang menutup entry padahal risiko OK"
    assert out["risk_ok"] is True
    assert out.get("entries_diblokir") is False


# ── pelaporan tidak boleh menyesatkan ────────────────────────────────
def test_shortlist_asli_tetap_dilaporkan_saat_ditahan(monkeypatch):
    """
    Saat entry diblokir, shortlist dikosongkan sebelum dikirim ke LLM.
    Yang DILAPORKAN harus tetap daftar aslinya — kalau tidak, dashboard
    menulis "Shortlist 0" dan itu bohong: filter menemukan 4 pair, hanya
    saja tidak ditawarkan. Nol karena tidak ada dan nol karena ditahan
    adalah dua keadaan berbeda.
    """
    _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=1, n_market=4))
    assert len(out["shortlist"]) == 4, (
        f"shortlist dilaporkan {out['shortlist']} — daftar asli hilang"
    )
    assert out["shortlist_ditahan"] is True


def test_shortlist_kosong_yang_ditahan_tidak_terbaca_sebagai_tak_ditahan(monkeypatch):
    """
    Perangkap kosong-vs-tidak-ada: shortlist asli yang KOSONG tetap
    berarti "ditahan". bool([]) adalah False dan akan melaporkan
    sebaliknya.
    """
    _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=1, n_market=0))
    assert out["shortlist"] == []
    assert out["shortlist_ditahan"] is True, (
        "shortlist asli kosong dilaporkan sebagai 'tidak ditahan' — "
        "bool([]) dipakai di tempat yang butuh `is not None`."
    )


def test_jalur_tanpa_posisi_juga_membawa_alasan_blokir(monkeypatch):
    """
    risk_ok=False tapi entries_diblokir=False akan jadi dua angka yang
    saling membantah di satu panel.
    """
    _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=0))
    assert out["risk_ok"] is False
    assert out["entries_diblokir"] is True
    assert out["alasan_blokir"], "alasan blokir tidak dilaporkan"


# ── LLM tidak boleh dinalar dari premis palsu ────────────────────────
def test_llm_diberi_tahu_entry_ditutup_bukan_kosong(monkeypatch):
    """
    Terukur di produksi 30 Sep: LLM menulis "Tidak ada kandidat pair yang
    lolos filter entry" padahal 20 pair lolos dan hanya ditahan. Prompt
    berbunyi "(tidak ada pair lolos gate)" karena shortlist dikosongkan.

    Penalaran itu DIJURNAL dan jadi bahan analisis performa. Premis palsu
    di sini mencemari justru data yang sedang diukur — jadi alasan gerbang
    harus sampai ke LLM.
    """
    dipanggil = _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    O.run_orchestrator(_konteks(cooldown=True, n_pos=2, n_market=5))
    assert dipanggil[0]["gerbang"], (
        "alasan gerbang tidak diteruskan ke LLM — ia akan menalar seolah "
        "tidak ada kandidat, padahal kandidatnya ditahan"
    )
    assert dipanggil[0]["n_ditahan"] == 5, (
        f"jumlah pair yang ditahan salah: {dipanggil[0]['n_ditahan']}"
    )


@pytest.fixture
def tangkap_prompt(monkeypatch):
    """
    Tangkap prompt yang dikirim ke LLM, tanpa panggilan jaringan.

    Yang distub `_call_with_fallback` (itu jalur nyatanya), BUKAN `_call_llm`.
    llm_self_review juga diblokir: ia disisipkan ke dalam prompt dan bisa
    memicu panggilan LLM sendiri — tes tidak boleh menyentuh jaringan.
    """
    import sys

    simpan = {}
    monkeypatch.setattr(O, "_call_with_fallback",
                        lambda prompt, system="": simpan.setdefault("p", prompt) and None)
    monkeypatch.setitem(sys.modules, "core.brain.llm_self_review", None)
    return simpan


def test_prompt_menyebut_ditahan_bukan_tidak_lolos(tangkap_prompt):
    O.evaluate_master_decision(
        [], {"label": "Neutral"}, {"pair_scores": {}},
        [{"pair": "P0/USDT", "pnl_pct": -1.0}], 10000.0,
        gerbang_entry_tutup="COOLDOWN aktif", n_shortlist_ditahan=7,
    )
    p = tangkap_prompt.get("p", "")
    assert p, "prompt tidak tertangkap — jalur panggilan berubah"
    assert "DITAHAN" in p.upper(), f"prompt tidak menyatakan ditahan: {p[:300]}"
    assert "COOLDOWN aktif" in p, "alasan gerbang tidak muncul di prompt"
    assert "7 pair" in p, "jumlah pair yang ditahan tidak disebut"
    assert "tidak ada pair lolos gate" not in p, (
        "prompt masih memakai kalimat premis palsu"
    )


def test_tanpa_gerbang_kalimat_lama_tetap_dipakai(tangkap_prompt):
    """Jalan normal tidak boleh berubah kata-katanya."""
    O.evaluate_master_decision(
        [], {"label": "Neutral"}, {"pair_scores": {}},
        [{"pair": "P0/USDT", "pnl_pct": -1.0}], 10000.0,
    )
    p = tangkap_prompt.get("p", "")
    assert "tidak ada pair lolos gate" in p
    assert "DITAHAN" not in p.upper()


def test_kunci_cache_membedakan_keadaan_gerbang(monkeypatch):
    """
    Shortlist kosong + posisi sama menghasilkan kunci identik kalau keadaan
    gerbang tidak ikut. Akibatnya keputusan beserta ALASANNYA dipakai ulang
    lintas keadaan — jurnal lalu mencatat alasan yang tidak sesuai.
    """
    dipanggil = _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "",
    })
    ctx = _konteks(cooldown=True, n_pos=1, n_market=0)
    O.run_orchestrator(ctx)
    ctx2 = _konteks(cooldown=False, n_pos=1, n_market=0)
    O.run_orchestrator(ctx2)
    assert len(dipanggil) == 2, (
        "keputusan dari keadaan gerbang berbeda dipakai ulang dari cache"
    )


# ── state untuk dashboard ────────────────────────────────────────────
def test_state_ditulis_juga_saat_gerbang_menutup(monkeypatch):
    """
    Dashboard paling butuh data justru saat ada yang salah. State yang
    hanya ditulis di jalur sukses akan diam persis saat diperlukan.
    """
    import json
    import os

    _pasang_master(monkeypatch, {
        "entries": [], "exits": [], "holds": [], "analysis": "x",
    })
    O.run_orchestrator(_konteks(cooldown=True, n_pos=0))
    assert os.path.exists(O._STATE_FILE), "state tidak ditulis di jalur blokir"
    d = json.loads(open(O._STATE_FILE).read())
    assert d["risk_ok"] is False
    assert "COOLDOWN" in d["analysis"].upper()


def test_gagal_menulis_state_tidak_menjatuhkan_pipeline(monkeypatch):
    """Pencatatan tidak boleh jadi jalur kritis."""
    monkeypatch.setattr(O, "_STATE_DIR", "/jalur/yang/tidak/mungkin/ada")
    monkeypatch.setattr(O, "_STATE_FILE", "/jalur/yang/tidak/mungkin/ada/s.json")
    _pasang_master(monkeypatch, {
        "entries": [], "exits": [{"pair": "P0/USDT"}], "holds": [],
        "analysis": "",
    })
    out = O.run_orchestrator(_konteks(cooldown=True, n_pos=1))
    assert out["exits"], "kegagalan mencatat ikut membatalkan keputusan"
