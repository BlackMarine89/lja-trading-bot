// Kantor 3D — gaya "trainer" cel-shaded ala game monster-capsule modern (desain ORIGINAL; tanpa aset berhak cipta).
// Membaca simulasi 2D yang sudah ada (OF.agents: x,y,path,state,say,emote,pose,...) dan hanya menggambarnya dalam 3D.
// 1 satuan 3D = 20 px dunia 2D. Sumbu: x→x, y→z (z positif = ke arah kamera/selatan).
import * as THREE from '/static/three/three.module.min.js';

const S = 1 / 20;
const HF = 3.4;                                   // tinggi satu lantai (4 lantai dari utara ke selatan: lantai 4 analis, lantai 3 rapat/ketua, lantai 2 mushola-santai-olahraga, lantai 1 lobby-auditor-pantry; warteg di samping lantai 1)
// tinggi lantai di posisi y (px dunia 2D): lorong di antara baris adalah TANGGA lebar yang menghubungkan lantai
export function floorH(y, x) {
  if (x !== undefined && x > 1285) return 0;                                        // halaman warteg di luar gedung: setinggi tanah
  if (y <= 342) return 3 * HF;
  if (y < 372) return 3 * HF - (y - 342) / 30 * HF;
  if (y <= 622) return 2 * HF;
  if (y < 650) return 2 * HF - (y - 622) / 28 * HF;
  if (y <= 880) return HF;                                                          // lantai 2: mushola, ruang santai, olahraga
  if (y < 910) return HF - (y - 880) / 30 * HF;
  return 0;                                                                         // lantai 1: lobby, auditor, pantry (+ warteg di samping)
}
const FONT = '"Trebuchet MS","Segoe UI",Arial,sans-serif';

