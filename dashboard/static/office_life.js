// Kehidupan kantor lantai 1: MUSHOLA, RUANG SANTAI (istirahat & game), OLAHRAGA, dan WARUNG TEGAL (samping gedung).
//  - jadwal sholat Kota Sukabumi (hisab astronomi, kriteria Kemenag RI) -> karyawan bergantian sholat di mushola
//  - jam makan pagi / siang / sore -> karyawan ke warteg atau pantry
//  - waktu kosong / menunggu proses -> menyebar ke pantry, lobby, ruang santai, olahraga (seperti perilaku pantry)
//  - pelayan warteg = tokoh non-LLM (hanya melayani pesanan karyawan; tidak membuat keputusan apa pun)
// Skrip ini memakai simulasi 2D bersama (OF.agents, ofGo, ofPantryGo, ...) yang dibaca juga oleh renderer 3D.
(function () {
  'use strict';
  const SUKABUMI = { lat: -6.9277, lon: 106.9300, tz: 7, elev: 584 };

  // ───────────────────────── jadwal sholat ─────────────────────────
  function jadwalSholat(tglMs, kota) {
    kota = kota || SUKABUMI;
    const rad = Math.PI / 180, deg = 180 / Math.PI;
    const d0 = new Date(tglMs + kota.tz * 3600e3);
    const jd = Date.UTC(d0.getUTCFullYear(), d0.getUTCMonth(), d0.getUTCDate(), 12) / 86400000 + 2440587.5 - kota.tz / 24;
    const D = jd - 2451545.0;
    const g = (357.529 + 0.98560028 * D) % 360, q = (280.459 + 0.98564736 * D) % 360;
    const L = (q + 1.915 * Math.sin(g * rad) + 0.020 * Math.sin(2 * g * rad)) % 360;
    const e = 23.439 - 0.00000036 * D;
    let RA = Math.atan2(Math.cos(e * rad) * Math.sin(L * rad), Math.cos(L * rad)) * deg / 15; RA = (RA + 24) % 24;
    const eqt = ((q / 15 - RA + 12) % 24 + 24) % 24 - 12;
    const decl = Math.asin(Math.sin(e * rad) * Math.sin(L * rad)) * deg;
    const dhuhr = 12 + kota.tz - kota.lon / 15 - eqt;
    const H = (ang) => { const c = (-Math.sin(ang * rad) - Math.sin(kota.lat * rad) * Math.sin(decl * rad)) / (Math.cos(kota.lat * rad) * Math.cos(decl * rad)); return Math.acos(Math.max(-1, Math.min(1, c))) * deg / 15; };
    const horizon = 0.833 + 0.0347 * Math.sqrt(kota.elev);
    const asrAng = Math.atan(1 / (1 + Math.tan(Math.abs(kota.lat - decl) * rad))) * deg;
    const asr = dhuhr + (() => { const c = (Math.sin(asrAng * rad) - Math.sin(kota.lat * rad) * Math.sin(decl * rad)) / (Math.cos(kota.lat * rad) * Math.cos(decl * rad)); return Math.acos(Math.max(-1, Math.min(1, c))) * deg / 15; })();
    const ih = 2 / 60;                                                            // ihtiyath Kemenag
    return { subuh: dhuhr - H(20) + ih, dzuhur: dhuhr + ih, ashar: asr + ih, maghrib: dhuhr + H(horizon) + ih, isya: dhuhr + H(18) + ih };
  }
  const NAMA = { subuh: 'Subuh', dzuhur: 'Dzuhur', ashar: 'Ashar', maghrib: 'Maghrib', isya: 'Isya' };
  const fJam = (h) => { const m = Math.round(h * 60); return String(Math.floor(m / 60) % 24).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0'); };
  const wib = () => new Date(Date.now() + 7 * 3600e3);
  const wibMenit = () => { const d = wib(); return d.getUTCHours() * 60 + d.getUTCMinutes() + d.getUTCSeconds() / 60; };
  const wibTgl = () => wib().toISOString().slice(0, 10);
  function jadwalHariIni() {
    const t = wibTgl(); const Lf = OF.life = OF.life || {};
    if (!Lf.jadwal || Lf.jadwalTgl !== t) { Lf.jadwal = jadwalSholat(Date.now()); Lf.jadwalTgl = t; }
    return Lf.jadwal;
  }
  const SHOLAT_JENDELA = 25;                                                       // menit setelah azan
  function sholatAktif() { const j = jadwalHariIni(), m = wibMenit(); for (const k of Object.keys(NAMA)) { const s = j[k] * 60; if (m >= s && m < s + SHOLAT_JENDELA) return { k, s }; } return null; }
  function sholatBerikut() {
    const j = jadwalHariIni(), m = wibMenit(); const urut = Object.keys(NAMA).map((k) => [k, j[k] * 60]);
    const n = urut.find(([, s]) => s + SHOLAT_JENDELA > m); return n ? { k: n[0], s: n[1], besok: false } : { k: 'subuh', s: urut[0][1], besok: true };
  }
  const MAKAN = [{ k: 'pagi', nama: 'Sarapan', a: 6.5 * 60, b: 8.5 * 60 }, { k: 'siang', nama: 'Makan siang', a: 12 * 60, b: 13.5 * 60 }, { k: 'sore', nama: 'Makan/ngemil sore', a: 15.5 * 60, b: 17 * 60 }];
  const makanAktif = () => { const m = wibMenit(); return MAKAN.find((w) => m >= w.a && m < w.b) || null; };
  window.ofJadwalSholat = jadwalSholat; window.ofJamSholat = () => { const j = jadwalHariIni(); return Object.keys(NAMA).map((k) => [NAMA[k], fJam(j[k])]); };

  // fase gerakan sholat (dipakai 2D & 3D): siklus 14 detik
  OF.lifePrayPhase = function (a, now) {
    if (!a.pantry || !a.pantry.arrived) return 'berdiri';
    const t = ((now - (a.pantry.t0 || 0)) % 14 + 14) % 14;
    return t < 3 ? 'berdiri' : t < 5 ? 'ruku' : t < 6.5 ? 'berdiri' : t < 9 ? 'sujud' : t < 10.5 ? 'duduk' : t < 13 ? 'sujud' : 'berdiri';
  };

  // ───────────────────────── titik berkumpul ─────────────────────────
  const DY = -200;                                                                  // mushola, ruang santai, olahraga ada di lantai 2 (y 650-880); koordinat rancangan memakai basis y=850 lalu digeser DY
  const mk = (lok, list) => list.map((s) => Object.assign({ lok, by: null, sit: false }, s, (lok === 'warteg' || lok === 'luar') ? {} : { y: s.y + DY, via: (s.via || []).map(([vx, vy]) => [vx, vy + DY]) }));
  const SP_MUSHOLA = (() => {
    const out = [];
    [960, 1000, 1040].forEach((y) => { [70, 115, 160, 205, 250].forEach((x) => out.push({ x, y, g: 'L', pose: 'pray', face: 0, via: [[312, 888]], emote: '🤲' })); });
    [960, 1000, 1040].forEach((y) => { [325, 360, 395].forEach((x) => out.push({ x, y, g: 'P', pose: 'pray', face: 0, via: [[332, 888]], emote: '🤲' })); });
    return mk('mushola', out);
  })();
  const SP_SANTAI = (() => {
    const v = [[645, 880]], out = [];
    [[470, 1048], [505, 1048], [540, 1048]].forEach(([x, y]) => out.push({ x, y, sit: true, pose: 'sit', face: Math.PI, emote: '😌', via: v, dur: [60, 140] }));      // sofa istirahat
    [[482, 940], [528, 958], [578, 942], [612, 988]].forEach(([x, y]) => out.push({ x, y, sit: true, pose: 'sit', face: 0, emote: '😴', via: v, dur: [60, 150] }));        // sako/bean bag
    [[472, 998], [505, 1014]].forEach(([x, y]) => out.push({ x, y, sit: true, pose: 'sit', face: 0, emote: '🧘', via: v, dur: [50, 120] }));                                 // tikar
    [700, 735, 770, 805].forEach((x) => out.push({ x, y: 968, sit: true, pose: 'play', face: Math.PI, emote: '🎮', via: v, dur: [90, 200] }));                            // sofa game (hadap TV)
    out.push({ x: 682, y: 1030, pose: 'game', face: Math.PI / 2, emote: '🏓', via: v, dur: [60, 140] }); out.push({ x: 820, y: 1030, pose: 'game', face: -Math.PI / 2, emote: '🏓', via: v, dur: [60, 140] });
    out.push({ x: 836, y: 940, pose: 'game', face: Math.PI, emote: '🕹️', via: v, dur: [50, 110] });
    return mk('santai', out);
  })();
  const SP_OLAHRAGA = (() => {
    const v = [[882, 965]], out = [];
    [905, 955, 1005].forEach((x) => out.push({ x, y: 925, pose: 'run', face: Math.PI, emote: '🏃', via: v, dur: [60, 150] }));
    [[1095, 960], [1145, 960]].forEach(([x, y]) => out.push({ x, y, pose: 'lift', face: 0, emote: '🏋️', via: v, dur: [50, 110] }));
    out.push({ x: 1190, y: 948, pose: 'lift', face: -Math.PI / 2, emote: '🥊', via: v, dur: [40, 90] });
    [910, 955, 1000].forEach((x) => out.push({ x, y: 1022, sit: true, pose: 'sit', face: 0, emote: '🧘', via: v, dur: [60, 130] }));
    [1100, 1150].forEach((x) => out.push({ x, y: 1045, sit: true, pose: 'sit', face: 0, emote: '💧', via: v, dur: [40, 90] }));
    return mk('olahraga', out);
  })();
  const TABEL_WARTEG = [[1375, 955], [1475, 955], [1375, 1025], [1475, 1025]];
  const SP_WARTEG = (() => {
    const v = [[1290, 935]], out = [];
    TABEL_WARTEG.forEach(([tx, ty]) => { [-20, 20].forEach((dx) => { out.push({ x: tx + dx, y: ty - 26, sit: true, pose: 'eat', face: 0, table: [tx, ty], emote: '🍛', via: v, dur: [300, 540] }); out.push({ x: tx + dx, y: ty + 26, sit: true, pose: 'eat', face: Math.PI, table: [tx, ty], emote: '🍛', via: v, dur: [300, 540] }); }); });
    return mk('warteg', out);
  })();
  // halaman depan kantor (di luar pintu lobby): berdiri menikmati udara/telepon & duduk di bangku; keluar-masuk lewat pintu lobby (x 660, y 1076)
  const PINTU = [660, 1076], VIA_LUAR = [[677, 1050], [660, 1076], [660, 1108]];
  const SP_LUAR = (() => {
    const out = [];
    [[500, 1152, '☀️'], [560, 1170, '📱'], [430, 1140, '😎'], [780, 1162, '📱'], [845, 1176, '☀️'], [905, 1150, '😎']].forEach(([x, y, e], i) => out.push({ x, y, face: i % 2 ? Math.PI : 0, emote: e, via: VIA_LUAR, dur: [40, 110] }));
    [[540, 1194], [800, 1196]].forEach(([x, y]) => out.push({ x, y, sit: true, pose: 'sit', face: 0, bench: true, emote: '😌', via: VIA_LUAR, dur: [50, 130] }));
    return mk('luar', out);
  })();
  OF_SPOT_SETS.luar = SP_LUAR;
  OF_SPOT_SETS.mushola = SP_MUSHOLA; OF_SPOT_SETS.santai = SP_SANTAI; OF_SPOT_SETS.olahraga = SP_OLAHRAGA; OF_SPOT_SETS.warteg = SP_WARTEG;
  OF.lifeSpots = { mushola: SP_MUSHOLA, santai: SP_SANTAI, olahraga: SP_OLAHRAGA, warteg: SP_WARTEG, luar: SP_LUAR, tabelWarteg: TABEL_WARTEG };

  // tempat tujuan waktu kosong (seperti pantry): berbobot, urutan fallback acak
  window.ofLifePilihTempat = function () {
    const mkn = makanAktif(); const w = { pantry: 0.3, lobby: 0.12, santai: 0.26, olahraga: 0.1, luar: 0.2, warteg: !wartegBuka() ? 0 : (mkn ? 0.4 : 0.06) };
    const pick = []; const keys = Object.keys(w);
    while (keys.length) { const tot = keys.reduce((s, k) => s + w[k], 0); let r = Math.random() * tot, i = 0; for (; i < keys.length - 1; i++) { r -= w[keys[i]]; if (r <= 0) break; } pick.push(keys.splice(i, 1)[0]); }
    return pick;
  };

  // ───────────────────────── pelayan warteg (bukan LLM) ─────────────────────────
  const MENU = ['Nasi + orek tempe + sayur asem', 'Nasi + ayam goreng + sambal', 'Nasi + telur balado + oseng kangkung', 'Nasi + ikan asin + lalapan', 'Nasi + tahu bacem + capcay', 'Nasi + rendang + sayur nangka'];
  function npcInit() {
    if (OF.npcs || !OF.agents.length) return;
    const buat = (i, nama, fem, x, y, warna) => {
      const a = { key: 'npc|' + nama, stage: 'warteg', model: 'npc-' + nama, lokal: false, name: nama, nick: nama, x, y, dx: -9999, dy: -9999, tx: x, ty: y, home: [x, y], path: [], state: 'idle', pose: null, dir: 1,
        emote: null, emoteUntil: 0, say: null, sayUntil: 0, sayAt: 0, phase: Math.random() * 6, color: warna, back: 0, seat: [x, y], job: null, carry: false, npc: true, statusText: 'Siap melayani', cw: 90 };
      const L = ofMakeLook(i, a); L.fem = fem; L.tie = false; L.glasses = false; L.skin = fem ? OF_SKIN[2] : OF_SKIN[3]; L.hair = '#1b1b22'; L.style = fem ? 'bun' : 'short';
      a.look = L; return a;
    };
    OF.npcs = [buat(1, 'Bu Tini', true, 1345, 880, '#c2410c'), buat(2, 'Mas Joko', false, 1440, 880, '#0e7490')];
  }
  function npcGo(w, x, y) { w.path = [[x, y]]; w.tx = x; w.ty = y; }
  // ── jam buka warteg Bu Tini: 08.00-20.00 WIB (mengikuti jam asli, atau jam pilihan tombol waktu). Di luar jam: tutup, pelanggan tidak dilayani, penjaga pulang. ──
  const WARTEG_BUKA = 8 * 60, WARTEG_TUTUP = 20 * 60;
  const jamMenitEfektif = () => { const m = OF.waktuMode || 'auto'; const v = parseFloat(m); return (m !== 'auto' && !isNaN(v)) ? v * 60 : wibMenit(); };
  const wartegBuka = () => { const m = jamMenitEfektif(); return m >= WARTEG_BUKA && m < WARTEG_TUTUP; };
  const PULANG_X = 1700, PULANG_Y = 1040;                                           // pintu keluar halaman warteg (di luar layar kanan)
  function npcJadwal(a, i, m) {                                                    // Bu Tini datang 07.30 & pulang 20.15 (beres-beres); Mas Joko datang 07.50 & pulang 20.00
    const datang = WARTEG_BUKA - (i === 0 ? 30 : 10), pulang = WARTEG_TUTUP + (i === 0 ? 15 : 0);
    const hadir = m >= datang && m < pulang;
    if (!hadir && !a.pulang) { a.pulang = true; a.job = null; a.carry = false; a.path = [[a.x, PULANG_Y], [PULANG_X, PULANG_Y]]; a.statusText = 'Pulang'; }
    if (!hadir && a.pulang && a.x >= PULANG_X - 10 && !a.hidden) { a.hidden = true; a.path = []; }
    if (hadir && a.pulang) { a.pulang = false; if (a.hidden) { a.hidden = false; a.x = PULANG_X; a.y = PULANG_Y; } a.path = [[1500, PULANG_Y], [a.home[0], a.home[1]]]; }
    if (a.hidden && !hadir) a.path = [];
  }
  function npcMove(now, dt) {
    const mEf = jamMenitEfektif();
    (OF.npcs || []).forEach((a, ni) => {
      npcJadwal(a, ni, mEf);
      if (a.path && a.path.length) {
        const p = a.path[0], dx = p[0] - a.x, dy = p[1] - a.y, d = Math.hypot(dx, dy);
        if (d <= 2) { a.x = p[0]; a.y = p[1]; a.path.shift(); } else { const sp = Math.min(d, 85 * dt); a.x += dx / d * sp; a.y += dy / d * sp; if (Math.abs(dx) > 1) a.dir = dx > 0 ? 1 : -1; }
      }
      if (!(a.path && a.path.length) && !a.job && !a.pulang && Math.hypot(a.x - a.home[0], a.y - a.home[1]) > 3) npcGo(a, a.home[0], a.home[1]);
      if (!a.job && !(a.path && a.path.length) && !a.emote && Math.random() < 0.004) { a.emote = ['🧽', '🍳', '🍚'][Math.floor(Math.random() * 3)]; a.emoteUntil = now + 2.5; }
      if (!a.pulang) a.statusText = a.job ? (a.carry ? 'Mengantar pesanan' : 'Menerima pesanan') : 'Siap melayani';
    });
  }
  function npcLayani(now) {
    if (!OF.npcs) return;
    const plgn = OF.agents.filter((a) => a.pantry && a.pantry.spot && a.pantry.spot.lok === 'warteg' && a.pantry.arrived && !(a.path && a.path.length));
    plgn.forEach((a) => {
      if (a.pantry.svc) return; const w = OF.npcs.find((n) => !n.job && !n.pulang && !n.hidden); if (!w) return;
      a.pantry.svc = 'dipesan'; w.job = { a, step: 0, t: now };
      const sp = a.pantry.spot, oy = sp.face === 0 ? -24 : 24; npcGo(w, sp.x + 14, sp.y + oy);
    });
    OF.npcs.forEach((w) => {
      const j = w.job; if (!j) return; const a = j.a; const jalan = w.path && w.path.length;
      if (!a.pantry || a.pantry.spot.lok !== 'warteg') { w.job = null; w.carry = false; npcGo(w, w.home[0], w.home[1]); return; }   // pelanggan sudah pergi
      if (jalan) return;
      if (j.step === 0) { w.say = 'Mau makan pakai apa?'; w.sayUntil = now + 2.2; w.sayAt = now; a.emote = '🤔'; a.emoteUntil = now + 2.2; j.step = 1; j.t = now; }
      else if (j.step === 1 && now - j.t > 2.4) { a.say = MENU[Math.floor(Math.random() * MENU.length)]; a.sayUntil = now + 3; a.sayAt = now; j.step = 2; j.t = now; npcGo(w, w.home[0], w.home[1]); }
      else if (j.step === 2 && now - j.t > 0.5) { w.carry = false; j.step = 3; j.t = now; w.emote = '🍳'; w.emoteUntil = now + 3; }
      else if (j.step === 3 && now - j.t > 3.2) { w.carry = true; j.step = 4; const sp = a.pantry.spot, oy = sp.face === 0 ? -24 : 24; npcGo(w, sp.x + 14, sp.y + oy); }
      else if (j.step === 4) { w.say = 'Silakan, selamat makan 🍛'; w.sayUntil = now + 2.6; w.sayAt = now; w.carry = false; a.pantry.served = true; a.emote = '😋'; a.emoteUntil = now + 3; j.step = 5; j.t = now; }
      else if (j.step === 5 && now - j.t > 2) { w.job = null; npcGo(w, w.home[0], w.home[1]); }
    });
  }

  // ───────────────────────── pejalan di depan kantor (bukan LLM) & pintu lobby ─────────────────────────
  // jalur: jalan kaki y 1172-1188, lari y 1200, sepeda y 1214-1222 (arah berlawanan); berputar dari ujung ke ujung
  const X_MIN = -450, X_MAX = 2000;
  function walkInit() {
    if (OF.walkers || !OF.agents.length) return;
    const defs = [['jalan', 1, 1172, 50], ['jalan', -1, 1186, 56], ['jalan', 1, 1180, 44], ['jalan', -1, 1176, 52], ['lari', 1, 1200, 120], ['lari', -1, 1204, 135], ['sepeda', 1, 1216, 190], ['sepeda', -1, 1224, 175], ['sepeda', 1, 1220, 205]];
    OF.walkers = defs.map(([tipe, dir, y, v], i) => {
      const warna = ['#ef4444', '#3b82f6', '#16a34a', '#f59e0b', '#a855f7', '#0ea5e9', '#ec4899', '#14b8a6', '#f97316'][i];
      const x = X_MIN + ((i * 277 + 130) % (X_MAX - X_MIN));
      const a = { key: 'wlk|' + i, stage: 'luar', model: 'wlk-' + i, lokal: false, name: '', nick: '', x, y, dx: -9999, dy: -9999, tx: x, ty: y, path: [[x + dir * 100, y]], state: 'idle', pose: tipe === 'sepeda' ? 'bike' : (tipe === 'lari' ? 'run' : null),
        dir, emote: null, emoteUntil: 0, say: null, sayUntil: 0, sayAt: 0, phase: Math.random() * 6, color: warna, back: 0, seat: [x, y], job: null, carry: false, npc: true, walker: tipe, fast: tipe !== 'jalan', bike: tipe === 'sepeda', v, statusText: '', cw: 90 };
      const L = ofMakeLook(i + 3, a); L.tie = false; L.glasses = i % 3 === 0; a.look = L; return a;
    });
  }
  function walkMove(dt) {
    (OF.walkers || []).forEach((a) => {
      a.x += a.dir * a.v * dt; if (a.x > X_MAX) a.x = X_MIN; if (a.x < X_MIN) a.x = X_MAX;
      a.path = [[a.x + a.dir * 100, a.y]];
    });
  }
  // pintu geser terbuka bila ada karyawan di dekatnya (masuk/keluar); OF.pintu.open 0..1 dibaca renderer 2D & 3D
  function pintuTick(dt) {
    const P = OF.pintu = OF.pintu || { open: 0 };
    const dekat = OF.agents.some((a) => Math.hypot(a.x - PINTU[0], a.y - PINTU[1]) < 100) || (OF.npcs || []).some((a) => Math.hypot(a.x - PINTU[0], a.y - PINTU[1]) < 100);
    P.near = dekat; P.open += ((dekat ? 1 : 0) - P.open) * Math.min(1, dt * 5);
    if (!dekat && P.open < 0.01) P.open = 0; if (dekat && P.open > 0.99) P.open = 1;
  }

  // ───────────────────────── rutinitas sholat & makan ─────────────────────────
  function bisaPergi(a) {
    if (a.state === 'working' || a.back || (a.path && a.path.length)) return false;
    if (OF.rapat && OF.rapatPeserta && OF.rapatPeserta.includes(a.key)) return false;
    return true;
  }
  function rutinitas(now) {
    const Lf = OF.life, m = wibMenit(), tgl = wibTgl(), sh = sholatAktif();
    if (sh) {
      const id = tgl + '|' + sh.k;
      if (!Lf.log) Lf.log = {};
      if (!Lf.log[id]) { Lf.log[id] = 1; const j = jadwalHariIni(); ofLog('🕌 Waktu ' + NAMA[sh.k] + ' ' + fJam(j[sh.k]) + ' WIB (Sukabumi) — karyawan bergantian sholat di mushola', 'warn'); }
      OF.agents.forEach((a) => {
        a.life = a.life || {};
        if (!a.life.sholat || a.life.sholat.id !== id) a.life.sholat = { id, at: Math.max(sh.s, m) + Math.random() * Math.max(2, SHOLAT_JENDELA - 8 - Math.max(0, m - sh.s)), done: false };
        const p = a.life.sholat; if (p.done || m < p.at) return;
        if (m > sh.s + SHOLAT_JENDELA + 12) { p.done = true; return; }
        if (!bisaPergi(a)) return;
        if (a.pantry && a.pantry.sholat) { p.done = true; return; }
        if (a.pantry) ofPantryLeave(a);
        const fem = !!(a.look && a.look.fem);
        if (ofPantryGo(a, now, 'mushola', { sholat: true, kind: 'sholat', dur: 230 + Math.random() * 110, pose: 'pray', force: true, fallback: [], filter: (s) => s.g === (fem ? 'P' : 'L') })) { p.done = true; }
      });
    }
    const mk = makanAktif();
    if (mk) {
      const id = tgl + '|' + mk.k; if (!Lf.log) Lf.log = {};
      if (!Lf.log[id]) { Lf.log[id] = 1; ofLog('🍛 ' + mk.nama + ' — karyawan ke warteg atau pantry', 'dim'); }
      if (sh) return;                                                              // sholat didahulukan
      OF.agents.forEach((a) => {
        a.life = a.life || {};
        if (!a.life.makan || a.life.makan.id !== id) a.life.makan = { id, at: Math.max(mk.a, m) + Math.random() * Math.max(5, (mk.b - Math.max(mk.a, m)) * 0.75), place: (wartegBuka() && Math.random() < 0.6) ? 'warteg' : 'pantry', done: false };
        const p = a.life.makan; if (p.done || m < p.at) return;
        if (m > mk.b) { p.done = true; return; }
        if (!bisaPergi(a)) return;
        if (a.pantry && (a.pantry.sholat || a.pantry.kind === 'makan')) return;
        if (a.pantry) ofPantryLeave(a);
        if (p.place === 'warteg' && !wartegBuka()) p.place = 'pantry';                 // warteg sudah tutup
        const w = p.place === 'warteg';
        if (ofPantryGo(a, now, p.place, { kind: 'makan', dur: w ? 300 + Math.random() * 240 : 150 + Math.random() * 150, force: true, fallback: w ? ['pantry'] : ['warteg', 'lobby'] })) p.done = true;
      });
    }
  }
  window.ofLifeTick = function (now, dt) {
    OF.wartegBuka = wartegBuka(); OF_SPOT_SETS.warteg = OF.wartegBuka ? SP_WARTEG : [];                       // tutup: tidak ada kursi yang bisa dipilih
    npcInit(); npcMove(now, dt || 0.016); walkInit(); walkMove(dt || 0.016); pintuTick(dt || 0.016);
    const Lf = OF.life = OF.life || {}; if (now < (Lf.next || 0)) return; Lf.next = now + 1.5;
    if (!OF.agents.length) return;
    try { const sh0 = sholatAktif(); Lf.sekarang = sh0 ? NAMA[sh0.k] : null; rutinitas(now); npcLayani(now); } catch (e) { console.error('ofLifeTick', e); }
  };

  // ───────────────────────── gambar 2D ─────────────────────────
  const PX = (c, x, y, w, h, col) => { c.fillStyle = col; c.fillRect(Math.round(x), Math.round(y), w, h); };
  const clipZona = (c, X, Y, W, H, fn) => { c.save(); c.beginPath(); c.rect(X + 2, Y + 2, W - 4, H - 4); c.clip(); fn(); c.restore(); };
  const lantai = (c, X, Y, W, H, a, b, k = 20) => { for (let gy = Y; gy < Y + H; gy += k) for (let gx = X; gx < X + W; gx += k) { c.fillStyle = (((gx - X) / k | 0) + ((gy - Y) / k | 0)) % 2 ? a : b; c.fillRect(gx, gy, k, k); } };
  const teks = (c, t, x, y, col, px) => { c.font = (px || 8) + 'px Menlo, monospace'; c.fillStyle = col; c.fillText(t, x, y); };

  function gMushola(c, now) {
    const X = 30, Y = 850, W = 390, H = 230, sh = sholatAktif();
    clipZona(c, X, Y, W, H, () => {
      lantai(c, X, Y, W, H, '#14352c', '#17402f', 24);
      PX(c, X, Y, W, 8, '#0b2019');
      PX(c, X + 40, Y + 105, 245, 118, '#1f5a45'); PX(c, X + 296, Y + 105, 112, 118, '#1d4e5a');                                  // karpet saf laki-laki & perempuan
    });
    // wudhu (kran + keramik)
    PX(c, 40, 862, 124, 52, '#bcd6df'); PX(c, 40, 862, 124, 5, '#6f93a1');
    [52, 78, 104, 130].forEach((x, i) => { PX(c, x, 870, 10, 6, '#9ca3af'); PX(c, x + 3, 876, 4, 3, '#38bdf8'); const ph = (now * 1.4 + i * .3) % 1; c.fillStyle = 'rgba(56,189,248,' + (0.8 * (1 - ph)).toFixed(2) + ')'; c.fillRect(x + 4, 879 + ph * 14, 2, 3); PX(c, x - 2, 897, 14, 5, '#e5e7eb'); });
    teks(c, 'TEMPAT WUDHU', 44, 910, '#2c4b57', 7);
    // rak sandal + papan waktu sholat
    PX(c, 346, 862, 58, 26, '#6b4a2b'); PX(c, 346, 874, 58, 2, '#4d351f'); for (let i = 0; i < 9; i++) PX(c, 350 + i * 6, 866 + (i % 2) * 12, 4, 6, ['#ef4444', '#3b82f6', '#fde68a', '#22c55e', '#f8fafc'][i % 5]);
    PX(c, 176, 860, 108, 46, '#0b1220'); PX(c, 178, 862, 104, 42, '#10261f'); const nx = sholatBerikut(), j = jadwalHariIni();
    teks(c, 'JADWAL SUKABUMI', 184, 872, '#86efac', 7);
    teks(c, (sh ? '● ' + NAMA[sh.k] + ' sekarang' : 'Berikut: ' + NAMA[nx.k] + ' ' + fJam(nx.s / 60)), 184, 884, sh ? '#fde047' : '#e5e7eb', 8);
    teks(c, 'S ' + fJam(j.subuh) + ' D ' + fJam(j.dzuhur) + ' A ' + fJam(j.ashar), 184, 895, '#9ca3af', 7); teks(c, 'M ' + fJam(j.maghrib) + ' I ' + fJam(j.isya), 184, 903, '#9ca3af', 7);
    // sajadah tiap titik (menyala bila dipakai)
    [SP_MUSHOLA].forEach((L) => L.forEach((s, i) => { const pakai = !!s.by; const sy = s.y - DY; PX(c, s.x - 13, sy - 6, 26, 17, pakai ? '#fde047' : (i % 2 ? '#15803d' : '#166534')); PX(c, s.x - 13, sy - 6, 26, 3, pakai ? '#ca8a04' : '#14532d'); PX(c, s.x - 4, sy + 1, 8, 6, 'rgba(255,255,255,.25)'); }));
    // tabir pemisah (kain) + pintu masuk
    PX(c, 290, 930, 4, 132, '#a7f3d0'); for (let y = 934; y < 1060; y += 14) PX(c, 289, y, 6, 3, '#34d399'); teks(c, 'LAKI-LAKI', 120, 944, '#6ee7b7', 7); teks(c, 'PEREMPUAN', 328, 944, '#7dd3fc', 7);
    // mihrab + lampu + rak Al-Qur'an
    PX(c, 150, 1060, 100, 18, '#d4af37'); PX(c, 156, 1064, 88, 14, '#1b1305'); c.fillStyle = '#d4af37'; c.beginPath(); c.arc(200, 1064, 22, Math.PI, 0); c.fill(); c.fillStyle = '#1b1305'; c.beginPath(); c.arc(200, 1064, 17, Math.PI, 0); c.fill();
    PX(c, 196, 1048, 8, 8, sh ? '#fde047' : '#a16207'); teks(c, 'الله', 188, 1074, '#fde68a', 9);
    PX(c, 262, 1052, 22, 22, '#6b4a2b'); for (let i = 0; i < 4; i++) PX(c, 264 + i * 5, 1056, 3, 10, ['#065f46', '#7c2d12', '#1e3a8a', '#92400e'][i]);
    // jam
    c.fillStyle = '#f3f4f6'; c.beginPath(); c.arc(60, 940, 11, 0, 7); c.fill(); c.strokeStyle = '#111'; c.lineWidth = 1.4; c.stroke(); const d = new Date(), hh = (d.getHours() % 12 + d.getMinutes() / 60) / 12 * 6.283 - 1.571, mm = d.getMinutes() / 60 * 6.283 - 1.571;
    c.beginPath(); c.moveTo(60, 940); c.lineTo(60 + Math.cos(hh) * 6, 940 + Math.sin(hh) * 6); c.moveTo(60, 940); c.lineTo(60 + Math.cos(mm) * 9, 940 + Math.sin(mm) * 9); c.stroke();
    ofTree(40, 1070); ofTree(412, 1068);
  }

  function gSantai(c, now) {
    const X = 440, Y = 850, W = 400, H = 230;
    clipZona(c, X, Y, W, H, () => {
      lantai(c, X, Y, W, H, '#2b2745', '#312c4f', 20); PX(c, X, Y, W, 10, '#1b1830');
      c.fillStyle = 'rgba(124,58,237,.35)'; c.beginPath(); c.ellipse(540, 985, 92, 56, 0, 0, 7); c.fill();                    // karpet istirahat
      c.fillStyle = 'rgba(15,23,42,.55)'; c.fillRect(664, 940, 170, 130);                                                      // area game gelap
    });
    // — ISTIRAHAT —
    PX(c, 455, 868, 54, 40, '#e5e7eb'); PX(c, 455, 868, 54, 6, '#9ca3af'); PX(c, 459, 874, 20, 16, '#f8fafc'); PX(c, 481, 880, 24, 22, '#60a5fa'); teks(c, 'KASUR', 466, 920, '#a78bfa', 7);          // kasur tidur siang
    PX(c, 560, 862, 78, 26, '#6b4a2b'); for (let i = 0; i < 10; i++) PX(c, 563 + i * 7, 866, 5, 18, ['#ef4444', '#fbbf24', '#3b82f6', '#22c55e', '#a78bfa'][i % 5]);                                   // rak buku
    PX(c, 458, 1034, 98, 10, '#1e3a8a'); PX(c, 458, 1040, 98, 24, '#2563eb'); for (let i = 0; i < 3; i++) PX(c, 462 + i * 31, 1042, 28, 18, '#3b82f6');                                       // sofa
    [[482, 940, '#f97316'], [528, 958, '#14b8a6'], [578, 942, '#ec4899'], [612, 988, '#eab308']].forEach(([x, y, col]) => { c.fillStyle = col; c.beginPath(); c.ellipse(x, y + 4, 15, 11, 0, 0, 7); c.fill(); c.fillStyle = 'rgba(255,255,255,.2)'; c.beginPath(); c.ellipse(x - 3, y, 8, 5, 0, 0, 7); c.fill(); });
    PX(c, 460, 990, 34, 20, '#f59e0b'); PX(c, 492, 1004, 34, 20, '#34d399');                                                                                                                  // tikar
    teks(c, 'ISTIRAHAT', 570, 1070, '#a78bfa', 7);
    // — GAME —
    PX(c, 688, 858, 126, 30, '#05070d'); PX(c, 691, 861, 120, 24, '#0b1b3a'); const fr = Math.floor(now * 3) % 4; for (let i = 0; i < 12; i++) PX(c, 694 + i * 10, 864 + ((i + fr) % 3) * 6, 8, 6, ['#22c55e', '#3b82f6', '#ef4444', '#facc15'][(i + fr) % 4]);    // TV
    PX(c, 722, 888, 22, 8, '#111827'); PX(c, 724, 890, 3, 3, '#22c55e'); PX(c, 752, 888, 22, 8, '#e5e7eb');
    PX(c, 686, 957, 128, 10, '#7f1d1d'); PX(c, 686, 963, 128, 22, '#be123c'); for (let i = 0; i < 4; i++) PX(c, 690 + i * 31, 965, 28, 16, '#e11d48');                                         // sofa game
    PX(c, 824, 884, 24, 36, '#1d4ed8'); PX(c, 827, 888, 18, 12, (Math.floor(now * 5) % 2) ? '#22d3ee' : '#0e7490'); PX(c, 827, 903, 18, 4, '#facc15'); PX(c, 826, 910, 6, 6, '#ef4444'); PX(c, 836, 910, 6, 6, '#22c55e');   // arcade
    PX(c, 696, 1008, 110, 46, '#14532d'); PX(c, 698, 1010, 106, 42, '#16a34a'); PX(c, 750, 1010, 2, 42, '#f8fafc'); PX(c, 696, 1008, 110, 2, '#d1d5db'); PX(c, 696, 1052, 110, 2, '#d1d5db');    // pingpong
    const bx = 750 + Math.sin(now * 5) * 40; PX(c, bx, 1028 + Math.abs(Math.sin(now * 10)) * -8, 3, 3, '#fff');
    teks(c, 'GAME & PINGPONG', 700, 1072, '#fb7185', 7);
    ofTree(448, 1070); ofTree(832, 1070);
  }

  function gOlahraga(c, now) {
    const X = 870, Y = 850, W = 380, H = 230;
    clipZona(c, X, Y, W, H, () => { lantai(c, X, Y, W, H, '#1f2a37', '#243142', 20); PX(c, X, Y, W, 10, '#101826'); for (let i = 0; i < 4; i++) PX(c, X + 4, Y + 70 + i * 40, W - 8, 2, 'rgba(6,182,212,.25)'); });
    PX(c, 890, 858, 130, 8, 'rgba(186,230,253,.6)'); teks(c, 'CERMIN', 940, 865, '#0c4a6e', 6);
    const pakaiRun = SP_OLAHRAGA.filter((s) => s.pose === 'run');
    pakaiRun.forEach((s, i) => { const x = s.x - 18; PX(c, x, 872, 36, 60, '#111827'); PX(c, x + 2, 878, 32, 50, '#1f2937'); const on = !!s.by; for (let k = 0; k < 6; k++) PX(c, x + 4, 880 + ((k * 9 + (on ? now * 40 : 0)) % 46), 28, 2, '#374151'); PX(c, x + 4, 866, 28, 10, on ? '#22d3ee' : '#334155'); PX(c, x + 6, 868, 6, 4, '#0b1220'); });
    PX(c, 1070, 868, 90, 22, '#374151'); for (let i = 0; i < 6; i++) { PX(c, 1074 + i * 14, 872, 10, 5, ['#ef4444', '#f59e0b', '#22c55e', '#3b82f6', '#a855f7', '#e5e7eb'][i]); PX(c, 1074 + i * 14, 882, 10, 5, '#111827'); }
    PX(c, 1088, 948, 66, 12, '#7f1d1d'); PX(c, 1096, 960, 8, 22, '#374151'); PX(c, 1138, 960, 8, 22, '#374151'); PX(c, 1090, 944, 62, 3, '#9ca3af'); PX(c, 1086, 940, 5, 12, '#6b7280'); PX(c, 1150, 940, 5, 12, '#6b7280');
    const goyang = SP_OLAHRAGA.find((s) => s.emote === '🥊' && s.by) ? Math.sin(now * 9) * 4 : 0; PX(c, 1196, 868, 2, 28, '#9ca3af'); PX(c, 1190 + goyang, 896, 14, 34, '#dc2626'); PX(c, 1190 + goyang, 896, 14, 4, '#991b1b');
    [[910, 1022, '#ec4899'], [955, 1022, '#22c55e'], [1000, 1022, '#3b82f6']].forEach(([x, y, col]) => { PX(c, x - 16, y - 8, 32, 40, col); PX(c, x - 16, y - 8, 32, 3, 'rgba(255,255,255,.3)'); });
    PX(c, 1100, 1030, 54, 6, '#4b5563'); PX(c, 1160, 1020, 12, 24, '#cbd5e1'); PX(c, 1162, 1012, 8, 10, 'rgba(125,211,252,.85)');
    PX(c, 1214, 1046, 24, 18, '#374151'); teks(c, 'GYM', 1218, 1060, '#67e8f9', 7); teks(c, 'LARI · ANGKAT · TINJU · YOGA', 900, 1074, '#22d3ee', 7);
    ofTree(1232, 1068);
  }

  function gWarteg(c, now) {
    const X = 1300, Y = 850, W = 260, H = 230;
    PX(c, X - 8, Y - 4, W + 16, H + 8, '#3b4a3a'); lantai(c, X, Y, W, H, '#5f646c', '#686d75', 20);                                         // halaman berpaving di luar gedung
    // tenda + papan nama
    for (let i = 0; i < 13; i++) PX(c, X + i * 20, Y + 6, 20, 18, i % 2 ? '#f8fafc' : '#dc2626'); PX(c, X, Y + 24, W, 3, '#7f1d1d');
    PX(c, X + 50, Y + 28, 160, 18, '#7c2d12'); teks(c, 'WARTEG BU TINI', X + 64, Y + 41, '#fde68a', 9);
    const buka = OF.wartegBuka !== false; PX(c, X + 214, Y + 28, 44, 14, buka ? '#166534' : '#991b1b'); teks(c, buka ? 'BUKA' : 'TUTUP', X + 222, Y + 39, '#fff', 8);
    // lemari kaca (etalase) + meja saji
    PX(c, X + 8, Y + 52, 196, 34, '#92400e'); PX(c, X + 8, Y + 52, 196, 5, '#b45309'); PX(c, X + 12, Y + 36, 188, 16, 'rgba(186,230,253,.55)'); PX(c, X + 12, Y + 36, 188, 2, '#9ca3af');
    ['#f97316', '#84cc16', '#facc15', '#ef4444', '#a16207', '#22c55e', '#fb923c', '#e5e7eb', '#78350f'].forEach((col, i) => { c.fillStyle = col; c.beginPath(); c.ellipse(X + 24 + i * 20, Y + 46, 8, 4, 0, 0, 7); c.fill(); PX(c, X + 17 + i * 20, Y + 49, 14, 2, '#e5e7eb'); });
    PX(c, X + 208, Y + 40, 20, 26, '#d1d5db'); PX(c, X + 210, Y + 42, 16, 8, '#f8fafc'); const uap = (now * 0.9) % 1; c.fillStyle = 'rgba(255,255,255,' + (0.5 * (1 - uap)).toFixed(2) + ')'; c.beginPath(); c.arc(X + 218, Y + 38 - uap * 12, 3 + uap * 2, 0, 7); c.fill();   // magic-com
    PX(c, X + 232, Y + 44, 20, 22, '#7c2d12'); for (let i = 0; i < 3; i++) PX(c, X + 235 + i * 6, Y + 47, 4, 14, ['#16a34a', '#16a34a', '#dc2626'][i]);                                                    // peti teh botol
    PX(c, X + 214, Y + 70, 18, 14, '#fbbf24'); PX(c, X + 216, Y + 66, 14, 5, '#fde68a');                                                                                                    // toples kerupuk
    // meja makan: taplak kotak-kotak + bangku
    TABEL_WARTEG.forEach(([tx, ty]) => {
      PX(c, tx - 36, ty - 28, 72, 10, '#9ca3af'); PX(c, tx - 36, ty + 20, 72, 10, '#9ca3af');                                                                                                // bangku
      PX(c, tx - 34, ty - 14, 68, 28, '#e5e7eb'); for (let i = 0; i < 6; i++) for (let k = 0; k < 2; k++) if ((i + k) % 2) PX(c, tx - 34 + i * 11.3, ty - 14 + k * 14, 11, 14, '#dc2626'); PX(c, tx - 34, ty - 14, 68, 2, '#fff');
      PX(c, tx - 4, ty - 12, 8, 8, '#bae6fd'); PX(c, tx + 12, ty + 2, 10, 6, '#92400e');
    });
    if (OF.wartegBuka === false) { for (let i = 0; i < 10; i++) PX(c, X + 8, Y + 34 + i * 5.4, 200, 4, i % 2 ? '#6b7280' : '#7c8591'); teks(c, 'TUTUP · BUKA 08.00-20.00', X + 40, Y + 92, '#fecaca', 7); }   // pintu rolling tertutup
    SP_WARTEG.forEach((s) => { if (!s.by) return; const a = OF.by && OF.by[s.by]; if (a && a.pantry && a.pantry.served) { const dy = s.face === 0 ? 17 : -15; PX(c, s.x - 6, s.y + dy, 12, 8, '#f8fafc'); PX(c, s.x - 4, s.y + dy + 1, 8, 4, '#fde68a'); PX(c, s.x + 5, s.y + dy + 2, 4, 5, '#fff'); } });
    ofTree(X + 14, Y + 218); ofTree(X + W - 14, Y + 216); teks(c, 'NASI · LAUK · ES TEH', X + 62, Y + 224, '#fbbf24', 7);
  }

  function gLuar(c, now) {
    // plaza + trotoar depan lobby (y 1084-1230)
    for (let gy = 1084; gy < 1230; gy += 24) for (let gx = 0; gx < 1580; gx += 24) { c.fillStyle = (((gx / 24) | 0) + ((gy / 24) | 0)) % 2 ? '#2b3150' : '#2f3556'; c.fillRect(gx, gy, 24, 24); }
    PX(c, 0, 1084, 1580, 3, '#4b5578'); PX(c, 0, 1166, 1580, 2, 'rgba(255,255,255,.06)'); PX(c, 0, 1208, 1580, 2, 'rgba(250,204,21,.35)');
    teks(c, 'JALAN DEPAN KANTOR', 8, 1226, '#94a3b8', 8);
    [[300, 1100], [1100, 1105], [1400, 1100], [60, 1110]].forEach(([x, y]) => { PX(c, x - 2, y - 14, 4, 14, '#7c4a2a'); PX(c, x - 11, y - 34, 22, 22, '#15803d'); PX(c, x - 7, y - 38, 14, 8, '#16a34a'); });
    [540, 800].forEach((x, i) => { const y = [1194, 1196][i]; PX(c, x - 24, y - 10, 48, 4, '#7c4a2a'); PX(c, x - 24, y - 20, 48, 5, '#a16207'); PX(c, x - 24, y - 4, 4, 8, '#3f3f46'); PX(c, x + 20, y - 4, 4, 8, '#3f3f46'); });
    // pintu geser lobby
    const o = (OF.pintu && OF.pintu.open) || 0, sl = o * 26;
    PX(c, PINTU[0] - 66, 1076, 132, 7, '#4c1d95'); PX(c, PINTU[0] - 62 - sl, 1077, 30, 5, 'rgba(165,243,252,.75)'); PX(c, PINTU[0] + 32 + sl, 1077, 30, 5, 'rgba(165,243,252,.75)');
    if (o > 0.05) PX(c, PINTU[0] - 32 + 2, 1077, 60 - 4, 5, 'rgba(250,204,21,.18)');
    // pejalan, pelari, pesepeda
    (OF.walkers || []).forEach((a) => {
      if (a.x < -40 || a.x > 1620) return;
      if (a.bike) { c.save(); c.translate(Math.round(a.x), Math.round(a.y)); c.scale(a.dir, 1); c.fillStyle = '#111827'; c.beginPath(); c.arc(-12, -4, 6, 0, 7); c.arc(12, -4, 6, 0, 7); c.fill(); c.strokeStyle = a.color; c.lineWidth = 2.5; c.beginPath(); c.moveTo(-12, -4); c.lineTo(-2, -14); c.lineTo(10, -14); c.lineTo(12, -4); c.moveTo(-2, -14); c.lineTo(2, -4); c.stroke(); c.restore(); }
      ofSprite(a, now);
    });
  }
  window.ofLifeDraw = function (c, now) {
    gLuar(c, now);
    c.save(); c.translate(0, DY); gMushola(c, now); gSantai(c, now); gOlahraga(c, now); c.restore();
    gWarteg(c, now);
    (OF.npcs || []).forEach((a) => { if (a.hidden) return; ofSprite(a, now); c.font = '9px Menlo, monospace'; const nw = c.measureText(a.name).width + 10; c.fillStyle = 'rgba(8,10,24,.78)'; c.fillRect(Math.round(a.x - nw / 2), a.y + 6, nw, 13); c.fillStyle = '#fbbf24'; c.fillText(a.name, Math.round(a.x - nw / 2 + 5), a.y + 16);
      if (a.carry) { PX(c, a.x + 8, a.y - 22, 12, 8, '#f8fafc'); PX(c, a.x + 10, a.y - 21, 8, 4, '#fde68a'); }
      if (a.say && now < a.sayUntil) ofBubble(a.x, a.y - 56, a.say); else if (a.emote && now < a.emoteUntil) { c.font = '14px serif'; c.fillText(a.emote, a.x - 6, a.y - 50); } });
    // pelanggan warteg & ruang sholat memakai gelembung/emote bawaan agen
  };
})();
