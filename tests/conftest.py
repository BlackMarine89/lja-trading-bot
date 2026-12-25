"""Shared pytest hooks — relax runtime lock for isolation unit tests."""

from __future__ import annotations

import os

import socket as _socket

import pytest

# Tes tidak boleh menghubungi bursa atau layanan lain: hasilnya jadi berubah-ubah dan IP pengguna bisa diblokir bursa.
_getaddrinfo_asli, _connect_asli = _socket.getaddrinfo, _socket.socket.connect
_LOKAL = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "", None}


def _getaddrinfo_lokal(host, *a, **k):
    if (host.decode() if isinstance(host, bytes) else host) not in _LOKAL:
        raise _socket.gaierror(f"jaringan dimatikan saat tes: {host}")
    return _getaddrinfo_asli(host, *a, **k)


def _connect_lokal(self, alamat):
    if self.family in (_socket.AF_INET, _socket.AF_INET6) and alamat[0] not in _LOKAL:
        raise OSError(f"jaringan dimatikan saat tes: {alamat[0]}")
    return _connect_asli(self, alamat)


_socket.getaddrinfo, _socket.socket.connect = _getaddrinfo_lokal, _connect_lokal

os.environ.setdefault("COST_PROFILE_ENABLED", "0")   # uji lain tidak boleh memanggil gerbang biaya/ menulis log nyata
os.environ.setdefault("TIER_SHADOW_LOG", "/tmp/jarvis_tier_shadow_test.jsonl")   # uji tidak menulis log bayangan nyata
os.environ.setdefault("ORCH_V2_STRUKTUR", "lama")   # uji orkestra memakai susunan lama; uji susunan v3.1 memuat ulang modul dengan env v31


# 13 Okt 2026: modul otonomi/struktur/ide/rekan menulis ke berkas data nyata dan memanggil LLM nyata bila _tick() dijalankan tes.
# Semua jalur ditunjuk ke direktori sementara dan semua mode dimatikan secara bawaan; tes yang membutuhkannya menyalakan sendiri.
import tempfile as _tf
_TMP_T = _tf.mkdtemp(prefix="jarvis_test_")
for _k, _v in {"STRUKTUR_ROSTER": "roster.json", "STRUKTUR_USUL": "struktur_usul.json", "STRUKTUR_TINJAU": "struktur_tinjau", "IDE_LOG": "ide.jsonl", "IDE_KLAIM": "ide_klaim",
               "REKAN_DIR": "rekan", "OTONOM_BUKU": "otonom_buku.jsonl", "OTONOM_STATE": "otonom_state.json", "OTONOM_BEKU": "otonom_beku",
               "BAYANGAN_OUT": "bayangan.jsonl", "BAYANGAN_RINGKAS": "bayangan_ringkas.json", "GAYA_REGISTRI": "gaya_pair.json", "ATURAN_BERKAS": "aturan.json", "EKSPLORASI_BERKAS": "eksplorasi.jsonl", "ATURAN_BUKU": "aturan_buku.jsonl", "ATURAN_KLAIM": "aturan_klaim", "GAYA_HASIL": "gaya_hasil.jsonl", "ARAH_PASAR_BERKAS": "arah_pasar.json", "GAYA_BUKTI": "gaya_bukti.json", "BELAJAR_BERKAS": "trade_belajar.jsonl", "KURVA_BELAJAR_BERKAS": "kurva_belajar.json", "V2_KARTU_SKOR_PATH": "v2_kartu_skor.json", "PY_SETELAN_BERKAS": "python_setelan.json", "GEMINI_KUOTA_BERKAS": "gemini_kuota.json"}.items():
    os.environ[_k] = os.path.join(_TMP_T, _v)
for _k in ("STRUKTUR_MODE", "IDE_MODE", "OTONOM_MODE", "REKAN_MODE", "SHORT_MODE", "ATURAN_MODE", "COST_EXPLORE_MODE", "SKENARIO_MODE", "ARAH_PASAR_MODE", "BELAJAR_MODE", "PUSAT_MEMORI_MODE", "HISTORIS_MODE", "GEMINI_MODE", "DERIVATIF_MODE", "PENGUMUMAN_MODE"):
    os.environ[_k] = "off"
os.environ["ORCH_V2_KETUA_CADANGAN"] = ""
os.environ["KETUA_REKAM"] = "off"
os.environ["KETUA_QWEN"] = "off"
os.environ["KETUA_JEV"] = "off"                            # tes tidak boleh memanggil Ketua Jev (berbayar)
os.environ["QWEN_CLOUD_URL"] = ""                          # tes tidak memakai Qwen Cloud (berbayar) sebagai cadangan tim                            # tes tidak boleh memanggil Ketua Qwen (berbayar)                           # tes tidak boleh menulis rekaman Ketua nyata                    # Ketua cadangan cloud (setelan produksi) tidak dipanggil dalam uji
os.environ["LIVE_PNL_STATS_EPOCH_TS"] = "1780351852"          # epoch riwayat produksi (reset) tidak boleh memengaruhi uji
os.environ["V2_TRADES_PATH"] = os.path.join(_TMP_T, "trades_kosong.jsonl")   # laporan keuangan uji tidak membaca trades nyata


@pytest.fixture(autouse=True)
def _runtime_authority_for_unit_tests(request, monkeypatch):
    """Managers tested without main.py boot should not require process lock."""
    mod = getattr(request.node, "module", None)
    if mod is not None and mod.__name__ == "test_runtime_authority":
        return
    monkeypatch.setenv("RUNTIME_AUTHORITY_ENFORCE", "0")


