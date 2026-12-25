# Panduan Pengguna: LJA Trading Bot

Untuk yang memasang dan memakai aplikasi. Tidak perlu Python atau pengetahuan pemrograman.

> **Baca dulu.** Trading kripto dapat menghabiskan seluruh modal. Strategi bawaan **belum terbukti
> menguntungkan** dan belum tervalidasi dengan uang sungguhan. Aplikasi ini bukan nasihat keuangan.

**Isi:** 1 Persiapan · 2 Pasang · 3 API key · 4 Pertama kali · 5 Modal simulasi · 6 Menjalankan bot ·
7 Membaca layar · 8 Mode live · 9 Menutup posisi · 10 Keadaan darurat · 11 Berhenti dan restart ·
12 Ganti API key · 13 Tanpa atau dengan AI · 14 Cadangan, pembaruan, uninstall · 15 Masalah umum · 16 Bantuan

---

## 1. Yang perlu disiapkan

| Kebutuhan | Keterangan |
|---|---|
| Komputer | Windows 64-bit |
| Internet | Stabil dan selalu tersambung |
| Akun Bybit | Akun demo untuk latihan, atau akun asli jenis **Unified** di **Bybit Global** (www.bybit.com) atau **Bybit Indonesia** (www.bybit.id) |
| Saldo | USDT, hanya diperlukan untuk akun asli |

**PC harus tetap menyala dan tidak tidur** selama bot berjalan. Buka **Settings → System → Power**, lalu
atur Sleep ke **Never** saat tersambung listrik. Kalau PC tidur atau mati, bot ikut berhenti dan posisi
tidak lagi dikelola.

## 2. Pasang

Klik dua kali berkas **LJATradingBot-Setup**, baca peringatan risikonya, lalu ikuti langkahnya sampai selesai.

Windows mungkin menampilkan "Windows melindungi PC Anda" karena installer belum bertanda tangan digital.
Lanjutkan lewat **More info → Run anyway** hanya jika berkasnya berasal dari halaman resmi:
<https://github.com/BlackMarine89/lja-trading-bot>.

## 3. Membuat API key di Bybit

Mulailah dengan **akun demo** bila tersedia. Kunci dari ketiga jenis akun ini berbeda dan tidak bisa ditukar.

- **Akun demo:** di www.bybit.com buka **Demo Trading → API**, lalu buat kunci.
- **Akun asli Bybit Global:** di www.bybit.com buka **Profil → API → Create New Key**.
- **Akun asli Bybit Indonesia:** di www.bybit.id buka pengaturan **API** pada profil, lalu buat kunci.

**Khusus Bybit Indonesia:**

- Aplikasi tidak menyediakan akun demo untuk wilayah ini. Berlatihlah dengan **mode simulasi**.
- Bot bertransaksi dengan **USDT**. Saldo Rupiah tidak dipakai, dan bot tidak menukarnya untuk Anda.
- Daftar koinnya lebih sedikit daripada Bybit Global. Bot otomatis hanya memakai koin yang tersedia.

Untuk akun asli:

- Beri izin baca dan **Trade**.
- **Jangan centang Withdraw.** Kunci dengan izin penarikan dana ditolak aplikasi.
- Kalau IP internet Anda tetap, batasi kunci ke IP itu. Kalau IP sering berubah, bot akan ditolak saat IP berganti.

Salin **API Key** dan **API Secret**. Secret hanya ditampilkan sekali. Jangan kirim keduanya kepada siapa
pun, termasuk pembuat program.

## 4. Membuka aplikasi pertama kali

1. Baca peringatan risiko, lalu centang persetujuannya.
2. Pilih jenis akun: **Akun demo**, **Bybit Global**, atau **Bybit Indonesia**. Pilihan ini harus sesuai tempat
   kunci dibuat.
3. Masukkan API Key dan Secret, lalu klik **Uji & Simpan**.

Kunci disimpan di Windows Credential Manager, bukan di berkas teks biasa.

## 5. Mengatur modal simulasi

Buka **Pengaturan → Modal Simulasi…** sebelum menekan Mulai Bot untuk pertama kali. Nilai bawaannya
300 USDT. Isi jumlah yang mendekati modal Anda sebenarnya supaya simulasinya lebih relevan.