export async function createOffice3D(host, OF, H) {
  const low = /[?&]q=low/.test(location.search) || (window.devicePixelRatio || 1) > 2.5;
  // GAYA: 'kantor' (bawaan, lembut & realistis: bahan standar, bayangan halus, tanpa garis tepi) atau ?gaya=kartun (gaya lama bernuansa game)
  const REAL = !/[?&]gaya=kartun/.test(location.search);
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(low ? 1 : 2, window.devicePixelRatio || 1));
  renderer.shadowMap.enabled = !low;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  if (REAL) { renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.08; }
  const cv = renderer.domElement;
  cv.id = 'of_canvas3d';
  cv.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;display:block;cursor:grab;touch-action:none';
  host.appendChild(cv);

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0xcfe9ff, 140, 330);
  const camera = new THREE.PerspectiveCamera(34, 1, 2, 420);

  // ── cahaya ──
  const hemi = new THREE.HemisphereLight(0xeaf6ff, 0xffe8cc, 1.05); scene.add(hemi);
  const sun = new THREE.DirectionalLight(0xfff4e0, 1.25);
  sun.position.set(26, 52, 40);
  sun.castShadow = !low;
  sun.shadow.mapSize.set(2048, 2048);
  const sc = sun.shadow.camera; sc.left = -48; sc.right = 48; sc.top = 40; sc.bottom = -40; sc.near = 5; sc.far = 170;
  sun.shadow.bias = -0.0006; sun.shadow.normalBias = 0.04;
  sun.target.position.set(32, 0, 20);
  scene.add(sun, sun.target);

  // ── bahan toon (3 tingkat bayangan) + garis tepi ──
  const grad = new THREE.DataTexture(new Uint8Array([105, 175, 255]), 3, 1, THREE.RedFormat);
  grad.minFilter = grad.magFilter = THREE.NearestFilter; grad.needsUpdate = true;
  const matCache = new Map();
  // mode kantor: redam warna jenuh & dekatkan ke nuansa hangat (kantor sungguhan, bukan game)
  const softC = (c) => { if (!REAL) return c; const col = new THREE.Color(c), hsl = {}; col.getHSL(hsl); col.setHSL(hsl.h, hsl.s * 0.66, hsl.l + (0.9 - hsl.l) * 0.07); return '#' + col.getHexString(); };
  const mat = (c0, o = {}) => {
    const c = softC(c0); const k = c + JSON.stringify(o);
    if (!matCache.has(k)) matCache.set(k, REAL ? new THREE.MeshStandardMaterial({ color: new THREE.Color(c), roughness: 0.78, metalness: 0.02, ...o })
                                              : new THREE.MeshToonMaterial({ color: new THREE.Color(c), gradientMap: grad, ...o }));
    return matCache.get(k);
  };
  const outlineMat = new THREE.MeshBasicMaterial({ color: 0x2b2447, side: THREE.BackSide });
  const geo = {
    box: (w, h, d) => new THREE.BoxGeometry(w, h, d),
  };
  const shade = (hex, k) => new THREE.Color(hex).lerp(new THREE.Color(k >= 0 ? 0xffffff : 0x000000), Math.abs(k));
  const hexOf = (c) => '#' + new THREE.Color(c).getHexString();

  function add(parent, geom, color, x = 0, y = 0, z = 0, o = {}) {
    const m = new THREE.Mesh(geom, o.material || mat(color, o.mo));
    m.position.set(x, y, z);
    if (o.rot) m.rotation.set(...o.rot);
    if (o.scale) m.scale.set(...o.scale);
    m.castShadow = o.cast !== false; m.receiveShadow = o.recv !== false;
    if (o.outline && !REAL) {
      const ol = new THREE.Mesh(geom, outlineMat);
      ol.scale.setScalar(1 + o.outline); ol.castShadow = false; ol.receiveShadow = false; m.add(ol);
    }
    (parent || scene).add(m);
    return m;
  }
  const B = (p, w, h, d, c, x, y, z, o) => add(p, geo.box(w, h, d), c, x, y, z, o);
  const C = (p, rt, rb, h, c, x, y, z, o, seg = 20) => add(p, new THREE.CylinderGeometry(rt, rb, h, seg), c, x, y, z, o);
  const Sp = (p, r, c, x, y, z, o) => add(p, new THREE.SphereGeometry(r, 20, 14), c, x, y, z, o);

  // ── tekstur kanvas ──
  function canvasTex(w, h, draw) {
    const c = document.createElement('canvas'); c.width = w; c.height = h;
    const x = c.getContext('2d'); const tex = new THREE.CanvasTexture(c);
    tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = 4;
    const o = { c, x, tex, redraw: (...a) => { draw(x, w, h, ...a); tex.needsUpdate = true; } };
    o.redraw();
    return o;
  }
  function roundRect(x, px, py, w, h, r) { x.beginPath(); x.roundRect(px, py, w, h, r); }
  function wrap(x, text, maxW, maxL) {
    const words = String(text).split(' '); const L = []; let cur = '';
    for (const w of words) { const t = (cur + ' ' + w).trim(); if (x.measureText(t).width > maxW && cur) { L.push(cur); cur = w; } else cur = t; }
    if (cur) L.push(cur);
    if (L.length > maxL) { L.length = maxL; L[maxL - 1] = L[maxL - 1].slice(0, -1) + '…'; }
    return L;
  }
  function label(text, { size = 38, color = '#fff', bg = 'rgba(30,24,56,.78)', w = 512, h = 96, scale = 6 } = {}) {
    const t = canvasTex(w, h, (x) => {
      x.clearRect(0, 0, w, h); x.font = `bold ${size}px ${FONT}`; x.textAlign = 'center'; x.textBaseline = 'middle';
      const tw = Math.min(w - 20, x.measureText(text).width + 40);
      x.fillStyle = bg; roundRect(x, (w - tw) / 2, 8, tw, h - 16, 24); x.fill();
      x.fillStyle = color; x.fillText(text, w / 2, h / 2 + 2);
    });
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: t.tex, transparent: true, depthWrite: false }));
    sp.scale.set(scale, scale * h / w, 1); sp.userData.tex = t;
    return sp;
  }
  const textPlane = (w, h, t, parent, x, y, z, ry = 0) => {
    // polygonOffset menarik bidang teks ke depan agar tidak 'z-fighting' dengan permukaan di belakangnya (papan hilang saat kamera bergerak)
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ map: t.tex, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 }));
    m.renderOrder = 2;
    m.position.set(x, y, z); m.rotation.y = ry; (parent || scene).add(m); return m;
  };

  const dyn = []; // tekstur yang diperbarui berkala: {t, every, fn}
  const world = new THREE.Group(); scene.add(world);
  const P = (x, y) => [x * S, y * S];

  // ════════════════════════════════════════════════════════
  // KARAKTER (chibi trainer): kepala besar, topi/rambut, tas punggung kecil
  // ════════════════════════════════════════════════════════
  const hashStr = (s) => { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; };
  function buildChar(a) {
    const L = a.look, h = hashStr(a.key);
    const root = new THREE.Group(), body = new THREE.Group(); root.add(body);
    const skin = L.skin, shirt = a.color, pants = L.fem ? hexOf(shade(a.color, -0.5)) : '#38476b';
    const OUT = 0.07;
    const r = { root, body };
    // kaki
    const mkLeg = (sx) => {
      const hip = new THREE.Group(); hip.position.set(sx * 0.3, 0.95, 0); body.add(hip);
      C(hip, 0.2, 0.18, 0.7, L.fem ? skin : pants, 0, -0.35, 0, { outline: OUT });
      if (REAL) Sp(hip, 0.26, '#2a2e35', 0, -0.78, 0.07, { scale: [1, 0.55, 1.5] });
      else { Sp(hip, 0.27, '#ffffff', 0, -0.78, 0.07, { scale: [1, 0.6, 1.5], outline: OUT });
      Sp(hip, 0.2, a.color, 0, -0.74, 0.17, { scale: [1.1, 0.35, 0.9], recv: false }); }
      return hip;
    };
    r.hipL = mkLeg(-1); r.hipR = mkLeg(1);
    // torso
    C(body, 0.5, 0.58, 0.95, shirt, 0, 1.4, 0, { outline: OUT });
    if (L.fem) C(body, 0.82, 0.58, 0.45, pants, 0, 1.0, 0, { outline: OUT });                      // rok
    else C(body, 0.6, 0.6, 0.3, pants, 0, 1.0, 0, { outline: OUT });                                // celana pendek
    if (REAL) {
      B(body, 0.5, 0.12, 0.08, '#f3f1ec', 0, 1.82, 0.5, { recv: false });                                   // kerah putih
      if (L.tie || a.stage === 'ketua') B(body, 0.12, 0.55, 0.05, a.stage === 'ketua' ? '#b8860b' : '#9f2f45', 0, 1.5, 0.55, { recv: false });
    } else {
    B(body, 0.2, 0.5, 0.06, '#ffffff', 0, 1.45, 0.52, { recv: false });                           // resleting/kancing
    if (L.tie) B(body, 0.14, 0.5, 0.05, '#e11d48', 0, 1.35, 0.56, { recv: false });
    Sp(body, 0.13, '#ffffff', -0.26, 1.15, 0.52, { recv: false });                                   // kapsul di ikat pinggang
    Sp(body, 0.13, '#ef4444', -0.26, 1.15, 0.52, { scale: [1, 1, 0.5], recv: false });
    // tas punggung
    if (h % 3 !== 0) B(body, 0.7, 0.8, 0.32, hexOf(shade(a.color, -0.25)), 0, 1.45, -0.55, { outline: OUT });
    }
    // lengan
    const mkArm = (sx) => {
      const sh = new THREE.Group(); sh.position.set(sx * 0.66, 1.75, 0); body.add(sh);
      C(sh, 0.17, 0.15, 0.7, shirt, 0, -0.32, 0, { outline: OUT });
      Sp(sh, 0.19, skin, 0, -0.75, 0, { outline: OUT });
      return sh;
    };
    r.armL = mkArm(-1); r.armR = mkArm(1);
    // cangkir (pantry)
    r.cup = new THREE.Group(); r.cup.visible = false; r.armR.add(r.cup);
    C(r.cup, 0.12, 0.1, 0.22, '#ffffff', 0, -0.9, 0.18, { cast: false }); add(r.cup, new THREE.TorusGeometry(0.07, 0.025, 6, 10), '#ffffff', 0.13, -0.9, 0.18, { cast: false });
    // kepala
    const head = new THREE.Group(); head.position.set(0, REAL ? 2.32 : 2.45, 0); if (REAL) { head.scale.setScalar(0.8); C(body, 0.2, 0.24, 0.3, skin, 0, 2.0, 0, {}); } body.add(head); r.head = head;
    Sp(head, 0.82, skin, 0, 0, 0, { outline: OUT });
    const eyeMat = mat('#241b3a');
    r.eyes = [];
    for (const sx of [-1, 1]) {
      const eg = new THREE.Group(); eg.position.set(sx * 0.3, 0.02, 0.72); head.add(eg);
      Sp(eg, 0.13, '#241b3a', 0, 0, 0, { scale: [0.9, 1.25, 0.5], material: eyeMat, cast: false });
      Sp(eg, 0.05, '#ffffff', 0.04, 0.07, 0.05, { cast: false });
      r.eyes.push(eg);
      if (L.fem) { Sp(head, 0.09, '#ff9fb2', sx * 0.52, -0.2, 0.6, { scale: [1.2, 0.7, 0.4], cast: false }); }
      if (L.glasses) add(eg, new THREE.TorusGeometry(0.2, 0.025, 8, 18), '#1b1b22', 0, 0, 0.08, { cast: false });
    }
    if (L.glasses) B(head, 0.18, 0.04, 0.04, '#1b1b22', 0, 0.02, 0.8, { cast: false });
    r.mouth = B(head, 0.14, 0.05, 0.05, '#9f3b52', 0, -0.32, 0.77, { cast: false });
    // rambut / topi
    const hc = L.hair;
    const cap = !REAL && ((h % 4 === 0 && !L.fem && a.stage !== 'ketua') || (h % 5 === 0 && L.fem && a.stage !== 'ketua'));
    if (cap) {
      add(head, new THREE.SphereGeometry(0.88, 20, 12, 0, Math.PI * 2, 0, Math.PI / 2.1), a.color, 0, 0.12, -0.08, { outline: OUT, rot: [-0.62, 0, 0] });
      C(head, 0.55, 0.55, 0.06, hexOf(shade(a.color, -0.2)), 0, 0.42, 0.78, { rot: [Math.PI / 2.2, 0, 0], scale: [1, 1, 0.8] });
      Sp(head, 0.15, '#ffffff', 0, 0.55, 0.76, { scale: [1, 1, 0.3] });
      Sp(head, 0.15, '#ef4444', 0, 0.55, 0.77, { scale: [0.8, 0.8, 0.3] });
      if (L.style === 'long' || L.style === 'pony') Sp(head, 0.35, hc, 0, -0.45, -0.7, { scale: [1.2, 1.7, 0.8], outline: OUT });
    } else {
      const top = add(head, new THREE.SphereGeometry(0.9, 20, 12, 0, Math.PI * 2, 0, Math.PI / 1.95), hc, 0, 0.12, -0.1, { outline: OUT, rot: [-0.7, 0, 0] });
      if (L.style === 'long') Sp(head, 0.8, hc, 0, -0.4, -0.35, { scale: [1.1, 1.4, 0.7], outline: OUT });
      else if (L.style === 'bob') { Sp(head, 0.86, hc, 0, -0.18, -0.2, { scale: [1.05, 0.95, 0.9], outline: OUT }); }
      else if (L.style === 'pony') { r.tail = new THREE.Group(); r.tail.position.set(0, 0.35, -0.8); head.add(r.tail); Sp(r.tail, 0.28, hc, 0, 0, 0, { outline: OUT }); Sp(r.tail, 0.26, hc, 0, -0.55, -0.1, { scale: [1, 2, 1], outline: OUT }); }
      else if (L.style === 'bun') { Sp(head, 0.34, hc, 0, 0.98, -0.1, { outline: OUT }); }
      else if (L.style === 'curly') { for (let i = 0; i < 7; i++) { const an = i / 7 * Math.PI * 2; Sp(head, 0.3, hc, Math.cos(an) * 0.6, 0.55 + (i % 2) * 0.18, Math.sin(an) * 0.55 - 0.05, { outline: OUT }); } }
      else if (L.style === 'spike') { for (let i = -1; i <= 1; i++) C(head, 0, 0.26, 0.55, hc, i * 0.42, 1.0, -0.05, { rot: [0, 0, -i * 0.35], outline: OUT }, 8); }
      else { Sp(head, 0.45, hc, 0.22, 0.62, 0.45, { scale: [1.2, 0.5, 0.6], outline: OUT }); }                       // poni
      void top;
    }
    if (a.stage === 'ketua' && !REAL) { const cr = new THREE.Group(); cr.position.set(0, 1.0, 0); head.add(cr); C(cr, 0.5, 0.55, 0.25, '#facc15', 0, 0, 0, { outline: OUT }, 8); for (let i = 0; i < 5; i++) { const an = i / 5 * Math.PI * 2; add(cr, new THREE.ConeGeometry(0.1, 0.3, 6), '#fde047', Math.cos(an) * 0.48, 0.25, Math.sin(an) * 0.48, { outline: OUT }); } }
    if (a.lokal) { add(head, new THREE.TorusGeometry(0.84, 0.05, 8, 24, Math.PI), '#374151', 0, 0.05, 0, { rot: [0, Math.PI / 2, 0], cast: false }); Sp(head, 0.17, '#374151', -0.85, -0.05, 0, { cast: false }); Sp(head, 0.17, '#374151', 0.85, -0.05, 0, { cast: false }); }
    // perlengkapan sholat: peci (laki-laki) / mukena (perempuan) — tampil hanya saat menuju & di mushola
    r.peci = new THREE.Group(); head.add(r.peci); r.peci.visible = false;
    r.mukena = new THREE.Group(); body.add(r.mukena); r.mukena.visible = false;
    if (!L.fem) add(r.peci, new THREE.SphereGeometry(0.86, 16, 10, 0, Math.PI * 2, 0, Math.PI / 2.4), '#f8fafc', 0, 0.18, -0.04, { rot: [-0.3, 0, 0], cast: false });
    else {
      add(r.peci, new THREE.SphereGeometry(0.98, 18, 12, 0, Math.PI * 2, 0, Math.PI / 1.7), '#f8fafc', 0, 0.08, -0.12, { rot: [-0.55, 0, 0], cast: false });
      add(r.mukena, new THREE.CylinderGeometry(0.62, 1.0, 2.1, 18), '#f8fafc', 0, 1.3, -0.02, { cast: false });
    }
    // pelayan warteg (bukan LLM): celemek + ikat kepala; piring pesanan di tangan
    if (a.npc && !a.walker) {
      B(body, 0.98, 1.25, 0.08, '#f8fafc', 0, 1.28, 0.6, { recv: false }); B(body, 0.12, 0.7, 0.06, '#f8fafc', -0.3, 1.85, 0.55, { recv: false }); B(body, 0.12, 0.7, 0.06, '#f8fafc', 0.3, 1.85, 0.55, { recv: false });
      add(head, new THREE.TorusGeometry(0.8, 0.07, 6, 20), '#c2410c', 0, 0.35, 0, { rot: [Math.PI / 2, 0, 0], cast: false });
    }
    r.plate = new THREE.Group(); r.plate.position.set(0, 1.6, 1.0); root.add(r.plate); r.plate.visible = false;
    C(r.plate, 0.38, 0.38, 0.05, '#f8fafc', 0, 0, 0, { cast: false }); C(r.plate, 0.24, 0.24, 0.12, '#fde68a', 0, 0.08, 0, { cast: false }); C(r.plate, 0.12, 0.12, 0.14, '#92400e', 0.2, 0.08, 0.12, { cast: false });
    // cincin bicara + bayangan sorot
    r.ring = add(root, new THREE.RingGeometry(1.0, 1.25, 28), '#ffffff', 0, 0.06, 0, { rot: [-Math.PI / 2, 0, 0], material: new THREE.MeshBasicMaterial({ color: 0xffe08a, transparent: true, opacity: 0.85, side: THREE.DoubleSide }), cast: false, recv: false });
    r.ring.visible = false;
    // hitbox untuk klik
    r.hit = new THREE.Mesh(new THREE.CylinderGeometry(1.1, 1.1, 3.6, 8), new THREE.MeshBasicMaterial({ visible: false }));
    r.hit.position.y = 1.8; r.hit.userData.key = a.key; root.add(r.hit);
    // label nama + gelembung
    if (REAL) { r.name = nameCard(a); r.name.position.set(0, 3.45, 0); root.add(r.name); }
    else { r.name = label(a.name, { size: 40, scale: 3.6, w: 512, h: 80 }); r.name.position.set(0, 0.15, 1.3); root.add(r.name); }
    r.bubble = null; r.bubbleText = ''; r.emote = null; r.emoteText = '';
    r.yaw = 0; r.seed = (a.phase || 0);
    root.userData.isChar = true; world.add(root); a.r3 = r;
    return r;
  }
  // kartu nama di atas kepala (gaya kantor): titik status + nama tebal + peran/status singkat
  const ROLE_ID = { warteg: 'Pelayan Warteg', analis_pasar: 'Analis Pasar', analis_konteks: 'Analis Konteks', panel_posisi: 'Panel Posisi', penantang: 'Penantang', risk_reviewer: 'Risk Reviewer', keuangan: 'Keuangan', juri: 'Juri', keuangan: 'Keuangan', ketua: 'Ketua', auditor: 'Pemeriksa Keputusan' };
  const STATUS_ID = { working: 'Sedang menganalisis…', ok: 'Selesai menjawab', gagal: 'Gagal / timeout', dibatalkan: 'Dibatalkan', idle: '' };
  function cardKey(a) { return [a.state, a.pantry ? 1 : 0, a.stage, a.name, a.statusText || '', a.pantry && a.pantry.sholat ? 'S' : '', a.pantry && a.pantry.kind || ''].join('|'); }
  function nameCard(a) {
    const W = 512, Hh = 132;
    const t = canvasTex(W, Hh, (x) => {
      x.clearRect(0, 0, W, Hh);
      const col = a.state === 'working' ? '#3b82f6' : a.state === 'ok' ? '#22c55e' : a.state === 'gagal' ? '#ef4444' : a.state === 'dibatalkan' ? '#f59e0b' : '#34d399';
      x.fillStyle = 'rgba(0,0,0,.13)'; roundRect(x, 10, 12, W - 20, Hh - 22, 26); x.fill();
      x.fillStyle = 'rgba(255,255,255,.97)'; roundRect(x, 6, 6, W - 20, Hh - 22, 26); x.fill();
      x.fillStyle = col; x.beginPath(); x.arc(44, 40, 11, 0, 7); x.fill();
      x.textAlign = 'left'; x.textBaseline = 'middle'; x.fillStyle = '#1f2937'; x.font = `bold 44px ${FONT}`; x.fillText(String(a.name || '').slice(0, 14), 68, 40);
      const lokT = a.pantry && a.pantry.spot ? ({ mushola: 'Sholat di mushola', santai: 'Istirahat / main game', olahraga: 'Berolahraga', warteg: 'Makan di warteg', luar: 'Menghirup udara di depan kantor', lobby: 'Ngobrol di lobby', pantry: 'Istirahat di pantry' })[a.pantry.spot.lok] : '';
      const st = a.npc ? a.statusText : (lokT || (a.pantry ? 'Istirahat (berkumpul)' : (STATUS_ID[a.state] || '')));
      x.fillStyle = '#6b7280'; x.font = `30px ${FONT}`; x.fillText(st || (ROLE_ID[a.stage] || a.stage), 30, 90);
    });
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: t.tex, transparent: true, depthWrite: false }));
    sp.scale.set(4.0, 4.0 * Hh / W, 1); sp.center.set(0.5, 0); sp.renderOrder = 6; sp.userData.tex = t; sp.userData.key = cardKey(a);
    return sp;
  }
  function setBubble(a, text) {
    const r = a.r3;
    if (!text) { if (r.bubble) r.bubble.visible = false; r.bubbleText = ''; return; }
    if (text !== r.bubbleText) {
      if (!r.bubble) { r.bubble = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthTest: false, depthWrite: false })); r.bubble.renderOrder = 10; r.root.add(r.bubble); }
      const W = 560, Hh = 280;
      const t = canvasTex(W, Hh, (x) => {
        x.clearRect(0, 0, W, Hh); x.font = `bold 34px ${FONT}`;
        const L = wrap(x, text, W - 60, 5); const bh = L.length * 42 + 36, by = Hh - 30 - bh;
        x.fillStyle = 'rgba(0,0,0,.18)'; roundRect(x, 14, by + 6, W - 24, bh, 26); x.fill();
        x.fillStyle = '#fffdf6'; roundRect(x, 10, by, W - 24, bh, 26); x.fill(); x.lineWidth = REAL ? 2 : 5; x.strokeStyle = REAL ? '#cfd4da' : '#2b2447'; x.stroke();
        x.fillStyle = '#fffdf6'; x.beginPath(); x.moveTo(W / 2 - 22, by + bh - 2); x.lineTo(W / 2 + 22, by + bh - 2); x.lineTo(W / 2, by + bh + 26); x.closePath(); x.fill(); x.stroke();
        x.fillStyle = REAL ? '#1f2937' : '#2b2447'; x.textAlign = 'left'; L.forEach((l, i) => x.fillText(l, 36, by + 46 + i * 42));
      });
      r.bubble.material.map && r.bubble.material.map.dispose(); r.bubble.material.map = t.tex; r.bubble.material.needsUpdate = true;
      r.bubble.scale.set(8.4, 4.2, 1); r.bubble.center.set(0.5, 0.0); r.bubble.position.set(0, REAL ? 4.75 : 4.0, 0); r.bubbleText = text;
    }
    r.bubble.visible = true;
  }
  function setEmote(a, em) {
    const r = a.r3;
    if (!em) { if (r.emote) r.emote.visible = false; r.emoteText = ''; return; }
    if (em !== r.emoteText) {
      if (!r.emote) { r.emote = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthTest: false, depthWrite: false })); r.emote.renderOrder = 11; r.root.add(r.emote); }
      const t = canvasTex(128, 128, (x) => { x.clearRect(0, 0, 128, 128); x.fillStyle = 'rgba(255,255,255,.95)'; x.beginPath(); x.arc(64, 64, 56, 0, 7); x.fill(); x.lineWidth = 5; x.strokeStyle = '#2b2447'; x.stroke(); x.font = '64px serif'; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText(em, 64, 70); });
      r.emote.material.map && r.emote.material.map.dispose(); r.emote.material.map = t.tex; r.emote.material.needsUpdate = true;
      r.emote.scale.set(1.9, 1.9, 1); r.emoteText = em;
    }
    r.emote.visible = true;
  }
  const lerpAng = (a, b, k) => { let d = ((b - a + Math.PI) % (Math.PI * 2) + Math.PI * 2) % (Math.PI * 2) - Math.PI; return a + d * k; };
  const TABLES = [[870 + 55, 930 + 100], [870 + 160, 930 + 100]];
  function bangunPejalan(a) {
    buildChar(a); const r = a.r3; if (!r) return;
    if (r.name) r.name.visible = false; if (r.hit && r.hit.parent) r.hit.parent.remove(r.hit);
    if (a.bike) {                                                                                                  // sepeda: dua roda, rangka, setang, sadel
      const g = new THREE.Group(); r.root.add(g); r.bikeG = { wheels: [] };
      for (const wz of [-0.95, 0.95]) { const w = new THREE.Group(); w.position.set(0, 0.5, wz); g.add(w); add(w, new THREE.TorusGeometry(0.48, 0.07, 6, 18), '#111827', 0, 0, 0, { rot: [0, Math.PI / 2, 0], cast: false }); B(w, 0.04, 0.9, 0.05, '#9ca3af', 0, 0, 0, { cast: false }); B(w, 0.04, 0.05, 0.9, '#9ca3af', 0, 0, 0, { cast: false }); r.bikeG.wheels.push(w); }
      B(g, 0.1, 0.1, 1.5, a.color, 0, 0.95, 0.05, { rot: [-0.15, 0, 0], cast: false }); B(g, 0.1, 0.8, 0.1, a.color, 0, 0.85, -0.55, { rot: [0.2, 0, 0], cast: false }); B(g, 0.1, 0.9, 0.1, a.color, 0, 0.85, 0.9, { rot: [-0.3, 0, 0], cast: false });
      B(g, 0.7, 0.07, 0.07, '#374151', 0, 1.45, 0.9, { cast: false }); B(g, 0.32, 0.1, 0.55, '#1f2937', 0, 1.3, -0.6, { cast: false });
    }
  }
  function animChar(a, now, dt) {
    const r = a.r3; if (!r) return;
    const moving = !!(a.path && a.path.length);
    const arrivedP = !!(a.pantry && a.pantry.arrived);
    const running = !moving && a.pose === 'run' && arrivedP;
    const walking = moving || running;
    const atDesk = Math.abs(a.x - a.dx) < 4 && Math.abs(a.y - (a.dy + 6)) < 4;
    const atSeat = !!(a.seat && Math.hypot(a.x - a.seat[0], a.y - a.seat[1]) < 6) && !a.npc;
    const fase = a.pose === 'pray' && OF.lifePrayPhase ? OF.lifePrayPhase(a, now) : '';
    const poseSit = a.pose === 'sit' || a.pose === 'eat' || a.pose === 'play' || fase === 'duduk';
    const sit = !moving && !running && (atDesk || poseSit || atSeat);
    const spotFace = !moving && arrivedP && a.pantry.spot && typeof a.pantry.spot.face === 'number' && ['mushola', 'santai', 'olahraga', 'warteg', 'luar'].includes(a.pantry.spot.lok);
    const working = a.state === 'working' && !walking;
    const t = now + (a.phase || 0);
    r.root.position.set(a.x * S, floorH(a.y, a.x), a.y * S);
    // arah hadap
    let yaw = r.yaw;
    if (moving) { const w = a.path[0]; const dx = w[0] - a.x, dz = w[1] - a.y; if (Math.hypot(dx, dz) > 0.5) yaw = lerpAng(r.yaw, Math.atan2(dx, dz), Math.min(1, dt * 10)); }
    else if (spotFace) yaw = lerpAng(r.yaw, a.pantry.spot.face, Math.min(1, dt * 8));
    else if (a.pantry && a.pose === 'sit' && a.pantry.spot && a.pantry.spot.lok === 'lobby') yaw = lerpAng(r.yaw, 0, Math.min(1, dt * 6));
    else if (a.pantry && a.pose === 'sit') { const tb = TABLES.slice().sort((p, q) => Math.hypot(p[0] - a.x, p[1] - a.y) - Math.hypot(q[0] - a.x, q[1] - a.y))[0]; yaw = lerpAng(r.yaw, Math.atan2(tb[0] - a.x, tb[1] - a.y), Math.min(1, dt * 6)); }
    else if (!atDesk && atSeat) yaw = lerpAng(r.yaw, Math.atan2(640 - a.x, 490 - a.y), Math.min(1, dt * 6));
    else yaw = lerpAng(r.yaw, 0, Math.min(1, dt * 6));
    r.yaw = yaw; r.root.rotation.y = yaw;
    // pose
    const step = walking ? Math.sin(now * (running || a.fast ? (a.bike ? 7 : 13) : 10) + (a.phase || 0)) : 0;
    let jump = 0; if (a.state === 'ok' && a.back && a.back - now > 6.5 && now > 0) jump = Math.abs(Math.sin((a.back - now - 6.5) * 9)) * 0.8;
    const bob = walking ? Math.abs(step) * 0.18 : Math.sin(t * 2.2) * 0.04;
    r.body.rotation.x = 0; r.body.position.z = 0;
    r.body.position.y = bob + jump - (sit ? (atDesk && !atSeat ? 0.3 : 0.55) : 0);
    r.hipL.rotation.x = sit ? -1.45 : step * 0.7; r.hipR.rotation.x = sit ? -1.45 : -step * 0.7;
    if (working) { const ty = Math.sin(now * 14 + (a.phase || 0)); r.armL.rotation.x = -1.1 + ty * 0.12; r.armR.rotation.x = -1.1 - ty * 0.12; r.armL.rotation.z = r.armR.rotation.z = 0; }
    else if (walking) { r.armL.rotation.x = -step * 0.8; r.armR.rotation.x = step * 0.8; r.armL.rotation.z = 0.05; r.armR.rotation.z = -0.05; }
    else if (jump > 0) { r.armL.rotation.x = r.armR.rotation.x = -0.4; r.armL.rotation.z = 2.5; r.armR.rotation.z = -2.5; }
    else if (a.pantry && a.pantry.arrived && !walking) { r.armL.rotation.x = 0; r.armR.rotation.x = -1.0 + Math.sin(t * 1.5) * 0.08; r.armL.rotation.z = 0.08; r.armR.rotation.z = -0.1; }
    else { r.armL.rotation.x = Math.sin(t * 2) * 0.05; r.armR.rotation.x = -Math.sin(t * 2) * 0.05; r.armL.rotation.z = 0.08; r.armR.rotation.z = -0.08; }
    if (a.bike) {                                                                                                  // pesepeda: duduk di sadel, kaki mengayuh, tangan di setang
      r.body.position.y = -0.5; r.hipL.rotation.x = -1.15 + Math.sin(now * 7 + (a.phase || 0)) * 0.5; r.hipR.rotation.x = -1.15 - Math.sin(now * 7 + (a.phase || 0)) * 0.5;
      r.armL.rotation.x = r.armR.rotation.x = -1.15; r.armL.rotation.z = 0.12; r.armR.rotation.z = -0.12; r.body.rotation.x = 0.18;
      if (r.bikeG) { const sp = now * 9; r.bikeG.wheels.forEach((w) => { w.rotation.x = sp; }); }
    } else if (a.walker === 'lari') { r.body.rotation.x = 0.16; r.armL.rotation.x = -step * 1.25; r.armR.rotation.x = step * 1.25; r.armL.rotation.z = 0.15; r.armR.rotation.z = -0.15; r.hipL.rotation.x = step * 1.0; r.hipR.rotation.x = -step * 1.0; }
    const t2 = now + (a.phase || 0);
    if (!moving && arrivedP) {
      if (a.pose === 'pray') {
        const bend = (th, drop) => { r.body.rotation.x = th; r.body.position.z = -0.95 * Math.sin(th); r.body.position.y += 0.95 * (1 - Math.cos(th)) - drop; r.hipL.rotation.x = r.hipR.rotation.x = -th + (drop ? 1.0 : 0); };
        if (fase === 'berdiri') { r.armL.rotation.x = r.armR.rotation.x = -1.0; r.armL.rotation.z = 0.55; r.armR.rotation.z = -0.55; r.head.rotation.x = 0.25; }
        else if (fase === 'ruku') { bend(1.3, 0); r.armL.rotation.x = r.armR.rotation.x = -0.2; r.armL.rotation.z = r.armR.rotation.z = 0; }
        else if (fase === 'sujud') { bend(1.75, 0.5); r.armL.rotation.x = r.armR.rotation.x = -0.3; r.armL.rotation.z = 0.15; r.armR.rotation.z = -0.15; }
        else if (fase === 'duduk') { r.armL.rotation.x = r.armR.rotation.x = -0.55; r.armL.rotation.z = 0.1; r.armR.rotation.z = -0.1; r.head.rotation.x = 0.15; }
      } else if (a.pose === 'lift') { const k = Math.abs(Math.sin(t2 * 3)); r.armL.rotation.x = -0.4 - k * 1.5; r.armR.rotation.x = -0.4 - (1 - k) * 1.5; r.armL.rotation.z = 0.1; r.armR.rotation.z = -0.1; r.body.position.y -= 0.12 * k; }
      else if (a.pose === 'game') { r.armL.rotation.x = -1.0 + Math.sin(t2 * 5) * 0.2; r.armR.rotation.x = -1.0 - Math.sin(t2 * 5) * 0.2; r.armL.rotation.z = 0.1; r.armR.rotation.z = -0.1; }
      else if (a.pose === 'play') { r.armL.rotation.x = -0.95 + Math.sin(t2 * 6) * 0.1; r.armR.rotation.x = -0.95 - Math.sin(t2 * 6) * 0.1; r.armL.rotation.z = 0.12; r.armR.rotation.z = -0.12; r.head.rotation.x = 0.1; }
      else if (a.pose === 'eat') { r.armR.rotation.x = -1.25 + Math.sin(t2 * 2.4) * 0.4; r.armL.rotation.x = -0.55; r.armL.rotation.z = 0.1; r.armR.rotation.z = -0.1; r.head.rotation.x = 0.12 + Math.max(0, Math.sin(t2 * 2.4)) * 0.1; }
    }
    if (r.peci) { const ber = !!(a.pantry && a.pantry.sholat); r.peci.visible = ber; r.mukena.visible = ber && !!(a.look && a.look.fem); }
    if (r.plate) { r.plate.visible = !!a.carry; if (a.carry) r.plate.position.set(0, 1.7 + Math.sin(now * 8) * 0.03, 1.0); }
    r.cup.visible = !!(a.pantry && a.pantry.arrived && !walking && a.pose !== 'pray' && a.pose !== 'eat' && a.pose !== 'lift' && a.pose !== 'play' && a.pose !== 'game');
    r.head.rotation.x = working ? 0.12 + Math.sin(now * 3 + (a.phase || 0)) * 0.03 : 0;
    r.head.rotation.z = a.state === 'gagal' && a.back - now > 2 ? Math.sin(now * 30) * 0.12 : 0;
    if (r.tail) r.tail.rotation.x = Math.sin(now * (walking ? 9 : 2) + (a.phase || 0)) * 0.25;
    // mata berkedip / tidur
    const blink = ((now * 0.8 + (a.phase || 0)) % 4) < 0.13 || a.state === 'dibatalkan';
    r.eyes.forEach((e) => { e.scale.y = blink ? 0.12 : 1; });
    const speaking = a.say && now < a.sayUntil;
    r.mouth.scale.y = speaking && Math.floor(now * 8) % 2 === 0 ? 3 : 1;
    r.ring.visible = !!speaking; if (speaking) r.ring.material.opacity = 0.55 + Math.sin(now * 6) * 0.3;
    setBubble(a, speaking ? a.say : '');
    setEmote(a, !speaking && a.emote && now < a.emoteUntil ? a.emote : '');
    if (r.bubble && r.bubble.visible && r.emote) r.emote.visible = false;
    if (r.emote) r.emote.position.set(0, 4.2, 0);
    if (REAL) { const ck = cardKey(a); if (r.name.userData.key !== ck) { r.name.userData.key = ck; r.name.userData.tex.redraw(); } }
    r.name.material.opacity = OF.selected === a.key ? 1 : 0.94;
  }

  // ════════════════════════════════════════════════════════
  // DUNIA: lantai, zona, dinding papan, kubikel, ruang rapat, pantry, arsip
  // ════════════════════════════════════════════════════════
  const pastel = (c, k = 0.72) => hexOf(shade(c, k));
  // palet kantor sungguhan: krem hangat, kayu muda, abu netral (mode kartun memakai lilac lama)
  const PAL = REAL ? { wall: '#efe8dc', trim: '#d7cbb6', mass: '#d9cdb8', stA: '#f1ebe0', stB: '#e8e0d2', rail: '#8d8472', lab: 'rgba(63,56,48,.9)', ground: ['#f3eee4', '#ebe4d5'] }
                    : { wall: '#e9defc', trim: '#cdbbf0', mass: '#cdbbf0', stA: '#f4eefc', stB: '#ece2fa', rail: '#9a86d6', lab: 'rgba(76,29,149,.9)', ground: ['#f7f0df', '#efe5cf'] };
  const zoneFloor = (col) => REAL ? hexOf(new THREE.Color('#e9dfcd').lerp(new THREE.Color(col), 0.1)) : pastel(col, 0.78);
  function tileTex(c1, c2, n = 2, size = 64) {
    const t = canvasTex(size, size, (x, w, h) => { x.fillStyle = c1; x.fillRect(0, 0, w, h); x.fillStyle = c2; x.fillRect(0, 0, w / 2, h / 2); x.fillRect(w / 2, h / 2, w / 2, h / 2); });
    t.tex.wrapS = t.tex.wrapT = THREE.RepeatWrapping; return t.tex;
  }
  function woodTex() {
    const t = canvasTex(256, 256, (x, w, h) => { for (let i = 0; i < 8; i++) { x.fillStyle = i % 2 ? '#c99a69' : '#d4a574'; x.fillRect(0, i * 32, w, 32); x.fillStyle = 'rgba(80,45,20,.25)'; x.fillRect(0, i * 32, w, 2); for (let j = 0; j < 3; j++) x.fillRect(((i * 97 + j * 83) % 250), i * 32, 2, 32); } });
    t.tex.wrapS = t.tex.wrapT = THREE.RepeatWrapping; return t.tex;
  }
  let plankBase = null;
  function plankTex() {                                                                                       // papan lantai kayu muda (tekstur dasar dibagi, repeat per zona)
    if (!plankBase) plankBase = canvasTex(256, 256, (x, w, h) => {
      const cols = ['#e6d3b3', '#dfcaa6', '#e9d8ba', '#d9c39e'];
      for (let i = 0; i < 8; i++) { x.fillStyle = cols[i % 4]; x.fillRect(0, i * 32, w, 32); x.fillStyle = 'rgba(95,70,40,.22)'; x.fillRect(0, i * 32, w, 2);
        for (let j = 0; j < 2; j++) x.fillRect(((i * 97 + j * 131) % 250), i * 32, 2, 32); x.fillStyle = 'rgba(255,255,255,.07)'; x.fillRect(0, i * 32 + 8, w, 5); }
    }).tex;
    plankBase.wrapS = plankBase.wrapT = THREE.RepeatWrapping; plankBase.anisotropy = 8;
    const t = plankBase.clone(); t.needsUpdate = true; t.wrapS = t.wrapT = THREE.RepeatWrapping; return t;
  }
  let built = null;      // agents saat dunia dibangun
  function clearWorld() { while (world.children.length) { const c = world.children.pop(); c.traverse?.((o) => { if (o.geometry) o.geometry.dispose?.(); }); } dyn.length = 0; }

  function buildWorld() {
    clearWorld(); built = OF.agents;
    const zones = H.zones;
    // tanah
    const gt = tileTex(PAL.ground[0], PAL.ground[1]); gt.repeat.set(100 / 4, 70 / 4);
    add(world, new THREE.PlaneGeometry(100, 70), '#fff', 33, -0.02, 22, { rot: [-Math.PI / 2, 0, 0], material: new THREE.MeshToonMaterial({ map: gt, gradientMap: grad }), cast: false });
    // zona
    zones.forEach(([x, y, w, h, col, nm]) => {
      const cx = (x + w / 2) * S, cz = (y + h / 2) * S;
      if (nm === 'WARUNG TEGAL') B(world, w * S, 0.16, h * S, REAL ? '#8a8d93' : '#9ca3af', cx, 0.0, cz, { cast: false });
      else if (REAL) {                                                                                           // lantai papan kayu muda (tiap zona sedikit berbeda tintanya)
        const pt = plankTex(); pt.repeat.set(Math.max(1, w * S / 7), Math.max(1, h * S / 7));
        add(world, new THREE.BoxGeometry(w * S, 0.16, h * S), '#fff', cx, 0.0, cz, { cast: false, material: new THREE.MeshStandardMaterial({ map: pt, color: new THREE.Color('#ffffff').lerp(new THREE.Color(col), 0.07), roughness: 0.82, metalness: 0.0 }) });
      } else B(world, w * S, 0.16, h * S, zoneFloor(col), cx, 0.0, cz, { cast: false });
      const ed = REAL ? hexOf(new THREE.Color('#cbbda5').lerp(new THREE.Color(col), 0.16)) : hexOf(shade(col, 0.1));
      B(world, w * S, 0.5, 0.14, ed, cx, 0.3, y * S, { cast: false }); B(world, w * S, 0.5, 0.14, ed, cx, 0.3, (y + h) * S, { cast: false });
      B(world, 0.14, 0.5, h * S, ed, x * S, 0.3, cz, { cast: false }); B(world, 0.14, 0.5, h * S, ed, (x + w) * S, 0.3, cz, { cast: false });
    });
    // dinding belakang + papan keputusan
    B(world, 66, 5.8, 0.7, PAL.wall, 32, 2.9, 3.7, {}); B(world, 66, 0.5, 0.78, PAL.trim, 32, 0.25, 3.7, {}); B(world, 66, 0.35, 0.78, PAL.trim, 32, 5.6, 3.7, {});
    [['entry', 'ENTRY', '#22c55e', 225], ['hold', 'HOLD', '#f59e0b', 640], ['exit', 'EXIT', '#ef4444', 1055]].forEach(([k, t, col, bx]) => {
      const tex = canvasTex(1480, 400, (x, w, hh) => {
        x.fillStyle = '#fbfbfd'; x.fillRect(0, 0, w, hh); x.fillStyle = col; x.fillRect(0, 0, w, 92);
        x.font = `bold 66px ${FONT}`; x.fillStyle = '#fff'; x.textBaseline = 'middle'; x.fillText(t, 34, 48);
        const F = OF.fungsi || {}; const items = (F[k] || []).filter((q) => k !== 'entry' || q.aksi !== 'SKIP').slice(0, 2);
        x.fillStyle = 'rgba(255,255,255,.9)'; x.font = `bold 40px ${FONT}`; x.textAlign = 'right'; x.fillText(((F[k] || []).length) + ' keputusan', w - 34, 50); x.textAlign = 'left';
        if (!items.length) { x.fillStyle = '#7b7b8a'; x.font = `bold 50px ${FONT}`; x.fillText(k === 'entry' ? 'Belum ada entry / veto' : 'Tidak ada', 34, 230); x.font = `34px ${FONT}`; x.fillText('pada siklus terakhir', 34, 290); }
        items.forEach((q, i) => {
          const y0 = 118 + i * 138; x.fillStyle = col; x.font = `bold 62px ${FONT}`; x.fillText(q.aksi + '  ' + String(q.pair).replace('/USDT', ''), 34, y0 + 36);
          x.fillStyle = '#3b3b4f'; x.font = `34px ${FONT}`; x.fillText(String(q.alasan || '').replace(/\s+/g, ' ').slice(0, 58), 34, y0 + 94);
        });
      });
      tex.tex.anisotropy = 8;
      textPlane(17, 4.6, tex, world, bx * S, 3.5, 4.15);
      B(world, 17.4, 5.0, 0.12, hexOf(shade(col, -0.2)), bx * S, 3.5, 4.02, {});
      dyn.push({ t: tex, every: 2.5, key: () => JSON.stringify(OF.fungsi && OF.fungsi[k]) });
    });
    // jam dinding
    const clk = canvasTex(128, 128, (x) => { x.clearRect(0, 0, 128, 128); x.fillStyle = '#fff'; x.beginPath(); x.arc(64, 64, 60, 0, 7); x.fill(); x.lineWidth = 6; x.strokeStyle = '#2b2447'; x.stroke(); const d = new Date(); const hh = (d.getHours() % 12 + d.getMinutes() / 60) / 12 * 6.283 - 1.571, mm = d.getMinutes() / 60 * 6.283 - 1.571; x.lineWidth = 7; x.beginPath(); x.moveTo(64, 64); x.lineTo(64 + Math.cos(hh) * 28, 64 + Math.sin(hh) * 28); x.stroke(); x.lineWidth = 4; x.beginPath(); x.moveTo(64, 64); x.lineTo(64 + Math.cos(mm) * 44, 64 + Math.sin(mm) * 44); x.stroke(); });
    textPlane(2.2, 2.2, clk, world, 432 * S, 4.6, 4.1); dyn.push({ t: clk, every: 20 });

    OF.agents.forEach((a, i) => { if (!a.r3) buildChar(a); else world.add(a.r3.root); buildCubicle(a); });
    (OF.npcs || []).forEach((a) => { if (!a.r3) buildChar(a); else world.add(a.r3.root); });
    (OF.walkers || []).forEach((a) => { if (!a.r3) bangunPejalan(a); else world.add(a.r3.root); });
    buildMeeting(); buildPantry(); buildLobby(); buildMushola(); buildSantai(); buildOlahraga(); buildWarteg(); buildDecor(); buildIsiRuang();
    buildFront(); liftRows(); daftarkanLampuDalam(); buildBuilding(); buildLabels(); buildCity();
    OF._world3d = world;                                          // diagnostik tata letak (audit tumpang tindih perabot)
  }

  // ── 3 lantai: kelompokkan isi dunia per baris lalu angkat; karakter dihitung tinggi lantainya tiap frame ──
  const rowOfZ = (zpx) => (zpx < 350 ? 3 : zpx < 640 ? 2 : zpx < 895 ? 1 : 0);
  function liftRows() {
    const box = new THREE.Box3(), sz = new THREE.Vector3(), ct = new THREE.Vector3();
    const groups = [0, 1, 2, 3].map((r) => { const g = new THREE.Group(); g.position.y = r * HF; world.add(g); return [g, r]; });
    const byRow = { 3: groups[3][0], 2: groups[2][0], 1: groups[1][0], 0: groups[0][0] };
    for (const c of world.children.slice()) {
      if (c.userData && c.userData.isChar) continue;
      if (groups.some(([g]) => g === c)) continue;
      box.setFromObject(c); if (box.isEmpty()) continue; box.getSize(sz); box.getCenter(ct);
      if (sz.z > 16) continue;                                  // tanah / objek raksasa tetap di dasar
      const row = (ct.x / S > 1285) ? 0 : rowOfZ(ct.z / S);       // halaman warteg di luar gedung: tetap setinggi tanah (dulu papan nama, dinding & tenda yang z<895 ikut terangkat ke lantai 2 = melayang)
      if (row === 0) continue;                                  // lantai 1 sudah di dasar
      byRow[row].add(c);
    }
  }
  function buildBuilding() {
    const W = 66, cx = 32, N = 7;
    const band = (z0, z1, hTop) => { B(world, W, hTop, z1 - z0, PAL.stA, cx, hTop / 2, (z0 + z1) / 2, { cast: true }); };
    // massa bangunan di bawah lantai 2 dan lantai 3 (tampak dari sisi luar)
    // lantai beton di bawah tiap baris (agar ruangan tidak tampak melayang): badan lantai + bibir + kolom di muka depan
    const slab = (z0, z1, fy) => {
      if (fy <= 0.05) return;
      B(world, 64.6, fy, z1 - z0, REAL ? '#d9d0bf' : PAL.stA, 32.2, fy / 2 - 0.09, (z0 + z1) / 2, { cast: true });                // badan
      B(world, 64.9, 0.3, 0.45, REAL ? '#b9ad96' : PAL.trim, 32.2, fy - 0.2, z1 + 0.05, { cast: false });                         // bibir pelat lantai depan
      for (let k = 0; k < 8; k++) B(world, 0.55, fy - 0.35, 0.4, REAL ? '#c8bda7' : PAL.mass, 1.2 + k * 8.9, (fy - 0.35) / 2, z1 + 0.05, { cast: false });   // kolom
      B(world, 64.6, 0.12, 0.06, '#2b3036', 32.2, 0.06, z1 + 0.3, { cast: false });                                                // garis bayangan dasar
    };
    slab(3.5, 342 * S, 3 * HF); slab(372 * S, 622 * S, 2 * HF); slab(650 * S, 880 * S, HF);
    const wallR = (h, d, z) => { B(world, 0.6, h, d, PAL.mass, -0.2, h / 2, z, {}); B(world, 0.6, h, d, PAL.mass, 64.6, h / 2, z, {}); };
    wallR(3 * HF + 6, 15, 11.0); wallR(2 * HF + 0.8, 14, 25.0); wallR(HF + 0.8, 11.5, 38.2); wallR(0.8, 8, 50.0);
    const stairs = (z0, z1, hHigh, hLow) => {                    // tangga lebar sepanjang lorong
      const dz = (z1 - z0) / N, dh = (hHigh - hLow) / N;
      for (let k = 0; k < N; k++) { const top = hHigh - (k + 1) * dh + 0.02; const h = Math.max(0.12, top); B(world, W - 2, h, dz + 0.01, k % 2 ? PAL.stA : PAL.stB, cx, h / 2, z0 + dz * (k + 0.5), { outline: 0.0 }); }
      for (const sx of [-1, 1]) B(world, 0.14, 0.9, z1 - z0, PAL.rail, cx + sx * (W / 2 - 1.1), hHigh - 0.1, (z0 + z1) / 2, { cast: false });
    };
    stairs(342 * S, 372 * S, 3 * HF, 2 * HF); stairs(622 * S, 650 * S, 2 * HF, HF); stairs(880 * S, 910 * S, HF, 0);
    // fasad lantai: kolom + tanda "LANTAI n"
    [[3, 'LANTAI 4 · RISET, PENANTANG & PANEL POSISI', 3 * HF, 17.1], [2, 'LANTAI 3 · KEUANGAN, RAPAT & KETUA', 2 * HF, 31.1], [1, 'LANTAI 2 · MUSHOLA, RUANG SANTAI & OLAHRAGA', HF, 44], [0, 'LANTAI 1 · LOBBY, AUDITOR & PANTRY', 0, 54]].forEach(([n, t, h, z]) => {
      const lb = label(t, { size: 34, scale: 11, w: 760, h: 80, color: '#fff', bg: PAL.lab }); lb.position.set(7.2, h + 1.2, z + 0.9); scene.add(lb);
    });
    // BILLBOARD di atap
    const bb = canvasTex(2048, 420, (x, w, hh) => {
      const g = x.createLinearGradient(0, 0, w, hh); g.addColorStop(0, '#3b0764'); g.addColorStop(0.55, '#6d28d9'); g.addColorStop(1, '#2563eb'); x.fillStyle = g; x.fillRect(0, 0, w, hh);
      x.fillStyle = 'rgba(255,255,255,.08)'; for (let i = 0; i < 9; i++) x.fillRect(i * 260 - 40, 0, 110, hh);
      x.lineWidth = 14; x.strokeStyle = '#fde68a'; x.strokeRect(14, 14, w - 28, hh - 28);
      // ikon grafik lilin (candlestick) dalam lingkaran
      x.save(); x.translate(250, 210); x.fillStyle = '#fff'; x.beginPath(); x.arc(0, 0, 124, 0, 7); x.fill(); x.fillStyle = '#4c1d95'; x.beginPath(); x.arc(0, 0, 108, 0, 7); x.fill();
      [[-62, -10, 70, '#34d399'], [-18, 20, 90, '#f87171'], [26, -30, 100, '#34d399'], [70, 0, 60, '#34d399']].forEach(([cx0, cy0, hh0, col]) => { x.strokeStyle = col; x.lineWidth = 8; x.beginPath(); x.moveTo(cx0, cy0 - hh0 / 2 - 18); x.lineTo(cx0, cy0 + hh0 / 2 + 18); x.stroke(); x.fillStyle = col; x.fillRect(cx0 - 15, cy0 - hh0 / 2, 30, hh0); });
      x.restore();
      x.textBaseline = 'middle'; x.textAlign = 'left'; x.font = `bold 190px ${FONT}`; x.lineJoin = 'round'; x.lineWidth = 22; x.strokeStyle = '#1f1147'; x.strokeText('JARVIS', 430, 150); x.fillStyle = '#fff'; x.fillText('JARVIS', 430, 150);
      x.font = `bold 116px ${FONT}`; x.strokeText('TRADING COMPANY', 430, 300); x.fillStyle = '#fde68a'; x.fillText('TRADING COMPANY', 430, 300);
    });
    const top = 3 * HF + 5.9;
    for (const sx of [-1, 1]) { C(world, 0.22, 0.28, 2.6, '#8f7bd0', cx + sx * 15, top + 1.3, 3.2, { outline: 0.03 }); }
    B(world, 40.8, 8.4, 0.5, '#2b1b66', cx, top + 6.1, 3.2, { outline: 0.012 });
    textPlane(40, 7.8, bb, world, cx, top + 6.1, 3.2 + 0.28);
    for (let i = 0; i < 9; i++) { const lx = cx - 19 + i * 4.75; const lb_ = C(world, 0.14, 0.14, 0.9, '#fde68a', lx, top + 10.9, 3.35, { rot: [Math.PI / 2, 0, 0], cast: false, mo: { emissive: new THREE.Color(0xfff2a8) } }, 10); }
  }

  function monitorTex(a) {
    return canvasTex(160, 104, (x, w, h, now = 0) => {
      const scr = a.state === 'working' ? '#082f49' : a.state === 'ok' ? '#052e1b' : a.state === 'gagal' ? '#3b0d0d' : '#0d1b33';
      x.fillStyle = scr; x.fillRect(0, 0, w, h); x.lineWidth = 3;
      if (a.state === 'working') { x.strokeStyle = '#38bdf8'; x.beginPath(); for (let i = 0; i <= w; i += 4) { const v = Math.sin((i + now * 60) / 9 + (a.phase || 0)) * h * 0.22 + Math.sin((i + now * 36) / 4) * h * 0.1; i ? x.lineTo(i, h / 2 + v) : x.moveTo(i, h / 2 + v); } x.stroke(); x.fillStyle = Math.floor(now * 4) % 2 ? '#fbbf24' : '#78350f'; x.fillRect(w - 18, 8, 10, 7); }
      else if (a.state === 'ok') { x.strokeStyle = '#4ade80'; x.lineWidth = 8; x.beginPath(); x.moveTo(w * 0.28, h * 0.55); x.lineTo(w * 0.44, h * 0.75); x.lineTo(w * 0.74, h * 0.28); x.stroke(); }
      else if (a.state === 'gagal') { x.strokeStyle = '#f87171'; x.lineWidth = 8; x.beginPath(); x.moveTo(w * 0.3, h * 0.25); x.lineTo(w * 0.7, h * 0.78); x.moveTo(w * 0.7, h * 0.25); x.lineTo(w * 0.3, h * 0.78); x.stroke(); }
      else { for (let i = 0; i < 7; i++) { const hh = 8 + (((a.phase || 0) * 7 + i * 3.1) % 1 + 1) % 1 * (h - 30); x.fillStyle = i % 2 ? '#1e4d7a' : '#14532d'; x.fillRect(10 + i * 21, h - 8 - hh, 12, hh); } }
    });
  }
  const ICON = { analis_pasar: '📊', analis_konteks: '📰', panel_posisi: '📍', penantang: '⚔️', risk_reviewer: '🛡️', juri: '⚖️', keuangan: '💰', ketua: '👑', auditor: '🔍' };
  function buildCubicle(a) {
    const g = new THREE.Group(); world.add(g);
    const h = hashStr(a.model), cw = (a.cw || 96) * S, cx = a.dx * S, z0 = a.dy * S, big = a.stage === 'ketua';
    const dw = (big ? Math.min(a.cw - 8, 84) : Math.min(a.cw - 10, 68)) * S;
    // karpet + sekat berwarna
    if (REAL) {
      B(g, cw - 0.3, 0.08, 4.8, '#d3cabb', cx, 0.13, z0 + 0.4, { cast: false });                                        // karpet abu hangat
      const glassM = new THREE.MeshStandardMaterial({ color: 0xbfd6e6, transparent: true, opacity: 0.26, roughness: 0.08, metalness: 0.1, depthWrite: false });
      for (const sx of [-1, 1]) {                                                                                       // sekat kaca berbingkai gelap
        const gx = cx + sx * (cw / 2 - 0.08);
        add(g, new THREE.BoxGeometry(0.05, 1.9, 4.4), '#bfd6e6', gx, 1.0, z0 + 0.35, { material: glassM, cast: false });
        B(g, 0.1, 0.1, 4.4, '#2b3036', gx, 1.97, z0 + 0.35, { cast: false }); B(g, 0.1, 0.1, 4.4, '#2b3036', gx, 0.08, z0 + 0.35, { cast: false });
        B(g, 0.1, 1.9, 0.1, '#2b3036', gx, 1.0, z0 - 1.85, { cast: false }); B(g, 0.1, 1.9, 0.1, '#2b3036', gx, 1.0, z0 + 2.55, { cast: false });
      }
    } else {
    B(g, cw - 0.3, 0.1, 4.8, pastel(a.color, 0.62), cx, 0.13, z0 + 0.4, { cast: false });
    for (const sx of [-1, 1]) { B(g, 0.16, 1.9, 4.4, '#ece6fa', cx + sx * (cw / 2 - 0.08), 0.95, z0 + 0.35, { outline: 0.0 }); B(g, 0.2, 0.22, 4.4, a.color, cx + sx * (cw / 2 - 0.08), 1.9, z0 + 0.35, { cast: false }); }
    }
    // lencana peran
    const bd = label(ICON[a.stage] || '🧠', { size: 54, scale: 1.7, w: 128, h: 128, bg: 'rgba(255,255,255,.95)' }); bd.position.set(cx - cw / 2 + 0.9, 2.5, z0 + 0.1); g.add(bd);
    // kursi (rendah) di belakang agen
    const chair = new THREE.Group(); chair.position.set(cx, 0, z0 + 0.3 - 0.0); g.add(chair);
    if (REAL) {
      C(chair, 0.62, 0.58, 0.2, '#30353b', 0, 0.62, 0, {}); B(chair, 0.95, 0.85, 0.12, '#30353b', 0, 1.15, -0.58, {}); C(chair, 0.06, 0.06, 0.5, '#8b9096', 0, 0.32, 0);
      C(chair, 0.5, 0.5, 0.05, '#23272b', 0, 0.1, 0, {}); for (let i = 0; i < 5; i++) { const an = i * 1.2566; Sp(chair, 0.07, '#15181b', Math.cos(an) * 0.48, 0.05, Math.sin(an) * 0.48, { cast: false }); }
    } else {
    C(chair, 0.6, 0.6, 0.18, hexOf(shade(a.color, -0.1)), 0, 0.6, 0, { outline: 0.06 }); B(chair, 1.0, 0.8, 0.14, hexOf(shade(a.color, -0.1)), 0, 1.1, -0.55, { outline: 0.05 }); C(chair, 0.06, 0.06, 0.5, '#555', 0, 0.3, 0);
    }
    // meja (diturunkan & dimundurkan agar tubuh agen terlihat)
    const dk = new THREE.Group(); dk.position.set(0, -0.32, 0.4); g.add(dk);
    const dz = (a.dy + 19) * S;
    if (REAL) {
      B(dk, dw, 0.16, 1.7, '#d9bf98', cx, 1.37, dz, {});                                                                // meja kayu oak muda
      B(dk, dw - 0.3, 0.9, 0.08, '#e6e1d8', cx, 0.95, dz - 0.7, {});                                                    // panel belakang
      const dr = cx + dw / 2 - 0.62; B(dk, 1.05, 1.28, 1.5, '#f1efe9', dr, 0.72, dz, {});                                // laci putih
      for (let q = 0; q < 3; q++) { B(dk, 0.9, 0.34, 0.03, '#e2dfd6', dr, 0.38 + q * 0.4, dz + 0.77, {}); B(dk, 0.3, 0.05, 0.04, '#9aa0a6', dr, 0.38 + q * 0.4 + 0.1, dz + 0.8, { cast: false }); }
      B(dk, 0.1, 1.28, 1.5, '#cfd3d7', cx - dw / 2 + 0.2, 0.72, dz, {});                                                // kaki logam sisi kiri
      // laptop (layar menghadap kamera agar aktivitas terlihat)
      const mon = new THREE.Group(); mon.position.set(cx - dw * 0.22, 1.45, dz - 0.05); mon.rotation.y = 0.2; dk.add(mon);
      B(mon, 1.5, 0.07, 1.0, a.lokal ? '#aeb4bb' : '#3b4046', 0, 0.04, 0.2, {}); B(mon, 1.2, 0.01, 0.55, '#23272b', 0, 0.085, 0.3, { cast: false });
      const hinge = new THREE.Group(); hinge.position.set(0, 0.08, -0.28); hinge.rotation.x = -0.26; mon.add(hinge);
      B(hinge, 1.5, 0.98, 0.06, a.lokal ? '#aeb4bb' : '#2f343a', 0, 0.49, 0, {});
      const mt = monitorTex(a); a.mon3 = mt;
      const sm = new THREE.Mesh(new THREE.PlaneGeometry(1.34, 0.84), new THREE.MeshBasicMaterial({ map: mt.tex, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 })); sm.position.set(0, 0.5, 0.04); hinge.add(sm);
      dyn.push({ t: mt, every: 0.22, anim: true, a });
      // papan nama di meja: Nama · Peran
      const ROLE = { analis_pasar: 'Analis Pasar', analis_konteks: 'Analis Konteks', panel_posisi: 'Panel Posisi', penantang: 'Penantang', risk_reviewer: 'Risk Reviewer', juri: 'Juri', keuangan: 'Keuangan', ketua: 'Ketua', auditor: 'Pemeriksa' };
      const np = canvasTex(320, 80, (x, w, hh) => { x.fillStyle = '#262b30'; x.fillRect(0, 0, w, hh); x.fillStyle = '#f4f1ea'; x.font = `bold 30px ${FONT}`; x.textBaseline = 'middle'; x.textAlign = 'center';
        x.fillText(String(a.nick || a.name || '').slice(0, 16), w / 2, 28); x.fillStyle = '#b8bec6'; x.font = `22px ${FONT}`; x.fillText(ROLE[a.stage] || a.stage, w / 2, 58); });
      B(dk, 1.5, 0.38, 0.06, '#262b30', cx - dw * 0.02, 1.55, dz + 0.78, { rot: [-0.12, 0, 0] }); textPlane(1.46, 0.36, np, dk, cx - dw * 0.02, 1.55, dz + 0.815).rotation.x = -0.12;
    } else {
    B(dk, dw, 0.2, 1.7, '#d4a574', cx, 1.35, dz, { outline: 0.03 });
    B(dk, dw - 0.2, 1.2, 0.14, '#b98756', cx, 0.7, dz + 0.78, {});
    for (const sx of [-1, 1]) B(dk, 0.14, 1.25, 1.5, '#b98756', cx + sx * (dw / 2 - 0.12), 0.7, dz, {});
    for (const sx of [-1, 1]) B(dk, dw * 0.26, 0.34, 0.06, '#9d7344', cx + sx * dw * 0.24, 0.95, dz + 0.86, {});
    for (const sx of [-1, 1]) B(dk, 0.5, 0.06, 0.04, '#e7cf9c', cx + sx * dw * 0.24, 0.95, dz + 0.9, { cast: false });
    // monitor (layar menghadap kamera)
    const mon = new THREE.Group(); mon.position.set(cx - dw * 0.3, 1.45, dz - 0.1); mon.rotation.y = 0.28; mon.scale.setScalar(0.82); dk.add(mon);   // di sisi kiri agar agen tetap terlihat
    C(mon, 0.35, 0.45, 0.1, '#2b2447', 0, 0.05, 0); C(mon, 0.07, 0.07, 0.45, '#2b2447', 0, 0.3, 0);
    B(mon, 2.1, 1.45, 0.14, a.lokal ? '#9ca3af' : '#1b1830', 0, 1.25, 0, { outline: 0.03 });
    const mt = monitorTex(a); a.mon3 = mt;
    const sm = new THREE.Mesh(new THREE.PlaneGeometry(1.9, 1.24), new THREE.MeshBasicMaterial({ map: mt.tex, toneMapped: false, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 })); sm.position.set(0, 1.25, 0.1); mon.add(sm);
    dyn.push({ t: mt, every: 0.22, anim: true, a });
    B(dk, 1.2, 0.06, 0.4, '#eeeaf8', cx + 0.35, 1.47, dz - 0.62, {});                                  // keyboard
    }
    // barang pribadi
    const my = h % 3, ml = (h >>> 3) % 3, L = cx + dw / 2 - 1.2, R = cx + dw / 2 - 0.45;
    if (my === 0) { C(dk, 0.17, 0.14, 0.34, '#ffffff', L, 1.62, dz + 0.1, { outline: 0.06 }); C(dk, 0.13, 0.13, 0.02, '#6b3f1d', L, 1.78, dz + 0.1, { cast: false }); }
    else if (my === 1) { C(dk, 0.2, 0.15, 0.25, '#c2724a', L, 1.57, dz + 0.1, {}); Sp(dk, 0.28, '#22c55e', L, 1.95, dz + 0.1, { outline: 0.05 }); }
    else { B(dk, 0.55, 0.14, 0.4, '#ef4444', L, 1.52, dz + 0.1, {}); B(dk, 0.5, 0.14, 0.38, '#3b82f6', L, 1.66, dz + 0.1, {}); B(dk, 0.45, 0.12, 0.36, '#f59e0b', L, 1.79, dz + 0.1, {}); }
    if (ml === 0) { C(dk, 0.03, 0.03, 0.7, '#94a3b8', R, 1.8, dz + 0.1, {}); add(dk, new THREE.ConeGeometry(0.28, 0.3, 12, 1, true), '#fde047', R, 2.2, dz + 0.1, { mo: { side: THREE.DoubleSide, emissive: new THREE.Color(0x665500) } }); }
    else if (ml === 1) { B(dk, 0.5, 0.45, 0.06, '#e2e8f0', R, 1.7, dz + 0.1, { rot: [-0.2, 0, 0] }); B(dk, 0.4, 0.35, 0.02, '#93c5fd', R, 1.7, dz + 0.14, { rot: [-0.2, 0, 0], cast: false }); }
    else { Sp(dk, 0.2, '#facc15', R, 1.62, dz + 0.1, { outline: 0.05 }); Sp(dk, 0.13, '#facc15', R + 0.14, 1.85, dz + 0.1, { outline: 0.05 }); B(dk, 0.12, 0.05, 0.1, '#f97316', R + 0.3, 1.84, dz + 0.1, {}); }
    // properti peran
    const st = a.stage, px = cx + dw / 2 + 0.1;
    if (st === 'analis_pasar') { for (let i = 0; i < 4; i++) B(dk, 0.14, 0.3 + (i % 3) * 0.2, 0.14, i % 2 ? '#22c55e' : '#ef4444', px - 0.6 + i * 0.22, 1.6 + (i % 3) * 0.1, dz + 0.5, {}); }
    else if (st === 'analis_konteks') { Sp(dk, 0.34, '#38bdf8', px - 0.3, 1.78, dz + 0.4, { outline: 0.05 }); add(dk, new THREE.TorusGeometry(0.42, 0.03, 6, 24), '#facc15', px - 0.3, 1.78, dz + 0.4, { rot: [1.2, 0, 0.4] }); B(dk, 0.6, 0.06, 0.45, '#f8fafc', px - 0.95, 1.5, dz + 0.4, { rot: [0, 0.3, 0] }); }
    else if (st === 'penantang') { B(dk, 0.7, 0.28, 0.5, '#7f1d1d', px - 0.4, 1.58, dz + 0.4, { outline: 0.04 }); C(dk, 0.13, 0.13, 0.3, '#ef4444', px - 0.4, 1.9, dz + 0.4, {}); }
    else if (st === 'risk_reviewer') { add(dk, new THREE.ConeGeometry(0.34, 0.8, 10), '#f59e0b', px - 0.35, 1.85, dz + 0.4, { outline: 0.05 }); C(dk, 0.4, 0.4, 0.06, '#fff', px - 0.35, 1.62, dz + 0.4, {}); }
    else if (st === 'juri' || st === 'keuangan') { C(dk, 0.04, 0.04, 0.9, '#facc15', px - 0.4, 1.9, dz + 0.4, {}); B(dk, 0.9, 0.04, 0.04, '#facc15', px - 0.4, 2.34, dz + 0.4, {}); C(dk, 0.2, 0.2, 0.03, '#fde68a', px - 0.8, 2.18, dz + 0.4, {}); C(dk, 0.2, 0.2, 0.03, '#fde68a', px, 2.18, dz + 0.4, {}); }
    else if (st === 'panel_posisi') { B(dk, 0.9, 0.8, 0.06, '#f8fafc', px - 0.4, 1.95, dz + 0.4, { outline: 0.03 }); B(dk, 0.9, 0.12, 0.08, '#14b8a6', px - 0.4, 2.3, dz + 0.4, {}); [['#ef4444', -0.2, 0.05], ['#3b82f6', 0.1, -0.15], ['#22c55e', -0.05, -0.3]].forEach(([c, ox, oy]) => Sp(dk, 0.06, c, px - 0.4 + ox, 2.0 + oy, dz + 0.46, {})); }
    if (st === 'ketua') {                                                // MONITOR EKUITAS: papan di dinding belakang kantor Ketua (equity, realized, unrealized, PnL)
      const pm = canvasTex(1024, 640, (x, w, hh) => {
        const pg = Math.floor(Date.now() / 9000) % 2, bay = OF.bay && OF.bay.bayangan;
        if (pg === 1 && bay && bay.pita_net_rr) {                       // halaman 2: kinerja trade bayangan (belajar dari kandidat tertolak)
          x.fillStyle = '#0b1226'; x.fillRect(0, 0, w, hh); x.fillStyle = '#8b5cf6'; x.fillRect(0, 0, w, 84); x.font = `bold 52px ${FONT}`; x.fillStyle = '#0b0720'; x.textBaseline = 'middle'; x.textAlign = 'left';
          x.fillText('KINERJA BAYANGAN  ·  n=' + (bay.n || 0), 28, 44);
          x.fillStyle = '#94a3b8'; x.font = `32px ${FONT}`; x.fillText('kandidat tertolak gerbang, disimulasikan (bersih setelah biaya)', 32, 128);
          x.font = `bold 36px ${FONT}`; x.fillStyle = '#cbd5e1'; x.fillText('Net RR', 40, 190); x.textAlign = 'right'; x.fillText('n', 420, 190); x.fillText('rata', 650, 190); x.fillText('menang', 900, 190); x.textAlign = 'left';
          let yy = 250; Object.entries(bay.pita_net_rr).forEach(([k, v]) => { const up = v.rata_net >= 0; x.font = `bold 44px ${FONT}`; x.fillStyle = '#e5e7eb'; x.fillText(k, 40, yy);
            x.textAlign = 'right'; x.fillStyle = '#94a3b8'; x.fillText(String(v.n), 420, yy); x.fillStyle = up ? '#4ade80' : '#f87171'; x.fillText((up ? '+' : '') + v.rata_net.toFixed(1) + '%', 650, yy);
            x.fillStyle = '#e5e7eb'; x.fillText(Math.round(v.wr * 100) + '%', 900, yy); x.textAlign = 'left'; yy += 62; });
          const S = OF.bay.struktur || {}; x.fillStyle = '#94a3b8'; x.font = `30px ${FONT}`; x.fillText('Struktur tim v' + (S.versi || 0) + '  ·  usulan Ketua: ' + ((S.usulan || []).length), 40, hh - 28);
          return;
        }
        const m = OF.pnl; x.fillStyle = '#0b1226'; x.fillRect(0, 0, w, hh);
        const col = !m ? '#64748b' : (m.status === 'bahaya' ? '#ef4444' : (m.status === 'waspada' ? '#f59e0b' : '#22c55e'));
        x.fillStyle = col; x.fillRect(0, 0, w, 84); x.font = `bold 52px ${FONT}`; x.fillStyle = '#04121f'; x.textBaseline = 'middle'; x.textAlign = 'left';
        x.fillText('MONITOR KETUA' + (m ? '  ·  ' + m.status.toUpperCase() : ''), 28, 44);
        if (!m) { x.fillStyle = '#94a3b8'; x.font = `bold 48px ${FONT}`; x.fillText('memuat…', 40, 300); return; }
        const f = (n, d = 2) => (n >= 0 ? '+' : '') + Number(n).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
        x.fillStyle = '#e5e7eb'; x.font = `bold 96px ${FONT}`; x.fillText(Number(m.equity).toLocaleString('en-US', { maximumFractionDigits: 0 }), 28, 160);
        x.fillStyle = '#94a3b8'; x.font = `34px ${FONT}`; x.fillText('EQUITY  ·  modal ' + Number(m.modal).toLocaleString('en-US', { maximumFractionDigits: 0 }) + ' USDT', 32, 222);
        x.textAlign = 'right'; x.fillStyle = m.pnl >= 0 ? '#4ade80' : '#f87171'; x.font = `bold 80px ${FONT}`; x.fillText('PnL ' + f(m.pnl_pct) + '%', w - 28, 160);
        x.font = `bold 40px ${FONT}`; x.fillText(f(m.pnl) + ' USDT', w - 28, 222); x.textAlign = 'left';
        x.font = `bold 46px ${FONT}`; x.fillStyle = m.realized >= 0 ? '#4ade80' : '#f87171'; x.fillText('Realized  ' + f(m.realized), 32, 300);
        x.fillStyle = m.unrealized >= 0 ? '#4ade80' : '#f87171'; x.fillText('Unrealized  ' + f(m.unrealized), 32, 360);
        x.fillStyle = '#94a3b8'; x.font = `36px ${FONT}`; x.fillText('Drawdown ' + m.dd_pct.toFixed(2) + '%   ·   ' + m.posisi + ' posisi   ·   ' + m.n_menang + '/' + m.n_trade + ' menang', 32, 420);
        const k = m.kurva || [];
        if (k.length > 3) {
          const lo = Math.min(...k, m.modal), hi = Math.max(...k, m.modal), r = Math.max(1e-9, hi - lo), X0 = 32, Y0 = 450, W0 = w - 64, H0 = 150;
          x.strokeStyle = 'rgba(148,163,184,.45)'; x.lineWidth = 3; x.setLineDash([10, 8]); const my = Y0 + H0 - ((m.modal - lo) / r) * H0; x.beginPath(); x.moveTo(X0, my); x.lineTo(X0 + W0, my); x.stroke(); x.setLineDash([]);
          x.strokeStyle = col; x.lineWidth = 6; x.beginPath(); k.forEach((v, i) => { const px = X0 + i * W0 / (k.length - 1), py = Y0 + H0 - ((v - lo) / r) * H0; i ? x.lineTo(px, py) : x.moveTo(px, py); }); x.stroke();
        }
      });
      pm.tex.anisotropy = 8;
      B(g, 5.4, 3.5, 0.16, '#1b1830', cx, 4.55, z0 - 1.7, { outline: 0.03 });
      textPlane(5.1, 3.2, pm, g, cx, 4.55, z0 - 1.7 + 0.1);
      dyn.push({ t: pm, every: 1.2, key: () => Math.floor(Date.now() / 9000) % 2 + JSON.stringify((OF.bay && OF.bay.bayangan && OF.bay.bayangan.n) || 0) + JSON.stringify(OF.pnl && [OF.pnl.equity, OF.pnl.realized, OF.pnl.unrealized, OF.pnl.status, (OF.pnl.kurva || []).length]) });
    }
    if (st === 'ketua') { C(dk, 0.03, 0.03, 1.5, '#9ca3af', cx - dw / 2 + 0.5, 2.2, dz + 0.3, {}); B(dk, 0.7, 0.45, 0.04, '#dc2626', cx - dw / 2 + 0.88, 2.75, dz + 0.3, {}); C(dk, 0.22, 0.14, 0.4, '#facc15', px - 0.5, 1.7, dz + 0.4, { outline: 0.05 }); Sp(dk, 0.3, '#fde047', px - 0.5, 2.0, dz + 0.4, { scale: [1, 0.5, 1] }); }
    else if (st === 'auditor') {
      const rk = new THREE.Group(); rk.position.set(px + 1.3, 0, dz - 0.2); dk.add(rk);                                       // mesin pemulih bergaya pusat monster
      B(rk, 1.5, 2.4, 1.0, '#e8e4f4', 0, 1.2, 0, { outline: 0.03 }); B(rk, 1.5, 0.3, 1.04, '#ef4444', 0, 2.35, 0, {});
      for (let i = 0; i < 6; i++) { const bx = -0.45 + (i % 3) * 0.45, by = 1.5 + Math.floor(i / 3) * 0.45; Sp(rk, 0.17, '#ffffff', bx, by, 0.5, { outline: 0.05 }); Sp(rk, 0.17, '#ef4444', bx, by + 0.02, 0.52, { scale: [1, 0.5, 0.5], cast: false }); }
      const led = B(rk, 0.18, 0.18, 0.06, '#22c55e', 0.5, 0.6, 0.52, { mo: { emissive: new THREE.Color(0x22c55e) }, cast: false }); a.led3 = led;
    }
  }

  // ════════════════════════════════════════════════════════
  // LATAR: kawasan gedung perkantoran + SIANG/MALAM (mengikuti jam WIB asli; kantor di dalam tetap terang)
  // ════════════════════════════════════════════════════════
  const cityAnim = [];
  let cityGroup = null;
  const cityMats = [];           // {m, base:Color, jendela:bool}
  const lampuMats = [];          // bahan bercahaya malam hari (lampu jalan, lampu mobil, lampu papan reklame)
  const lampuDalam = [], haloDalam = [], haloKota = [], sorotMobil = [];   // lampu DALAM kantor, halo cahaya (dalam/jalan), sorot lampu depan mobil: ikut jam (siang redup, senja/malam menyala)
  let _glow = null;
  const glowTex = () => _glow || (_glow = canvasTex(128, 128, (x) => { const g = x.createRadialGradient(64, 64, 0, 64, 64, 64); g.addColorStop(0, 'rgba(255,230,160,1)'); g.addColorStop(0.35, 'rgba(255,200,110,.45)'); g.addColorStop(1, 'rgba(255,190,90,0)'); x.fillStyle = g; x.fillRect(0, 0, 128, 128); }));
  function tambahHalo(mesh, ukuran, daftar) {
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex().tex, color: 0xffd98a, transparent: true, opacity: 0, depthWrite: false, fog: false, blending: THREE.AdditiveBlending }));
    sp.scale.set(ukuran, ukuran, 1); sp.position.set(0, -0.1, 0); mesh.add(sp); daftar.push(sp.material);
  }
  function daftarkanLampuDalam() {                                   // lampu hangat di dalam kantor (kap meja, lampu gantung/lantai, mihrab, pantry): ikut jam, bukan menyala konstan
    lampuDalam.length = 0; haloDalam.length = 0;
    world.traverse((o) => {
      if (!o.isMesh || !o.material || Array.isArray(o.material) || !o.material.emissive || o.material.emissive.getHex() === 0) return;
      const e = o.material.emissive; if (!(e.r > 0.3 && e.g > 0.25 && e.b < 0.55)) return;      // hanya cahaya hangat (LED hijau/cyan dibiarkan)
      const c = o.material.clone(); o.material = c; lampuDalam.push({ m: c, em: c.emissive.clone() });
      tambahHalo(o, o.geometry && o.geometry.type === 'SphereGeometry' ? 2.2 : 3.0, haloDalam);
    });
  }
  function winTile(skema) {
    const sama = (x, w, h, mode) => {
      x.fillStyle = mode === 'emi' ? '#000' : skema.dinding; x.fillRect(0, 0, w, h);
      for (let r = 0; r < 2; r++) for (let q = 0; q < 2; q++) {
        const lit = ((r * 3 + q * 5 + skema.seed) % 7) < 2, malam = ((r * 5 + q * 3 + skema.seed * 2) % 5) < 3;
        if (mode === 'emi') { if (malam) { x.fillStyle = '#ffe9a8'; x.fillRect(10 + q * 60, 10 + r * 60, 46, 46); } continue; }
        x.fillStyle = lit ? skema.nyala : skema.kaca; x.fillRect(10 + q * 60, 10 + r * 60, 46, 46);
        x.fillStyle = 'rgba(255,255,255,.25)'; x.fillRect(10 + q * 60, 10 + r * 60, 46, 8);
      }
    };
    const t = canvasTex(128, 128, (x, w, h) => sama(x, w, h, 'siang')), e = canvasTex(128, 128, (x, w, h) => sama(x, w, h, 'emi'));
    for (const q of [t.tex, e.tex]) { q.wrapS = q.wrapT = THREE.RepeatWrapping; }
    return { tex: t.tex, emi: e.tex };
  }
  function buildFront() {                                                                                           // halaman depan kantor: plaza berpaving, jalur lari/sepeda, bangku & pohon (pejalan: OF.walkers)
    add(world, new THREE.PlaneGeometry(86, 6.8), '#ddd6c6', 35, 0.02, 57.4, { rot: [-Math.PI / 2, 0, 0], cast: false });
    add(world, new THREE.PlaneGeometry(6.6, 5.4), '#cfc7b4', 33, 0.03, 56.7, { rot: [-Math.PI / 2, 0, 0], cast: false });                // jalan masuk ke pintu lobby
    for (let i = -8; i <= 8; i++) B(world, 3.2, 0.03, 0.12, '#f8fafc', 33 + i * 5.4, 0.04, 60.45, { cast: false });                    // marka jalur sepeda
    for (const [x, z] of [[27, 59.7], [40, 59.8]]) { B(world, 2.4, 0.16, 0.7, '#a16207', x, 0.62, z, { cast: false }); B(world, 2.4, 0.7, 0.14, '#a16207', x, 1.0, z + 0.3 - 0.28, { cast: false }); for (const dx of [-1.0, 1.0]) B(world, 0.12, 0.6, 0.6, '#3f3f46', x + dx, 0.3, z, { cast: false }); }
    for (const [x, z] of [[15, 55.2], [55, 55.0], [70, 55.2], [3, 55.5]]) { C(world, 0.5, 0.4, 0.5, '#c2724a', x, 0.35, z, { outline: 0.05 }); C(world, 0.12, 0.14, 1.4, '#7c4a2a', x, 1.0, z, {}); Sp(world, 1.2, '#4ade80', x, 2.3, z, { outline: 0.04 }); Sp(world, 0.8, '#22c55e', x + 0.4, 2.9, z + 0.2, {}); }
  }
  function buildCity() {
    if (cityGroup) { scene.remove(cityGroup); }
    cityAnim.length = 0; cityMats.length = 0; lampuMats.length = 0; haloKota.length = 0; sorotMobil.length = 0;
    const city = new THREE.Group(); cityGroup = city; scene.add(city);
    const skemas = [{ dinding: '#c7d2fe', kaca: '#5b8def', nyala: '#fde68a', seed: 0 }, { dinding: '#fde68a', kaca: '#7aa7d9', nyala: '#fff3b0', seed: 2 },
      { dinding: '#e5e7eb', kaca: '#4b5d7a', nyala: '#fde68a', seed: 4 }, { dinding: '#fbcfe8', kaca: '#6b8fc7', nyala: '#fff3b0', seed: 1 }, { dinding: '#bbf7d0', kaca: '#4f8a9c', nyala: '#fde68a', seed: 3 }];
    if (REAL) skemas.forEach((sk, i) => { const Pn = [['#d8d3c6', '#7d92a8'], ['#cfd3d6', '#6a7f93'], ['#e2dccf', '#8499ad'], ['#c9cdd0', '#5f7387'], ['#d6d0c2', '#72889b']][i]; sk.dinding = Pn[0]; sk.kaca = Pn[1]; });   // gedung sekitar: netral
    const tiles = skemas.map(winTile);
    const atap = '#cbd5e1';
    function gedung(x, z, w, d, h, si) {
      const T = tiles[si % tiles.length], sx = T.tex.clone(), sz = T.tex.clone(), ex = T.emi.clone(), ez = T.emi.clone();
      sx.repeat.set(d / 3, h / 3); sz.repeat.set(w / 3, h / 3); ex.repeat.copy(sx.repeat); ez.repeat.copy(sz.repeat); sx.needsUpdate = sz.needsUpdate = ex.needsUpdate = ez.needsUpdate = true;
      const mk = (map, emi) => { const m = new THREE.MeshToonMaterial({ map, gradientMap: grad, emissive: new THREE.Color(0xffffff), emissiveMap: emi, emissiveIntensity: 0 }); cityMats.push({ m, base: new THREE.Color(0xffffff), jendela: true }); return m; };
      const mx = mk(sx, ex), mz = mk(sz, ez), mt = new THREE.MeshToonMaterial({ color: atap, gradientMap: grad }); cityMats.push({ m: mt, base: new THREE.Color(atap) });
      const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), [mx, mx, mt, mt, mz, mz]);
      m.position.set(x, h / 2, z); city.add(m);
      B(city, w * 0.35, 0.8, d * 0.35, '#94a3b8', x + w * 0.15, h + 0.4, z, { cast: false });
      if (h > 26) { C(city, 0.08, 0.1, 5, '#94a3b8', x - w * 0.25, h + 2.5, z, { cast: false }, 6); const lp = Sp(city, 0.2, '#ef4444', x - w * 0.25, h + 5.1, z, { cast: false, mo: { emissive: new THREE.Color(0xff3030) } }); lp.userData.lampu = true; }
      return m;
    }
    [[-46, 1], [-34, 3], [-22, 0], [-10, 2], [2, 4], [14, 1], [26, 3], [38, 0], [50, 2], [62, 4], [74, 1], [86, 3], [98, 0]].forEach(([x, si], i) => gedung(x, -22 - (i % 3) * 5, 9 + (i % 4) * 2, 9 + (i % 3) * 2, 24 + ((i * 7) % 5) * 7, si));
    [[-24, 12, 1, 18], [-24, 28, 4, 14], [-22, 46, 2, 20], [-36, 20, 0, 26], [-38, 38, 3, 16]].forEach(([x, z, si, h]) => gedung(x, z, 10, 10, h, si));
    [[92, 10, 3, 20], [92, 28, 0, 16], [90, 46, 2, 22], [104, 18, 4, 28], [104, 36, 1, 18]].forEach(([x, z, si, h]) => gedung(x, z, 10, 10, h, si));
    add(city, new THREE.PlaneGeometry(700, 700), '#d4ebc6', 32, -0.07, -20, { rot: [-Math.PI / 2, 0, 0], cast: false });
    add(city, new THREE.PlaneGeometry(260, 60), '#e8e2d4', 32, -0.06, -14, { rot: [-Math.PI / 2, 0, 0], cast: false });
    const ZS = 16;                                                                                          // lantai 1 + warteg memanjang ke z=54: jalan & trotoar digeser ke selatan
    add(city, new THREE.PlaneGeometry(260, 11), '#6b7280', 32, -0.03, 53.5 + ZS, { rot: [-Math.PI / 2, 0, 0], cast: false });
    for (let i = -6; i <= 6; i++) B(city, 3, 0.02, 0.28, '#f8fafc', 32 + i * 9, -0.01, 53.5 + ZS, { cast: false });
    add(city, new THREE.PlaneGeometry(260, 4), '#e5ded0', 32, -0.02, 46 + ZS, { rot: [-Math.PI / 2, 0, 0], cast: false });
    add(city, new THREE.PlaneGeometry(260, 14), '#cdeac0', 32, -0.04, 63 + ZS, { rot: [-Math.PI / 2, 0, 0], cast: false });
    for (let i = -5; i <= 6; i++) {
      const x = 32 + i * 11; C(city, 0.1, 0.12, 4.4, '#64748b', x, 2.2, 45.2 + ZS, { cast: false }, 6); B(city, 1.2, 0.14, 0.14, '#64748b', x + 0.5, 4.4, 45.2 + ZS, { cast: false });
      const lp = Sp(city, 0.28, '#fde68a', x + 1.05, 4.3, 45.2 + ZS, { cast: false, mo: { emissive: new THREE.Color(0xffd166) } }); lp.userData.lampu = true; tambahHalo(lp, 3.4, haloKota);
      if (i % 2) { C(city, 0.5, 0.4, 0.5, '#c2724a', x + 5.5, 0.3, 47.4 + ZS, {}); C(city, 0.12, 0.12, 1.0, '#7c4a2a', x + 5.5, 0.9, 47.4 + ZS, {}); Sp(city, 1.0, '#4ade80', x + 5.5, 2.0, 47.4 + ZS, { outline: 0.04 }); }
    }
    const warna = ['#ef4444', '#3b82f6', '#facc15', '#22c55e', '#f8fafc', '#a855f7'];
    // mobil proporsional (sedan ~4,4 m x 1,85 m x 1,5 m; roda r 0,36): bodi rendah + kabin kaca + kap/bagasi, lampu depan/belakang, bemper, plat; sorot lampu depan menyala senja/malam
    const bangunMobil = (w) => {
      const car = new THREE.Group(), gelap = '#1f2937';
      B(car, 4.4, 0.52, 1.85, w, 0, 0.62, 0, { outline: 0.03 });
      B(car, 1.05, 0.14, 1.78, w, 1.58, 0.95, 0, {}); B(car, 0.85, 0.14, 1.78, w, -1.62, 0.95, 0, {});
      B(car, 1.9, 0.5, 1.6, '#bfe3ff', -0.1, 1.17, 0, { outline: 0.03 });
      B(car, 1.98, 0.07, 1.68, w, -0.1, 1.46, 0, {});
      B(car, 0.07, 0.5, 1.58, '#9ccbee', 0.98, 1.17, 0, { rot: [0, 0, -0.55], cast: false }); B(car, 0.07, 0.5, 1.58, '#9ccbee', -1.18, 1.17, 0, { rot: [0, 0, 0.55], cast: false });
      for (const wx of [-1.4, 1.4]) for (const wz of [-0.86, 0.86]) { C(car, 0.36, 0.36, 0.3, gelap, wx, 0.36, wz, { rot: [Math.PI / 2, 0, 0], cast: false }, 14); C(car, 0.2, 0.2, 0.32, '#cbd5e1', wx, 0.36, wz, { rot: [Math.PI / 2, 0, 0], cast: false }, 10); }
      B(car, 0.12, 0.18, 1.8, '#374151', 2.2, 0.42, 0, { cast: false }); B(car, 0.12, 0.18, 1.8, '#374151', -2.2, 0.42, 0, { cast: false }); B(car, 0.04, 0.14, 0.42, '#f8fafc', -2.24, 0.56, 0, { cast: false });
      for (const sz of [-1, 1]) {
        B(car, 0.08, 0.2, 0.46, '#fff3b0', 2.21, 0.74, sz * 0.62, { cast: false, mo: { emissive: new THREE.Color(0xffe8a0) } }).userData.lampu = true;
        B(car, 0.08, 0.18, 0.5, '#ef4444', -2.21, 0.74, sz * 0.62, { cast: false, mo: { emissive: new THREE.Color(0xff2020) } }).userData.lampu = true;
        const sorot = new THREE.Mesh(new THREE.ConeGeometry(0.6, 3.2, 14, 1, true), new THREE.MeshBasicMaterial({ color: 0xffd98a, transparent: true, opacity: 0, depthWrite: false, side: THREE.DoubleSide, blending: THREE.AdditiveBlending }));
        sorot.rotation.z = Math.PI / 2; sorot.position.set(2.21 + 1.6, 0.62, sz * 0.62); sorot.userData.sorot = true; car.add(sorot); sorotMobil.push(sorot.material);
      }
      return car;
    };
    for (let i = 0; i < 6; i++) {
      const car = bangunMobil(warna[i % warna.length]);
      const dir = i % 2 ? 1 : -1; car.position.set(-60 + i * 22, 0, 53.5 + ZS + (dir > 0 ? -2.2 : 2.2)); car.rotation.y = dir > 0 ? 0 : Math.PI; city.add(car);
      cityAnim.push({ car, dir, v: 3 + (i % 3) * 1.2 });
    }
    const awanTex = canvasTex(256, 128, (x, w, h) => { x.clearRect(0, 0, w, h); x.fillStyle = 'rgba(255,255,255,.95)'; [[70, 80, 40], [120, 64, 50], [175, 82, 38], [100, 92, 34], [150, 94, 30]].forEach(([cx, cy, r]) => { x.beginPath(); x.arc(cx, cy, r, 0, 7); x.fill(); }); });
    for (let i = 0; i < 7; i++) { const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: awanTex.tex, transparent: true, depthWrite: false, fog: false, opacity: 0.9 })); sp.scale.set(26 + (i % 3) * 8, 13 + (i % 3) * 4, 1); sp.position.set(-70 + i * 28, 48 + (i % 3) * 9, -40 - (i % 2) * 20); city.add(sp); cityAnim.push({ awan: sp, v: 0.6 + (i % 3) * 0.3 }); cityMats.push({ m: sp.material, base: new THREE.Color(0xffffff) }); }
    // registrasi bahan kota: salin per bahan agar gelap-terangnya tidak mempengaruhi isi kantor (bahan toon di-cache bersama)
    const peta = new Map();
    city.traverse((o) => {
      if (!o.isMesh || o.userData.sorot) return;
      const ganti = (mm) => { if (cityMats.some((r) => r.m === mm)) return mm; if (!peta.has(mm)) { const c = mm.clone(); peta.set(mm, c); if (mm.emissive && mm.emissive.getHex() !== 0) lampuMats.push({ m: c, em: mm.emissive.clone() }); else cityMats.push({ m: c, base: mm.color ? mm.color.clone() : new THREE.Color(0xffffff) }); if (o.userData.lampu) { const i = cityMats.findIndex((r) => r.m === c); if (i >= 0) cityMats.splice(i, 1); if (!lampuMats.some((r) => r.m === c)) lampuMats.push({ m: c, em: c.emissive ? c.emissive.clone() : new THREE.Color(0xffe8a0) }); } } return peta.get(mm); };
      o.material = Array.isArray(o.material) ? o.material.map(ganti) : ganti(o.material);
    });
    waktuTerakhir = -1; terapkanWaktu(true);
  }
  function animCityFrame(dt) {
    for (const a of cityAnim) {
      if (a.car) { a.car.position.x += a.dir * a.v * dt; if (a.car.position.x > 100) a.car.position.x = -100; if (a.car.position.x < -100) a.car.position.x = 100; }
      else if (a.awan) { a.awan.position.x += a.v * dt; if (a.awan.position.x > 110) a.awan.position.x = -110; }
    }
  }

  // ── siang / senja / malam ──
  const ss = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
  function jamSekarang() { const m = OF.waktuMode || 'auto'; if (m !== 'auto') return parseFloat(m); const d = new Date(); return d.getHours() + d.getMinutes() / 60 + d.getSeconds() / 3600; }
  function faktorWaktu(h) {
    const siang = ss(5.2, 7.0, h) * (1 - ss(17.0, 18.8, h));
    const senja = Math.min(1, Math.max(0, 1 - Math.abs(h - 6.0) / 1.2) + Math.max(0, 1 - Math.abs(h - 18.0) / 1.4));
    return { siang, malam: 1 - siang, senja };
  }
  const warna3 = (hex) => new THREE.Color(hex);
  const skyCv = document.createElement('canvas'); skyCv.width = 4; skyCv.height = 256; const skyTex = new THREE.CanvasTexture(skyCv); skyTex.colorSpace = THREE.SRGBColorSpace; scene.background = skyTex;
  // bintang + bulan menempel pada kamera (selalu terlihat di langit)
  scene.add(camera);
  const bintang = (() => { const n = 260, pos = new Float32Array(n * 3); for (let i = 0; i < n; i++) { pos[i * 3] = (Math.random() - 0.5) * 360; pos[i * 3 + 1] = Math.random() * 120 - 5; pos[i * 3 + 2] = -300 + Math.random() * 20; }
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(pos, 3)); const p = new THREE.Points(g, new THREE.PointsMaterial({ color: 0xffffff, size: 1.6, transparent: true, opacity: 0, depthWrite: false, fog: false, sizeAttenuation: false })); camera.add(p); return p; })();
  const bulan = (() => { const c = canvasTex(128, 128, (x) => { x.clearRect(0, 0, 128, 128); const g = x.createRadialGradient(64, 64, 10, 64, 64, 62); g.addColorStop(0, 'rgba(255,255,235,1)'); g.addColorStop(0.35, 'rgba(255,255,230,.95)'); g.addColorStop(1, 'rgba(255,255,230,0)'); x.fillStyle = g; x.fillRect(0, 0, 128, 128); });
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: c.tex, transparent: true, opacity: 0, depthWrite: false, fog: false })); sp.scale.set(30, 30, 1); sp.position.set(90, 70, -280); camera.add(sp); return sp; })();
  let waktuTerakhir = -1, waktuMode0 = null;
  function terapkanWaktu(paksa) {
    const h = jamSekarang(), f = faktorWaktu(h);
    if (!paksa && waktuMode0 === (OF.waktuMode || 'auto') && Math.abs(f.siang - waktuTerakhir) < 0.004) return;
    waktuTerakhir = f.siang; waktuMode0 = OF.waktuMode || 'auto';
    // langit
    const mix = (a, b, t) => warna3(a).lerp(warna3(b), t);
    let atas = mix('#070d1f', '#6db7f5', f.siang), horz = mix('#1c2c5a', '#f2fbff', f.siang);
    atas = atas.lerp(warna3('#4d4a99'), f.senja * 0.7); horz = horz.lerp(warna3('#ff9f6e'), f.senja * 0.85);
    const ctx = skyCv.getContext('2d'), gr = ctx.createLinearGradient(0, 0, 0, 256); gr.addColorStop(0, '#' + atas.getHexString()); gr.addColorStop(0.62, '#' + atas.clone().lerp(horz, 0.75).getHexString()); gr.addColorStop(1, '#' + horz.getHexString());
    ctx.fillStyle = gr; ctx.fillRect(0, 0, 4, 256); skyTex.needsUpdate = true;
    scene.fog.color.copy(horz);
    // cahaya: matahari/bulan; hemisfer tetap tinggi supaya ISI KANTOR terang sepanjang waktu
    const sunT = Math.min(1, Math.max(0, (h - 6) / 12));
    if (f.siang > 0.05) sun.position.set(32 - Math.cos(Math.PI * sunT) * 52, 12 + Math.sin(Math.PI * sunT) * 52, 40);
    else sun.position.set(-20, 55, 30);
    sun.intensity = 0.28 + 0.97 * f.siang; sun.color.set(f.senja > 0.2 ? '#ffc99a' : (f.siang > 0.1 ? '#fff4e0' : '#9db4ff'));
    hemi.intensity = 0.95 + 0.1 * f.siang; hemi.color.set(f.siang > 0.3 ? '#eaf6ff' : '#c9d6ff');
    // kota: gelap di malam hari, hangat saat senja; jendela & lampu menyala
    const tint = warna3('#4b5a8c').lerp(warna3('#ffffff'), f.siang).multiply(warna3('#ffffff').lerp(warna3('#ffd9b8'), f.senja * 0.45));
    for (const r of cityMats) { r.m.color.copy(r.base).multiply(tint); if (r.jendela) r.m.emissiveIntensity = Math.min(1.25, f.malam * 1.25 + f.senja * 0.35); }
    for (const r of lampuMats) { r.m.emissive.copy(r.em); r.m.emissiveIntensity = 0.15 + f.malam * 1.6 + f.senja * 0.5; }
    for (const r of lampuDalam) { r.m.emissive.copy(r.em); r.m.emissiveIntensity = 0.3 + f.malam * 1.2 + f.senja * 0.35; }          // lampu dalam kantor: redup siang, terang senja/malam
    for (const m of haloDalam) m.opacity = Math.min(0.85, f.malam * 0.6 + f.senja * 0.22);
    for (const m of haloKota) m.opacity = Math.min(0.95, f.malam * 0.85 + f.senja * 0.35);                                           // halo lampu jalan
    for (const m of sorotMobil) m.opacity = Math.min(0.16, f.malam * 0.15 + f.senja * 0.06);                                          // sorot lampu depan mobil
    bintang.material.opacity = Math.max(0, f.malam - 0.35) / 0.65 * (1 - f.senja * 0.8); bulan.material.opacity = Math.max(0, f.malam - 0.45) / 0.55;
  }

  // label ruangan: di TEPI DEPAN sisi kanan tiap ruangan (menghadap kamera), terbaca di atas tangga/lorong
  function buildLabels() {
    H.zones.forEach(([x, y, w, h, col, nm]) => {
      if (nm === 'PANTRY') return;                                   // label pantry sudah di tempat yang benar
      const lebar = Math.min(8.4, w * S * 0.95);
      const lb = label(nm, { size: 46, scale: lebar, w: 640, h: 96, color: hexOf(shade(col, -0.45)), bg: 'rgba(255,255,255,.95)' });
      lb.position.set((x + w) * S - lebar / 2 - 0.2, floorH(y + h - 4, x) + 0.85, (y + h) * S + 0.75);
      lb.material.depthTest = false; lb.renderOrder = 5; world.add(lb);
    });
  }

  // ════════════════════════════════════════════════════════
  // LANTAI 1: MUSHOLA, RUANG SANTAI (istirahat & game), OLAHRAGA  +  WARUNG TEGAL (di samping gedung)
  // ════════════════════════════════════════════════════════
  const LS = () => OF.lifeSpots || { mushola: [], santai: [], olahraga: [], warteg: [], tabelWarteg: [[1375, 955], [1475, 955], [1375, 1025], [1475, 1025]] };
  function sofa3(x, z, w, col, yaw = 0, parent = world) {                    // sofa: alas + sandaran + lengan; yaw 0 = menghadap kamera (selatan)
    const g = new THREE.Group(); g.position.set(x, 0, z); g.rotation.y = yaw; parent.add(g);
    B(g, w, 0.55, 1.3, col, 0, 0.45, 0, {}); B(g, w, 0.9, 0.3, hexOf(shade(col, -0.12)), 0, 1.0, -0.55, {});
    for (const sx of [-1, 1]) B(g, 0.3, 0.8, 1.3, hexOf(shade(col, -0.08)), sx * (w / 2 - 0.15), 0.7, 0, {});
    for (let i = 0; i < Math.max(1, Math.round(w / 1.6)); i++) B(g, w / Math.max(1, Math.round(w / 1.6)) - 0.12, 0.2, 1.0, hexOf(shade(col, 0.1)), -w / 2 + 0.3 + (i + 0.5) * ((w - 0.6) / Math.max(1, Math.round(w / 1.6))), 0.8, 0.05, { cast: false });
    return g;
  }
  function rak3(x, z, w, q, parent = world) {                                // rak buku kayu terbuka
    const BK = ['#b5533c', '#d9a441', '#3f6f8f', '#6b8e5a', '#7d5a8c', '#c9c2b2', '#a63d40', '#4a6572'];
    const g = new THREE.Group(); g.position.set(x, 0, z); parent.add(g);
    B(g, w, 3.2, 0.12, '#c9ab82', 0, 1.6, -0.4, {}); for (const sx of [-1, 1]) B(g, 0.14, 3.2, 0.95, '#c9ab82', sx * (w / 2 - 0.07), 1.6, 0, {});
    for (let k = 0; k < 5; k++) B(g, w, 0.1, 0.95, '#c9ab82', 0, 0.1 + k * 0.78, 0, {});
    for (let k = 0; k < 4; k++) { let bx = -w / 2 + 0.2; for (let m = 0; m < 12; m++) { const bw = 0.15 + ((m * 7 + q + k) % 4) * 0.06, bh = 0.5 + ((m * 5 + k * 2 + q) % 3) * 0.1; if (bx + bw > w / 2 - 0.2) break; B(g, bw, bh, 0.5, BK[(m + k * 3 + q) % BK.length], bx + bw / 2, 0.15 + k * 0.78 + bh / 2 + 0.04, 0, { cast: false }); bx += bw + 0.05; } }
    return g;
  }
  function papanTeks(w, h, tw, th, draw) { return canvasTex(tw, th, draw); }

  function buildMushola() {
    const wd = new THREE.Group(); wd.position.z = -200 * S; world.add(wd);                      // lantai 2 digeser 200 px ke utara (basis rancangan y=850)
    const L = LS(), X = 30, Y = 850;
    // karpet shaf (laki-laki hijau, perempuan biru-hijau) + sajadah tiap titik
    B(wd, 12.4, 0.07, 6.2, '#2c6b53', (40 + 122) * S + 0.1, 0.12, 1015 * S, { cast: false }); B(wd, 5.7, 0.07, 6.2, '#27606a', 352 * S, 0.12, 1015 * S, { cast: false });
    L.mushola.forEach((sp, i) => { const sy = sp.y + 200; B(wd, 1.3, 0.05, 0.95, i % 2 ? '#15803d' : '#166534', sp.x * S, 0.17, sy * S, { cast: false }); B(wd, 0.9, 0.055, 0.1, '#e5c76b', sp.x * S, 0.2, (sy - 6) * S, { cast: false }); });
    // tabir pemisah (kain) dengan pintu masuk di sisi utara
    B(wd, 0.08, 2.3, 6.5, '#c7ecda', 292 * S, 1.2, 1062 * S - 3.3, { cast: false }); B(wd, 0.14, 0.12, 6.5, '#8d8472', 292 * S, 2.4, 1062 * S - 3.3, { cast: false });
    // mihrab (relung berlengkung) + kaligrafi + lampu
    B(wd, 5.4, 2.2, 0.3, '#d9c9a3', 200 * S, 1.1, 1078 * S, {}); B(wd, 3.4, 1.7, 0.1, '#2b2417', 200 * S, 0.95, 1078 * S - 0.18, {});
    add(wd, new THREE.TorusGeometry(1.7, 0.12, 8, 28, Math.PI), '#d4af37', 200 * S, 1.75, 1078 * S - 0.2, { scale: [1, 0.6, 1] }); B(wd, 0.24, 1.7, 0.2, '#d4af37', 200 * S - 1.7, 0.95, 1078 * S - 0.2, {}); B(wd, 0.24, 1.7, 0.2, '#d4af37', 200 * S + 1.7, 0.95, 1078 * S - 0.2, {});
    const kal = canvasTex(256, 96, (x, w, h) => { x.clearRect(0, 0, w, h); x.fillStyle = '#e8cf7a'; x.font = `bold 70px ${FONT}`; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText('الله', w / 2, h / 2); });
    textPlane(2.4, 0.9, kal, wd, 200 * S, 1.2, 1078 * S - 0.25).rotation.y = Math.PI;
    Sp(wd, 0.22, '#fde68a', 200 * S, 2.5, 1078 * S - 0.7, { mo: { emissive: new THREE.Color(0xffd166) } });
    // tempat wudhu: dinding keramik, 4 kran + wastafel, bangku
    B(wd, 6.2, 0.1, 2.6, '#c5dde5', 102 * S, 0.12, 888 * S, { cast: false }); B(wd, 6.2, 1.8, 0.14, '#cfe0e6', 102 * S, 0.9, 861 * S, {});
    for (let i = 0; i < 4; i++) { const fx = (52 + i * 26) * S; B(wd, 0.7, 0.18, 0.55, '#e5e7eb', fx, 0.95, 868 * S, {}); C(wd, 0.05, 0.05, 0.5, '#9ca3af', fx, 1.45, 862 * S + 0.1, {}); B(wd, 0.08, 0.08, 0.3, '#9ca3af', fx, 1.68, 862 * S + 0.25, {}); B(wd, 0.5, 0.25, 0.5, '#e5e7eb', fx, 0.2, 888 * S, {}); }
    const wdh = canvasTex(512, 96, (x, w, h) => { x.fillStyle = '#17657d'; x.fillRect(0, 0, w, h); x.fillStyle = '#fff'; x.font = `bold 52px ${FONT}`; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText('TEMPAT WUDHU', w / 2, h / 2); });
    textPlane(3.4, 0.64, wdh, wd, 102 * S, 2.1, 861 * S + 0.1);
    // rak sandal + papan jadwal sholat (hidup)
    B(wd, 2.9, 1.2, 0.9, '#6b4a2b', 375 * S, 0.6, 872 * S, {}); for (let i = 0; i < 9; i++) B(wd, 0.22, 0.1, 0.4, ['#ef4444', '#3b82f6', '#fde68a', '#22c55e', '#f8fafc'][i % 5], (350 + i * 6) * S, 0.5 + (i % 2) * 0.55, 872 * S + 0.2, { cast: false });
    const jd = canvasTex(768, 400, (x, w, h) => {
      const J = window.ofJamSholat ? window.ofJamSholat() : []; const mk = (OF.life && OF.life.sekarang) || null;
      x.fillStyle = '#0b1c16'; x.fillRect(0, 0, w, h); x.fillStyle = '#16a34a'; x.fillRect(0, 0, w, 78); x.fillStyle = '#fff'; x.font = `bold 46px ${FONT}`; x.textBaseline = 'middle'; x.textAlign = 'left'; x.fillText('JADWAL SHOLAT · SUKABUMI', 24, 40);
      J.forEach(([n, t], i) => { const aktif = mk === n; x.fillStyle = aktif ? '#fde047' : '#e5e7eb'; x.font = `${aktif ? 'bold ' : ''}52px ${FONT}`; x.textAlign = 'left'; x.fillText((aktif ? '▶ ' : '') + n, 40, 124 + i * 54); x.textAlign = 'right'; x.fillText(t, w - 40, 124 + i * 54); });
    });
    B(wd, 5.6, 3.0, 0.14, '#1b2b24', 230 * S, 4.4, 862 * S, {}); textPlane(5.4, 2.8, jd, wd, 230 * S, 4.4, 862 * S + 0.1); dyn.push({ t: jd, every: 5 });
  }

  function buildSantai() {
    const wd = new THREE.Group(); wd.position.z = -200 * S; world.add(wd);                      // lantai 2 digeser 200 px ke utara (basis rancangan y=850)
    const L = LS();
    // karpet istirahat + area game gelap
    add(wd, new THREE.CylinderGeometry(1, 1, 0.05, 36), '#7c3aed', 540 * S, 0.14, 985 * S, { scale: [4.7, 1, 2.9], cast: false });
    B(wd, 8.4, 0.05, 6.4, '#1f2433', 749 * S, 0.14, 1005 * S, { cast: false });
    // kasur tidur siang + rak buku + sofa istirahat + sako + tikar
    B(wd, 2.8, 0.5, 2.0, '#e5e7eb', 482 * S, 0.4, 888 * S, {}); B(wd, 2.6, 0.18, 1.8, '#f1f5f9', 482 * S, 0.74, 888 * S, {}); B(wd, 0.9, 0.16, 0.6, '#ffffff', 470 * S, 0.9, 880 * S, {}); B(wd, 1.5, 0.2, 1.7, '#60a5fa', 495 * S, 0.88, 892 * S, {});
    rak3(599 * S, 868 * S, 3.9, 3);
    sofa3(507 * S, 1052 * S, 5.0, '#2563eb', Math.PI);
    [[482, 940, '#f97316'], [528, 958, '#14b8a6'], [578, 942, '#ec4899'], [612, 988, '#eab308']].forEach(([x, y, col]) => { Sp(wd, 0.8, col, x * S, 0.55, y * S, { scale: [1, 0.7, 1] }); Sp(wd, 0.5, hexOf(shade(col, 0.15)), x * S, 0.9, (y - 4) * S, { scale: [1, 0.5, 1], cast: false }); });
    B(wd, 1.7, 0.06, 1.0, '#f59e0b', 477 * S, 0.17, 1000 * S, { cast: false }); B(wd, 1.7, 0.06, 1.0, '#34d399', 509 * S, 0.17, 1014 * S, { cast: false });
    // TV besar + konsol + sofa game + arcade + pingpong
    B(wd, 6.5, 3.4, 0.2, '#0b0f1a', 749 * S, 3.0, 862 * S, {});
    const tv = canvasTex(512, 256, (x, w, h, now = 0) => { x.fillStyle = '#0b1b3a'; x.fillRect(0, 0, w, h); const fr = Math.floor(now * 3) % 4; for (let i = 0; i < 16; i++) for (let k = 0; k < 6; k++) { x.fillStyle = ['#22c55e', '#3b82f6', '#ef4444', '#facc15', '#a855f7'][(i + k * 2 + fr) % 5]; x.globalAlpha = ((i * 5 + k * 7 + fr) % 6) < 3 ? 0.9 : 0.25; x.fillRect(12 + i * 31, 12 + k * 38, 26, 30); } x.globalAlpha = 1; });
    textPlane(6.1, 3.0, tv, wd, 749 * S, 3.0, 862 * S + 0.12); dyn.push({ t: tv, every: 0.4, anim: true });
    B(wd, 1.1, 0.25, 0.7, '#111827', 733 * S, 1.0, 890 * S, {}); B(wd, 1.1, 0.25, 0.7, '#e5e7eb', 763 * S, 1.0, 890 * S, {}); B(wd, 6.5, 0.5, 0.9, '#6b4a2b', 749 * S, 0.5, 884 * S, {});
    sofa3(749 * S, 975 * S, 6.6, '#be123c', 0);
    for (const ax of [836, 852]) { B(wd, 1.2, 3.0, 1.0, ax === 836 ? '#1d4ed8' : '#b91c1c', ax * S - 0.6, 1.5, 905 * S, {}); const sc = canvasTex(96, 96, (x, w, h, now = 0) => { x.fillStyle = (Math.floor(now * 4) % 2) ? '#22d3ee' : '#0e7490'; x.fillRect(0, 0, w, h); x.fillStyle = '#facc15'; x.fillRect(10, 60, 76, 10); }); textPlane(0.9, 0.9, sc, wd, ax * S - 0.6, 2.3, 905 * S + 0.52); dyn.push({ t: sc, every: 0.3, anim: true }); }
    B(wd, 5.5, 0.15, 2.5, '#16a34a', 749 * S, 1.45, 1030 * S, {}); B(wd, 5.6, 0.04, 2.6, '#e5e7eb', 749 * S, 1.38, 1030 * S, { cast: false }); B(wd, 0.05, 0.45, 2.5, '#f8fafc', 749 * S, 1.72, 1030 * S, { cast: false });
    for (const sx of [-1, 1]) for (const sz of [-1, 1]) B(wd, 0.15, 1.4, 0.15, '#374151', 749 * S + sx * 2.5, 0.7, 1030 * S + sz * 1.0, {});
    OF._bola = Sp(wd, 0.1, '#ffffff', 749 * S, 1.65, 1030 * S, { cast: false });
    const lab = canvasTex(512, 96, (x, w, h) => { x.fillStyle = 'rgba(30,24,56,.85)'; x.fillRect(0, 0, w, h); x.fillStyle = '#fff'; x.font = `bold 46px ${FONT}`; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText('RUANG SANTAI', w / 2, h / 2); });
    textPlane(4.4, 0.8, lab, wd, 640 * S, 3.4, 851 * S + 0.05);
  }

  function buildOlahraga() {
    const wd = new THREE.Group(); wd.position.z = -200 * S; world.add(wd);                      // lantai 2 digeser 200 px ke utara (basis rancangan y=850)
    const L = LS(); OF._belts = [];
    B(wd, 18.8, 0.05, 11.2, '#2a3340', 1060 * S, 0.13, 965 * S, { cast: false });
    // cermin dinding + treadmill (belt bergerak saat dipakai)
    B(wd, 6.5, 2.2, 0.08, '#cfe8f3', 955 * S, 2.1, 859 * S, { mo: { metalness: 0.5, roughness: 0.15 } });
    L.olahraga.filter((s) => s.pose === 'run').forEach((sp, i) => {
      const x = sp.x * S, z = 902 * S; B(wd, 1.8, 0.45, 3.1, '#111827', x, 0.4, z, {}); B(wd, 1.5, 0.06, 2.7, '#1f2937', x, 0.66, z, {});
      for (let k = 0; k < 6; k++) { const bm = B(wd, 1.5, 0.02, 0.1, '#374151', x, 0.7, z - 1.2 + k * 0.48, { cast: false }); OF._belts.push({ m: bm, sp, base: z - 1.2, k }); }
      for (const sx of [-1, 1]) B(wd, 0.1, 1.5, 0.1, '#6b7280', x + sx * 0.8, 1.2, z - 1.3, {}); B(wd, 1.8, 0.7, 0.3, '#1f2937', x, 2.0, z - 1.35, {}); B(wd, 1.2, 0.35, 0.05, '#22d3ee', x, 2.05, z - 1.18, { cast: false, mo: { emissive: new THREE.Color(0x0e7490) } });
    });
    // rak dumbbell + bench press + samsak + matras yoga + dispenser
    B(wd, 4.5, 1.2, 0.8, '#374151', 1115 * S, 0.6, 868 * S, {}); for (let i = 0; i < 6; i++) { const c0 = ['#ef4444', '#f59e0b', '#22c55e', '#3b82f6', '#a855f7', '#e5e7eb'][i]; add(wd, new THREE.CylinderGeometry(0.14, 0.14, 0.7, 10), c0, (1074 + i * 14) * S, 1.45, 868 * S, { rot: [0, 0, Math.PI / 2], cast: false }); }
    B(wd, 3.3, 0.5, 0.85, '#7f1d1d', 1121 * S, 0.65, 953 * S, {}); for (const sx of [-1, 1]) { B(wd, 0.14, 1.5, 0.14, '#6b7280', 1121 * S + sx * 1.2, 0.95, 953 * S - 0.4, {}); }
    add(wd, new THREE.CylinderGeometry(0.1, 0.1, 3.4, 10), '#9ca3af', 1121 * S, 1.9, 953 * S - 0.4, { rot: [0, 0, Math.PI / 2] }); for (const sx of [-1, 1]) add(wd, new THREE.CylinderGeometry(0.4, 0.4, 0.22, 16), '#1f2937', 1121 * S + sx * 1.55, 1.9, 953 * S - 0.4, { rot: [0, 0, Math.PI / 2] });
    const bag = new THREE.Group(); bag.position.set(1196 * S, 0, 868 * S); wd.add(bag); C(bag, 0.03, 0.03, 1.6, '#9ca3af', 0, 3.4, 0, {}); const bg = new THREE.Group(); bg.position.set(0, 2.6, 0); bag.add(bg); C(bg, 0.45, 0.4, 1.8, '#dc2626', 0, -0.9, 0, {}); bg.userData.samsak = true; OF._samsak = bg;
    [[910, '#ec4899'], [955, '#22c55e'], [1000, '#3b82f6']].forEach(([x, col]) => B(wd, 1.5, 0.06, 2.0, col, x * S, 0.17, 1022 * S, { cast: false }));
    B(wd, 0.7, 1.4, 0.7, '#cbd5e1', 1166 * S, 0.7, 1032 * S, {}); C(wd, 0.3, 0.3, 0.6, '#7dd3fc', 1166 * S, 1.7, 1032 * S, { cast: false });
    const lab = canvasTex(512, 96, (x, w, h) => { x.fillStyle = 'rgba(8,60,80,.9)'; x.fillRect(0, 0, w, h); x.fillStyle = '#fff'; x.font = `bold 46px ${FONT}`; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText('RUANG OLAHRAGA', w / 2, h / 2); });
    textPlane(4.4, 0.8, lab, wd, 1085 * S, 3.4, 851 * S + 0.05);
  }

  function buildWarteg() {
    const L = LS(), X = 1300, Y = 850;
    // paving halaman + dinding toko + tenda belang
    B(world, 13.4, 0.08, 11.8, '#6c7078', (X + 130) * S, 0.12, (Y + 115) * S, { cast: false });
    B(world, 13.2, 3.6, 0.35, '#c9a36b', (X + 130) * S, 1.8, (Y + 4) * S, {}); B(world, 13.4, 0.2, 0.5, '#7a5a35', (X + 130) * S, 3.62, (Y + 4) * S, {});
    for (let i = 0; i < 13; i++) { const aw = B(world, 1.0, 0.12, 2.0, i % 2 ? '#f8fafc' : '#dc2626', (X + 10 + i * 20) * S, 3.55 - 0.18, (Y + 15) * S, { rot: [0.32, 0, 0] }); aw.castShadow = true; }
    for (const px of [X + 8, X + 252]) C(world, 0.08, 0.08, 3.5, '#4b5563', px * S, 1.75, (Y + 28) * S, {});
    const sign = canvasTex(768, 140, (x, w, h) => { x.fillStyle = '#7c2d12'; x.fillRect(0, 0, w, h); x.strokeStyle = '#fde68a'; x.lineWidth = 8; x.strokeRect(10, 10, w - 20, h - 20); x.fillStyle = '#fde68a'; x.font = `bold 76px ${FONT}`; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText('WARTEG BU TINI', w / 2, h / 2 + 4); });
    B(world, 6.2, 1.2, 0.2, '#7c2d12', (X + 130) * S, 4.35, (Y + 6) * S, {}); textPlane(6.0, 1.1, sign, world, (X + 130) * S, 4.35, (Y + 6) * S + 0.12);
    // pintu rolling (tertutup di luar jam buka 08.00-20.00) + papan BUKA/TUTUP
    { const sh = new THREE.Group(); sh.position.set((X + 106) * S, 0, (Y + 69) * S + 1.15); world.add(sh);
      B(sh, 10.4, 3.1, 0.14, '#9aa3ad', 0, 1.6, 0, {}); for (let k = 0; k < 12; k++) B(sh, 10.4, 0.05, 0.18, '#6b7280', 0, 0.2 + k * 0.25, 0, { cast: false }); B(sh, 10.6, 0.16, 0.22, '#4b5563', 0, 3.2, 0, {}); B(sh, 0.4, 0.5, 0.2, '#374151', 0, 0.3, 0.1, {});
      sh.visible = false; OF._wartegShutter = sh; }
    const bukaTex = canvasTex(256, 112, (x, w, h) => { const b = OF.wartegBuka !== false; x.fillStyle = b ? '#166534' : '#991b1b'; x.fillRect(0, 0, w, h); x.strokeStyle = '#fff'; x.lineWidth = 6; x.strokeRect(6, 6, w - 12, h - 12); x.fillStyle = '#fff'; x.textAlign = 'center'; x.textBaseline = 'middle';
      x.font = `bold 46px ${FONT}`; x.fillText(b ? 'BUKA' : 'TUTUP', w / 2, 38); x.font = `bold 24px ${FONT}`; x.fillText('08.00 - 20.00', w / 2, 82); });
    B(world, 2.2, 1.0, 0.12, '#3b2a1c', (X + 240) * S, 2.6, (Y + 76) * S + 0.2, {}); textPlane(2.0, 0.9, bukaTex, world, (X + 240) * S, 2.6, (Y + 76) * S + 0.28); dyn.push({ t: bukaTex, every: 3, key: () => (OF.wartegBuka !== false ? 1 : 0) });
    // etalase kaca + lauk + penanak nasi + peti teh botol + toples kerupuk
    B(world, 9.8, 1.2, 1.7, '#92400e', (X + 106) * S, 0.6, (Y + 69) * S, {}); B(world, 9.8, 0.1, 1.9, '#b45309', (X + 106) * S, 1.25, (Y + 69) * S, {});
    B(world, 9.4, 1.1, 1.3, '#cfe8f3', (X + 106) * S, 1.85, (Y + 66) * S, { mo: { transparent: true, opacity: 0.32, roughness: 0.1 }, cast: false });
    ['#f97316', '#84cc16', '#facc15', '#ef4444', '#a16207', '#22c55e', '#fb923c', '#e5e7eb', '#78350f'].forEach((col, i) => { C(world, 0.34, 0.34, 0.16, col, (X + 24 + i * 20) * S, 1.45, (Y + 66) * S, { cast: false }); C(world, 0.4, 0.4, 0.04, '#e5e7eb', (X + 24 + i * 20) * S, 1.33, (Y + 66) * S, { cast: false }); });
    B(world, 1.0, 1.3, 0.9, '#d1d5db', (X + 218) * S, 0.65, (Y + 55) * S, {}); C(world, 0.5, 0.5, 0.5, '#f1f5f9', (X + 218) * S, 1.6, (Y + 55) * S, {}); B(world, 1.0, 1.0, 0.8, '#7c2d12', (X + 242) * S, 0.5, (Y + 58) * S, {}); C(world, 0.35, 0.35, 0.8, '#fbbf24', (X + 224) * S, 0.5, (Y + 82) * S, {});
    // meja makan: taplak kotak-kotak + bangku
    const cek = canvasTex(128, 64, (x, w, h) => { x.fillStyle = '#f8fafc'; x.fillRect(0, 0, w, h); x.fillStyle = '#dc2626'; for (let i = 0; i < 8; i++) for (let k = 0; k < 4; k++) if ((i + k) % 2) x.fillRect(i * 16, k * 16, 16, 16); });
    L.tabelWarteg.forEach(([tx, ty]) => {
      add(world, new THREE.BoxGeometry(3.5, 0.12, 1.45), '#fff', tx * S, 1.3, ty * S, { material: new THREE.MeshStandardMaterial({ map: cek.tex, roughness: 0.9 }) });
      for (const sx of [-1, 1]) for (const sz of [-1, 1]) B(world, 0.1, 1.25, 0.1, '#6b7280', tx * S + sx * 1.6, 0.65, ty * S + sz * 0.6, {});
      for (const sz of [-1, 1]) { B(world, 3.6, 0.1, 0.5, '#9ca3af', tx * S, 0.85, ty * S + sz * 1.3, {}); for (const sx of [-1, 1]) B(world, 0.1, 0.8, 0.1, '#6b7280', tx * S + sx * 1.6, 0.4, ty * S + sz * 1.3, {}); }
      C(world, 0.14, 0.14, 0.3, '#bae6fd', tx * S - 0.2, 1.5, ty * S, { cast: false });
    });
    // piring tersaji (muncul saat pelayan sudah mengantar)
    OF._piringWarteg = L.warteg.map((sp) => { const g = new THREE.Group(); const dz = sp.face === 0 ? 0.62 : -0.62; g.position.set(sp.x * S, 1.4, sp.y * S + dz); C(g, 0.34, 0.34, 0.04, '#f8fafc', 0, 0, 0, { cast: false }); C(g, 0.2, 0.2, 0.1, '#fde68a', 0, 0.07, 0, { cast: false }); C(g, 0.1, 0.1, 0.12, '#92400e', 0.16, 0.07, 0.1, { cast: false }); g.visible = false; world.add(g); return { sp, g }; });
    const menu = canvasTex(384, 256, (x, w, h) => { x.fillStyle = '#14281f'; x.fillRect(0, 0, w, h); x.strokeStyle = '#a16207'; x.lineWidth = 8; x.strokeRect(6, 6, w - 12, h - 12); x.fillStyle = '#fde68a'; x.font = `bold 38px ${FONT}`; x.textAlign = 'center'; x.fillText('MENU HARI INI', w / 2, 52); x.font = `28px ${FONT}`; x.fillStyle = '#d1fae5'; x.textAlign = 'left';
      ['Nasi Rp 5.000', 'Ayam goreng Rp 10.000', 'Telur balado Rp 6.000', 'Tempe orek Rp 4.000', 'Es teh Rp 3.000'].forEach((t, i) => x.fillText(t, 26, 102 + i * 34)); });
    B(world, 3.2, 2.2, 0.12, '#3b2a1c', (X + 24) * S, 2.0, (Y + 108) * S - 0.3, { rot: [0, 0.5, 0] }); const mp = textPlane(3.0, 2.0, menu, world, (X + 24) * S, 2.0, (Y + 108) * S - 0.2); mp.rotation.y = 0.5;   // digeser ke selatan: tidak menempel etalase
  }

  function buildMeeting() {
    const X = 440, Y = 372, W = 400, Hh = 230, cx = (X + W / 2) * S, cz = (Y + Hh / 2) * S;
    const wt = woodTex(); wt.repeat.set(5, 3);
    add(world, new THREE.PlaneGeometry(W * S - 0.3, Hh * S - 0.3), '#fff', cx, 0.1, cz, { rot: [-Math.PI / 2, 0, 0], material: new THREE.MeshToonMaterial({ map: wt, gradientMap: grad }), cast: false });
    B(world, 14.4, 0.08, 7.6, '#4c3a86', 640 * S, 0.16, 495 * S, { cast: false }); B(world, 13.6, 0.1, 6.8, '#6a55b4', 640 * S, 0.17, 495 * S, { cast: false });
    // meja oval
    const tg = new THREE.CylinderGeometry(1, 1, 0.3, 40);
    add(world, tg, '#c98d52', 640 * S, 1.45, 490 * S, { scale: [5.9, 1, 2.1], outline: 0.012 });
    add(world, new THREE.CylinderGeometry(1, 1, 0.12, 40), '#e3b17a', 640 * S, 1.64, 490 * S, { scale: [5.6, 1, 1.9], cast: false });
    C(world, 0.7, 1.0, 1.3, '#8a5a2e', 640 * S, 0.7, 490 * S, {});
    [[585, 482], [620, 470], [670, 468], [700, 484], [690, 505], [600, 505]].forEach(([x, y], i) => { B(world, 0.7, 0.04, 0.5, '#cfd6e6', x * S, 1.72, y * S, { cast: false }); B(world, 0.6, 0.26, 0.04, '#22c55e', x * S, 1.9, (y - 4) * S, { rot: [-0.3, 0, 0], mo: { emissive: new THREE.Color(0x0a4a28) }, cast: false }); });
    Sp(world, 0.25, '#22d3ee', 640 * S, 1.8, 488 * S, { scale: [1, 0.5, 1], mo: { emissive: new THREE.Color(0x0e7490) } });
    // kursi tiap agen
    OF.agents.forEach((a) => {
      const g = new THREE.Group(); g.position.set(a.seat[0] * S, 0, a.seat[1] * S); g.rotation.y = Math.atan2(640 - a.seat[0], 490 - a.seat[1]); world.add(g);
      C(g, 0.55, 0.55, 0.16, a.color, 0, 0.34, 0, { outline: 0.06 }); B(g, 0.9, 0.7, 0.12, hexOf(shade(a.color, -0.15)), 0, 0.8, -0.5, { outline: 0.05 }); C(g, 0.06, 0.06, 0.3, '#555', 0, 0.12, 0);
    });
    // layar proyektor + papan tulis (berdiri)
    const pj = canvasTex(512, 220, (x, w, hh) => {
      const rp = OF.rapat && performance.now() / 1000 < OF.rapat.until, live = !!OF.live || rp;
      x.fillStyle = live ? '#12304f' : '#0f1a2e'; x.fillRect(0, 0, w, hh); x.font = `bold 34px ${FONT}`; x.fillStyle = live ? '#67e8f9' : '#64748b';
      const fase = String(OF.liveFase || '').replace('_', ' ').toUpperCase();
      x.fillText(rp ? ('RAPAT ' + String(OF.rapat.jenis || '').replace('besar_', 'BESAR ').toUpperCase()).slice(0, 22) : (live ? ('SIDANG: ' + (fase || '…')).slice(0, 22) : 'RAPAT KOSONG'), 22, 56);
      const m = OF.mem && OF.mem.ringkas, cp = OF.chart && OF.chart.pair, cd = cp && OF.chart.data[cp];
      x.font = `28px ${FONT}`; x.fillStyle = live ? '#a5f3fc' : '#475569'; x.fillText(cd ? cp : (m ? (m.total + ' keputusan · ' + m.pair_unik + ' pair') : '—'), 22, 100);
      if (cd && cd.length) { const cl = cd.map((k) => k[4]), mn = Math.min(...cl), mx = Math.max(...cl), up = cl[cl.length - 1] >= cl[0]; x.strokeStyle = up ? '#4ade80' : '#f87171'; x.lineWidth = 4; x.beginPath(); cl.forEach((v, i) => { const px = 22 + i * (w - 44) / (cl.length - 1), py = hh - 26 - ((v - mn) / ((mx - mn) || 1)) * 80; i ? x.lineTo(px, py) : x.moveTo(px, py); }); x.stroke(); }
    });
    B(world, 8.4, 3.4, 0.2, '#e5e7eb', 600 * S, 2.6, 390 * S, { outline: 0.01 }); textPlane(7.8, 3.0, pj, world, 600 * S, 2.6, 390 * S + 0.12);
    for (const sx of [-3.6, 3.6]) C(world, 0.08, 0.08, 1.4, '#9ca3af', 600 * S + sx, 0.7, 390 * S, {});
    dyn.push({ t: pj, every: 0.5 });
    const wb = canvasTex(256, 160, (x, w, hh) => { x.fillStyle = '#fafafa'; x.fillRect(0, 0, w, hh); const live = !!OF.live; [['#22c55e', .5], ['#3b82f6', .8], ['#ef4444', .35], ['#f59e0b', .65], ['#8b5cf6', .9], ['#14b8a6', .55]].forEach(([c, v], i) => { const b = Math.max(10, (v + Math.sin(performance.now() / 1000 * (live ? 2 : .6) + i) * .08) * 110); x.fillStyle = c; x.fillRect(20 + i * 38, hh - 20 - b, 26, b); }); x.fillStyle = '#111'; x.fillRect(14, hh - 20, w - 28, 3); });
    B(world, 4.2, 2.6, 0.18, '#cbd5e1', 795 * S, 2.4, 392 * S, { outline: 0.01 }); textPlane(3.9, 2.35, wb, world, 795 * S, 2.4, 392 * S + 0.11); dyn.push({ t: wb, every: 0.4 });
    for (const lx of [560, 640, 720]) { C(world, 0.02, 0.02, 2.0, '#94a3b8', lx * S, 6.0, 420 * S, {}); add(world, new THREE.ConeGeometry(0.7, 0.55, 14, 1, true), '#fde68a', lx * S, 5.0, 420 * S, { mo: { side: THREE.DoubleSide, emissive: new THREE.Color(0x9a7b1a) }, cast: false }); }
    dyn.push({ every: 0.5, t: null, lamp: true });
  }

  function buildPantry() {
    const X = 870, Y = 930, W = 380, Hh = 150, cx = (X + W / 2) * S, cz = (Y + Hh / 2) * S;
    const tt = tileTex('#e7e2f5', '#d5cdef'); tt.repeat.set(W / 20 / 2, Hh / 20 / 2);
    add(world, new THREE.PlaneGeometry(W * S - 0.3, Hh * S - 0.3), '#fff', cx, 0.1, cz, { rot: [-Math.PI / 2, 0, 0], material: new THREE.MeshToonMaterial({ map: tt, gradientMap: grad }), cast: false });
    // counter, mesin kopi, microwave, wastafel
    B(world, 11.8, 1.5, 1.3, '#f6e7d0', (X + 126) * S, 0.8, (Y + 42) * S, { outline: 0.02 }); B(world, 11.9, 0.16, 1.4, '#c98d52', (X + 126) * S, 1.6, (Y + 42) * S, {});
    B(world, 1.0, 1.2, 0.8, '#3b2f63', (X + 34) * S, 2.3, (Y + 36) * S, { outline: 0.03 }); B(world, 0.5, 0.2, 0.05, '#ef4444', (X + 34) * S, 2.5, (Y + 36) * S + 0.42, { cast: false });
    B(world, 1.5, 0.9, 1.0, '#cbd5e1', (X + 93) * S, 2.05, (Y + 36) * S, { outline: 0.03 }); B(world, 0.9, 0.6, 0.04, '#111827', (X + 91) * S, 2.05, (Y + 36) * S + 0.52, { cast: false });
    Sp(world, 0.26, '#ef4444', (X + 140) * S, 1.95, (Y + 36) * S, { outline: 0.05 }); Sp(world, 0.26, '#facc15', (X + 148) * S, 1.95, (Y + 36) * S, { outline: 0.05 });
    B(world, 1.7, 0.1, 0.8, '#94a3b8', (X + 193) * S, 1.72, (Y + 38) * S, {}); C(world, 0.05, 0.05, 0.6, '#94a3b8', (X + 193) * S, 2.0, (Y + 33) * S, {});
    for (let i = 0; i < 7; i++) C(world, 0.2, 0.17, 0.34, ['#ef4444', '#3b82f6', '#22c55e', '#f59e0b', '#a78bfa', '#14b8a6', '#ec4899'][i], (X + 24 + i * 20) * S, 3.9, (Y + 18) * S, { outline: 0.06 });
    B(world, 8.2, 0.12, 0.7, '#c98d52', (X + 82) * S, 3.6, (Y + 18) * S, {});
    // kulkas, mesin minuman, dispenser, papan menu
    B(world, 1.5, 3.4, 1.3, '#e5e7eb', (X + 262) * S, 1.7, (Y + 32) * S, { outline: 0.02 }); B(world, 0.08, 0.7, 0.06, '#6b7280', (X + 268) * S, 2.2, (Y + 32) * S + 0.68, {});
    const vend = canvasTex(160, 240, (x, w, hh) => { x.fillStyle = '#0f172a'; x.fillRect(0, 0, w, hh); for (let r = 0; r < 4; r++) for (let q = 0; q < 3; q++) { x.fillStyle = ['#ef4444', '#f59e0b', '#22c55e', '#3b82f6', '#a78bfa', '#ec4899'][(r * 3 + q) % 6]; x.beginPath(); x.roundRect(14 + q * 46, 16 + r * 44, 32, 32, 8); x.fill(); } x.fillStyle = OF.live ? '#22d3ee' : '#334155'; x.fillRect(w - 18, 20, 8, 80); });
    B(world, 2.0, 3.4, 1.3, '#312e81', (X + 303) * S, 1.7, (Y + 34) * S, { outline: 0.02 }); textPlane(1.7, 2.5, vend, world, (X + 302) * S, 2.0, (Y + 34) * S + 0.67); dyn.push({ t: vend, every: 2 });
    C(world, 0.45, 0.5, 1.5, '#f1f5f9', (X + 337) * S, 0.8, (Y + 44) * S, { outline: 0.04 }); C(world, 0.38, 0.38, 0.9, '#7dd3fc', (X + 337) * S, 2.15, (Y + 44) * S, { mo: { transparent: true, opacity: 0.8 } });
    const mn = canvasTex(180, 130, (x, w, hh) => { x.fillStyle = '#14281f'; x.fillRect(0, 0, w, hh); x.strokeStyle = '#a16207'; x.lineWidth = 8; x.strokeRect(4, 4, w - 8, hh - 8); x.fillStyle = '#d1fae5'; x.font = `bold 26px ${FONT}`; x.fillText('MENU', 50, 40); x.font = `18px ${FONT}`; x.fillText('☕ kopi    ✓', 20, 70); x.fillText('🍪 kue     ✓', 20, 96); });
    textPlane(2.6, 1.9, mn, world, (X + 363) * S, 3.4, (Y + 19) * S);
    // meja bundar + bangku (tempat duduk)
    [55, 160].forEach((tx, i) => { C(world, 1.2, 1.2, 0.16, i ? '#e9a089' : '#7ec8d8', (X + tx) * S, 1.1, (Y + 100) * S, { outline: 0.03 }); C(world, 0.15, 0.3, 1.0, '#8a5a2e', (X + tx) * S, 0.55, (Y + 100) * S, {}); C(world, 0.2, 0.2, 0.1, '#ffffff', (X + tx - 8) * S, 1.24, (Y + 100) * S, {}); });
    H.spots.filter((s) => s.sit && s.x < 870 + 240).forEach((s) => { C(world, 0.5, 0.45, 0.2, '#8a6a44', s.x * S, 0.32, s.y * S, { outline: 0.05 }); C(world, 0.07, 0.07, 0.25, '#555', s.x * S, 0.12, s.y * S, {}); });
    // sofa + meja kopi + lampu lantai
    const sfx = (X + 310) * S, sfz = (Y + 98) * S;
    B(world, 5.6, 0.7, 1.6, '#e11d48', sfx, 0.5, sfz, { outline: 0.02 }); B(world, 5.6, 1.4, 0.5, '#be123c', sfx, 1.2, sfz - 0.7, { outline: 0.02 });
    for (const sx of [-2.9, 2.9]) B(world, 0.4, 1.1, 1.7, '#9f1239', sfx + sx, 0.75, sfz, { outline: 0.02 });
    for (let i = 0; i < 4; i++) B(world, 1.2, 0.2, 1.2, '#fb7185', sfx - 2.0 + i * 1.33, 0.95, sfz + 0.05, {});
    B(world, 2.5, 0.12, 0.8, '#c98d52', (X + 317) * S, 0.7, (Y + 127) * S, {}); for (const sx of [-1, 1]) B(world, 0.1, 0.6, 0.1, '#8a5a2e', (X + 317) * S + sx * 1.1, 0.35, (Y + 127) * S, {});
    C(world, 0.04, 0.04, 2.6, '#94a3b8', (X + 223) * S, 1.5, (Y + 128) * S, {}); add(world, new THREE.ConeGeometry(0.5, 0.5, 12, 1, true), '#fde047', (X + 223) * S, 3.0, (Y + 128) * S, { mo: { side: THREE.DoubleSide, emissive: new THREE.Color(0x8a6d00) }, cast: false });
    const lb = label('PANTRY', { size: 40, scale: 5, w: 512, h: 80, color: '#b45309', bg: 'rgba(255,255,255,.92)' }); lb.position.set((X + 320) * S, 0.9, (Y + 142) * S); world.add(lb);
  }

  function buildLobby() {
    const X = 470, Y = 930, W = 380, Hh = 150, cx = (X + W / 2) * S;
    const tt = tileTex('#f6f2fc', '#e6e0f4'); tt.repeat.set(W / 20 / 2, Hh / 20 / 2);
    add(world, new THREE.PlaneGeometry(W * S - 0.3, Hh * S - 0.3), '#fff', cx, 0.1, (Y + 75) * S, { rot: [-Math.PI / 2, 0, 0], material: new THREE.MeshToonMaterial({ map: tt, gradientMap: grad }), cast: false });
    // karpet merah-ungu dari pintu ke resepsionis
    B(world, 5.2, 0.06, 6.2, '#7c3aed', cx, 0.16, (Y + 100) * S, { cast: false }); B(world, 4.7, 0.07, 5.7, '#a78bfa', cx, 0.17, (Y + 100) * S, { cast: false });
    // layar sambutan di dinding belakang
    const wl = canvasTex(1024, 300, (x, w, hh) => {
      const g = x.createLinearGradient(0, 0, w, hh); g.addColorStop(0, '#312e81'); g.addColorStop(1, '#6d28d9'); x.fillStyle = g; x.fillRect(0, 0, w, hh);
      x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillStyle = '#fde68a'; x.font = `bold 62px ${FONT}`; x.fillText('SELAMAT DATANG', w / 2, 70);
      x.fillStyle = '#fff'; x.font = `bold 44px ${FONT}`; x.fillText('Jarvis Trading Company', w / 2, 140);
      const m = OF.mem && OF.mem.ringkas, F = OF.fungsi || {};
      x.fillStyle = '#c4b5fd'; x.font = `32px ${FONT}`;
      x.fillText(m ? `${m.total} keputusan tercatat · ${m.siklus} siklus · ${m.pair_unik} pair` : 'tim LLM siap bekerja', w / 2, 205);
      x.fillText(`posisi ditinjau: ${(F.hold || []).length} · entry/veto terakhir: ${(F.entry || []).filter((q) => q.aksi !== 'SKIP').length}`, w / 2, 250);
    });
    B(world, 12.4, 3.6, 0.22, '#e5e7eb', cx, 3.2, (Y + 10) * S, { outline: 0.01 }); textPlane(11.8, 3.4, wl, world, cx, 3.2, (Y + 10) * S + 0.16); dyn.push({ t: wl, every: 3 });
    // meja resepsionis
    const rx = (X + 105) * S, rz = (Y + 66) * S;
    B(world, 7.4, 1.5, 1.7, '#6d28d9', rx, 0.8, rz, { outline: 0.02 }); B(world, 7.6, 0.16, 1.9, '#f1e4cf', rx, 1.62, rz, {});
    const emb = canvasTex(256, 96, (x, w, hh) => { x.fillStyle = '#4c1d95'; x.fillRect(0, 0, w, hh); x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillStyle = '#fde68a'; x.font = `bold 44px ${FONT}`; x.fillText('JARVIS', w / 2, 36); x.fillStyle = '#fff'; x.font = `bold 24px ${FONT}`; x.fillText('TRADING CO.', w / 2, 72); });
    textPlane(3.2, 1.2, emb, world, rx, 0.85, rz + 0.9);
    C(world, 0.2, 0.26, 0.14, '#facc15', rx - 2.6, 1.78, rz + 0.3, { outline: 0.05 }); Sp(world, 0.1, '#facc15', rx - 2.6, 1.9, rz + 0.3, {});            // bel meja
    B(world, 1.2, 0.07, 0.8, '#d1d5db', rx + 1.5, 1.74, rz, {}); B(world, 1.2, 0.8, 0.05, '#1f2937', rx + 1.5, 2.15, rz - 0.35, { rot: [-0.25, 0, 0] });
    C(world, 0.2, 0.15, 0.3, '#c2724a', rx + 3.0, 1.85, rz + 0.1, {}); Sp(world, 0.3, '#34d399', rx + 3.0, 2.25, rz + 0.1, { outline: 0.05 });
    // area tunggu: sofa + meja kopi + kursi
    const sx0 = (X + 290) * S, sz0 = (Y + 100) * S;
    B(world, 5.6, 0.7, 1.6, '#0ea5e9', sx0, 0.5, sz0, { outline: 0.02 }); B(world, 5.6, 1.4, 0.5, '#0284c7', sx0, 1.2, sz0 - 0.7, { outline: 0.02 });
    for (const dx of [-2.9, 2.9]) B(world, 0.4, 1.1, 1.7, '#0369a1', sx0 + dx, 0.75, sz0, { outline: 0.02 });
    for (let i = 0; i < 4; i++) B(world, 1.2, 0.2, 1.2, '#38bdf8', sx0 - 2.0 + i * 1.33, 0.95, sz0 + 0.05, {});
    C(world, 1.0, 1.0, 0.12, '#c98d52', sx0, 0.62, sz0 + 2.0, { outline: 0.03 }); C(world, 0.12, 0.2, 0.55, '#8a5a2e', sx0, 0.3, sz0 + 2.0, {});
    B(world, 0.6, 0.05, 0.45, '#f8fafc', sx0 - 0.2, 0.7, sz0 + 2.0, { rot: [0, 0.3, 0] }); B(world, 0.5, 0.05, 0.4, '#fca5a5', sx0 + 0.3, 0.72, sz0 + 1.9, { rot: [0, -0.4, 0] });
    // pintu masuk kaca di tepi depan + keset
    const dz = (Y + Hh - 4) * S;
    for (const dx of [-3.2, 3.2]) B(world, 0.3, 4.2, 0.3, '#7c6bc4', cx + dx, 2.1, dz, { outline: 0.02 }); B(world, 6.9, 0.35, 0.3, '#7c6bc4', cx, 4.25, dz, { outline: 0.02 });
    const pane = (sx, hx) => { const g = new THREE.Group(); g.position.set(cx + sx, 2.1, dz); world.add(g); B(g, 3.0, 4.0, 0.06, '#a5f3fc', 0, 0, 0, { cast: false, mo: { transparent: true, opacity: 0.35 } }); B(g, 0.06, 0.9, 0.08, '#e5e7eb', hx, -0.1, 0.1, { cast: false }); return g; };   // pintu geser: terbuka bila karyawan keluar/masuk
    OF._pintu3 = { kiri: pane(-1.5, 1.2), kanan: pane(1.5, -1.2), x0: cx };
    B(world, 3.6, 0.05, 1.3, '#4c1d95', cx, 0.15, dz - 0.9, { cast: false });
    // tanaman + lampu gantung
    [[X + 18, Y + 130], [X + W - 18, Y + 60], [X + 235, Y + 135]].forEach(([px, pz]) => { C(world, 0.5, 0.4, 0.5, '#c2724a', px * S, 0.35, pz * S, { outline: 0.05 }); C(world, 0.12, 0.12, 0.8, '#7c4a2a', px * S, 0.9, pz * S, {}); [[0, 1.6, 0, 0.95], [-0.5, 1.3, 0.2, 0.7], [0.5, 1.4, -0.1, 0.7]].forEach(([tx, ty, tz, tr]) => Sp(world, tr, '#4ade80', px * S + tx, ty, pz * S + tz, { outline: 0.05 })); });
    for (const lx of [X + 105, X + 290]) { C(world, 0.02, 0.02, 2.0, '#94a3b8', lx * S, 6.0, (Y + 80) * S, {}); add(world, new THREE.ConeGeometry(0.7, 0.55, 14, 1, true), '#fde68a', lx * S, 5.0, (Y + 80) * S, { mo: { side: THREE.DoubleSide, emissive: new THREE.Color(0x9a7b1a) }, cast: false }); }
  }

  // ── 11 Okt 2026: isi ruang yang kosong sesuai tugas tiap divisi (lantai 4: riset, penantang & risk, panel posisi; lantai 3: keuangan, kantor Ketua) ──
  function buildIsiRuang() {
    const Y0 = 0.08;
    const kursi = (x, z, yaw, col = '#52606d') => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); g.rotation.y = yaw; world.add(g);
      B(g, 0.7, 0.12, 0.7, col, 0, 0.55, 0, {}); B(g, 0.7, 0.75, 0.1, col, 0, 0.95, -0.3, {}); C(g, 0.06, 0.06, 0.55, '#2b3036', 0, 0.28, 0, { cast: false }); B(g, 0.6, 0.06, 0.6, '#2b3036', 0, 0.05, 0, { cast: false }); return g; };
    const tanam = (x, z, big = 1) => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); world.add(g);
      C(g, 0.5 * big, 0.38 * big, 0.7 * big, '#e8e3d9', 0, 0.35 * big, 0, {});
      for (let k = 0; k < 6; k++) { const an = k / 6 * Math.PI * 2, rr = 0.3 * big, hh = (1.0 + (k % 3) * 0.3) * big; C(g, 0.03, 0.04, hh, '#5d7a3e', Math.cos(an) * rr * 0.4, 0.7 * big + hh / 2, Math.sin(an) * rr * 0.4, { cast: false }); Sp(g, 0.38 * big, k % 2 ? '#4f8a3f' : '#5e9a48', Math.cos(an) * rr, 0.75 * big + hh, Math.sin(an) * rr, { scale: [1, 0.6, 0.8] }); }
      return g; };
    const papanTulis = (x, z, w, judul, warna) => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); world.add(g);
      B(g, w + 0.2, 2.1, 0.1, '#6b7280', 0, 1.95, 0, {}); for (const sx of [-1, 1]) B(g, 0.1, 1.0, 0.1, '#6b7280', sx * (w / 2), 0.5, 0, {});
      const t = canvasTex(512, 256, (c, ww, hh) => { c.fillStyle = '#fafafa'; c.fillRect(0, 0, ww, hh); c.fillStyle = warna; c.fillRect(0, 0, ww, 46); c.font = 'bold 30px sans-serif'; c.fillStyle = '#fff'; c.textBaseline = 'middle'; c.fillText(judul, 14, 24);
        c.strokeStyle = '#94a3b8'; c.lineWidth = 3; c.beginPath(); c.moveTo(30, 220); c.lineTo(30, 70); c.moveTo(30, 220); c.lineTo(480, 220); c.stroke();
        c.strokeStyle = warna; c.lineWidth = 5; c.beginPath(); c.moveTo(40, 200); [[110, 150], [180, 175], [250, 110], [330, 130], [400, 85], [470, 100]].forEach(([a, b]) => c.lineTo(a, b)); c.stroke(); });
      textPlane(w, 1.8, t, g, 0, 1.95, 0.07); return g; };
    const mejaBulat = (x, z, r, nKursi) => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); world.add(g);
      C(g, r, r, 0.1, '#d9c9a3', 0, 0.95, 0, {}); C(g, 0.18, 0.22, 0.9, '#6b7280', 0, 0.45, 0, {}); C(g, r * 0.5, r * 0.5, 0.03, '#334155', 0, 1.02, 0, { cast: false });
      for (let k = 0; k < nKursi; k++) { const an = k / nKursi * Math.PI * 2; kursi(x + Math.cos(an) * (r + 0.7) / S, z + Math.sin(an) * (r + 0.7) / S, -an - Math.PI / 2); }
      return g; };
    const mejaPanjang = (x, z, w, nKursi) => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); world.add(g);
      B(g, w, 0.12, 1.5, '#d9c9a3', 0, 0.95, 0, {}); for (const sx of [-1, 1]) B(g, 0.12, 0.9, 1.2, '#6b7280', sx * (w / 2 - 0.3), 0.45, 0, {});
      for (let k = 0; k < nKursi; k++) { const px = -w / 2 + (k + 0.5) * (w / nKursi); B(g, 0.55, 0.04, 0.4, '#1f2937', px, 1.03, -0.1, {}); B(g, 0.55, 0.3, 0.03, '#334155', px, 1.2, -0.28, { rot: [-0.3, 0, 0] }); }
      for (let k = 0; k < nKursi; k++) { const px = -w / 2 + (k + 0.5) * (w / nKursi); kursi(x + px / S, z + 1.5 / S, Math.PI); }
      return g; };
    const lemari = (x, z, w, col = '#c9ab82') => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); world.add(g);                    // lemari rendah (tidak menutupi papan di dinding)
      B(g, w, 1.0, 0.8, col, 0, 0.5, 0, {}); B(g, w + 0.1, 0.08, 0.86, '#a98d68', 0, 1.02, 0, {});
      for (let k = 0; k < Math.max(2, Math.round(w / 1.1)); k++) B(g, w / Math.max(2, Math.round(w / 1.1)) - 0.1, 0.8, 0.04, hexOf(shade(col, -0.1)), -w / 2 + (k + 0.5) * (w / Math.max(2, Math.round(w / 1.1))), 0.5, 0.42, { cast: false });
      for (let k = 0; k < 4; k++) B(g, 0.18, 0.4 + (k % 2) * 0.12, 0.3, ['#b5533c', '#3f6f8f', '#d9a441', '#6b8e5a'][k], -w / 2 + 0.6 + k * 0.28, 1.28 + (k % 2) * 0.06, 0, { cast: false });
      return g; };
    const arsip = (x, z, n) => { const g = new THREE.Group(); g.position.set(x * S, Y0, z * S); world.add(g);                                                // lemari arsip berlaci
      for (let k = 0; k < n; k++) { B(g, 0.9, 1.5, 0.8, '#8b95a1', k * 1.0, 0.75, 0, {}); for (let d = 0; d < 3; d++) { B(g, 0.7, 0.04, 0.03, '#4b5563', k * 1.0, 0.35 + d * 0.45, 0.42, { cast: false }); B(g, 0.2, 0.05, 0.05, '#e5e7eb', k * 1.0, 0.42 + d * 0.45, 0.43, { cast: false }); } }
      return g; };
    // ── LANTAI 4 · RISET (x30-480): meja diskusi + papan tulis + dispenser + printer ──
    mejaBulat(290, 306, 1.4, 4);
    papanTulis(120, 322, 3.0, 'TREN · MOMENTUM', '#3b82f6');
    { const g = new THREE.Group(); g.position.set(448 * S, Y0, 305 * S); world.add(g); B(g, 0.6, 1.1, 0.6, '#e5e7eb', 0, 0.55, 0, {}); C(g, 0.22, 0.22, 0.6, '#7dd3fc', 0, 1.4, 0, { cast: false }); B(g, 0.5, 0.06, 0.5, '#9ca3af', 0, 1.12, 0, {}); }
    { const g = new THREE.Group(); g.position.set(52 * S, Y0, 296 * S); world.add(g); B(g, 1.6, 0.8, 0.9, '#c9ab82', 0, 0.4, 0, {}); B(g, 1.1, 0.5, 0.7, '#d1d5db', 0, 1.05, 0, {}); B(g, 0.8, 0.04, 0.4, '#f8fafc', 0, 1.34, 0.05, {}); }
    tanam(468, 330, 0.9);
    // ── LANTAI 4 · PENANTANG & RISK (x500-830): sudut debat + matriks risiko ──
    sofa3(606 * S, 300 * S, 3.4, '#9f3a3a', Math.PI / 2); sofa3(752 * S, 300 * S, 3.4, '#a8671f', -Math.PI / 2);
    { const g = new THREE.Group(); g.position.set(679 * S, Y0, 300 * S); world.add(g); B(g, 1.4, 0.12, 2.6, '#d9c9a3', 0, 0.55, 0, {}); for (const sz of [-1, 1]) B(g, 1.2, 0.5, 0.1, '#6b7280', 0, 0.28, sz * 1.1, {}); B(g, 0.3, 0.08, 0.3, '#ef4444', 0.1, 0.65, -0.5, {}); B(g, 0.3, 0.08, 0.3, '#f59e0b', -0.1, 0.65, 0.5, {}); }
    papanTulis(795, 326, 2.6, 'MATRIKS RISIKO', '#ef4444');
    tanam(520, 330, 0.9);
    lemari(690, 112, 3.4); lemari(330, 112, 3.4);
    // ── LANTAI 4 · PANEL POSISI (x850-1250): meja tinjau posisi + layar pemantau ──
    mejaPanjang(1010, 295, 6.0, 4);
    { const g = new THREE.Group(); g.position.set(1180 * S, Y0, 300 * S); world.add(g); B(g, 0.12, 3.0, 0.12, '#374151', 0, 1.5, 0, {}); B(g, 1.0, 0.1, 0.8, '#374151', 0, 0.05, 0, {});
      const t = canvasTex(256, 384, (c, w, h) => { c.fillStyle = '#04121f'; c.fillRect(0, 0, w, h); c.fillStyle = '#14b8a6'; c.fillRect(0, 0, w, 40); c.font = 'bold 26px sans-serif'; c.fillStyle = '#04121f'; c.textBaseline = 'middle'; c.fillText('POSISI', 12, 21);
        [['#22c55e', 0.7], ['#22c55e', 0.5], ['#ef4444', 0.35], ['#22c55e', 0.8], ['#f59e0b', 0.45]].forEach(([col, v], i) => { c.fillStyle = '#1e293b'; c.fillRect(14, 60 + i * 62, w - 28, 44); c.fillStyle = col; c.fillRect(14, 60 + i * 62, (w - 28) * v, 44); }); });
      B(g, 1.5, 2.2, 0.1, '#111827', 0, 2.2, 0, {}); textPlane(1.38, 2.08, t, g, 0, 2.2, 0.07); }
    arsip(884, 325, 2); tanam(1220, 334, 0.9);
    lemari(1150, 112, 3.4);
    // ── LANTAI 3 · KEUANGAN (x30-410): brankas + arsip + kalkulator di kolom kanan yang kosong ──
    { const g = new THREE.Group(); g.position.set(358 * S, Y0, 430 * S); world.add(g); B(g, 1.8, 2.0, 1.4, '#374151', 0, 1.0, 0, {}); B(g, 1.5, 1.7, 0.06, '#4b5563', 0, 1.0, 0.72, {}); C(g, 0.32, 0.32, 0.1, '#fbbf24', 0, 1.1, 0.78, { rot: [Math.PI / 2, 0, 0] }); for (let k = 0; k < 4; k++) B(g, 0.05, 0.4, 0.05, '#fde68a', Math.cos(k * 1.57) * 0.3, 1.1 + Math.sin(k * 1.57) * 0.3, 0.84, { cast: false }); }
    arsip(335, 500, 3);
    { const g = new THREE.Group(); g.position.set(358 * S, Y0, 568 * S); world.add(g); B(g, 1.6, 0.12, 1.0, '#d9c9a3', 0, 0.95, 0, {}); for (const sx of [-1, 1]) B(g, 0.1, 0.9, 0.9, '#6b7280', sx * 0.7, 0.45, 0, {}); B(g, 0.5, 0.08, 0.7, '#f8fafc', -0.3, 1.04, 0, {}); B(g, 0.45, 0.06, 0.55, '#1f2937', 0.35, 1.04, 0, {}); for (let r = 0; r < 3; r++) for (let q = 0; q < 3; q++) B(g, 0.1, 0.03, 0.1, '#94a3b8', 0.22 + q * 0.13, 1.08, -0.15 + r * 0.14, { cast: false }); }
    tanam(398, 598, 0.9);
    // ── LANTAI 3 · KANTOR KETUA (x870-1250): meja Ketua (x990) & Python (x1110) berdampingan di y490; sofa tamu kiri bawah, kredensa piala di dinding belakang kanan (label lantai bebas), globe di kanan Python ──
    sofa3(940 * S, 574 * S, 4.0, '#7c3a2d', 0);
    { const g = new THREE.Group(); g.position.set(940 * S, Y0, 607 * S); world.add(g); B(g, 2.2, 0.1, 1.0, '#d9c9a3', 0, 0.5, 0, {}); for (const sx of [-1, 1]) B(g, 0.1, 0.45, 0.8, '#6b7280', sx * 0.95, 0.25, 0, {}); C(g, 0.18, 0.14, 0.16, '#f8fafc', 0, 0.62, 0, {}); }
    { const g = new THREE.Group(); g.position.set(1218 * S, Y0, 470 * S); world.add(g); C(g, 0.4, 0.5, 0.1, '#374151', 0, 0.05, 0, {}); C(g, 0.05, 0.05, 1.0, '#9ca3af', 0, 0.6, 0, {}); Sp(g, 0.55, '#3b82f6', 0, 1.45, 0, { rot: [0.4, 0, 0.4] }); Sp(g, 0.56, '#22c55e', 0.12, 1.5, 0.05, { scale: [0.9, 0.5, 0.6] }); add(g, new THREE.TorusGeometry(0.62, 0.03, 6, 24), '#fbbf24', 0, 1.45, 0, { rot: [0.4, 0, 0.4] }); }
    { const g = new THREE.Group(); g.position.set(1150 * S, Y0, 396 * S); world.add(g); B(g, 3.8, 1.2, 0.9, '#5b4636', 0, 0.6, 0, {}); B(g, 3.9, 0.08, 1.0, '#7c5d45', 0, 1.24, 0, {});
      for (const px of [-1.2, 0, 1.2]) { C(g, 0.16, 0.2, 0.05, '#fbbf24', px, 1.31, 0, {}); C(g, 0.06, 0.06, 0.35, '#fbbf24', px, 1.5, 0, {}); Sp(g, 0.16, '#fbbf24', px, 1.78, 0, {}); }
      B(g, 0.4, 0.5, 0.05, '#fde68a', 1.5, 1.6, -0.2, { rot: [0, 0, 0.15] }); }
    tanam(898, 440, 1.1); tanam(1232, 548, 0.9);
  }

  function buildDecor() {
    [[24, 118], [1255, 118], [428, 384], [850, 384], [26, 668], [1256, 668], [452, 590], [828, 590], [24, 380], [1262, 330], [26, 1058], [1256, 1058], [455, 1060]].forEach(([x, y], i) => {
      const g = new THREE.Group(); g.position.set(x * S, 0, y * S); world.add(g);
      if (REAL) {                                                                                             // tanaman pot keramik berdaun lebar
        C(g, 0.55, 0.42, 0.75, i % 2 ? '#e8e3d9' : '#9aa3a8', 0, 0.38, 0, {}); C(g, 0.5, 0.5, 0.06, '#4a3a2c', 0, 0.76, 0, {});
        for (let k = 0; k < 7; k++) { const an = k / 7 * Math.PI * 2 + i, rr = 0.25 + (k % 3) * 0.12, hh = 1.15 + (k % 4) * 0.28; C(g, 0.03, 0.04, hh, '#5d7a3e', Math.cos(an) * rr * 0.4, 0.78 + hh / 2, Math.sin(an) * rr * 0.4, { cast: false });
          Sp(g, 0.42, k % 2 ? '#4f8a3f' : '#5e9a48', Math.cos(an) * rr, 0.85 + hh, Math.sin(an) * rr, { scale: [1, 0.55, 0.8], rot: [0, an, 0.3] }); }
        g.userData.sway = i; return;
      }
      C(g, 0.5, 0.4, 0.5, '#c2724a', 0, 0.35, 0, { outline: 0.05 }); C(g, 0.12, 0.12, 0.8, '#7c4a2a', 0, 0.9, 0, {});
      [[0, 1.6, 0, 0.95], [-0.5, 1.3, 0.2, 0.7], [0.5, 1.4, -0.1, 0.7]].forEach(([tx, ty, tz, tr]) => Sp(g, tr, i % 2 ? '#34d399' : '#4ade80', tx, ty, tz, { outline: 0.05 }));
      g.userData.sway = i;
    });
    if (REAL) {                                                                                               // rak buku kayu + bingkai dinding
      const BK = ['#b5533c', '#d9a441', '#3f6f8f', '#6b8e5a', '#7d5a8c', '#c9c2b2', '#a63d40', '#4a6572'];
      [[196, 384], [955, 384], [372, 392], [372, 952]].forEach(([x, y], q) => {          // 11 Okt 2026: rak tinggi di dinding belakang lantai 4 menutupi papan -> diganti lemari rendah (buildIsiRuang); rak di meja Keuangan/Auditor dipindah
        const g = new THREE.Group(); g.position.set(x * S, 0, y * S); world.add(g);
        B(g, 3.4, 3.7, 0.12, '#c9ab82', 0, 1.85, -0.4, {}); for (const sx of [-1, 1]) B(g, 0.14, 3.7, 0.95, '#c9ab82', sx * 1.65, 1.85, 0, {});
        for (let k = 0; k < 5; k++) B(g, 3.4, 0.1, 0.95, '#c9ab82', 0, 0.1 + k * 0.9, 0, {});
        for (let k = 0; k < 4; k++) { let bx = -1.45; for (let m = 0; m < 9; m++) { const bw = 0.16 + ((m * 7 + q * 3 + k) % 4) * 0.06, bh = 0.55 + ((m * 5 + k * 2 + q) % 3) * 0.12; B(g, bw, bh, 0.55, BK[(m + k * 3 + q) % BK.length], bx + bw / 2, 0.15 + k * 0.9 + bh / 2 + 0.04, 0, { cast: false }); bx += bw + 0.05; if (bx > 1.35) break; } }
      });
      [[225, 5.2], [1055, 5.2]].forEach(([x, q]) => { const fr = canvasTex(256, 160, (c, w, hh) => { c.fillStyle = '#f7f4ee'; c.fillRect(0, 0, w, hh); const gr = c.createLinearGradient(0, 0, w, hh); gr.addColorStop(0, '#7aa6c2'); gr.addColorStop(1, '#e3b98a'); c.fillStyle = gr; c.fillRect(18, 18, w - 36, hh - 36); c.fillStyle = 'rgba(255,255,255,.55)'; c.beginPath(); c.arc(w * 0.68, hh * 0.38, 26, 0, 7); c.fill(); c.fillStyle = 'rgba(40,60,70,.55)'; c.beginPath(); c.moveTo(18, hh - 18); c.lineTo(w * 0.35, hh * 0.5); c.lineTo(w * 0.55, hh * 0.8); c.lineTo(w * 0.8, hh * 0.45); c.lineTo(w - 18, hh - 18); c.fill(); });
        void q; B(world, 2.9, 1.9, 0.1, '#3a342c', (x + 210) * S, 4.1, 4.02, {}); textPlane(2.6, 1.6, fr, world, (x + 210) * S, 4.1, 4.09); });
    }
  }

  // ════════════════════════════════════════════════════════
  // KAMERA, INTERAKSI, LOOP
  // ════════════════════════════════════════════════════════
  OF.az = OF.az || 0; OF.el = OF.el || 0.95;
  const FOV = 34;
  let W = 800, Hh = 600;
  function resize() {
    const r = host.getBoundingClientRect(); if (r.width < 50) return;
    W = r.width; Hh = r.height; renderer.setSize(W, Hh, false); camera.aspect = W / Hh; camera.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize); ro.observe(host); resize();
  const kPix = () => { const d = camDist(); return (2 * d * Math.tan(THREE.MathUtils.degToRad(FOV / 2))) / Hh; };   // satuan 3D per piksel layar
  function camDist() { const asp = W / Hh; const base = Math.max(98, 90 / (asp * 0.611)); return base / Math.max(0.3, OF.cam.z / H.fit()); }
  function applyCamera() {
    const d = camDist(), el = OF.el, az = OF.az;
    const tx = OF.cam.x * S, tz = OF.cam.y * S;
    const ty = floorH(OF.cam.y, OF.cam.x) + 0.8; camera.position.set(tx + d * Math.sin(az) * Math.cos(el), ty + d * Math.sin(el), tz + d * Math.cos(az) * Math.cos(el));
    camera.lookAt(tx, floorH(OF.cam.y, OF.cam.x) + 0.8, tz);
  }
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  function pick(e) {
    const r = cv.getBoundingClientRect(); ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    const hits = ray.intersectObjects(OF.agents.map((a) => a.r3 && a.r3.hit).filter(Boolean), false);
    return hits.length ? OF.by[hits[0].object.userData.key] : null;
  }
  let drag = null;
  const stamp = () => performance.now() / 1000;
  cv.addEventListener('contextmenu', (e) => e.preventDefault());
  cv.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, y: e.clientY, cx: OF.cam.x, cy: OF.cam.y, az: OF.az, el: OF.el, rot: e.button === 2 || e.shiftKey, moved: false }; cv.setPointerCapture(e.pointerId); cv.style.cursor = 'grabbing'; });
  cv.addEventListener('pointermove', (e) => {
    if (!drag) { const hit = pick(e); cv.style.cursor = hit ? 'pointer' : 'grab'; return; }
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true; if (!drag.moved) return;
    if (drag.rot) { OF.az = drag.az - dx * 0.006; OF.el = Math.min(1.35, Math.max(0.45, drag.el + dy * 0.004)); }
    else { const k = kPix(), az = OF.az, rx = Math.cos(az), rz = -Math.sin(az), fx = -Math.sin(az), fz = -Math.cos(az), ks = k / Math.max(0.35, Math.sin(OF.el));
      OF.cam.x = drag.cx + (-dx * k * rx + dy * ks * fx * -1) / S * 1; OF.cam.y = drag.cy + (-dx * k * rz + dy * ks * fz * -1) / S * 1; OF.tgt.x = OF.cam.x; OF.tgt.y = OF.cam.y; }
    OF.userUntil = stamp() + 8; OF.follow = null;
  });
  cv.addEventListener('pointerup', (e) => {
    const d = drag; drag = null; cv.style.cursor = 'grab';
    if (d && !d.moved) { const hit = pick(e); if (hit) H.inspect(hit); else { OF.selected = null; OF.follow = null; OF.userUntil = 0; } }
  });
  cv.addEventListener('wheel', (e) => { e.preventDefault(); const f = e.deltaY < 0 ? 1.12 : 1 / 1.12; OF.tgt.z = Math.max(H.fit() * 0.8, Math.min(H.fit() * 4.2, OF.cam.z * f)); OF.cam.z = OF.tgt.z; OF.userUntil = stamp() + 8; }, { passive: false });

  // uap kopi + ayunan tanaman + pembaruan tekstur dinamis
  const steam = []; for (let i = 0; i < 3; i++) { const sp = new THREE.Sprite(new THREE.SpriteMaterial({ color: 0xffffff, transparent: true, opacity: 0.5, depthWrite: false })); sp.scale.set(0.5, 0.5, 1); scene.add(sp); steam.push(sp); }
  let last = 0;
  function frame(now, dt) {
    if (built !== OF.agents) buildWorld();
    OF.agents.forEach((a) => animChar(a, now, dt || 0.016));
    (OF.npcs || []).forEach((a) => { if (!a.r3) buildChar(a); animChar(a, now, dt || 0.016); if (a.r3 && a.r3.root) a.r3.root.visible = !a.hidden; });    // penjaga warteg pulang setelah tutup
    if (OF._wartegShutter) OF._wartegShutter.visible = OF.wartegBuka === false;                    // pelayan warteg (non-LLM)
    (OF.walkers || []).forEach((a) => { if (!a.r3) bangunPejalan(a); animChar(a, now, dt || 0.016); });              // pejalan/pelari/pesepeda di depan kantor (non-LLM)
    if (OF._pintu3) { const o = (OF.pintu && OF.pintu.open) || 0, P = OF._pintu3; P.kiri.position.x = P.x0 - 1.5 - o * 1.9; P.kanan.position.x = P.x0 + 1.5 + o * 1.9; P.kiri.visible = P.kanan.visible = true; }
    if (OF._piringWarteg) OF._piringWarteg.forEach(({ sp, g }) => { const ag = sp.by && OF.by && OF.by[sp.by]; g.visible = !!(ag && ag.pantry && ag.pantry.served && ag.pantry.spot === sp); });
    if (OF._samsak) { const ada = (OF.lifeSpots && OF.lifeSpots.olahraga || []).some((q) => q.emote === '🥊' && q.by); OF._samsak.rotation.z = ada ? Math.sin(now * 9) * 0.28 : OF._samsak.rotation.z * 0.9; }
    if (OF._belts) OF._belts.forEach((b) => { const on = !!b.sp.by; if (on) b.m.position.z = b.base + (((b.k * 0.48 + now * 2.2) % 2.88) + 2.88) % 2.88; });
    if (OF._bola) { OF._bola.position.x = 749 * S + Math.sin(now * 4) * 2.3; OF._bola.position.y = 1.62 + Math.abs(Math.sin(now * 8)) * 0.55; }
    OF.agents.forEach((a) => { if (a.r3 && OF.selected === a.key) a.r3.ring.visible = true; if (a.led3) a.led3.visible = Math.floor(now * 3 + (a.phase || 0)) % 2 === 0; });
    for (const d of dyn) {
      if (!d.t) continue;
      if (d.anim) { if (now - (d.last || 0) > d.every) { d.last = now; d.t.redraw(now); } }
      else if (d.key) { const k = d.key(); if (k !== d.k0 && now - (d.last || 0) > 0.5) { d.k0 = k; d.last = now; d.t.redraw(); } }
      else if (now - (d.last || 0) > d.every) { d.last = now; d.t.redraw(); }
    }
    animCityFrame(dt || 0.016);
    if (now - (frame._tw || 0) > 1) { frame._tw = now; terapkanWaktu(false); }
    steam.forEach((sp, i) => { const ph = (now * 0.7 + i / 3) % 1; sp.position.set((870 + 34) * S + Math.sin(ph * 6 + i) * 0.2, 3.1 + ph * 1.4, (930 + 36) * S); sp.material.opacity = 0.5 * (1 - ph); sp.scale.setScalar(0.4 + ph * 0.5); });
    world.children.forEach((c) => { if (c.userData && c.userData.sway !== undefined) c.rotation.z = Math.sin(now * 1.1 + c.userData.sway) * 0.04; });
    applyCamera();
    renderer.render(scene, camera);
    last = now;
  }
  function dispose() { ro.disconnect(); renderer.dispose(); cv.remove(); }
  function show(v) { cv.style.display = v ? 'block' : 'none'; }
  buildWorld();
  return { frame, resize, dispose, show, canvas: cv, pick };
}
