# LJA Trading Bot — paket produk

Antarmuka desktop native (PySide6/Qt) + installer Windows, menggantikan
dashboard HTML untuk pengguna.

## Struktur

```
produk/
├── jarvis_gui/
│   ├── app.py            titik masuk; pilih wizard atau jendela utama
│   ├── onboarding.py     3 langkah: risiko → API key → mulai paper
│   ├── main_window.py    dashboard native: ringkasan, posisi, riwayat, log
│   ├── botctl.py         start/stop bot + GERBANG MODE PAPER
│   ├── keystore.py       Windows Credential Manager
│   ├── bybit_check.py    validasi kunci; TOLAK kunci ber-withdraw
│   ├── datafeed.py       baca state bot → model UI
│   └── theme.py          tema gelap
├── installer/
│   ├── jarvis.iss        Inno Setup
│   └── RISIKO.txt        pengungkapan risiko (tampil saat install)
├── tests/test_produk.py  21 tes, jalan tanpa display
├── build_windows.py      PyInstaller
└── requirements-gui.txt
```

## Menjalankan dari sumber

```bash
pip install -r produk/requirements-gui.txt
python -m produk.jarvis_gui.app
```

## Membangun installer (WAJIB di Windows)

```powershell
python produk\build_windows.py       # → dist\LJATradingBot\
iscc produk\installer\jarvis.iss     # → dist\installer\*.exe
```

PyInstaller tidak bisa lintas-platform. Membangun di macOS menghasilkan
aplikasi macOS.

## Keputusan desain yang menyangkut keselamatan

**API key tidak pernah menyentuh disk sebagai teks biasa.** Alurnya
Credential Manager → variabel lingkungan → proses bot. `config.py` bot
sudah membaca `os.getenv("BYBIT_API_KEY")`, jadi tidak ada satu baris pun
di bot yang perlu diubah, dan tidak ada file yang perlu ditulis.

**Kunci dengan izin penarikan dana DITOLAK,** bukan sekadar diperingatkan.
Bot tidak membutuhkannya. Dengan kunci trade-only, kerugian terburuk dari
kebocoran adalah posisi yang salah — bukan saldo yang hilang. Kalau
pemeriksaan izin sendiri gagal dijalankan, itu diperlakukan sebagai TIDAK
LULUS. Gagal tertutup, bukan gagal terbuka.

**Log diredaksi sebelum tampil.** Pengguna akan mengirim screenshot saat
minta bantuan; log yang memuat kunci berarti kunci bocor lewat dukungan
pelanggan.

**Gerbang paper butuh DUA syarat** — 72 jam berjalan dan 30 transaksi.
Waktu saja bisa dilewati dengan membiarkan bot menganggur; transaksi saja
bisa terkumpul dalam satu jam di pasar ramai. Penambahan waktu di atas
satu jam sekali panggil ditolak, jadi memutar jam sistem tidak membuka
gerbang.

Gerbang ini **bukan** pengaman anti-rugi dan bukan tanda bot sudah
tervalidasi. Ia hanya memastikan pengguna pernah melihat bot bekerja
sebelum mempertaruhkan uang. Orang yang bertekad melewatinya tetap bisa.

**Angka tidak diketahui tampil "—", tidak pernah "0,00".** Dan profit
factor tanpa kerugian tampil "—", bukan "∞" — menampilkan tak hingga
memberi kesan sistem sempurna, padahal artinya cuma "belum pernah rugi".

**PnL dibaca dari `closed_positions.json`,** bukan `trade_history.json`.
`trade_history.json` disaring untuk tampilan sehingga statistiknya bisa
bias. Di aplikasi untuk umum, angka yang
terlalu bagus jauh lebih berbahaya daripada angka yang jelek.

**Panel diagnostik tidak dibawa.** Dashboard pengembang punya 24 panel
karena dipakai membedah bot. Angka yang tidak bisa ditindaklanjuti hanya
menciptakan ilusi pemahaman.

**553 parameter `.env` tidak diekspos.** Pengguna hanya mengatur API key
dan modal; sisanya terkunci di nilai yang sudah diuji.

## Untuk uji internal di Windows

Lihat **`UJI_DI_WINDOWS.md`**. Ringkasnya: jalankan
`python produk\periksa_windows.py` lebih dulu — ia memeriksa 7 hal dan
menyebutkan cara memperbaiki tiap kegagalan. Installer tidak diperlukan
untuk uji; menjalankan dari sumber lebih mudah didiagnosis.

## Yang belum ada

- [ ] Tanda tangan digital; tanpa ini Windows SmartScreen menampilkan peringatan
- [ ] Ikon (`produk/assets/icon.ico`)
- [ ] Mekanisme pembaruan otomatis
- [ ] Uji build dan installer di Windows untuk versi ini