- Setelah simulasi dimulai, modal awalnya tidak bisa diubah lagi.
- **Angka ini tidak membatasi mode live.** Di mode live, bot memakai saldo akun Bybit Anda.

## 6. Menjalankan bot

Klik **Mulai Bot**. Bot berjalan dalam **MODE SIMULASI** dengan dana virtual. Meskipun Anda memakai kunci akun
asli, dalam mode ini bot hanya membaca akun: ia tidak membuat, mengubah, atau membatalkan order di Bybit.

Pastikan bot benar-benar berjalan: status di kiri atas berubah menjadi **Berjalan**, dan baris baru muncul di
tab **Log**. Pemanasan awal bisa memakan waktu beberapa menit. Bot juga bisa berjam-jam tidak membuka
posisi; itu normal kalau tidak ada sinyal yang memenuhi syarat.

Jalankan hanya **satu** bot di komputer yang sama.

## 7. Membaca layar

| Bagian | Arti |
|---|---|
| Ekuitas | Total nilai akun |
| Laba / Rugi | Hasil bersih setelah biaya transaksi |
| Tingkat menang | Persentase transaksi yang untung. Angka tinggi belum tentu berarti untung secara total |
| Profit factor | Total untung ÷ total rugi. Di bawah 1 berarti rugi |
| Dashboard | Tampilan rinci. Bisa kosong sebentar setelah bot dinyalakan |
| Posisi Terbuka | Posisi yang sedang dipegang, beserta stop loss dan take profit |
| Riwayat Transaksi | Posisi yang sudah ditutup |
| Log | Aktivitas bot, berguna saat meminta bantuan |
| Brain, Memory, Exit Analytics, Performance, Risk | Rincian lanjutan; boleh diabaikan |

Tanda **"—"** berarti data belum ada, bukan nol.

## 8. Mode live

Mode live terkunci sampai simulasi berjalan **72 jam** dan menutup **30 transaksi**. Syarat ini bukan tanda
bahwa bot menguntungkan. Pelajari dulu hasil simulasinya; kalau rugi, jangan lanjut ke uang sungguhan.

**Sebelum memakai uang sungguhan**

- Coba dulu mode live dengan **akun demo** (Bybit Global).
- Pisahkan dana, misalnya di sub-akun Bybit, dan isi **hanya sebesar yang siap hilang seluruhnya**.
  Ini cara paling pasti untuk membatasi risiko, karena bot memakai saldo akun itu.
- Jangan membuka posisi manual di akun yang sama. Saat mulai dalam mode live, bot **membatalkan order TP/SL spot**
  yang masih ada di akun itu, termasuk yang Anda pasang sendiri.

**Mengaktifkannya**

1. Klik **Buka Mode Live**, lalu baca konfirmasinya.
2. Untuk akun asli, ketik **UANG ASLI** saat diminta.
3. Kalau bot sedang berjalan, klik **Restart Bot**. Sebelum itu bot masih memakai mode simulasi.
4. Periksa banner: **AKUN DEMO BYBIT** berarti dana latihan, **UANG SUNGGUHAN** berarti dana asli.

> **Setiap kali aplikasi ditutup lalu dibuka lagi, mode kembali ke simulasi.** Kalau bot terakhir berjalan
> live, aplikasi akan bertanya saat Anda klik **Mulai Bot**. Pilih **Lanjutkan live** kalau masih ada posisi
> live yang terbuka; dalam mode simulasi, posisi itu tidak dikelola oleh bot.

**Batas risiko bawaan**

| Batas | Nilai |
|---|---|
| Posisi terbuka bersamaan | 5 |
| Batas rugi harian | 3% dari modal |
| Batas rugi harian termasuk posisi yang masih terbuka | 5% dari modal |
| Stop loss di Bybit | Aktif |

Batas ini mengurangi risiko, bukan menjamin. Harga yang melonjak cepat bisa membuat rugi melebihi batas.

## 9. Menutup posisi sendiri

Di tab **Posisi Terbuka**, klik **Tutup** pada posisi itu. Bot menutupnya pada siklus berikutnya. Pastikan
posisinya benar-benar hilang dari daftar. Tombol ini hanya bekerja saat bot berjalan.

## 10. Keadaan darurat

