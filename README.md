<p align="center">
  <img src="docs/gambar/banner.png" alt="LJA Trading Bot: bot trading kripto dengan mode simulasi" width="100%">
</p>

<p align="center">
  <img alt="Python 3.13+" src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white">
  <img alt="Bybit Global dan Indonesia" src="https://img.shields.io/badge/Bybit-Global%20%7C%20Indonesia-F7A600">
  <img alt="Bawaan: simulasi" src="https://img.shields.io/badge/bawaan-simulasi-2EA043">
  <img alt="Status: eksperimental" src="https://img.shields.io/badge/status-eksperimental-D29922">
  <a href="LICENSE.md"><img alt="Lisensi: PolyForm Noncommercial" src="https://img.shields.io/badge/lisensi-nonkomersial-8B949E"></a>
</p>

<p align="center">
  <b>Bot trading kripto yang memantau pasar, membuka posisi, dan menjaganya dengan stop loss.</b><br>
  Dimulai dari simulasi dengan dana virtual. AI boleh dipakai, boleh juga tidak.
</p>

<p align="center">
  <a href="#mulai-dalam-5-menit">Mulai</a> ·
  <a href="produk/PANDUAN_PENGGUNA.md">Panduan lengkap</a> ·
  <a href="#cara-kerjanya">Cara kerja</a> ·
  <a href="#status-proyek">Status</a> ·
  <a href="#in-english">English</a>
</p>

> [!WARNING]
> Trading kripto dapat menghabiskan seluruh modal Anda. Strategi bawaan **belum terbukti menguntungkan**.
> Proyek ini untuk belajar dan bereksperimen, bukan nasihat keuangan.

## Tampilan

![Aplikasi desktop dalam mode simulasi](docs/gambar/aplikasi.png)

<details>
<summary><b>Lihat dashboard web</b></summary>

![Dashboard web dalam mode simulasi](docs/gambar/dashboard.png)

</details>

Kedua gambar diambil dari simulasi yang baru dinyalakan.

## Yang bisa dilakukan

| | |
|---|---|
| 🔎 **Memantau pasar** | Memindai banyak koin dan menilai sinyal secara berkala |
| 🛡️ **Menjaga posisi** | Stop loss, trailing stop, penjualan bertahap saat untung, dan batas risiko |
| 🧪 **Simulasi dulu** | Harga pasar nyata, dana virtual. Di aplikasi desktop, mode live terkunci sampai 72 jam dan 30 transaksi simulasi |
| 🧠 **AI opsional** | Tanpa AI, Ollama Cloud, atau Ollama di komputer sendiri |
| 🔑 **Kunci lebih aman** | Aplikasi desktop menolak kunci API yang bisa menarik dana, dan menyimpannya di penyimpanan rahasia sistem |
| 🇮🇩 **Bybit Indonesia** | Bisa memakai akun Bybit Global maupun Bybit Indonesia |

## Mulai dalam 5 menit

Anda memerlukan Python 3.13 atau lebih baru. Simulasi **tidak memerlukan kunci API**.

```bash
git clone https://github.com/BlackMarine89/lja-trading-bot.git
cd lja-trading-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python main.py
```

Untuk membuka dashboard, jalankan perintah ini di terminal kedua, lalu buka <http://localhost:8600>:

```bash
.venv/bin/python dashboard/server.py
```

<details>
<summary><b>Perintah untuk Windows (PowerShell)</b></summary>

```powershell
git clone https://github.com/BlackMarine89/lja-trading-bot.git
cd lja-trading-bot
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
.venv\Scripts\python main.py
```

</details>

<details>
<summary><b>Memakai aplikasi desktop</b></summary>

Aplikasi desktop ditujukan untuk Windows dan meminta kunci API saat pertama dibuka. Gunakan kunci akun demo.

```powershell
.venv\Scripts\pip install -r produk\requirements-gui.txt
.venv\Scripts\python -m produk.jarvis_gui.app
```

Installer siap pakai belum tersedia. Cara membuatnya ada di [produk/README_PRODUK.md](produk/README_PRODUK.md).

</details>

Langkah berikutnya: baca [Panduan Pengguna](produk/PANDUAN_PENGGUNA.md), termasuk bagian keadaan darurat,
sebelum mempertimbangkan mode live.

## Cara kerjanya

```mermaid
flowchart LR
    A[Data pasar Bybit] --> B[Pemindaian koin]
    B --> C[Penilaian sinyal]
    C --> D{Batas risiko}
    D -- ditolak --> B
    D -- lolos --> E[Buka posisi]
    E --> F[Stop loss dan<br>trailing stop]
    F --> G[Tutup posisi]
    H[AI, opsional] -.-> C
    H -.-> F
```

| Folder | Isi |
|---|---|
| [`main.py`](main.py), [`strategy.py`](strategy.py), [`execution.py`](execution.py) | Alur utama, sinyal, dan eksekusi |
| [`core/`](core) | Analisis, risiko, bursa, dan lapisan AI |
| [`dashboard/`](dashboard) | Dashboard web |
| [`produk/`](produk) | Aplikasi desktop, installer, dan panduan |
| [`tests/`](tests) | Tes otomatis |

Rinciannya ada di [docs/PROJECT_LAYOUT.md](docs/PROJECT_LAYOUT.md).

## Status proyek

Proyek ini masih eksperimental. Keadaannya saat ini:

- ✅ Mode simulasi berjalan di macOS dengan data Bybit Global dan Bybit Indonesia
- ✅ Bot bisa berjalan tanpa AI dan tanpa kunci API
- ⚠️ Sebagian tes otomatis lama masih gagal dan belum selesai dipilah
- ⚠️ Versi ini belum diuji di Windows, dan installernya belum dibangun
- ⚠️ Order di akun asli Bybit Indonesia belum diuji

## Keamanan

- Jangan pernah membagikan `.env` atau kunci API, termasuk di issue.
- Gunakan kunci **tanpa izin penarikan dana**.
- Jangan membuka dashboard ke internet.

Menemukan celah? Ikuti [SECURITY.md](SECURITY.md).

## Berkontribusi

Laporan masalah dan perbaikan dipersilakan. Bantuan yang paling berguna saat ini: pengujian di Windows dan
perbaikan tes yang gagal. Sertakan langkah untuk mengulang masalahnya, dan hapus data akun dari log.

## Lisensi

[PolyForm Noncommercial 1.0.0](LICENSE.md): bebas dipakai, dipelajari, dan diubah untuk tujuan **nonkomersial**.
Program disediakan apa adanya, tanpa jaminan.

Proyek ini tidak berafiliasi dengan Bybit, Binance, atau Ollama. Merek mereka milik pemiliknya masing-masing.

## In English

LJA Trading Bot is an experimental crypto trading bot for Bybit (Global and Indonesia), written in Python. It scans
the market, scores signals, and manages positions with stop losses, trailing stops and risk limits. It starts in
simulation mode, needs no API key to try, and AI is optional. The default strategy is **not proven to be profitable**.
Documentation is in Indonesian. Free for noncommercial use.
