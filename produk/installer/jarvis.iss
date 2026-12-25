; ════════════════════════════════════════════════════════════════════
;  LJA Trading Bot — installer Windows (Inno Setup 6)
;
;  Compile:  iscc produk\installer\jarvis.iss
;  Prasyarat: jalankan produk\build_windows.py lebih dulu.
;
;  CATATAN PENTING
;  ─────────────────────────────────────────────────────────────────
;  Installer ini TIDAK meminta hak administrator (PrivilegesRequired=
;  lowest) dan memasang ke folder pengguna. Alasannya: bot tidak butuh
;  akses sistem, dan meminta hak admin untuk perangkat lunak yang
;  menyentuh uang adalah permintaan yang wajar dicurigai pengguna.
;
;  Data pengguna (kredensial, status gerbang paper) TIDAK berada di
;  folder pemasangan — semuanya di %APPDATA%\LJATradingBot, supaya
;  tidak ikut terhapus saat uninstall kecuali diminta secara eksplisit.
; ════════════════════════════════════════════════════════════════════

#define NamaApp        "LJA Trading Bot"
#define VersiApp       "0.1.0"
#define PenerbitApp    "BlackMarine89"
#define SitusApp       "https://github.com/BlackMarine89/lja-trading-bot"
#define ExeApp         "LJATradingBot.exe"

[Setup]
AppId={{8F3A1C7E-4B2D-4E5A-9C1F-2D6B8E4A7C13}
AppName={#NamaApp}
AppVersion={#VersiApp}
AppPublisher={#PenerbitApp}
AppPublisherURL={#SitusApp}
AppSupportURL={#SitusApp}
; ── LOKASI PEMASANGAN — INI BUKAN PILIHAN GAYA ──────────────────────
;
; Dipasang ke %LOCALAPPDATA%\Programs, BUKAN Program Files.
;
; Alasannya keras: 130 berkas di dalam bot menurunkan jalur datanya dari
; `__file__` — riwayat transaksi, state dompet, posisi terbuka, semuanya
; ditulis ke dalam folder aplikasi. Program Files bersifat hanya-baca
; bagi pengguna biasa, jadi pemasangan di sana membuat bot GAGAL MENULIS
; sejak transaksi pertama.
;
; Menambal 130 berkas itu tidak masuk akal. Memasang ke lokasi yang bisa
; ditulis adalah praktik standar: Chrome, VS Code, Slack, dan Teams
; semuanya memasang per-pengguna ke AppData dengan alasan serupa.
;
; PrivilegesRequiredOverridesAllowed SENGAJA TIDAK diaktifkan. Kalau
; pengguna bisa memilih "pasang untuk semua pengguna", ia akan mendarat
; di Program Files dan bot rusak secara senyap.
DefaultDirName={localappdata}\Programs\LJATradingBot
DefaultGroupName={#NamaApp}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist\installer
OutputBaseFilename=LJATradingBot-Setup-{#VersiApp}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=RISIKO.txt

; Tampil rapi di "Apps & features" seperti program lain.
UninstallDisplayName={#NamaApp}
UninstallDisplayIcon={app}\{#ExeApp}
AppVersion={#VersiApp}
VersionInfoVersion={#VersiApp}

; ── Pembaruan di atas versi yang sedang berjalan ────────────────────
; Kalau bot sedang jalan, berkasnya terkunci dan pembaruan gagal separuh
; jalan — itu cara termudah merusak pemasangan pengguna. Restart Manager
; menutup aplikasi lebih dulu dan membukanya kembali setelah selesai.
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=yes
SetupMutex={#NamaApp}-setup
; SetupIconFile=..\assets\icon.ico

[Languages]
Name: "id"; MessagesFile: "compiler:Default.isl"

[Tasks]
; Dicentang secara bawaan — pengguna mengharapkan ikon desktop dari
; program yang dipasang lewat setup, sama seperti aplikasi Office.
Name: "desktopicon"; Description: "Buat ikon di Desktop"; \
  GroupDescription: "Pintasan tambahan"
Name: "quicklaunchicon"; Description: "Sematkan ke bilah tugas"; \
  GroupDescription: "Pintasan tambahan"; Flags: unchecked

[Files]
Source: "..\..\dist\LJATradingBot\*"; DestDir: "{app}"; \
  Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Menu Start
Name: "{group}\{#NamaApp}";           Filename: "{app}\{#ExeApp}"; \
  WorkingDir: "{app}"; Comment: "Jalankan {#NamaApp}"
Name: "{group}\Uninstall {#NamaApp}"; Filename: "{uninstallexe}"
; Desktop
Name: "{autodesktop}\{#NamaApp}";     Filename: "{app}\{#ExeApp}"; \
  WorkingDir: "{app}"; Comment: "Jalankan {#NamaApp}"; Tasks: desktopicon
; Bilah tugas
Name: "{userappdata}\Microsoft\Internet Explorer\Quick Launch\{#NamaApp}"; \
  Filename: "{app}\{#ExeApp}"; WorkingDir: "{app}"; Tasks: quicklaunchicon

[Run]
Filename: "{app}\{#ExeApp}"; \
  Description: "Jalankan {#NamaApp} sekarang"; \
  Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Folder pemasangan saja. Data pengguna di %APPDATA% sengaja DIBIARKAN
; supaya kredensial dan riwayat tidak lenyap saat upgrade.
Type: filesandordirs; Name: "{app}"

[Code]
// ── Peringatan risiko sebelum pemasangan ──────────────────────────
// Ini BUKAN pengganti pengungkapan di dalam aplikasi, yang lebih rinci.
// Tujuannya supaya tidak ada pembeli yang bisa berkata ia sampai ke
// layar pemasangan tanpa pernah melihat peringatan sama sekali.
function InitializeSetup(): Boolean;
var
  Jawab: Integer;
begin
  Jawab := MsgBox(
    'PERINGATAN RISIKO' + #13#10#13#10 +
    'Perangkat lunak ini memperdagangkan mata uang kripto secara otomatis ' +
    'menggunakan uang sungguhan, dan dapat menyebabkan kerugian hingga ' +
    'seluruh modal Anda.' + #13#10#13#10 +
    'Yang perlu Anda ketahui:' + #13#10 +
    '  - Belum ada strategi yang terbukti menguntungkan secara statistik.' + #13#10 +
    '  - Perangkat lunak ini belum tervalidasi dengan uang sungguhan.' + #13#10 +
    '  - Hasil simulasi tidak menjamin hasil di masa depan.' + #13#10#13#10 +
    'Ini bukan nasihat keuangan. Gunakan hanya dana yang siap Anda ' +
    'kehilangan sepenuhnya.' + #13#10#13#10 +
    'Lanjutkan pemasangan?',
    mbCriticalError, MB_YESNO);
  Result := (Jawab = IDYES);
end;

// Uninstall: tawarkan menghapus kredensial. Jangan lakukan diam-diam —
// pengguna yang sekadar upgrade akan kaget kuncinya hilang.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Folder: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if MsgBox('Hapus juga data Anda (kredensial tersimpan dan riwayat) ?' + #13#10#13#10 +
              'Pilih Tidak jika Anda sedang memperbarui versi.',
              mbConfirmation, MB_YESNO) = IDYES then
    begin
      Folder := ExpandConstant('{userappdata}\LJATradingBot');
      DelTree(Folder, True, True, True);
    end;
  end;
end;
