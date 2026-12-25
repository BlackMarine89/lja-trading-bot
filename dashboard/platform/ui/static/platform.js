const $ = (id) => document.getElementById(id);
const f = (v, d = 2) => { v = +v; return Number.isFinite(v) ? v.toFixed(d) : '—'; };
const pct = (v) => { v = +v || 0; return (v >= 0 ? '+' : '') + v.toFixed(2) + '%'; };

async function api(path) {
  const sep = path.includes('?') ? '&' : '?';
  const r = await fetch(path + sep + 't=' + Date.now(), { cache: 'no-store' });
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}

function setRoleBadge(me) {
  const el = $('role_badge');
  if (!el || !me) return;
  el.textContent = (me.role || 'public').toUpperCase();
}

function scoreColor(score) {
  if (score >= 70) return 'up';
  if (score < 45) return 'down';
  return 'warn';
}

function renderJIS(container, data) {
  if (!container || !data) return;
  const score = +data.score || 0;
  container.innerHTML = `
    <div class="score-label">Jarvis Intelligence Score</div>
    <div class="score-val ${scoreColor(score)}">${f(score, 1)}<small>/100</small></div>
    <div class="sub">${data.label || ''} · ${data.interpretation || ''}</div>
    <div class="comp-grid" style="margin-top:14px">
      ${Object.entries(data.components || {}).map(([k, v]) => `
        <div class="comp"><div class="k">${k.replace(/_/g, ' ')}</div><div class="v">${f(v, 1)}</div></div>
      `).join('')}
    </div>`;
}

function renderTable(tbody, rows, cols) {
  if (!tbody) return;
  if (!rows || !rows.length) {
    tbody.innerHTML = '<tr><td class="l sub" colspan="99">No data yet — waiting for bot cycle</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map((row, ri) => {
    return '<tr>' + cols.map((c) => {
      const raw = typeof c === 'function' ? c(row) : row[c.key];
      const cls = c.cls ? ` class="${c.cls(row)}"` : (c.align === 'l' ? ' class="l"' : '');
      const val = c.fmt ? c.fmt(raw, row, ri) : (raw ?? '—');
      return `<td${cls}>${val}</td>`;
    }).join('') + '</tr>';
  }).join('');
}

function renderReasoning(listEl, decisions) {
  if (!listEl) return;
  const items = decisions || [];
  if (!items.length) {
    listEl.innerHTML = '<div class="sub">No recent decisions</div>';
    return;
  }
  listEl.innerHTML = items.map((d) => {
    const cls = d.action === 'REJECT' ? 'reject' : d.action === 'ENTRY' ? 'entry' : '';
    const lines = Array.isArray(d.reasoning) ? d.reasoning.map((x) => '• ' + x).join('\n') : (d.reasoning_text || '');
    return `<div class="reason ${cls}">
      <h4>${d.title || d.action} — ${d.asset || ''} <span class="num">(${f(d.score, 1)})</span></h4>
      <pre>${lines}\nDecision: ${d.decision || '—'}</pre>
    </div>`;
  }).join('');
}

function healthClass(score) {
  if (score >= 72) return 'up';
  if (score < 45) return 'down';
  return 'warn';
}

function bindTabs(root) {
  root.querySelectorAll('.tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const v = tab.dataset.v;
      root.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === tab));
      root.querySelectorAll('.view').forEach((el) => el.classList.toggle('active', el.id === 'v-' + v));
    });
  });
}

async function bootstrapLayer(bundlePath, renderFn) {
  try {
    const me = await api('/intel/api/me');
    setRoleBadge(me);
    const data = await api(bundlePath);
    renderFn(data, me);
    const age = $('data_age');
    if (age) age.textContent = 'updated ' + new Date().toLocaleTimeString();
  } catch (e) {
    const err = $('load_err');
    if (err) err.textContent = String(e.message || e);
  }
}

function startPolling(fn, ms) {
  fn();
  setInterval(fn, ms);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') fn();
  });
}

window.JarvisPlatform = { api, renderJIS, renderTable, renderReasoning, bindTabs, bootstrapLayer, startPolling, $, f, pct, healthClass };
