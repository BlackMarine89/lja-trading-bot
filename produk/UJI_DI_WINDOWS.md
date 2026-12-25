# Panduan uji di Windows

Untuk penguji. Ikuti berurutan — langkah 2 menangkap sebagian besar
masalah sebelum sempat membingungkan.

## 1. Siapkan

Pasang **Python 3.11** dari python.org — centang **"Add Python to PATH"**
saat memasang. Lalu:

```powershell
cd <folder-bot>
pip install -r requirements.txt
pip install -r produk\requirements-gui.txt
```

## 2. Periksa kesiapan — JALANKAN INI DULU

```powershell
python produk\periksa_windows.py
```

Memeriksa 7 hal: versi Python, pustaka, modul bot, impor sungguhan, izin
tulis, Credential Manager, dan koneksi ke Bybit. Tiap kegagalan disertai
cara memperbaikinya.

**Kalau ada yang gagal, kirim seluruh keluarannya.** Jangan lanjut ke
langkah 3 — GUI hanya akan gagal dengan pesan yang lebih membingungkan.

## 3. Jalankan

```powershell
python -m produk.jarvis_gui.app
```

Alurnya: peringatan risiko → masukkan API key → mode simulasi.

Untuk uji, **buat kunci API Bybit baru dengan izin "Trade" saja.**
Kunci ber-izin Withdraw akan ditolak aplikasi. Kalau ingin menguji
penolakan itu, buat satu kunci ber-Withdraw dan lihat pesannya — lalu
hapus kunci tersebut.

## 4. Melewati gerbang 72 jam (khusus uji)

Mode live normalnya terkunci sampai 72 jam + 30 transaksi simulasi.
Untuk menguji jalur live tanpa menunggu 3 hari:

```powershell
set JARVIS_MODE_UJI=saya-paham-ini-melewati-pengaman
python -m produk.jarvis_gui.app
```

Frasanya sengaja panjang dan persis — `1` atau `true` tidak akan bekerja.
Saat aktif, banner merah permanen muncul di aplikasi dan tidak bisa
ditutup.

**Jangan tinggalkan variabel ini terpasang** setelah selesai menguji.

## Yang perlu dilaporkan

Untuk setiap masalah, sertakan:

1. Keluaran lengkap `periksa_windows.py`
2. Versi Windows (`winver`)
3. Apa yang dilakukan sebelum masalah muncul
4. Isi tab **Log** di aplikasi (sudah otomatis meredaksi kunci API —
   aman dikirim)

## Yang belum pernah diuji di Windows sama sekali

Seluruh verifikasi sejauh ini dilakukan headless di Linux. Berikut yang
**belum pernah** dijalankan di Windows sungguhan:

- Rendering Qt dan penskalaan layar (terutama pada layar 125%/150%)
- Windows Credential Manager (penyimpanan kunci API)
- Peluncuran bot sebagai subprocess dengan `CREATE_NO_WINDOW`
- Penghentian bot secara sopan lewat `terminate()`
- Jalur berkas Windows di seluruh modul bot

Artinya: kegagalan di area ini wajar dan memang inilah yang dicari.
Aplikasi belum pernah menyentuh Windows sebelum uji ini.

## Catatan untuk yang membangun installer

Installer (`produk\installer\jarvis.iss`) belum diperlukan untuk uji ini
— menjalankan dari sumber sudah cukup dan lebih mudah didiagnosis.

Kalau tetap ingin membangun paketnya:

```powershell
python produk\build_windows.py --periksa    # pastikan daftar modul lengkap
python produk\build_windows.py
```

`--periksa` membandingkan daftar bundel dengan impor nyata di `main.py`.
Jalankan tiap kali `main.py` berubah: modul yang tertinggal tidak
menimbulkan error saat build, hanya saat pengguna membuka aplikasi.

Tanpa sertifikat penandatanganan, Windows SmartScreen akan menampilkan
"Windows melindungi PC Anda". Untuk uji internal, klik **More info →
Run anyway**.
