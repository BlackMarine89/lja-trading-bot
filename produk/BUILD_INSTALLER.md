# Membangun installer Windows

Hasil akhir: satu berkas `LJATradingBot-Setup-0.1.0.exe`. Teman Anda
klik dua kali, next-next-finish, lalu ada ikon di desktop. **Tidak perlu
Python di komputernya** — Python ikut di dalam paket.

## Prasyarat (di komputer Windows)

Harus Windows. PyInstaller tidak bisa lintas-platform — membangun di
macOS menghasilkan aplikasi macOS.

1. **Python 3.11** — python.org, centang "Add Python to PATH"
2. **Inno Setup 6** — https://jrsoftware.org/isdl.php
3. Salin seluruh folder bot ke komputer Windows itu

```powershell
cd <folder-bot>
pip install -r requirements.txt
pip install -r produk\requirements-gui.txt
```

## Tiga perintah

```powershell
python produk\build_windows.py --periksa
python produk\build_windows.py
iscc produk\installer\jarvis.iss
```

Hasil: `dist\installer\LJATradingBot-Setup-0.1.0.exe`

Langkah `--periksa` membandingkan daftar modul bundel dengan impor nyata
di `main.py`. **Ulangi tiap kali `main.py` berubah** — modul yang
tertinggal tidak menggagalkan build, hanya menggagalkan aplikasi saat
dibuka pengguna.

## WAJIB diuji sebelum dibagikan

Jalankan `dist\LJATradingBot\LJATradingBot.exe`:

1. Wizard onboarding muncul
2. Masukkan API key uji — tersimpan
3. **Klik "Mulai Bot" — tab Log harus terisi dalam ~30 detik**
4. Tutup aplikasi — periksa Task Manager, tidak boleh ada proses sisa

**Langkah 3 adalah yang paling penting.** Kalau Log tetap kosong tanpa
pesan error, artinya bot tidak jalan meski tombolnya terlihat berhasil —
lihat penjelasan di bawah.

## Dua keputusan yang menentukan, dan alasannya

### Dipasang ke AppData, bukan Program Files

130 berkas di dalam bot menurunkan jalur datanya dari `__file__` —
riwayat transaksi, state dompet, posisi terbuka, semuanya ditulis ke
dalam folder aplikasi.

Program Files bersifat hanya-baca bagi pengguna biasa. Memasang di sana
membuat bot gagal menulis sejak transaksi pertama. Menambal 130 berkas
tidak masuk akal; memasang ke lokasi yang bisa ditulis adalah praktik
standar — Chrome, VS Code, Slack, dan Teams semuanya begitu.

Karena itu `PrivilegesRequiredOverridesAllowed` sengaja **tidak**
diaktifkan. Kalau pengguna bisa memilih "pasang untuk semua pengguna",
ia mendarat di Program Files dan bot rusak secara senyap.

### Bot diluncurkan lewat bendera, bukan main.py

Di dalam paket PyInstaller, `sys.executable` menunjuk ke
`LJATradingBot.exe`, **bukan** `python.exe`. Versi pertama kode ini
memanggil:

```python
subprocess.Popen([sys.executable, "main.py"])
```

Di komputer pengembang itu berjalan benar (ada Python). Di komputer
pengguna ia membuka **salinan GUI kedua** dan bot tidak pernah jalan —
argumen `main.py` diabaikan diam-diam.

Gejalanya paling menyesatkan: tombol "Mulai Bot" tampak berhasil, tidak
ada pesan error, tapi tidak ada satu pun transaksi selamanya.

Sekarang `.exe` yang sama dipanggil dengan `--jalankan-bot`, dan
`app.py` membelokkannya ke mesin bot sebelum menyentuh Qt. Empat tes
mengunci perilaku ini, termasuk satu yang gagal kalau konstanta
benderanya berubah di satu sisi saja.

### onedir, bukan onefile

onefile mengekstrak ~200 MB ke folder temp setiap kali dibuka: start
lambat 5–15 detik, dan antivirus kerap menandainya karena pola
"ekstrak lalu jalankan" menyerupai malware. Untuk aplikasi yang berjalan
berjam-jam, onedir jauh lebih tepat.

## Yang akan teman Anda lihat — dan itu normal

**"Windows melindungi PC Anda"** dari SmartScreen. Tanpa sertifikat
penandatanganan kode, ini muncul di setiap pemasangan.

Untuk uji internal: klik **More info → Run anyway**.

Kalau nanti dibagikan lebih luas, sertifikat EV (~$300–600/tahun)
menghilangkannya sejak hari pertama; sertifikat OV lebih murah tapi
harus mengumpulkan reputasi dulu.

**Antivirus mungkin mengkarantina** .exe hasil PyInstaller. Ini
false positive yang umum. Kalau terjadi, tambahkan folder pemasangan ke
pengecualian, atau kirim berkasnya ke vendor antivirus untuk ditinjau.

## Kalau ada masalah

Aplikasi terpasang punya diagnostik bawaan:

```powershell
"%LOCALAPPDATA%\Programs\LJATradingBot\LJATradingBot.exe" --periksa
```

Kalau itu pun tidak jalan, jalankan `produk\periksa_windows.py` dari
sumber di komputer yang sama — ia memeriksa 7 hal dan menyebutkan cara
memperbaiki tiap kegagalan.