Lakukan ini kalau bot macet, PC mati, internet putus, atau Anda ingin segera keluar dari pasar:

1. Buka aplikasi atau situs **Bybit**, dari HP juga bisa.
2. Periksa posisi dan aset yang masih terbuka, lalu **tutup langsung dari Bybit**.
3. Batalkan order yang masih menggantung.
4. Kalau PC bisa diakses, klik **Hentikan** supaya bot tidak membuka posisi baru.
5. Kalau Anda curiga kunci bocor, **hapus API key di Bybit** saat itu juga.

Jangan menganggap stop loss selalu terpasang di bursa. Periksa sendiri di Bybit.

## 11. Menghentikan dan restart

- **Hentikan:** bot berhenti, tetapi **posisi live tetap terbuka di Bybit** dan tidak dikelola.
- **Restart Bot:** mematikan lalu menyalakan bot dengan mode yang sama. Tunggu sampai ada tanda berhasil.
- **Menutup aplikasi saat bot berjalan:** pilih **Matikan semua + keluar**. Pilihan **Biarkan jalan** membuat bot
  bekerja di latar belakang, dan saat aplikasi dibuka lagi bot itu tidak bisa dikendalikan dari jendela baru.
  Untuk menghentikannya, akhiri **LJATradingBot.exe** lewat Task Manager.

## 12. Mengganti atau menghapus API key

Buka **Pengaturan → Ganti API Key…**, pilih jenis akunnya, masukkan kunci baru, lalu jalankan ulang bot.
Kunci yang tidak dibatasi IP biasanya kedaluwarsa setelah sekitar 90 hari.

Di jendela yang sama ada pilihan untuk menghapus kunci tersimpan. Menghapus kunci tidak menutup posisi.

## 13. Tanpa AI atau dengan AI

Anda memilih sendiri siapa yang memutuskan kapan membuka posisi. Pilihan ini muncul saat pertama kali menjalankan
bot, dan bisa diubah kapan saja di **Pengaturan → Pengaturan AI…**. Pilihan aktif tertulis di Log saat bot dijalankan.

| | Tanpa AI | Dengan AI: Ollama Cloud | Dengan AI: Ollama di PC |
|---|---|---|---|
| Yang membuka posisi | Mesin aturan bawaan | AI saja | AI saja |
| Yang dibutuhkan | Tidak ada | Akun dan kunci Ollama | Ollama terpasang, PC yang kuat |
| Biaya tambahan | Tidak ada | Dibayar ke Ollama sesuai pemakaian | Tidak ada, selain listrik |
| Data keluar ke layanan AI | Tidak ada | Data pasar, saldo, dan posisi | Tidak ada |

Kalau ragu, mulailah dengan **Tanpa AI**. AI bisa salah dan tidak menjamin hasil yang lebih baik.

**Yang sama di semua pilihan:** stop loss, batas rugi harian, jumlah posisi, dan tombol Tutup tetap dikerjakan bot.

### Memakai Ollama Cloud

1. Buat akun di **ollama.com**, lalu isi kredit atau pilih paket. Lihat harga terbaru di **ollama.com/pricing**.
2. Buat kunci di **ollama.com/settings/keys** dan salin.
3. Di aplikasi, buka **Pengaturan → Pengaturan AI…** dan pilih **Dengan AI — Ollama Cloud**.
4. Tempel kuncinya. Nama model sudah terisi; ganti hanya kalau Anda tahu model yang diinginkan.
5. Klik **Uji & Simpan**. Pilihan baru disimpan kalau AI menjawab.
6. Kalau bot sedang berjalan, klik **Restart Bot**.

Bot bertanya kepada AI kira-kira setiap 15 menit untuk mencari posisi baru, dan setiap 10 menit untuk meninjau posisi
terbuka. Biayanya bergantung pada model. Periksa pemakaian di **ollama.com/settings**, terutama pada hari pertama.

### Memakai Ollama di PC sendiri

1. Pasang Ollama dari **ollama.com/download**.
2. Buka Command Prompt, lalu unduh modelnya: `ollama pull qwen3:8b` (beberapa GB).
3. Di aplikasi, pilih **Dengan AI — Ollama di PC ini**, lalu klik **Uji & Simpan**.

Ollama harus tetap berjalan selama bot berjalan. Model kecil di PC bisa lambat dan lebih sering keliru.