# 5 Okt 2026: otak aturan (hermes_brain_run) dipensiunkan; source._baca_ekor() kini
# mengembalikan kosong secara bawaan. Tes yang MEMANG menguji jalur baca lama
# (gate/exits/watchlist) menyalakannya eksplisit; perilaku bawaan diuji di
# tests/test_brain_aturan_pensiun.py.
import os as _os_cf
_os_cf.environ.setdefault("OFFICE_DISABLE", "1")   # scheduler kantor tidak boleh jalan saat tes
import pytest as _pytest


@_pytest.fixture(autouse=True)
def _rule_brain_input_untuk_tes_jalur_lama(request, monkeypatch):
    nama = request.node.fspath.basename if hasattr(request.node, "fspath") else ""
    if nama in ("test_brain_exits.py", "test_brain_gate_integration.py", "test_brain_watchlist.py"):
        monkeypatch.setenv("RULE_BRAIN_INPUT", "1")
    yield


# 6 Okt 2026: Orchestrator V2 menjadi pemutus bawaan (ORCH_MASTER=v2). Tes lama menstub
# evaluate_master_decision (V1); tanpa ini run_orchestrator akan memanggil panel V2 SUNGGUHAN (cloud).
# Tes V2 memanggil evaluate_master_decision_v2 langsung dan tidak terpengaruh.
@_pytest.fixture(autouse=True)
def _orch_master_v1_untuk_tes_lama(monkeypatch):
    monkeypatch.setenv("ORCH_MASTER", "v1")
    yield


# 6 Okt 2026: tes yang memanggil run_orchestrator menulis data/brain/orchestrator_state.json ASLI
# (state dashboard + bacaan orchestrator_poll bot yang sedang berjalan). Arahkan ke direktori sementara.
@_pytest.fixture(autouse=True)
def _orch_state_ke_tmp(tmp_path, monkeypatch):
    try:
        import core.brain.orchestrator as _o
        monkeypatch.setattr(_o, "_STATE_DIR", str(tmp_path))
        monkeypatch.setattr(_o, "_STATE_FILE", str(tmp_path / "orchestrator_state.json"))
        monkeypatch.setattr(_o, "_HOLD_STATE_FILE", str(tmp_path / "orchestrator_hold_state.json"))
        import core.experiments.orchestrator_poll as _op
        monkeypatch.setattr(_op, "_HOLD_FILE", str(tmp_path / "orchestrator_hold_state.json"))
    except Exception:
        pass
    yield


# 6 Okt 2026: Orchestrator V2 menulis ke berkas statistik, memori keputusan (SQLite), dan jejak percakapan di
# data/brain. Tes memakai pair sintetis (AAA/USDT dst.) — arahkan semua ke direktori sementara supaya tidak
# mencemari data bot yang sebenarnya.
@_pytest.fixture(autouse=True)
def _v2_penyimpanan_ke_tmp(tmp_path, monkeypatch):
    try:
        from core.brain import llm_team_stats as _s, v2_live as _l, v2_memory as _m
        monkeypatch.setattr(_s, "RUNS_PATH", str(tmp_path / "v2_runs.jsonl"))
        monkeypatch.setattr(_s, "QUALITY_PATH", str(tmp_path / "v2_quality.json"))
        monkeypatch.setattr(_s, "LABELS_PATH", str(tmp_path / "v2_labels.json"))
        monkeypatch.setattr(_s, "_maybe_refresh_quality", lambda: None)
        monkeypatch.setattr(_l, "LIVE_PATH", str(tmp_path / "v2_live.json"))
        monkeypatch.setattr(_l, "HOLD_LIVE_PATH", str(tmp_path / "v2_live_hold.json"))
        monkeypatch.setattr(_l, "CHAT_PATH", str(tmp_path / "v2_chat.jsonl"))
        monkeypatch.setattr(_m, "DB_PATH", str(tmp_path / "v2_memory.db"))
        monkeypatch.setattr(_s, "LABELS_PATH", str(tmp_path / "v2_labels.json"))
        from core.brain import v2_experience as _x
        monkeypatch.setattr(_x, "OUT_PATH", str(tmp_path / "v2_experience.json"))
        _x._cache.update(ts=0.0, data=None)
    except Exception:
        pass
    yield


# Ambang yang menjadi asumsi tes kunci profit; bawaan program sekarang lebih longgar (mulai puncak 1-2,5%).
_AMBANG_KUNCI_PROFIT = {"PROFIT_FLOOR_MIN_PEAK_PCT": 0.003, "PROFIT_WATCH_TRIGGER_PCT": 0.003, "PROFIT_WATCH_RETRACE_PCT": 0.0025,
                        "PROFIT_WATCH_MIN_LOCK_PCT": 0.001, "LIVE_EARLY_SL_RATCHET_ENABLED": True,
                        "PROFIT_LOCK_RETRACE": 0.006, "CONSENSUS_PROFIT_LOCK_RETRACE": 0.006,
                        "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM": False,
                        "SPIKE_GIVEBACK_ARM_PEAK_PCT": 0.01, "SPIKE_GIVEBACK_LADDER_PEAK_PCT": 0.017,
                        "SPIKE_GIVEBACK_WARN_PROFIT_PCT": 0.017, "SPIKE_GIVEBACK_EXIT_PROFIT_PCT": 0.015}
_BERKAS_KUNCI_PROFIT = {"test_profit_watch.py", "test_exit_engine_stabilization.py", "test_consensus_early_lock.py",
                        "test_spike_giveback_exit.py", "test_opn_exit_regression.py", "test_operational_reconciliation.py"}


@pytest.fixture(autouse=True)
def _ambang_kunci_profit(request, monkeypatch):
    if request.node.path.name in _BERKAS_KUNCI_PROFIT:
        import config
        for nama, nilai in _AMBANG_KUNCI_PROFIT.items():
            monkeypatch.setattr(config, nama, nilai, raising=False)
