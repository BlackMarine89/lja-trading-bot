"""
Uji modul produk tanpa GUI.

Qt butuh display; yang diuji di sini adalah lapisan yang menentukan
KESELAMATAN dan KEBENARAN ANGKA — dan itu semua bisa diuji headless:

  * kredensial tidak pernah bocor ke disk / log
  * kunci ber-izin withdraw DITOLAK, termasuk saat pemeriksaan gagal
  * gerbang paper tidak bisa dilewati dengan memutar jam
  * angka yang tidak diketahui tampil "—", bukan 0,00
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

AKAR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AKAR / "produk"))
sys.path.insert(0, str(AKAR))


# ── keystore: rahasia tidak boleh menyentuh disk ─────────────────────
def test_metadata_tidak_pernah_memuat_rahasia(tmp_path, monkeypatch):
    from jarvis_gui import keystore

    monkeypatch.setattr(keystore, "_META_DIR", tmp_path)
    monkeypatch.setattr(keystore, "_META_PATH", tmp_path / "account.json")

    keystore._tulis_meta({"key_last4": "wXYZ", "tersimpan": True})
    isi = (tmp_path / "account.json").read_text()
    for terlarang in ("api_secret", "secret", "api_key"):
        assert terlarang not in isi, f"metadata memuat '{terlarang}'"


def test_metadata_lama_yang_tercemar_dibersihkan_saat_dibaca(tmp_path, monkeypatch):
    """
    Pertahanan berlapis: kalau versi lama sempat menulis rahasia, jangan
    sebarkan saat dibaca.
    """
    from jarvis_gui import keystore

    p = tmp_path / "account.json"
    p.write_text(json.dumps({"api_key": "BOCOR", "secret": "BOCOR", "key_last4": "1234"}))
    monkeypatch.setattr(keystore, "_META_PATH", p)

    d = keystore.baca_meta()
    assert "api_key" not in d and "secret" not in d
    assert d.get("key_last4") == "1234"


def test_redaksi_menghapus_kunci_dari_log(monkeypatch):
    """Pembeli akan mengirim screenshot log saat minta bantuan."""
    from jarvis_gui import keystore

    monkeypatch.setattr(keystore, "baca_kredensial",
                        lambda: ("KUNCIRAHASIA123", "SECRETRAHASIA456"))
    teks = "GET /order key=KUNCIRAHASIA123 sig=SECRETRAHASIA456 ok"
    hasil = keystore.redaksi(teks)
    assert "KUNCIRAHASIA123" not in hasil
    assert "SECRETRAHASIA456" not in hasil


def test_kredensial_kosong_ditolak(monkeypatch):
    from jarvis_gui import keystore

    with pytest.raises(keystore.KeystoreError):
        keystore.simpan_kredensial("", "x" * 20)


# ── validasi kunci: gagal TERTUTUP ───────────────────────────────────
def test_izin_withdraw_tidak_pernah_aman():
    from jarvis_gui.bybit_check import HasilValidasi

    h = HasilValidasi(ok=True, boleh_withdraw=True)
    assert not h.aman_disimpan, "kunci ber-withdraw dianggap aman"


def test_izin_tidak_diketahui_tidak_pernah_aman():
    """
    Ini menyangkut uang orang lain: 'tidak tahu' harus diperlakukan sama
    dengan 'tidak aman', bukan sebaliknya.
    """
    from jarvis_gui.bybit_check import HasilValidasi

    h = HasilValidasi(ok=True, boleh_withdraw=None)
    assert not h.aman_disimpan


def test_hanya_trade_only_yang_aman():
    from jarvis_gui.bybit_check import HasilValidasi

    assert HasilValidasi(ok=True, boleh_withdraw=False).aman_disimpan


@pytest.mark.parametrize("k,s", [("", ""), ("abc", "def"), ("x" * 20, "")])
def test_input_cacat_ditolak_tanpa_menyentuh_jaringan(k, s):
    from jarvis_gui import bybit_check

    h = bybit_check.validate(k, s)
    assert not h.aman_disimpan


# ── gerbang paper ────────────────────────────────────────────────────
@pytest.fixture
def ctl(tmp_path, monkeypatch):
    from jarvis_gui import botctl

    monkeypatch.setattr(botctl, "_STATE_DIR", tmp_path)
    monkeypatch.setattr(botctl, "_GATE_PATH", tmp_path / "gate.json")
    c = botctl.BotController(tmp_path)
    (tmp_path / "data" / "live").mkdir(parents=True, exist_ok=True)
    return c


def _pasang_trade(ctl, n):
    p = ctl.repo / "data" / "live" / "closed_positions.json"
    p.write_text(json.dumps({"closed_positions": [{"pnl": 1.0} for _ in range(n)]}))


def test_live_terkunci_di_awal(ctl):
    st = ctl.status_gerbang()
    assert not st.syarat_terpenuhi
    assert not ctl.buka_live()[0]


def test_lompatan_jam_besar_ditolak(ctl):
    """
    Memutar jam sistem tidak boleh membuka gerbang. Penambahan di atas
    satu jam sekali panggil ditolak.
    """
    from jarvis_gui.botctl import MIN_JAM_PAPER

    ctl.catat_waktu_jalan(MIN_JAM_PAPER * 3600 * 2)      # sekali lompat
    assert ctl.status_gerbang().jam_paper == 0.0


def test_waktu_wajar_terakumulasi(ctl):
    for _ in range(10):
        ctl.catat_waktu_jalan(60)
    assert ctl.status_gerbang().jam_paper == pytest.approx(600 / 3600, abs=1e-6)


def test_jam_cukup_tapi_trade_kurang_tetap_terkunci(ctl):
    from jarvis_gui.botctl import MIN_JAM_PAPER

    for _ in range(int(MIN_JAM_PAPER) + 1):
        ctl.catat_waktu_jalan(3600)
    _pasang_trade(ctl, 1)
    assert not ctl.status_gerbang().syarat_terpenuhi


def test_trade_cukup_tapi_jam_kurang_tetap_terkunci(ctl):
    from jarvis_gui.botctl import MIN_TRADE_PAPER

    _pasang_trade(ctl, MIN_TRADE_PAPER + 10)
    assert not ctl.status_gerbang().syarat_terpenuhi


def test_kedua_syarat_terpenuhi_membuka_live(ctl):
    from jarvis_gui.botctl import MIN_JAM_PAPER, MIN_TRADE_PAPER

    for _ in range(int(MIN_JAM_PAPER) + 1):
        ctl.catat_waktu_jalan(3600)
    _pasang_trade(ctl, MIN_TRADE_PAPER)
    assert ctl.status_gerbang().syarat_terpenuhi
    assert ctl.buka_live()[0]


def test_start_live_ditolak_saat_gerbang_terkunci(ctl):
    ok, pesan = ctl.start("live")
    assert not ok
    assert "terkunci" in pesan.lower()


# ── mode uji: harus sulit diaktifkan, mustahil tidak terlihat ────────
@pytest.mark.parametrize("nilai", [
    "", "1", "true", "ya", "on", "saya-paham", "SAYA-PAHAM-INI-MELEWATI-PENGAMAN",
])
def test_mode_uji_tidak_aktif_karena_nilai_asal(ctl, monkeypatch, nilai):
    """
    Nilainya sengaja panjang dan persis. '1' atau 'true' tidak boleh
    melewati pengaman — itu terlalu mudah terjadi tanpa sengaja.
    """
    monkeypatch.setenv("JARVIS_MODE_UJI", nilai)
    assert not ctl.mode_uji()
    assert not ctl.status_gerbang().syarat_terpenuhi


def test_mode_uji_aktif_dengan_frasa_persis(ctl, monkeypatch):
    monkeypatch.setenv("JARVIS_MODE_UJI", "saya-paham-ini-melewati-pengaman")
    st = ctl.status_gerbang()
    assert st.uji
    assert st.syarat_terpenuhi
    assert "MODE UJI" in st.alasan()


def test_mode_uji_selalu_terlihat_di_alasan(ctl, monkeypatch):
    """
    Pengaman yang dilewati diam-diam adalah pengaman yang suatu hari lupa
    dikembalikan. Statusnya harus selalu bisa dibaca UI.
    """
    monkeypatch.setenv("JARVIS_MODE_UJI", "saya-paham-ini-melewati-pengaman")
    assert ctl.status_gerbang().uji is True


def test_tanpa_variabel_gerbang_tetap_normal(ctl, monkeypatch):
    monkeypatch.delenv("JARVIS_MODE_UJI", raising=False)
    assert not ctl.status_gerbang().uji


# ── peluncuran bot: cacat yang HANYA muncul di komputer pengguna ─────
#
# Di dalam paket PyInstaller, sys.executable = LJATradingBot.exe.
# Memanggilnya dengan "main.py" membuka GUI KEDUA dan bot tidak pernah
# jalan — tanpa error, tanpa gejala, selain tidak ada transaksi selamanya.
#
# Di komputer pengembang kedua jalur sama-sama berhasil, jadi cacat ini
# mustahil ketahuan tanpa tes yang memalsukan kondisi "sudah dibundel".

def _tangkap_perintah(ctl, monkeypatch, frozen: bool):
    """Jalankan start() dan kembalikan daftar argumen Popen-nya."""
    import subprocess

    from jarvis_gui import botctl, keystore

    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(sys, "executable", "/palsu/LJATradingBot.exe")
    monkeypatch.setattr(keystore, "env_untuk_bot",
                        lambda: {"BYBIT_API_KEY": "k", "BYBIT_API_SECRET": "s"})
    (ctl.repo / "main.py").write_text("# stub", encoding="utf-8")

    ditangkap: dict = {}

    class _Proc:
        stdout = None

        def poll(self):
            return None

    def _popen(perintah, **kw):
        ditangkap["perintah"] = perintah
        ditangkap["cwd"] = kw.get("cwd")
        return _Proc()

    monkeypatch.setattr(botctl.subprocess, "Popen", _popen)
    ok, pesan = ctl.start("paper")
    assert ok, pesan
    return ditangkap


def test_saat_dibundel_tidak_meluncurkan_main_py(ctl, monkeypatch):
    """
    INTI CACATNYA: memanggil .exe dengan 'main.py' hanya membuka GUI lagi.
    """
    d = _tangkap_perintah(ctl, monkeypatch, frozen=True)
    perintah = d["perintah"]
    assert not any(str(a).endswith("main.py") for a in perintah), (
        f"paket meluncurkan main.py lewat .exe — akan membuka GUI kedua: {perintah}"
    )


def test_saat_dibundel_memakai_bendera_bot(ctl, monkeypatch):
    from jarvis_gui.app import BENDERA_BOT

    d = _tangkap_perintah(ctl, monkeypatch, frozen=True)
    assert BENDERA_BOT in d["perintah"], (
        f"bendera bot tidak dikirim; .exe akan membuka GUI: {d['perintah']}"
    )


def test_dari_sumber_tetap_meluncurkan_main_py(ctl, monkeypatch):
    """Kontrol: jalur pengembang tidak boleh ikut berubah."""
    d = _tangkap_perintah(ctl, monkeypatch, frozen=False)
    assert any(str(a).endswith("main.py") for a in d["perintah"])


def test_start_gagal_sopan_tanpa_kredensial(ctl, monkeypatch):
    """
    Setelah pengguna menghapus kunci lewat menu, tombol Mulai harus gagal
    dengan pesan yang bisa dimengerti — bukan traceback.
    """
    from jarvis_gui import keystore

    monkeypatch.setattr(
        keystore, "env_untuk_bot",
        lambda: (_ for _ in ()).throw(keystore.KeystoreError("Belum ada kredensial tersimpan.")),
    )
    (ctl.repo / "main.py").write_text("# stub", encoding="utf-8")
    ok, pesan = ctl.start("paper")
    assert not ok
    assert "kredensial" in pesan.lower()


def test_titik_masuk_bundel_tanpa_impor_relatif():
    """
    PyInstaller menjalankan titik masuk sebagai `__main__` tanpa konteks
    paket, jadi impor relatif di dalamnya GAGAL:

        ImportError: attempted relative import with no known parent package

    Cacat ini tidak pernah muncul di komputer pengembang, karena di sana
    aplikasi dijalankan lewat `python -m produk.jarvis_gui.app` yang
    justru MEMBERI konteks paket. Ia hanya muncul setelah dibundel.
    """
    import ast

    from jarvis_gui import app as _app

    launcher = Path(_app.__file__).resolve().parent.parent / "jarvis_launcher.py"
    assert launcher.is_file(), "jarvis_launcher.py hilang — titik masuk bundel"

    pohon = ast.parse(launcher.read_text(encoding="utf-8"))
    relatif = [
        n for n in ast.walk(pohon)
        if isinstance(n, ast.ImportFrom) and (n.level or 0) > 0
    ]
    assert not relatif, (
        f"titik masuk memuat {len(relatif)} impor relatif — akan gagal saat dibundel"
    )


def test_build_memakai_launcher_bukan_app():
    """
    Kalau titik masuk build dikembalikan ke app.py, cacat impor relatif
    kembali — dan baru ketahuan di komputer pengguna.
    """
    src = (Path(__file__).resolve().parents[1] / "build_windows.py").read_text(
        encoding="utf-8"
    )
    assert "jarvis_launcher.py" in src, "build tidak memakai launcher"
    baris_entry = [
        b for b in src.splitlines()
        if "perintah.append" in b and "jarvis_gui" in b and "app.py" in b
    ]
    assert not baris_entry, f"build masih memakai app.py sebagai titik masuk: {baris_entry}"


def test_launcher_bisa_menemukan_paket():
    """Launcher harus menyiapkan sys.path sebelum mengimpor paketnya."""
    src = (Path(__file__).resolve().parents[1] / "jarvis_launcher.py").read_text(
        encoding="utf-8"
    )
    assert "_MEIPASS" in src, "launcher tidak menangani jalur bundel PyInstaller"
    assert "jarvis_gui" in src


def test_bendera_bot_dikenali_app(monkeypatch):
    """
    Bendera hanya berguna kalau app.py benar-benar membacanya. Kalau
    konstanta ini berubah di satu sisi saja, bot berhenti jalan diam-diam.
    """
    from jarvis_gui import app

    assert app.BENDERA_BOT.startswith("--")
    src = (Path(app.__file__)).read_text(encoding="utf-8")
    assert "BENDERA_BOT in sys.argv" in src, (
        "app.py tidak lagi memeriksa bendera — proses bot akan membuka GUI"
    )


# ── datafeed: None bukan nol ─────────────────────────────────────────
def test_fmt_none_bukan_nol():
    from jarvis_gui.datafeed import fmt

    assert fmt(None) == "—"
    assert fmt(None, " USDT") == "—"
    assert fmt(0.0) == "0.00"          # nol sungguhan tetap nol


def test_snapshot_kosong_tidak_mengarang_angka(tmp_path):
    from jarvis_gui.datafeed import DataFeed

    r = DataFeed(tmp_path).snapshot().ringkasan
    assert r.ekuitas is None
    assert r.pnl_bersih is None
    assert r.win_rate is None
    assert r.berjalan is False


def test_profit_factor_tanpa_kerugian_tetap_None(tmp_path):
    """
    Menampilkan 'tak hingga' ke pembeli memberi kesan sistem sempurna.
    Artinya cuma 'belum pernah rugi' — dan itu sementara.
    """
    from jarvis_gui.datafeed import DataFeed

    d = tmp_path / "data" / "live"
    d.mkdir(parents=True)
    (d / "closed_positions.json").write_text(
        json.dumps({"closed_positions": [{"pnl": 5.0}, {"pnl": 3.0}]})
    )
    r = DataFeed(tmp_path).snapshot().ringkasan
    assert r.profit_factor is None
    assert r.win_rate == 100.0


def test_pnl_dihitung_dari_closed_positions(tmp_path):
    """
    SUMBER KEBENARAN. trade_history disaring, jadi statistiknya bisa bias.
    """
    from jarvis_gui.datafeed import DataFeed

    d = tmp_path / "data" / "live"
    d.mkdir(parents=True)
    (d / "closed_positions.json").write_text(
        json.dumps({"closed_positions": [{"pnl": 10.0}, {"pnl": -4.0}, {"pnl": 2.0}]})
    )
    # Umpan palsu: kalau ada yang memindahkan sumber ke sini, tes gagal.
    (tmp_path / "data" / "trade_history.json").write_text(
        json.dumps([{"pnl_quote": 999.0}])
    )
    r = DataFeed(tmp_path).snapshot().ringkasan
    assert r.pnl_bersih == pytest.approx(8.0)
    assert r.trade_total == 3
    assert r.profit_factor == pytest.approx(3.0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ── 10 Nov 2026: akun demo / asli dari aplikasi ───────────────────────
class _KeyringPalsu:
    def __init__(self):
        self.isi = {}

    def set_password(self, svc, akun, nilai):
        self.isi[(svc, akun)] = nilai

    def get_password(self, svc, akun):
        return self.isi.get((svc, akun))

    def delete_password(self, svc, akun):
        self.isi.pop((svc, akun), None)


@pytest.fixture
def ks(tmp_path, monkeypatch):
    from jarvis_gui import keystore

    kr = _KeyringPalsu()
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    monkeypatch.setattr(keystore, "_META_DIR", tmp_path)
    monkeypatch.setattr(keystore, "_META_PATH", tmp_path / "account.json")
    return keystore


def test_akun_demo_memakai_slot_dan_nama_env_demo(ks):
    ks.simpan_kredensial("DEMOKEY123456", "DEMOSECRET123456", "demo")
    env = ks.env_untuk_bot()
    assert env == {"BYBIT_DEMO": "1", "BYBIT_WILAYAH": "global", "BYBIT_DEMO_API_KEY": "DEMOKEY123456",
                   "BYBIT_DEMO_SECRET": "DEMOSECRET123456"}
    assert ks.baca_kredensial("asli") == ("", ""), "kunci demo tidak boleh masuk slot akun asli"


def test_akun_asli_memakai_nama_env_yang_dibaca_config(ks):
    ks.simpan_kredensial("ASLIKEY123456", "ASLISECRET123456", "asli")
    env = ks.env_untuk_bot()
    assert env["BYBIT_DEMO"] == "0" and env["BYBIT_WILAYAH"] == "global"
    assert env["BYBIT_API_KEY"] == "ASLIKEY123456"
    assert env["BYBIT_SECRET_KEY"] == "ASLISECRET123456"
    assert "BYBIT_DEMO_API_KEY" not in env


def test_pemasangan_lama_tidak_menyentuh_bybit_demo(ks):
    """Tanpa jenis akun, .env tetap menentukan demo/asli — BYBIT_DEMO tidak boleh dipaksa 0."""
    ks.simpan_kredensial("LAMAKEY123456", "LAMASECRET123456")
    env = ks.env_untuk_bot()
    assert "BYBIT_DEMO" not in env and "BYBIT_WILAYAH" not in env
    assert env["BYBIT_SECRET_KEY"] == "LAMASECRET123456"


def test_akun_indonesia_punya_slot_dan_wilayah_sendiri(ks):
    ks.simpan_kredensial("ASLIKEY123456", "ASLISECRET123456", "asli")
    ks.simpan_kredensial("INDOKEY123456", "INDOSECRET123456", "indonesia")
    env = ks.env_untuk_bot()
    assert env["BYBIT_WILAYAH"] == "indonesia" and env["BYBIT_DEMO"] == "0"
    assert env["BYBIT_API_KEY"] == "INDOKEY123456" and env["BYBIT_SECRET_KEY"] == "INDOSECRET123456"
    assert ks.baca_kredensial("asli") == ("ASLIKEY123456", "ASLISECRET123456"), "kunci global tidak tertimpa"
    assert "INDOSECRET" not in ks.redaksi("x INDOSECRET123456 y")
    ks.hapus_kredensial()
    assert ks.baca_kredensial("indonesia") == ("", "")


def test_pemeriksa_kunci_memakai_server_indonesia():
    pytest.importorskip("ccxt")
    import sys
    from pathlib import Path

    from jarvis_gui import bybit_check
    ex = bybit_check._klien("k" * 12, "s" * 12, indonesia=True)
    assert ex.sign("v5/account/wallet-balance", "private")["url"].startswith("https://api.bybit.id/")
    ex = bybit_check._klien("k" * 12, "s" * 12)
    assert ex.sign("v5/account/wallet-balance", "private")["url"].startswith("https://api.bybit.com/")
    assert not bybit_check.validate("k" * 12, "s" * 12, demo=True, indonesia=True).ok
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from core.exchange import wilayah
    assert wilayah._HOST["indonesia"] == bybit_check.HOST_INDONESIA


def test_metadata_jenis_akun_tanpa_rahasia(ks, tmp_path):
    ks.simpan_kredensial("DEMOKEY123456", "DEMOSECRET123456", "demo")
    isi = (tmp_path / "account.json").read_text()
    assert "DEMOSECRET" not in isi and "DEMOKEY123456" not in isi
    assert ks.jenis_aktif() == "demo"


def test_jenis_akun_asing_ditolak(ks):
    with pytest.raises(ks.KeystoreError):
        ks.simpan_kredensial("KEY123456789", "SECRET123456789", "uang")


def test_redaksi_menutup_kedua_slot(ks):
    ks.simpan_kredensial("ASLIKEY123456", "ASLISECRET123456", "asli")
    ks.simpan_kredensial("DEMOKEY123456", "DEMOSECRET123456", "demo")
    t = ks.redaksi("a ASLISECRET123456 b DEMOSECRET123456 c ASLIKEY123456")
    assert "ASLISECRET" not in t and "DEMOSECRET" not in t and "ASLIKEY123456" not in t


def test_hapus_mengosongkan_kedua_slot(ks):
    ks.simpan_kredensial("ASLIKEY123456", "ASLISECRET123456", "asli")
    ks.simpan_kredensial("DEMOKEY123456", "DEMOSECRET123456", "demo")
    ks.hapus_kredensial()
    assert ks.baca_kredensial("asli") == ("", "") and ks.baca_kredensial("demo") == ("", "")
    assert ks.jenis_aktif() == ""


def test_demo_tanpa_info_izin_boleh_disimpan_asli_tidak():
    from jarvis_gui.bybit_check import HasilValidasi

    assert HasilValidasi(ok=True, boleh_withdraw=None, demo=True).aman_disimpan
    assert not HasilValidasi(ok=True, boleh_withdraw=None, demo=False).aman_disimpan
    assert not HasilValidasi(ok=True, boleh_withdraw=True, demo=True).aman_disimpan


def _start_tangkap_env(ctl, monkeypatch, env_kunci, mode):
    from jarvis_gui import botctl, keystore

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(keystore, "env_untuk_bot", lambda: dict(env_kunci))
    monkeypatch.setattr(botctl, "ada_bot_lain", lambda: False)
    (ctl.repo / "main.py").write_text("# stub", encoding="utf-8")

    class _St:
        live_terbuka = True

        def alasan(self):
            return ""

    monkeypatch.setattr(ctl, "status_gerbang", lambda: _St())
    ditangkap: dict = {}

    class _Proc:
        stdout = None

        def poll(self):
            return None

    def _popen(perintah, **kw):
        if "env" in kw and "env" not in ditangkap:
            ditangkap["env"] = kw["env"]
        return _Proc()

    monkeypatch.setattr(botctl.subprocess, "Popen", _popen)
    monkeypatch.delenv("LIVE_UANG_ASLI", raising=False)
    ok, pesan = ctl.start(mode)
    return ok, pesan, ditangkap.get("env") or {}


ASLI = {"BYBIT_DEMO": "0", "BYBIT_API_KEY": "k", "BYBIT_SECRET_KEY": "s"}
INDONESIA = {**ASLI, "BYBIT_WILAYAH": "indonesia"}
DEMO = {"BYBIT_DEMO": "1", "BYBIT_DEMO_API_KEY": "k", "BYBIT_DEMO_SECRET": "s"}


def test_live_akun_asli_tanpa_persetujuan_ditolak(ctl, monkeypatch):
    ok, pesan, env = _start_tangkap_env(ctl, monkeypatch, ASLI, "live")
    assert not ok and "uang sungguhan" in pesan.lower()
    assert not env


def test_live_akun_asli_disetujui_menyuntik_uang_asli(ctl, monkeypatch):
    ctl.setujui_uang_asli()
    ok, pesan, env = _start_tangkap_env(ctl, monkeypatch, ASLI, "live")
    assert ok, pesan
    assert env["LIVE_UANG_ASLI"] == "1" and env["TRADING_MODE"] == "live"


def test_live_akun_demo_tidak_pernah_uang_asli(ctl, monkeypatch):
    ctl.setujui_uang_asli()
    monkeypatch.setenv("LIVE_UANG_ASLI", "1")
    ok, pesan, env = _start_tangkap_env(ctl, monkeypatch, DEMO, "live")
    assert ok, pesan
    assert env["LIVE_UANG_ASLI"] == "0" and env["BYBIT_DEMO"] == "1"


def test_cabut_persetujuan_uang_asli(ctl):
    ctl.setujui_uang_asli()
    assert ctl.uang_asli_disetujui()
    ctl.cabut_uang_asli()
    assert not ctl.uang_asli_disetujui()


# ── paket pembeli: tanpa .env dan tanpa Python ────────────────────────
@pytest.fixture
def ctl_paket(tmp_path, monkeypatch):
    from jarvis_gui import botctl, keystore

    monkeypatch.setattr(botctl, "_STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(botctl, "_GATE_PATH", tmp_path / "state" / "gate.json")
    monkeypatch.setattr(botctl, "ada_bot_lain", lambda: False)
    monkeypatch.setattr(keystore, "env_untuk_bot", lambda: {"BYBIT_DEMO": "1"})
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "main.py").write_text("")
    return botctl.BotController(tmp_path / "repo")


def _env_start(ctl_paket, monkeypatch, mode="paper"):
    from jarvis_gui import botctl

    tangkap = {}

    def palsu(cmd, **kw):
        tangkap.setdefault("env", kw["env"])
        raise OSError("berhenti di sini")

    monkeypatch.setattr(botctl.subprocess, "Popen", palsu)
    ctl_paket.start(mode)
    return tangkap["env"]


def test_bot_selalu_memakai_bybit(ctl_paket, monkeypatch):
    monkeypatch.setenv("EXCHANGE", "binance")
    assert _env_start(ctl_paket, monkeypatch)["EXCHANGE"] == "bybit"


def test_modal_simulasi_diteruskan_ke_bot(ctl_paket, monkeypatch):
    monkeypatch.delenv("PAPER_STARTING_BALANCE_QUOTE", raising=False)
    assert "PAPER_STARTING_BALANCE_QUOTE" not in _env_start(ctl_paket, monkeypatch)
    ctl_paket.simpan_modal_simulasi(1500)
    assert float(_env_start(ctl_paket, monkeypatch)["PAPER_STARTING_BALANCE_QUOTE"]) == 1500


def test_tutup_posisi_memakai_berkas_yang_dibaca_bot(ctl_paket, monkeypatch):
    berkas = ctl_paket.repo / "data" / "owner_close.json"
    ok, _ = ctl_paket.minta_tutup("BTC/USDT")
    assert not ok and not berkas.exists(), "bot mati: jangan berpura-pura perintah terkirim"
    monkeypatch.setattr(ctl_paket, "berjalan", lambda: True)
    assert ctl_paket.minta_tutup("BTC/USDT")[0] and ctl_paket.minta_tutup("ETH/USDT")[0]
    assert json.loads(berkas.read_text()) == ["BTC/USDT", "ETH/USDT"]
    main_py = (Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8")
    assert '"owner_close.json"' in main_py


def test_bendera_dashboard_menjalankan_server(tmp_path, monkeypatch):
    from jarvis_gui import app

    (tmp_path / "dashboard").mkdir()
    (tmp_path / "dashboard" / "server.py").write_text("open('jalan.txt','w').write(__name__)")
    monkeypatch.setattr(app, "_repo_dir", lambda: str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["x.exe", app.BENDERA_DASHBOARD])
    monkeypatch.chdir(tmp_path)
    assert app.main() == 0
    assert (tmp_path / "jalan.txt").read_text() == "__main__"


def test_paket_memuat_eksekutor_dan_pustaka_bot():
    import importlib.util as iu

    sp = iu.spec_from_file_location("bw", Path(__file__).resolve().parents[1] / "build_windows.py")
    bw = iu.module_from_spec(sp)
    sp.loader.exec_module(bw)
    assert {"exchange_executor.py", "bybit_executor.py", "binance_executor.py"} <= {s for s, _ in bw.DATA}
    assert {"requests", "sqlite3", "logging.handlers"} <= set(bw._impor_nyata())


def test_setelan_aman_dikirim_tapi_bisa_ditimpa(ctl_paket, monkeypatch):
    monkeypatch.delenv("MAX_DAILY_DRAWDOWN_PCT", raising=False)
    monkeypatch.setenv("MAX_OPEN_POSITIONS", "3")
    env = _env_start(ctl_paket, monkeypatch)
    assert env["MAX_DAILY_DRAWDOWN_PCT"] == "0.03"
    assert env["EXCHANGE_SLTP_ENABLED"] == "1"
    assert env["MAX_OPEN_POSITIONS"] == "3"


def test_sesi_live_diingat_tanpa_menyalakan_live(ctl_paket):
    assert not ctl_paket.sesi_terakhir_live()
    ctl_paket.tandai_sesi("live")
    assert ctl_paket.sesi_terakhir_live()
    assert not ctl_paket.status_gerbang().live_terbuka
    ctl_paket.tandai_sesi("paper")
    assert not ctl_paket.sesi_terakhir_live()


def test_pemberitahuan_lisensi_dibuat(tmp_path):
    import importlib.util as iu

    sp = iu.spec_from_file_location("bw2", Path(__file__).resolve().parents[1] / "build_windows.py")
    bw = iu.module_from_spec(sp)
    sp.loader.exec_module(bw)
    keluar = tmp_path / "L.txt"
    assert bw.tulis_lisensi_pihak_ketiga(keluar) > 5
    isi = keluar.read_text(encoding="utf-8")
    assert "ccxt" in isi and "LGPL" in isi


# ── pilihan tanpa AI / dengan AI ──────────────────────────────────────
@pytest.fixture
def ai(tmp_path, monkeypatch):
    from jarvis_gui import ai_setelan, keystore

    palsu = _KeyringPalsu()
    monkeypatch.setattr(keystore, "_keyring", lambda: palsu)
    monkeypatch.setattr(keystore, "_META_DIR", tmp_path / "meta")
    return ai_setelan


def test_ai_belum_dipilih_berarti_tanpa_ai(ai):
    assert ai.baca()["pilihan"] == ""
    env = ai.env_untuk_bot()
    assert env["AI_MODE"] == "off" and env["BRAIN_AUTHORITY"] == "rule" and env["OLLAMA_PRO_API_KEY"] == ""


def test_dengan_ai_hanya_ai_yang_membuka_posisi(ai):
    ai.simpan("cloud", "model-x", "kunci-uji")
    env = ai.env_untuk_bot()
    assert (env["AI_MODE"], env["BRAIN_AUTHORITY"], env["BRAIN_REQUIRE_HERMES"]) == ("on", "hermes", "1")
    assert env["OLLAMA_PRO_API_KEY"] == "kunci-uji" and env["OLLAMA_PRO_MODEL"] == "model-x"
    assert float(env["SIZE_MAX_PCT"]) <= 0.10
    assert env["GEMINI_API_KEY"] == ""


def test_kunci_ai_tidak_ditulis_ke_berkas(ai, tmp_path):
    ai.simpan("cloud", "model-x", "kunci-uji")
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and "kunci-uji" in p.read_text()]


def test_cloud_tanpa_kunci_ditolak(ai):
    from jarvis_gui import keystore

    with pytest.raises(keystore.KeystoreError):
        ai.simpan("cloud", "model-x")
    assert ai.baca()["pilihan"] == ""


def test_hapus_kunci_kembali_tanpa_ai(ai):
    ai.simpan("cloud", "model-x", "kunci-uji")
    ai.hapus_kunci()
    assert ai.baca()["pilihan"] == "tanpa" and not ai.ada_kunci()


def test_lokal_tidak_menghubungi_cloud(ai):
    ai.simpan("lokal", "qwen3:8b")
    assert ai.env_untuk_bot()["OLLAMA_PRO_BASE_URL"].startswith("http://127.0.0.1")


@pytest.mark.parametrize("kode,kata", [(401, "ditolak"), (404, "tidak ditemukan"), (429, "Batas")])
def test_uji_ai_menjelaskan_galat(ai, monkeypatch, kode, kata):
    import urllib.error

    def gagal(req, timeout):
        raise urllib.error.HTTPError(req.full_url, kode, "x", {}, None)

    monkeypatch.setattr(ai.urllib.request, "urlopen", gagal)
    ok, pesan = ai.uji("cloud", "model-x", "kunci-uji")
    assert not ok and kata in pesan and "kunci-uji" not in pesan


def test_pilihan_ai_sampai_ke_proses_bot(ai, ctl_paket, monkeypatch):
    monkeypatch.setenv("AI_MODE", "on")
    assert _env_start(ctl_paket, monkeypatch)["AI_MODE"] == "off"
    ai.simpan("lokal", "qwen3:8b")
    assert _env_start(ctl_paket, monkeypatch)["BRAIN_AUTHORITY"] == "hermes"


def test_kunci_ai_diredaksi_dari_log(ai):
    from jarvis_gui import keystore

    ai.simpan("cloud", "model-x", "kunci-uji-rahasia")
    assert "kunci-uji-rahasia" not in keystore.redaksi("galat: Bearer kunci-uji-rahasia")