### Yang perlu diketahui saat memakai AI

- Kalau AI tidak menjawab, kuota habis, atau kuncinya ditolak, bot **tidak membuka posisi baru**. Posisi yang sudah
  terbuka tetap dijaga stop loss.
- AI juga bisa menyarankan menutup posisi lebih awal.
- Batas bawaan mode AI: paling besar 10% modal per posisi, 50% modal terpakai, dan rugi sekitar 1% modal per posisi
  kalau stop loss tersentuh pada harganya. Saat harga melompat, rugi bisa lebih besar.
- Coba dulu di mode simulasi setiap kali Anda mengganti pilihan atau model.

**Kembali ke Tanpa AI:** pilih **Tanpa AI**, klik **Simpan**, lalu **Restart Bot**. Tombol **Hapus kunci AI** menghapus
kunci dari PC ini; untuk mematikannya sepenuhnya, hapus juga di ollama.com/settings/keys.

**Data Anda:** kunci Bybit hanya dipakai untuk Bybit dan tidak pernah dikirim ke layanan AI. Kunci AI disimpan di
Windows Credential Manager. Aplikasi tidak mengirim saldo, posisi, atau riwayat kepada pembuat program. Aplikasi juga
mengambil data pasar dan berita dari internet.

## 14. Cadangan, pembaruan, dan uninstall

**Mencadangkan data:** hentikan bot, buka **Berkas → Buka folder data…**, lalu salin seluruh folder itu ke tempat lain.

**Memperbarui:** tutup semua posisi live, hentikan bot, dan cadangkan data. Setelah itu jalankan installer baru
**tanpa uninstall versi lama**.

**Uninstall:**

1. Tutup semua posisi live dan hentikan bot.
2. Cadangkan data. **Uninstall menghapus riwayat transaksi** yang ada di folder aplikasi.
3. Hapus kunci lewat **Pengaturan → Ganti API Key…**.
4. Uninstall lewat **Settings → Apps**.
5. Hapus juga API key-nya di Bybit.

## 15. Masalah umum

| Gejala | Yang perlu dilakukan |
|---|---|
| API key ditolak | Periksa salah ketik, masa berlaku, dan jenis akun (demo, Bybit Global, atau Bybit Indonesia) |
| Kunci punya izin penarikan dana | Buat kunci baru tanpa Withdraw |
| Ditolak karena pembatasan IP | Perbarui IP yang diizinkan di pengaturan API Bybit |
| Sudah ada proses bot yang berjalan | Tutup LJATradingBot.exe lain lewat Task Manager |
| Tab Dashboard kosong | Tunggu 1–2 menit setelah bot dinyalakan, lalu klik Restart Bot |
| Tidak ada transaksi | Pastikan status Berjalan dan Log bertambah; bisa jadi memang belum ada sinyal |
| Bot berhenti sendiri | Catat pesan yang muncul, lihat baris terakhir Log, dan periksa posisi di Bybit |
| Modal simulasi tidak bisa diubah | Simulasi sudah dimulai; ini disengaja |
| Kunci AI ditolak | Buat kunci baru di ollama.com/settings/keys, lalu Uji & Simpan lagi |
| Ollama tidak ditemukan di PC | Buka aplikasi Ollama, lalu ulangi Uji & Simpan |
| Mode AI, tetapi tidak ada posisi baru | Periksa kuota dan kunci AI. Bisa jadi AI memang belum menemukan peluang |
| Antivirus memblokir aplikasi | Jangan matikan antivirus. Pastikan berkasnya asli dan laporkan di halaman GitHub |

Pemeriksaan otomatis tersedia di **Bantuan → Jalankan diagnostik…**.

## 16. Meminta bantuan

Kirimkan hasil diagnostik, versi Windows (tekan Win+R, ketik `winver`), potongan Log, dan langkah sebelum
masalah muncul. Kunci API disensor di Log, tetapi periksa lagi sebelum mengirim karena Log bisa memuat
saldo dan posisi Anda.

- Laporkan di: <https://github.com/BlackMarine89/lja-trading-bot/issues>. Halaman itu terbuka untuk umum: jangan pernah menempelkan kunci API.
- Program ini dibagikan tanpa jaminan dan tanpa janji dukungan.
