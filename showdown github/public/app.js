'use strict';
/* IAASUKA Next — logique de l'interface. Textes : i18n.js (t()). */

const $ = (id) => document.getElementById(id);
const API = '/api';
const AUTO = 'auto';

const store = {
  get(key, fallback) {
    try { const v = localStorage.getItem('iaasuka.' + key); return v === null ? fallback : JSON.parse(v); }
    catch { return fallback; }
  },
  set(key, value) { try { localStorage.setItem('iaasuka.' + key, JSON.stringify(value)); } catch {} },
};

const S = {
  page: 'training',
  status: null,
  checkpoints: [],
  cpSignature: '',
  selCp: store.get('brain', AUTO),
  teams: { formats: {}, flat: {} },
  teamEditId: '',
  trainTotal: 0,
  onlineTotal: 0,
  botName: '',
  statsSrc: 'online',
  history: { points: [], evals: [] },
};

// ── Utilitaires ─────────────────────────────────────────────
async function api(path, opts = {}) {
  try {
    const init = { method: opts.method || 'GET' };
    if (opts.body !== undefined) {
      init.headers = { 'Content-Type': 'application/json' };
      init.body = JSON.stringify(opts.body);
    }
    const r = await fetch(path.startsWith(API + '/') ? path : API + path, init);
    const data = await r.json().catch(() => ({}));
    if (!r.ok && !data.error) data.error = `HTTP ${r.status}`;
    return data;
  } catch {
    return { error: t('err_network') };
  }
}
const post = (path, body) => api(path, { method: 'POST', body });

const nf = (n, digits = 0) => new Intl.NumberFormat(I18N.locale(), { maximumFractionDigits: digits, minimumFractionDigits: digits }).format(Number(n) || 0);
const pct = (n, digits = 1) => (n === null || n === undefined || !Number.isFinite(Number(n)))
  ? '—'
  : new Intl.NumberFormat(I18N.locale(), { style: 'percent', maximumFractionDigits: digits, minimumFractionDigits: digits }).format(Number(n) / 100);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const toId = (s) => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');

function duration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60);
  if (h) return t('dur_hm', { h, m: String(m).padStart(2, '0') });
  if (m) return t('dur_m', { m });
  return t('dur_s', { s: seconds });
}

function toast(message, kind = 'info') {
  const icons = { good: 'i-check', bad: 'i-x', warn: 'i-warn', info: 'i-info' };
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.innerHTML = `<svg><use href="#${icons[kind] || 'i-info'}"/></svg><span></span>`;
  el.querySelector('span').textContent = message;
  $('toasts').appendChild(el);
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 300); }, kind === 'bad' ? 6000 : 3500);
}

function ring(level, size = 48) {
  const r = size / 2 - 4, c = 2 * Math.PI * r;
  const v = Math.max(0, Math.min(100, Math.round(Number(level) || 0)));
  return `<svg viewBox="0 0 ${size} ${size}"><circle class="track" cx="${size / 2}" cy="${size / 2}" r="${r}"/>` +
    `<circle class="value" cx="${size / 2}" cy="${size / 2}" r="${r}" stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - v / 100)}"/></svg><b>${v}</b>`;
}

function setSegmented(el, value) {
  el.querySelectorAll('button').forEach((b) => b.classList.toggle('sel', (b.dataset.v || b.dataset.f) === value));
}

// ── Navigation ──────────────────────────────────────────────
const PAGES = ['training', 'online', 'battle', 'brains', 'teams', 'stats', 'stream'];

function showPage(name) {
  if (!PAGES.includes(name)) name = 'training';
  S.page = name;
  store.set('page', name);
  if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.page === name));
  document.querySelectorAll('.page').forEach((p) => p.classList.toggle('active', p.id === `page-${name}`));
  renderPageTitle();
  document.body.classList.toggle('streaming', name === 'stream');
  if (name === 'stream') { S.beforeStream = S.beforeStream || 'training'; loadHistory(); requestAnimationFrame(renderStream); }
  else S.beforeStream = name;
  if (name === 'training') { loadHistory(); requestAnimationFrame(renderChart); }
  if (name === 'battle') loadBattle();
  if (name === 'stats') loadStats();
  if (name === 'online' || name === 'teams') loadTeams(); // équipes ajoutées ailleurs (API, autre fenêtre)
  if (name === 'teams') renderTeamManager();
  if (name === 'brains') renderBrains();
  document.querySelector('main').scrollTop = 0;
}

function renderPageTitle() {
  $('page-title').textContent = t(`page_${S.page}`);
  $('page-sub').textContent = t(`page_${S.page}_sub`);
  document.title = `${t(`page_${S.page}`)} · IAASUKA`;
}

// ── Apparence (thème, couleur, langue) ──────────────────────
const ACCENTS = ['#4c8dff', '#8b7cf6', '#22b07d', '#ec5c9a', '#f08a3c'];

function applyTheme(choice) {
  store.set('theme', choice);
  localStorage.setItem('iaasuka.theme', choice); // lu sans JSON par le script du <head>
  const real = choice === 'system' ? (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark') : choice;
  document.documentElement.setAttribute('data-theme', real);
  document.querySelectorAll('[data-theme-opt]').forEach((b) => b.classList.toggle('sel', b.dataset.themeOpt === choice));
  if (S.page === 'training') renderChart();
}

function applyAccent(color) {
  document.documentElement.style.setProperty('--accent', color);
  localStorage.setItem('iaasuka.accent', color);
  document.querySelectorAll('.swatch').forEach((s) => s.classList.toggle('sel', s.dataset.c === color));
}

function setupAppearance() {
  $('swatches').innerHTML = ACCENTS.map((c) => `<button class="swatch" data-c="${c}" style="background:${c}" aria-label="${c}"></button>`).join('');
  $('swatches').addEventListener('click', (e) => { const s = e.target.closest('.swatch'); if (s) applyAccent(s.dataset.c); });
  document.querySelectorAll('[data-theme-opt]').forEach((b) => b.addEventListener('click', () => applyTheme(b.dataset.themeOpt)));
  applyTheme(localStorage.getItem('iaasuka.theme') || 'dark');
  applyAccent(localStorage.getItem('iaasuka.accent') || ACCENTS[0]);
  matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
    if ((localStorage.getItem('iaasuka.theme') || 'dark') === 'system') applyTheme('system');
  });

  const menus = [['lang-btn', 'lang-menu'], ['settings-btn', 'settings-menu']];
  menus.forEach(([btn, menu]) => {
    $(btn).addEventListener('click', (e) => {
      e.stopPropagation();
      const open = !$(menu).classList.contains('open');
      menus.forEach(([, m]) => $(m).classList.remove('open'));
      $(menu).classList.toggle('open', open);
    });
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.menu')) menus.forEach(([, m]) => $(m).classList.remove('open'));
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') menus.forEach(([, m]) => $(m).classList.remove('open'));
  });

  $('lang-list').innerHTML = I18N.LANGS.map((l) =>
    `<button class="menu-item" data-lang="${l.code}"><svg class="check"><use href="#i-check"/></svg><span>${l.name}</span><small>${l.english}</small></button>`).join('');
  document.querySelectorAll('[data-lang]').forEach((b) => b.addEventListener('click', () => {
    I18N.setChoice(b.dataset.lang);
    $('lang-menu').classList.remove('open');
  }));
}

function renderLanguageButton() {
  const lang = I18N.LANGS.find((l) => l.code === I18N.lang);
  $('lang-name').textContent = lang.name;
  $('lang-code').textContent = lang.code.toUpperCase();
  const choice = I18N.choice();
  document.querySelectorAll('[data-lang]').forEach((b) => b.classList.toggle('sel', b.dataset.lang === choice));
  const detected = I18N.LANGS.find((l) => l.code === I18N.detect());
  $('lang-auto-hint').textContent = detected ? detected.name : '';
}

// Tout ce qui est généré par le code est redessiné quand la langue change.
function onLanguageChange() {
  renderLanguageButton();
  renderPageTitle();
  populateFormats('o-fmt', 'o-fmt-custom', store.get('format', 'gen9randombattle'));
  populateFormats('tm-fmt', 'tm-fmt-custom', getFormat('tm-fmt', 'tm-fmt-custom') || 'gen9ou');
  populateIntroPresets();
  renderBrainSelect();
  renderTeamPresets();
  onFormatChange();
  renderTeamManager();
  renderBrains();
  renderChart();
  if (S.status) renderStatus(S.status);
  renderStream();
  if (S.page === 'stats') loadStats();
  renderBattleHeader();
  renderUpdate(lastAppInfo);
}

// ── Cerveaux ────────────────────────────────────────────────
function brainLabel(cp) {
  if (!cp) return t('brain_none');
  const map = { 'iaasuka_v3_best.pt': 'brain_best', 'iaasuka_v3_latest.pt': 'brain_latest', 'iaasuka_v3_online.pt': 'brain_online' };
  if (map[cp.name]) return t(map[cp.name]);
  const bss = String(cp.name || '').replace('_bss_', '_');
  if (bss !== cp.name && map[bss]) return `${t(map[bss])} · ${t('brain_bss')}`;
  if (cp.source === 'training') return t('brain_training');
  return String(cp.name || '').replace(/\.pt$/, '');
}

function autoBrain() {
  return S.checkpoints.find((c) => c.is_auto) || S.checkpoints[0] || null;
}

function selectedBrain() {
  if (S.selCp === AUTO) return autoBrain();
  return S.checkpoints.find((c) => c.path === S.selCp) || null;
}

function setBrain(value, announce = false) {
  if (value !== AUTO && !S.checkpoints.some((c) => c.path === value)) value = AUTO;
  S.selCp = value;
  store.set('brain', value);
  $('o-cp').value = value;
  renderBrains();
  renderSideBrain();
  if (announce) toast(t('toast_brain_selected', { name: brainLabel(selectedBrain()) }), 'good');
}

function setCheckpoints(list) {
  const cps = Array.isArray(list) ? list : [];
  const sig = cps.map((c) => `${c.path}|${c.wr}|${c.modified}|${c.is_auto}`).join(';');
  if (sig === S.cpSignature) return;
  S.cpSignature = sig;
  S.checkpoints = cps;
  renderBrainSelect();
  if (S.page === 'brains') renderBrains();
  renderSideBrain();
}

function renderBrainSelect() {
  const sel = $('o-cp');
  const v3 = S.checkpoints.filter((c) => c.is_v3);
  const legacy = S.checkpoints.filter((c) => !c.is_v3).sort((a, b) => (b.level || 0) - (a.level || 0));
  const auto = autoBrain();
  const opt = (c) => `<option value="${esc(c.path)}">${esc(brainLabel(c))} · ${t('level_short', { n: c.level || 0 })}</option>`;
  sel.innerHTML = `<option value="${AUTO}">${esc(t('brain_auto', { name: auto ? brainLabel(auto) : '—' }))}</option>` +
    (v3.length ? `<optgroup label="${esc(t('brains_v3'))}">${v3.map(opt).join('')}</optgroup>` : '') +
    (legacy.length ? `<optgroup label="${esc(t('brains_legacy'))}">${legacy.map(opt).join('')}</optgroup>` : '');
  const value = S.selCp === AUTO || S.checkpoints.some((c) => c.path === S.selCp) ? S.selCp : AUTO;
  sel.value = value;
  S.selCp = value;
}

function renderSideBrain() {
  const st = S.status;
  const active = st && st.active_brain;
  const brain = active || selectedBrain() || (st && st.default_brain);
  $('side-ring').innerHTML = ring(brain ? brain.level : 0);
  $('side-brain-title').textContent = active
    ? t(active.source === 'training' ? 'side_training' : 'side_online')
    : t('active_brain');
  $('side-brain-name').textContent = brain ? brainLabel(brain) : t('brain_none');
  $('side-brain-meta').textContent = brain && brain.level ? t('level_of', { n: brain.level }) : '';
}

function renderBrains() {
  const list = $('brain-list');
  const v3 = S.checkpoints.filter((c) => c.is_v3);
  const legacy = S.checkpoints.filter((c) => !c.is_v3).sort((a, b) => (b.level || 0) - (a.level || 0));
  const chosen = selectedBrain();
  const isSel = (c) => chosen && chosen.path === c.path;

  if (!v3.length) {
    list.innerHTML = `<div class="empty"><svg><use href="#i-chip"/></svg>${esc(t('brains_empty'))}</div>`;
  } else {
    list.innerHTML = v3.map((c) => {
      const badges = [
        c.name === 'iaasuka_v3_best.pt' ? `<span class="badge good"><svg width="11" height="11"><use href="#i-star"/></svg>${esc(t('badge_best'))}</span>` : '',
        isSel(c) ? `<span class="badge accent">${esc(t(S.selCp === AUTO ? 'badge_used_auto' : 'badge_used'))}</span>` : '',
      ].join('');
      return `<div class="brain${isSel(c) ? ' sel' : ''}">
        <div class="brain-top"><div class="ring">${ring(c.level)}</div>
          <div style="min-width:0"><b>${esc(brainLabel(c))}</b><small>${esc(c.name)}</small></div></div>
        <div class="brain-meta">
          <span>${esc(t('eval_score'))}</span><b>${pct(c.wr)}</b>
          <span>${esc(t('trained_on'))}</span><b>${c.battles ? esc(t('n_battles_short', { n: nf(c.battles) })) : '—'}</b>
          <span>${esc(t('modified'))}</span><b>${esc(c.modified || '—')}</b>
          <span>${esc(t('size'))}</span><b>${c.size_kb ? nf(c.size_kb / 1024, 1) + ' MB' : '—'}</b>
        </div>
        <div class="brain-foot"><div style="display:flex;gap:6px;flex-wrap:wrap">${badges}</div>
          <button class="btn sm${isSel(c) && S.selCp !== AUTO ? '' : ' primary'}" data-use="${esc(c.path)}" ${isSel(c) && S.selCp !== AUTO ? 'disabled' : ''}>${esc(t('use_brain'))}</button></div>
      </div>`;
    }).join('');
  }

  $('legacy-wrap').hidden = !legacy.length;
  $('legacy-title').textContent = t('legacy_title', { n: legacy.length });
  $('legacy-body').innerHTML = legacy.map((c) => `<tr>
    <td>${esc(c.name)}${isSel(c) ? ` <span class="badge accent">${esc(t('badge_used'))}</span>` : ''}</td>
    <td class="num">${c.level || 0}</td><td>${esc(c.modified || '—')}</td>
    <td class="num"><button class="btn ghost sm" data-use="${esc(c.path)}">${esc(t('use_brain'))}</button></td></tr>`).join('');
}

// ── Statut global (toutes les 2 s) ──────────────────────────
async function refreshStatus() {
  const st = await api('/status');
  if (st.error) {
    $('pill-training').className = 'pill warn';
    $('pill-training').querySelector('span').textContent = t('backend_down');
    $('pill-online').hidden = true;
    return;
  }
  $('pill-online').hidden = false;
  S.status = st;
  setCheckpoints(st.checkpoints);
  renderStatus(st);
}

function renderStatus(st) {
  const tr = !!st.training, on = !!st.online, stopping = !!st.training_stopping, soft = !!st.online_stop_after_battle;

  const pt = $('pill-training');
  pt.className = 'pill' + (stopping ? ' warn' : tr ? ' on' : '');
  pt.querySelector('span').textContent = t(stopping ? 'pill_stopping' : tr ? 'pill_training_on' : 'pill_training_off');
  const po = $('pill-online');
  po.className = 'pill' + (soft ? ' warn' : on ? ' on' : '');
  po.querySelector('span').textContent = t(on ? (st.online_room ? 'pill_in_battle' : 'pill_online_on') : 'pill_online_off');
  $('live-training').hidden = !tr;
  $('live-online').hidden = !on;
  $('live-battle').hidden = !st.online_room;

  // Entraînement
  $('btn-train-start').disabled = tr || on;
  $('btn-train-stop').disabled = !tr || stopping;
  $('t-battles').disabled = tr;
  $('t-eval').disabled = tr;
  $('t-format').disabled = tr;
  const battles = st.battles || 0, target = st.target || 0;
  $('k-battles').textContent = nf(battles);
  $('k-progress').style.width = target ? `${Math.min(100, battles / target * 100)}%` : '0%';
  let sub = target ? t('of_target', { n: nf(target) }) : t('no_session_yet');
  if (tr && st.speed > 0 && target > battles) sub += ' · ' + t('remaining', { d: duration((target - battles) / st.speed * 3600) });
  $('k-battles-sub').textContent = sub;
  $('k-wr100').textContent = battles ? pct(st.wr100) : '—';
  $('k-wr-total').textContent = battles ? t('wr_session', { v: pct(st.wr_total) }) : t('no_session_yet');
  $('k-speed').textContent = st.speed ? nf(st.speed) : '—';
  $('k-elapsed').textContent = st.speed ? t('per_hour') + (st.elapsed ? ' · ' + t('elapsed', { d: duration(st.elapsed) }) : '') : t('per_hour');
  $('k-eval').textContent = st.last_eval !== null && st.last_eval !== undefined ? pct(st.last_eval) : '—';
  const ph = tr || battles ? (st.phase || 1) : 0;
  [1, 2].forEach((n) => {
    $(`step-${n}`).className = 'step' + (ph === n ? ' active' : ph > n ? ' done' : '');
  });

  // En ligne
  $('btn-online-start').disabled = on || tr;
  $('btn-online-soft').disabled = !on || soft;
  $('btn-online-stop').disabled = !on;
  $('o-stop-note').hidden = !soft;
  $('o-learn').disabled = on;
  const ob = st.online_battles || 0, ow = st.online_wins || 0;
  [['o-battles', 'b-battles', nf(ob)], ['o-wins', 'b-wins', nf(ow)], ['o-losses', 'b-losses', nf(ob - ow)],
    ['o-wr', 'b-wr', ob ? pct(st.online_wr) : '—']].forEach(([a, b, v]) => { $(a).textContent = v; $(b).textContent = v; });
  const state = $('o-state');
  const duel = store.get('mode', 'ladder') === 'duel';
  if (on && st.online_room) {
    state.className = 'session-state on';
    $('o-state-title').textContent = t('state_battle');
    $('o-state-sub').textContent = st.online_room;
  } else if (on) {
    state.className = 'session-state wait';
    $('o-state-title').textContent = t(duel ? 'state_challenge' : 'state_search');
    $('o-state-sub').textContent = duel ? store.get('opponent', '') : t('state_search_sub');
  } else {
    state.className = 'session-state';
    $('o-state-title').textContent = t('state_idle');
    $('o-state-sub').textContent = tr ? t('state_idle_training') : t('state_idle_sub');
  }

  renderSideBrain();
  if (S.page === 'stream') renderStream();
  if (S.page === 'battle' && (st.online_room || null) !== S.battleRoom) loadBattle();
}

// ── Entraînement ────────────────────────────────────────────
async function startTraining() {
  const battles = parseInt($('t-battles').value, 10);
  if (!Number.isFinite(battles) || battles < 100) { toast(t('err_battles'), 'bad'); return; }
  $('btn-train-start').disabled = true;
  const format = $('t-format').value;
  const r = await post('/start_training', { battles, checkpoint: parseInt($('t-eval').value, 10), format });
  if (r.error) { toast(r.error, 'bad'); $('btn-train-start').disabled = false; return; }
  store.set('trainBattles', battles);
  store.set('trainEval', $('t-eval').value);
  store.set('trainFormat', format);
  S.trainTotal = 0;
  $('train-term').innerHTML = '';
  S.history = { points: [], evals: [] };
  renderChart();
  toast(t('toast_training_started'), 'good');
  refreshStatus();
}

async function stopTraining() {
  $('btn-train-stop').disabled = true;
  const r = await post('/stop_training');
  if (r.error) { toast(r.error, 'bad'); return; }
  toast(t('toast_training_stopping'), 'warn');
  refreshStatus();
}

function classifyTrainLine(line) {
  if (/Traceback|Error|Erreur/i.test(line)) return 'lose';
  if (/^\[\s*\d+/.test(line)) return line.includes('WIN') ? 'win' : 'lose';
  if (line.includes('PHASE')) return 'phase';
  if (line.includes('Checkpoint')) return 'ckpt';
  return 'info';
}

function classifyOnlineLine(line) {
  if (/Traceback|Error|Erreur/i.test(line)) return 'lose';
  if (/\bWIN\b/.test(line)) return 'win';
  if (/\bLOSE\b/.test(line)) return 'lose';
  if (/checkpoint|Apprentissage/i.test(line)) return 'ckpt';
  if (/^(ROOM|ROOM_END)/.test(line)) return 'me';
  return 'info';
}

function appendLines(term, lines, classify, max = 600) {
  if (!lines.length) return;
  const nearBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 40;
  term.querySelector('.term-empty')?.remove();
  const frag = document.createDocumentFragment();
  lines.forEach((line) => {
    if (!line.trim()) return;
    const d = document.createElement('div');
    const cls = classify(line);
    d.className = cls;
    if (cls !== 'win' && cls !== 'lose' || /Traceback|Error|Erreur/i.test(line)) d.dataset.key = '1';
    d.textContent = line;
    frag.appendChild(d);
  });
  term.appendChild(frag);
  while (term.children.length > max) term.removeChild(term.firstChild);
  if (nearBottom) term.scrollTop = term.scrollHeight;
}

async function pollTrainLogs() {
  const d = await api(`/logs?since=${S.trainTotal}`);
  if (d.error || !Array.isArray(d.lines)) return;
  if (d.total < S.trainTotal) $('train-term').innerHTML = '';
  S.trainTotal = d.total;
  appendLines($('train-term'), d.lines, classifyTrainLine);
  collectStreamEvents(d.lines, 'training');
}

// ── Graphique de progression ────────────────────────────────
async function loadHistory() {
  const d = await api('/train/history');
  if (d.error) return;
  S.history = { points: d.points || [], evals: d.evals || [] };
  renderChart();
}

function renderChart() { drawChart('train-chart'); drawChart('stream-chart'); }

function drawChart(wrapId) {
  const wrap = $(wrapId);
  if (!wrap || !wrap.offsetParent) return;
  const pts = S.history.points.filter((p) => p[0] >= 100);
  const evals = S.history.evals;
  if (pts.length < 2) {
    wrap.innerHTML = `<div class="empty" style="height:100%"><svg><use href="#i-chart"/></svg>${esc(t('chart_empty'))}</div>`;
    return;
  }
  const W = wrap.clientWidth, H = wrap.clientHeight;
  const m = { l: 44, r: 16, t: 12, b: 28 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const xMax = Math.max(pts[pts.length - 1][0], ...evals.map((e) => e[0]), 1);
  const ys = [...pts.map((p) => p[1]), ...evals.map((e) => e[1]), 50];
  const yMin = Math.max(0, Math.floor((Math.min(...ys) - 5) / 10) * 10);
  const yMax = Math.min(100, Math.ceil((Math.max(...ys) + 5) / 10) * 10);
  const x = (v) => m.l + v / xMax * iw;
  const y = (v) => m.t + (1 - (v - yMin) / (yMax - yMin)) * ih;

  let g = '';
  for (let v = yMin; v <= yMax; v += (yMax - yMin) > 40 ? 20 : 10) {
    g += `<line class="gridline" x1="${m.l}" x2="${W - m.r}" y1="${y(v)}" y2="${y(v)}"/>` +
      `<text x="${m.l - 8}" y="${y(v) + 4}" text-anchor="end">${v} %</text>`;
  }
  // Graduations « rondes » (1, 2 ou 5 × 10^k) sur l'axe des combats.
  const raw = xMax / 5, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * mag).find((v) => v >= raw);
  for (let v = 0; v <= xMax; v += step) {
    const px = x(v);
    if (px > W - m.r - 24 && v !== 0) break;
    g += `<text x="${px}" y="${H - 8}" text-anchor="${v === 0 ? 'start' : 'middle'}">${nf(v)}</text>`;
  }
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join('');
  const area = `${line}L${x(pts[pts.length - 1][0]).toFixed(1)},${y(yMin)}L${x(pts[0][0]).toFixed(1)},${y(yMin)}Z`;
  const ref = yMin < 50 && yMax > 50
    ? `<line class="ref" x1="${m.l}" x2="${W - m.r}" y1="${y(50)}" y2="${y(50)}"/><text class="ref-label" x="${W - m.r}" y="${y(50) - 6}" text-anchor="end">${esc(t('chart_ref'))}</text>`
    : '';
  const dots = evals.map((e) => `<circle class="eval" cx="${x(e[0])}" cy="${y(e[1])}" r="5"/>`).join('');
  // Étiquette directe sur la dernière évaluation (la couleur seule ne suffit pas sur fond clair).
  const lastEval = evals[evals.length - 1];
  const evalLabel = lastEval
    ? `<text class="ref-label" style="fill:var(--text-2);font-weight:600" x="${x(lastEval[0])}" y="${y(lastEval[1]) - 10}" text-anchor="${x(lastEval[0]) > W - 60 ? 'end' : 'middle'}">${pct(lastEval[1])}</text>`
    : '';

  wrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(t('chart_title'))}">
    <g class="axis">${g}</g>${ref}<path class="area" d="${area}"/><path class="line" d="${line}"/>${dots}${evalLabel}
    <line class="cross" id="${wrapId}-cx" y1="${m.t}" y2="${m.t + ih}" visibility="hidden"/><circle class="hover-dot" id="${wrapId}-cd" r="4.5" visibility="hidden"/>
    <rect x="${m.l}" y="${m.t}" width="${iw}" height="${ih}" fill="transparent" id="${wrapId}-hit"/></svg><div class="tooltip" id="${wrapId}-tt"></div>`;

  const hit = $(`${wrapId}-hit`), tt = $(`${wrapId}-tt`), cx = $(`${wrapId}-cx`), cd = $(`${wrapId}-cd`);
  const hide = () => { tt.style.display = 'none'; cx.setAttribute('visibility', 'hidden'); cd.setAttribute('visibility', 'hidden'); };
  hit.addEventListener('mouseleave', hide);
  hit.addEventListener('mousemove', (ev) => {
    const rect = wrap.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const bx = (mx - m.l) / iw * xMax;
    let best = pts[0];
    for (const p of pts) if (Math.abs(p[0] - bx) < Math.abs(best[0] - bx)) best = p;
    const near = evals.find((e) => Math.abs(x(e[0]) - x(best[0])) < 14);
    const px = x(best[0]), py = y(best[1]);
    cx.setAttribute('x1', px); cx.setAttribute('x2', px); cx.setAttribute('visibility', 'visible');
    cd.setAttribute('cx', px); cd.setAttribute('cy', py); cd.setAttribute('visibility', 'visible');
    tt.innerHTML = `<div class="tt-title">${esc(t('n_battles_short', { n: nf(best[0]) }))}</div>
      <div class="tt-row"><i class="sw-line" style="width:12px;height:2px;background:var(--series-1)"></i>${esc(t('chart_series_wr'))}<b>${pct(best[1])}</b></div>` +
      (near ? `<div class="tt-row"><i style="width:8px;height:8px;border-radius:50%;background:var(--series-2)"></i>${esc(t('chart_series_eval'))}<b>${pct(near[1])}</b></div>` : '');
    tt.style.display = 'block';
    const left = px + 14 + tt.offsetWidth > W ? px - 14 - tt.offsetWidth : px + 14;
    tt.style.left = `${left}px`;
    tt.style.top = `${Math.max(0, Math.min(H - tt.offsetHeight, py - tt.offsetHeight / 2))}px`;
  });
}

// ── Formats ─────────────────────────────────────────────────
const CUSTOM = '__custom__';
const FORMAT_GROUPS = [
  ['fmt_group_champions', [
    ['gen9championsbssregmd', '[Champions] BSS Reg M-D'], ['gen9championsou', '[Champions] OU'],
    ['gen9championsvgc2026regmd', '[Champions] VGC 2026 Reg M-D'],
  ]],
  ['fmt_group_gen9', [
    ['gen9randombattle', 'Gen 9 Random Battle'], ['gen9randomdoublesbattle', 'Gen 9 Random Doubles Battle'],
    ['gen9ou', 'Gen 9 OU'], ['gen9ubers', 'Gen 9 Ubers'], ['gen9uu', 'Gen 9 UU'], ['gen9ru', 'Gen 9 RU'],
    ['gen9nu', 'Gen 9 NU'], ['gen9pu', 'Gen 9 PU'], ['gen9lc', 'Gen 9 LC'], ['gen9monotype', 'Gen 9 Monotype'],
    ['gen9anythinggoes', 'Gen 9 Anything Goes'], ['gen91v1', 'Gen 9 1v1'], ['gen9doublesou', 'Gen 9 Doubles OU'],
    ['gen9doublesubers', 'Gen 9 Doubles Ubers'], ['gen9vgc2026regf', 'Gen 9 VGC 2026 Reg F'], ['gen9vgc2026regi', 'Gen 9 VGC 2026 Reg I'],
  ]],
  ['fmt_group_natdex', [
    ['gen9nationaldex', 'Gen 9 National Dex'], ['gen9nationaldexubers', 'Gen 9 National Dex Ubers'],
    ['gen9nationaldexuu', 'Gen 9 National Dex UU'], ['gen9nationaldexmonotype', 'Gen 9 National Dex Monotype'],
    ['gen9nationaldexdoubles', 'Gen 9 National Dex Doubles'], ['gen9nationaldexag', 'Gen 9 National Dex AG'],
  ]],
  ['fmt_group_other', [
    ['gen9almostanyability', 'Gen 9 Almost Any Ability'], ['gen9balancedhackmons', 'Gen 9 Balanced Hackmons'],
    ['gen9godlygift', 'Gen 9 Godly Gift'], ['gen9mixandmega', 'Gen 9 Mix and Mega'],
    ['gen9sharedpower', 'Gen 9 Shared Power'], ['gen9stabmons', 'Gen 9 STABmons'],
  ]],
  ['fmt_group_past_random', [8, 7, 6, 5, 4, 3, 2, 1].map((g) => [`gen${g}randombattle`, `Gen ${g} Random Battle`])],
  ['fmt_group_past_ou', [
    ...[8, 7, 6, 5, 4, 3, 2, 1].map((g) => [`gen${g}ou`, `Gen ${g} OU`]),
    ['gen8doublesou', 'Gen 8 Doubles OU'], ['gen7doublesou', 'Gen 7 Doubles OU'], ['gen6doublesou', 'Gen 6 Doubles OU'],
  ]],
];
const KNOWN_FORMATS = new Set(FORMAT_GROUPS.flatMap(([, opts]) => opts.map(([id]) => id)));

function populateFormats(selectId, customId, preferred) {
  const sel = $(selectId);
  sel.innerHTML = FORMAT_GROUPS.map(([label, opts]) =>
    `<optgroup label="${esc(t(label))}">${opts.map(([id, name]) => `<option value="${id}">${name}</option>`).join('')}</optgroup>`).join('') +
    `<option value="${CUSTOM}">${esc(t('format_custom'))}</option>`;
  if (KNOWN_FORMATS.has(preferred)) {
    sel.value = preferred;
  } else {
    sel.value = CUSTOM;
    $(customId).value = preferred && preferred !== CUSTOM ? preferred : '';
  }
  $(`${customId}-wrap`).hidden = sel.value !== CUSTOM;
}

function getFormat(selectId, customId) {
  const v = $(selectId).value;
  return v === CUSTOM ? toId($(customId).value) : v;
}

const formatNeedsTeam = (fmt) => !!fmt && !['random', 'battlefactory', 'challengecup', 'hackmonscup'].some((k) => fmt.includes(k));
const formatKey = (fmt) => (fmt || '').toLowerCase().replace(/^gen\d+/, '') || fmt;

// ── Équipes ─────────────────────────────────────────────────
async function loadTeams(retries = 0) {
  const d = await api('/teams');
  // Au démarrage, le serveur Python peut ne pas être prêt : on réessaie.
  if (d.error) { if (retries > 0) setTimeout(() => loadTeams(retries - 1), 2000); return; }
  setTeams(d);
}

function setTeams(payload) {
  S.teams = payload && payload.formats ? { formats: payload.formats, flat: payload.flat || {} } : { formats: {}, flat: {} };
  renderTeamPresets();
  onFormatChange();
  renderTeamManager();
}

const teamsFor = (fmt) => (S.teams.formats[formatKey(fmt)] || {}).teams || [];
function defaultTeam(fmt) {
  const bucket = S.teams.formats[formatKey(fmt)];
  if (!bucket) return null;
  return (bucket.teams || []).find((x) => x.id === bucket.default || x.is_default) || (bucket.teams || [])[0] || null;
}

function teamSpecies(text) {
  return String(text || '').split(/\r?\n\s*\r?\n/).map((block) => {
    const first = block.trim().split(/\r?\n/)[0] || '';
    if (!first) return '';
    let name = first.split('@')[0].trim().replace(/\s*\((M|F)\)\s*$/, '');
    const nick = name.match(/\(([^)]+)\)\s*$/);
    if (nick) name = nick[1];
    return name.trim();
  }).filter(Boolean);
}

function renderTeamPresets() {
  const fmt = getFormat('o-fmt', 'o-fmt-custom');
  const sel = $('o-team-preset');
  const prev = sel.value;
  const teams = teamsFor(fmt);
  sel.innerHTML = `<option value="">${esc(t('team_manual'))}</option>` +
    teams.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}${x.is_default ? ' · ' + esc(t('default')) : ''}</option>`).join('');
  if (teams.some((x) => x.id === prev)) sel.value = prev;
}

function onFormatChange() {
  const fmt = getFormat('o-fmt', 'o-fmt-custom');
  $('o-fmt-custom-wrap').hidden = $('o-fmt').value !== CUSTOM;
  if (fmt) store.set('format', fmt);
  const needs = formatNeedsTeam(fmt);
  $('o-team-wrap').hidden = !needs;
  if (!needs) return;
  renderTeamPresets();
  const def = defaultTeam(fmt);
  const area = $('o-team');
  if (def && (!area.value.trim() || area.dataset.auto === '1')) {
    $('o-team-preset').value = def.id;
    area.value = def.team;
    area.dataset.auto = '1';
  } else if (!def && area.dataset.auto === '1') {
    area.value = '';
    $('o-team-preset').value = '';
  }
  const n = teamSpecies(area.value).length;
  $('o-team-note').textContent = area.value.trim()
    ? t('team_detected', { n })
    : t('team_required');
}

function renderTeamManager() {
  const fmt = getFormat('tm-fmt', 'tm-fmt-custom');
  $('tm-fmt-custom-wrap').hidden = $('tm-fmt').value !== CUSTOM;
  const list = $('tm-list');
  const teams = fmt ? teamsFor(fmt) : [];
  if (S.teamEditId && !teams.some((x) => x.id === S.teamEditId)) S.teamEditId = '';
  list.innerHTML = teams.length
    ? teams.map((x) => `<button class="team-item${x.id === S.teamEditId ? ' sel' : ''}" data-team="${esc(x.id)}">
        <div class="ti-head"><b>${esc(x.name || x.id)}</b>${x.is_default ? `<span class="badge good">${esc(t('default'))}</span>` : ''}</div>
        <div class="ti-mons">${esc(teamSpecies(x.team).join(' · ') || '—')}</div></button>`).join('')
    : `<div class="empty"><svg><use href="#i-team"/></svg>${esc(t(fmt ? 'teams_empty' : 'teams_pick_format'))}</div>`;
  $('tm-editor-title').textContent = t(S.teamEditId ? 'team_edit' : 'team_new');
  $('tm-delete').hidden = !S.teamEditId;
  updateTeamCount();
}

function updateTeamCount() {
  const n = teamSpecies($('tm-team').value).length;
  $('tm-count').textContent = $('tm-team').value.trim() ? t('team_detected', { n }) : '';
}

function editTeam(id) {
  const fmt = getFormat('tm-fmt', 'tm-fmt-custom');
  const x = teamsFor(fmt).find((e) => e.id === id);
  if (!x) return;
  S.teamEditId = id;
  $('tm-name').value = x.name || '';
  $('tm-team').value = x.team || '';
  $('tm-default').checked = !!x.is_default;
  renderTeamManager();
}

function newTeam() {
  S.teamEditId = '';
  $('tm-name').value = '';
  $('tm-team').value = '';
  $('tm-default').checked = !teamsFor(getFormat('tm-fmt', 'tm-fmt-custom')).length;
  renderTeamManager();
  $('tm-name').focus();
}

async function saveTeam() {
  const format = getFormat('tm-fmt', 'tm-fmt-custom');
  const name = $('tm-name').value.trim();
  const team = $('tm-team').value.trim();
  if (!format) return toast(t('err_format'), 'bad');
  if (!name) return toast(t('err_team_name'), 'bad');
  if (!team) return toast(t('err_team_empty'), 'bad');
  const r = await post('/teams', { format, name, team, team_id: S.teamEditId, set_default: $('tm-default').checked });
  if (r.error || !r.ok) return toast(r.error || t('err_generic'), 'bad');
  S.teamEditId = r.team_id || S.teamEditId;
  setTeams(r.teams);
  toast(t('toast_team_saved'), 'good');
}

async function deleteTeam() {
  if (!S.teamEditId || !confirm(t('confirm_delete_team'))) return;
  const r = await api('/teams', { method: 'DELETE', body: { format: getFormat('tm-fmt', 'tm-fmt-custom'), team_id: S.teamEditId } });
  if (r.error || !r.ok) return toast(r.error || t('err_generic'), 'bad');
  S.teamEditId = '';
  $('tm-name').value = ''; $('tm-team').value = ''; $('tm-default').checked = false;
  setTeams(r.teams);
  toast(t('toast_team_deleted'), 'warn');
}

// ── Message d'intro ─────────────────────────────────────────
const INTRO_PRESETS = [
  ['intro_feedback', 'GLHF, I am an AI created by Rei. My goal is to train by playing against players. If possible, please add me on Discord to give feedback: rei2027. Commands: $help'],
  ['intro_info', 'GLHF, I am an AI created by Rei. My goal is to train by playing against players. For any questions, their Discord is: rei2027. Commands: $help'],
  ['intro_short', 'GLHF, I am an AI created by Rei. I am training by playing on ladder. Feedback on Discord: rei2027. Commands: $help'],
  ['intro_none', ''],
];

function populateIntroPresets() {
  const sel = $('o-intro-preset');
  const message = store.get('intro', INTRO_PRESETS[0][1]);
  sel.innerHTML = INTRO_PRESETS.map(([key]) => `<option value="${key}">${esc(t(key))}</option>`).join('') +
    `<option value="custom">${esc(t('intro_custom'))}</option>`;
  $('o-intro').value = message;
  syncIntroPreset();
}

function syncIntroPreset() {
  const found = INTRO_PRESETS.find(([, text]) => text === $('o-intro').value.trim());
  $('o-intro-preset').value = found ? found[0] : 'custom';
  $('o-intro').hidden = $('o-intro-preset').value === 'intro_none';
}

// ── En ligne ────────────────────────────────────────────────
function setMode(mode) {
  store.set('mode', mode);
  setSegmented($('o-mode'), mode);
  $('o-opponent-wrap').hidden = mode !== 'duel';
  $('o-n-label').textContent = t(mode === 'duel' ? 'n_duels' : 'n_battles');
}

async function startOnline() {
  const mode = store.get('mode', 'ladder');
  const format = getFormat('o-fmt', 'o-fmt-custom');
  const opponent = $('o-opponent').value.trim();
  const team = formatNeedsTeam(format) ? $('o-team').value.trim() : '';
  const n = parseInt($('o-n').value, 10);
  if (!format) return toast(t('err_format'), 'bad');
  if (mode === 'duel' && !opponent) { $('o-opponent').focus(); return toast(t('err_opponent'), 'bad'); }
  if (formatNeedsTeam(format) && !team) { $('o-team').focus(); return toast(t('team_required'), 'bad'); }
  if (!Number.isFinite(n) || n < 1) return toast(t('err_battles'), 'bad');

  $('btn-online-start').disabled = true;
  const r = await post('/start_online', {
    checkpoint: S.selCp, n_battles: n, username: $('o-user').value.trim() || 'IAASUKA',
    password: $('o-pass').value, mode, opponent, learn_online: $('o-learn').checked,
    format, team, intro_message: $('o-intro').hidden ? '' : $('o-intro').value.trim(),
  });
  if (r.error) { toast(r.error, 'bad'); $('btn-online-start').disabled = false; return; }
  S.onlineTotal = 0;
  S.botName = '';
  $('online-term').innerHTML = '';
  if (r.saved_team_key) loadTeams();
  toast(t(mode === 'duel' ? 'toast_duel_started' : 'toast_online_started', { name: opponent }), 'good');
  refreshStatus();
}

async function stopOnline(soft) {
  const r = await post(soft ? '/stop_online_after_battle' : '/stop_online');
  if (r.error) return toast(r.error, 'bad');
  toast(t(soft ? 'toast_stop_after' : 'toast_online_stopped'), 'warn');
  refreshStatus();
}

async function pollOnlineLogs() {
  const d = await api(`/online/logs?since=${S.onlineTotal}`);
  if (d.error || !Array.isArray(d.lines)) return;
  if (d.total < S.onlineTotal) $('online-term').innerHTML = '';
  S.onlineTotal = d.total;
  d.lines.forEach((l) => {
    const m = l.match(/^Connecte en tant que (.+)$/);
    if (m) S.botName = m[1].trim();
  });
  appendLines($('online-term'), d.lines.filter((l) => !/^(ROOM:|ROOM_END)/.test(l)), classifyOnlineLine, 400);
  collectStreamEvents(d.lines, 'online');
}

// ── Combat en direct (WebSocket vers le serveur officiel) ───
const B = { room: null, ws: null, wsUrl: 'wss://sim3.psim.us/showdown/websocket', url: null, botSide: 'p1', sides: {}, connected: false };

function sideState() { return { name: '', size: 6, roster: {}, active: {} }; }

function battleLog(text, cls = '') {
  const term = $('battle-log');
  term.querySelector('.term-empty')?.remove();
  const near = term.scrollHeight - term.scrollTop - term.clientHeight < 40;
  const d = document.createElement('div');
  d.className = cls;
  d.textContent = text;
  term.appendChild(d);
  while (term.children.length > 400) term.removeChild(term.firstChild);
  if (near) term.scrollTop = term.scrollHeight;
}

// L'élément affiché : "p1" = carte du bot, "p2" = carte adverse.
const uiSide = (side) => (side === B.botSide ? 'p1' : 'p2');
const sideOf = (ref) => (String(ref || '').startsWith('p1') ? 'p1' : 'p2');
const monName = (raw) => String(raw || '').split(',')[0].trim();

function resetBattleView() {
  B.sides = { p1: sideState(), p2: sideState() };
  B.botSide = 'p1';
  ['p1', 'p2'].forEach((p) => {
    $(`${p}-name`).textContent = '—';
    $(`${p}-poke`).textContent = '—';
    $(`${p}-hp`).style.width = '0%';
    $(`${p}-hp`).style.background = 'var(--good)';
    $(`${p}-hp-txt`).textContent = '—';
    $(`${p}-team`).innerHTML = '';
  });
  $('b-result').hidden = true;
}

function renderPips(side) {
  const st = B.sides[side];
  const el = $(`${uiSide(side)}-team`);
  const names = Object.keys(st.roster);
  let html = names.slice(0, st.size).map((n) => `<span class="pip${st.roster[n] ? '' : ' ko'}" title="${esc(n)}"></span>`).join('');
  for (let i = names.length; i < st.size; i++) html += '<span class="pip unknown"></span>';
  el.innerHTML = html;
}

function setHP(side, name, hp) {
  const ui = uiSide(side);
  if (name) $(`${ui}-poke`).textContent = name;
  let p = null;
  if (/fnt/.test(hp) || hp === '0') { p = 0; $(`${ui}-hp-txt`).textContent = t('ko'); }
  else if (hp && hp.includes('/')) {
    const [cur, max] = hp.split('/').map(Number);
    p = max > 0 ? Math.round(cur / max * 100) : 0;
    $(`${ui}-hp-txt`).textContent = max === 100 ? `${p} %` : `${cur}/${max} · ${p} %`;
  }
  if (p === null) return;
  $(`${ui}-hp`).style.width = `${p}%`;
  $(`${ui}-hp`).style.background = p > 50 ? 'var(--good)' : p > 20 ? 'var(--warn)' : 'var(--bad)';
}

function handleBattleLine(line) {
  if (!line.startsWith('|')) return;
  const parts = line.slice(1).split('|');
  const cmd = parts[0];
  const who = (side) => (side === B.botSide ? t('side_bot') : t('side_opp'));
  switch (cmd) {
    case 'player': {
      const side = parts[1], name = parts[2];
      if (!name || !B.sides[side]) break;
      B.sides[side].name = name;
      const bot = toId(S.botName || store.get('username', ''));
      if (bot && toId(name).startsWith(bot.slice(0, 12))) {
        if (B.botSide !== side) {
          B.botSide = side;
          ['p1', 'p2'].forEach((s) => { if (B.sides[s].name) $(`${uiSide(s)}-name`).textContent = B.sides[s].name; renderPips(s); });
        }
      }
      $(`${uiSide(side)}-name`).textContent = name;
      break;
    }
    case 'teamsize': {
      const n = Number(parts[2]);
      if (B.sides[parts[1]] && n > 0) { B.sides[parts[1]].size = n; renderPips(parts[1]); }
      break;
    }
    case 'poke': {
      const side = parts[1];
      if (B.sides[side]) { B.sides[side].roster[monName(parts[2])] = true; renderPips(side); }
      break;
    }
    case 'switch': case 'drag': {
      const side = sideOf(parts[1]);
      const name = monName(parts[2]);
      B.sides[side].active[parts[1].split(':')[0]] = name;
      if (!(name in B.sides[side].roster)) B.sides[side].roster[name] = true;
      renderPips(side);
      setHP(side, name, (parts[3] || '').split(' ')[0]);
      battleLog(`⇄ ${who(side)} : ${name}`, side === B.botSide ? 'me' : 'info');
      break;
    }
    case '-damage': case '-heal': {
      const side = sideOf(parts[1]);
      setHP(side, null, (parts[2] || '').split(' ')[0]);
      break;
    }
    case 'faint': {
      const side = sideOf(parts[1]);
      const name = B.sides[side].active[parts[1].split(':')[0]] || monName(parts[1].split(':')[1]);
      B.sides[side].roster[name] = false;
      renderPips(side);
      setHP(side, null, '0 fnt');
      battleLog(`✖ ${t('fainted', { name })}`, side === B.botSide ? 'lose' : 'win');
      break;
    }
    case 'move': {
      const side = sideOf(parts[1]);
      battleLog(`${who(side)} → ${parts[2] || '?'}`, side === B.botSide ? 'me' : '');
      break;
    }
    case '-supereffective': battleLog(`  ${t('super_effective')}`, 'phase'); break;
    case '-crit': battleLog(`  ${t('crit')}`, 'phase'); break;
    case '-terastallize': battleLog(`✦ ${t('tera', { type: parts[2] || '' })}`, 'ckpt'); break;
    case 'turn': battleLog(`— ${t('turn', { n: parts[1] })} —`, 'ckpt'); break;
    case 'win': {
      const winner = parts[1];
      const won = toId(winner) === toId(B.sides[B.botSide].name);
      const box = $('b-result');
      box.hidden = false;
      box.className = 'callout ' + (won ? 'info' : 'warn');
      box.innerHTML = `<svg><use href="#${won ? 'i-star' : 'i-warn'}"/></svg><span></span>`;
      box.querySelector('span').textContent = t(won ? 'battle_won' : 'battle_lost', { name: winner });
      battleLog(`★ ${t('winner', { name: winner })}`, won ? 'win' : 'lose');
      break;
    }
    case 'tie': battleLog(t('tie'), 'phase'); break;
    case 'error': battleLog(`✖ ${parts[1] || ''}`, 'lose'); break;
    default: break;
  }
}

function connectBattle(room) {
  if (B.ws) { try { B.ws.close(); } catch {} }
  B.room = room;
  resetBattleView();
  $('battle-log').innerHTML = '';
  const ws = new WebSocket(B.wsUrl);
  B.ws = ws;
  let joined = false;
  ws.onopen = () => { B.connected = true; renderBattleHeader(); };
  ws.onclose = () => { if (B.ws === ws) { B.connected = false; B.ws = null; renderBattleHeader(); } };
  ws.onerror = () => battleLog(t('ws_error'), 'lose');
  ws.onmessage = (e) => {
    let data = String(e.data), roomId = '';
    if (data.startsWith('>')) { const nl = data.indexOf('\n'); roomId = data.slice(1, nl); data = data.slice(nl + 1); }
    if (!joined && data.includes('|challstr|')) {
      joined = true;
      ws.send(`|/join ${room}`); // spectateur invité : pas besoin de compte
      return;
    }
    if (roomId === room) data.split('\n').forEach(handleBattleLine);
  };
}

function renderBattleHeader() {
  const running = S.status && S.status.online;
  $('b-title').textContent = B.room ? t('battle_live') : running ? t('state_search') : t('battle_idle');
  $('b-room').textContent = B.room || (running ? t('state_search_sub') : t('battle_idle_sub'));
  $('b-open').disabled = !B.room;
  const ws = $('b-ws');
  ws.hidden = !B.room;
  ws.className = 'badge ' + (B.connected ? 'good' : '');
  ws.textContent = t(B.connected ? 'ws_connected' : 'ws_disconnected');
}

async function loadBattle() {
  const d = await api('/online/current-battle');
  if (d.error) return;
  if (d.ws_url) B.wsUrl = d.ws_url;
  B.url = d.url || null;
  const room = d.room || null;
  S.battleRoom = room;
  if (room && room !== B.room) connectBattle(room);
  if (!room && B.room) {
    // Combat terminé : on garde l'affichage, on ferme la connexion.
    if (B.ws) { try { B.ws.close(); } catch {} }
    B.room = null;
  }
  renderBattleHeader();
}

// ── Statistiques ────────────────────────────────────────────
async function loadStats() {
  const d = await api(S.statsSrc === 'online' ? '/online/stats' : '/stats');
  if (d.error) return;
  const total = d.total_battles || 0, wins = d.total_wins || 0, losses = d.total_losses || 0;
  $('s-total').textContent = nf(total);
  $('s-wins').textContent = nf(wins);
  $('s-losses').textContent = nf(losses);
  $('s-wins-sub').textContent = total ? pct(wins / total * 100) : '';
  $('s-losses-sub').textContent = total ? pct(losses / total * 100) : '';
  $('s-best').textContent = total ? pct(d.best_wr) : '—';
  const bff = d.total_bot_ff || 0, off = d.total_opponent_ff || 0;
  $('s-ff').textContent = nf(bff + off);
  $('s-ff-sub').textContent = t('ff_detail', { bot: nf(bff), opp: nf(off) });
  const sessions = (d.sessions || []).slice().reverse();
  $('s-body').innerHTML = sessions.length
    ? sessions.map((s) => {
      const wr = Number(s.wr) || 0;
      const cls = wr >= 50 ? 'good' : wr >= 35 ? 'warn' : 'bad';
      return `<tr><td>${s.is_live ? `<span class="badge accent">${esc(t('live'))}</span>` : esc(s.date)}</td>
        <td class="num">${nf(s.battles)}</td><td class="num">${nf(s.wins)}</td><td class="num">${nf(s.losses)}</td>
        <td class="num"><span class="badge ${cls}">${pct(wr)}</span></td><td class="num">${s.level || 0}</td></tr>`;
    }).join('')
    : `<tr><td colspan="6"><div class="empty" style="border:0">${esc(t(S.statsSrc === 'online' ? 'stats_empty_online' : 'stats_empty_training'))}</div></td></tr>`;
}

async function resetStats() {
  if (!confirm(t('confirm_reset_stats'))) return;
  const r = await post('/reset_stats');
  if (r.error) return toast(r.error, 'bad');
  toast(t('toast_stats_reset'), 'warn');
  loadStats();
}

// ── Mises à jour de l'application ───────────────────────────
let lastAppInfo = null;
let updDismissed = null;
let updPoll = null;

async function appInfo() { const d = await api('/api/next/app'); return d.error ? null : d; }

function renderUpdate(d) {
  lastAppInfo = d;
  if (!d) return;
  if (d.version) $('app-version').textContent = `IAASUKA Next v${d.version}`;
  if (!d.desktop) return;
  const u = d.update || {};
  const busy = u.status === 'downloading' || u.status === 'installing';
  const show = (u.available && u.latest !== updDismissed) || busy;
  $('upd').hidden = !show;
  if (!show) return;
  $('upd-version').textContent = 'v' + (u.latest || '');
  $('upd-bar').hidden = !busy;
  $('upd-install').disabled = busy;
  $('upd-later').hidden = busy;
  const p = Math.round((u.progress || 0) * 100);
  if (u.status === 'downloading') { $('upd-msg').textContent = t('upd_downloading', { p }); $('upd-fill').style.width = `${p}%`; }
  else if (u.status === 'installing') { $('upd-msg').textContent = t('upd_installing'); $('upd-fill').style.width = '100%'; }
  else if (u.status === 'error') $('upd-msg').textContent = t('upd_error', { e: u.error || '?' });
  else $('upd-msg').textContent = t('upd_msg');
}

async function installUpdate() {
  $('upd-install').disabled = true;
  const r = await post('/next/app/install-update');
  if (r.error) { $('upd-msg').textContent = t('upd_error', { e: r.error }); $('upd-install').disabled = false; return; }
  clearInterval(updPoll);
  updPoll = setInterval(async () => renderUpdate(await appInfo()), 700);
}


// ── Mode stream (écran plein pour partage d'écran) ──────────
const STREAM = { training: { results: [], events: [] }, online: { results: [], events: [] } };

function collectStreamEvents(lines, source) {
  const bucket = STREAM[source];
  const time = new Date().toLocaleTimeString(I18N.locale(), { hour: '2-digit', minute: '2-digit' });
  lines.forEach((line) => {
    let m;
    if (source === 'training' && (m = line.match(/^\[\s*(\d+)\s*\/\s*\d+\]\s*(WIN|LOSE).*?\|\s*vs\s+(.+?)\s*\|/))) {
      bucket.results.push({ win: m[2] === 'WIN', opp: m[3].replace(/^vs\s+/, '') });
    } else if (source === 'online' && (m = line.match(/^Combat\s+(\d+):\s*(WIN|LOSE)/))) {
      bucket.results.push({ win: m[2] === 'WIN', opp: '' });
      bucket.events.push({ time, text: line, kind: m[2] === 'WIN' ? 'good' : 'bad' });
    } else if (source === 'training' && (m = line.match(/Checkpoint -> (\S+) \| Niveau: (\d+)\/100 \| Eval vs Heuristique: ([\d.]+)%(.*)/))) {
      const record = /nouveau record/.test(m[4]);
      bucket.events.push({ time, kind: record ? 'good' : 'info',
        text: t(record ? 'stream_ev_record' : 'stream_ev_eval', { v: pct(Number(m[3])) }) });
    } else if (source === 'training' && /\*\*\* PHASE (\d)/.test(line)) {
      const ph = line.match(/\*\*\* PHASE (\d)/)[1];
      bucket.events.push({ time, kind: 'info', text: t('stream_ev_phase', { name: t(`phase_${ph}`) }) });
    }
  });
  if (bucket.results.length > 60) bucket.results.splice(0, bucket.results.length - 60);
  if (bucket.events.length > 30) bucket.events.splice(0, bucket.events.length - 30);
  if (S.page === 'stream') renderStreamLists();
}

function streamSource() {
  const st = S.status || {};
  return st.online && !st.training ? 'online' : 'training';
}

function renderStream() {
  if (S.page !== 'stream') return;
  const st = S.status || {};
  const src = streamSource();
  const live = src === 'online' ? !!st.online : !!st.training;
  $('st-state').textContent = t(live ? (src === 'online' ? (st.online_room ? 'state_battle' : 'stream_online') : 'stream_training') : 'stream_idle');
  $('st-live').classList.toggle('on', live);
  const brain = st.active_brain || selectedBrain() || st.default_brain;
  $('st-brain').textContent = brain ? `${brainLabel(brain)} · ${t('level_of', { n: brain.level || 0 })}` : '';
  const tiles = src === 'online'
    ? [
      [t('battles'), nf(st.online_battles || 0), st.online_room || ''],
      [t('wins'), nf(st.online_wins || 0), ''],
      [t('losses'), nf((st.online_battles || 0) - (st.online_wins || 0)), ''],
      [t('winrate'), st.online_battles ? pct(st.online_wr) : '—', ''],
    ]
    : [
      [t('kpi_battles'), nf(st.battles || 0), st.target ? t('of_target', { n: nf(st.target) }) + (st.training && st.speed && st.target > st.battles ? ' · ' + t('remaining', { d: duration((st.target - st.battles) / st.speed * 3600) }) : '') : ''],
      [t('kpi_wr100'), st.battles ? pct(st.wr100) : '—', st.battles ? t('wr_session', { v: pct(st.wr_total) }) : ''],
      [t('kpi_eval'), st.last_eval !== null && st.last_eval !== undefined ? pct(st.last_eval) : '—', t('kpi_eval_sub')],
      [t('kpi_speed'), st.speed ? nf(st.speed) : '—', t('per_hour')],
    ];
  $('st-kpis').innerHTML = tiles.map(([label, value, sub]) =>
    `<div class="st-kpi"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div><div class="sub">${esc(sub)}</div></div>`).join('');
  const progress = src === 'training' && st.target ? Math.min(100, (st.battles || 0) / st.target * 100) : 0;
  $('st-progress').style.width = `${progress}%`;
  $('st-progress-wrap').hidden = src !== 'training' || !st.target;
  $('st-chart-card').hidden = src !== 'training';
  if (src === 'training') drawChart('stream-chart');
  renderStreamLists();
}

function renderStreamLists() {
  const bucket = STREAM[streamSource()];
  const recent = bucket.results.slice(-24);
  const wins = recent.filter((r) => r.win).length;
  $('st-results').innerHTML = recent.length
    ? recent.map((r) => `<span class="res ${r.win ? 'w' : 'l'}" title="${esc(r.opp)}">${r.win ? t('res_w') : t('res_l')}</span>`).join('')
    : `<span class="muted">${esc(t('stream_no_results'))}</span>`;
  $('st-results-sum').textContent = recent.length ? t('stream_recent_sum', { w: wins, n: recent.length }) : '';
  $('st-events').innerHTML = bucket.events.length
    ? bucket.events.slice().reverse().slice(0, 8).map((e) =>
      `<div class="ev ${e.kind}"><time>${esc(e.time)}</time><span>${esc(e.text)}</span></div>`).join('')
    : `<div class="muted">${esc(t('stream_no_events'))}</div>`;
}

function enterStream() {
  S.beforeStream = S.page === 'stream' ? 'training' : S.page;
  showPage('stream');
  if (document.documentElement.requestFullscreen && !document.fullscreenElement) {
    document.documentElement.requestFullscreen().catch(() => {});
  }
}

function exitStream() {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  showPage(S.beforeStream && S.beforeStream !== 'stream' ? S.beforeStream : 'training');
}

// ── Branchements ────────────────────────────────────────────
function bind() {
  $('stream-btn').addEventListener('click', enterStream);
  $('st-exit').addEventListener('click', exitStream);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && S.page === 'stream') exitStream(); });
  document.querySelectorAll('.nav-item').forEach((b) => b.addEventListener('click', () => showPage(b.dataset.page)));
  document.addEventListener('click', (e) => {
    const go = e.target.closest('[data-goto]');
    if (go) showPage(go.dataset.goto);
    const use = e.target.closest('[data-use]');
    if (use) setBrain(use.dataset.use, true);
    const team = e.target.closest('[data-team]');
    if (team) editTeam(team.dataset.team);
  });

  // Entraînement
  $('t-battles').value = store.get('trainBattles', 20000);
  $('t-eval').value = store.get('trainEval', '5000');
  $('t-format').value = store.get('trainFormat', 'gen9randombattle');
  const fmtHint = () => { $('t-format-hint').hidden = !$('t-format').value.includes('bss'); };
  $('t-format').addEventListener('change', fmtHint);
  fmtHint();
  $('btn-train-start').addEventListener('click', startTraining);
  $('btn-train-stop').addEventListener('click', stopTraining);
  $('log-filter').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    setSegmented($('log-filter'), b.dataset.f);
    $('train-term').classList.toggle('key-only', b.dataset.f === 'key');
  });
  $('log-clear').addEventListener('click', () => { $('train-term').innerHTML = ''; });

  // En ligne
  $('o-user').value = store.get('username', '');
  $('o-user').addEventListener('input', () => store.set('username', $('o-user').value.trim()));
  $('o-opponent').value = store.get('opponent', '');
  $('o-opponent').addEventListener('input', () => store.set('opponent', $('o-opponent').value.trim()));
  $('o-n').value = store.get('onlineN', 10);
  $('o-n').addEventListener('change', () => store.set('onlineN', parseInt($('o-n').value, 10) || 10));
  $('o-learn').checked = store.get('learn', true);
  $('o-learn').addEventListener('change', () => store.set('learn', $('o-learn').checked));
  $('o-pass-toggle').addEventListener('click', () => {
    const show = $('o-pass').type === 'password';
    $('o-pass').type = show ? 'text' : 'password';
    $('o-pass-toggle').innerHTML = `<svg><use href="#${show ? 'i-eye-off' : 'i-eye'}"/></svg>`;
  });
  $('o-mode').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setMode(b.dataset.v); });
  $('o-fmt').addEventListener('change', () => { $('o-team').dataset.auto = '1'; onFormatChange(); });
  $('o-fmt-custom').addEventListener('input', () => { $('o-team').dataset.auto = '1'; onFormatChange(); });
  $('o-cp').addEventListener('change', () => setBrain($('o-cp').value));
  $('o-team-preset').addEventListener('change', () => {
    const x = teamsFor(getFormat('o-fmt', 'o-fmt-custom')).find((e) => e.id === $('o-team-preset').value);
    if (x) { $('o-team').value = x.team; $('o-team').dataset.auto = '1'; }
    onFormatChange();
  });
  $('o-team').addEventListener('input', () => {
    $('o-team').dataset.auto = '0';
    const x = teamsFor(getFormat('o-fmt', 'o-fmt-custom')).find((e) => e.id === $('o-team-preset').value);
    if (x && x.team !== $('o-team').value) $('o-team-preset').value = '';
    $('o-team-note').textContent = $('o-team').value.trim() ? t('team_detected', { n: teamSpecies($('o-team').value).length }) : t('team_required');
  });
  $('o-intro-preset').addEventListener('change', () => {
    const p = INTRO_PRESETS.find(([k]) => k === $('o-intro-preset').value);
    if (p) $('o-intro').value = p[1];
    $('o-intro').hidden = $('o-intro-preset').value === 'intro_none';
    if ($('o-intro-preset').value === 'custom') $('o-intro').focus();
    store.set('intro', $('o-intro').value);
  });
  $('o-intro').addEventListener('input', () => { store.set('intro', $('o-intro').value); syncIntroPreset(); });
  $('btn-online-start').addEventListener('click', startOnline);
  $('btn-online-soft').addEventListener('click', () => stopOnline(true));
  $('btn-online-stop').addEventListener('click', () => stopOnline(false));

  // Combat
  $('b-open').addEventListener('click', () => {
    if (B.room) window.open(B.url || `https://play.pokemonshowdown.com/${B.room}`, '_blank', 'width=1200,height=800');
  });
  $('b-reconnect').addEventListener('click', () => { if (B.room) connectBattle(B.room); else loadBattle(); });

  // Équipes
  $('tm-fmt').addEventListener('change', () => { S.teamEditId = ''; renderTeamManager(); });
  $('tm-fmt-custom').addEventListener('input', () => { S.teamEditId = ''; renderTeamManager(); });
  $('tm-new').addEventListener('click', newTeam);
  $('tm-save').addEventListener('click', saveTeam);
  $('tm-delete').addEventListener('click', deleteTeam);
  $('tm-team').addEventListener('input', updateTeamCount);

  // Stats
  $('stats-src').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    S.statsSrc = b.dataset.v;
    setSegmented($('stats-src'), S.statsSrc);
    loadStats();
  });
  $('stats-reset').addEventListener('click', resetStats);

  // Mise à jour
  $('upd-later').addEventListener('click', () => { updDismissed = (lastAppInfo?.update || {}).latest; $('upd').hidden = true; });
  $('upd-install').addEventListener('click', installUpdate);

  let resizeTimer;
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderChart, 120); });
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderChart, 80); });
    ['train-chart', 'stream-chart'].forEach((id) => { const el = $(id); if (el) ro.observe(el); });
  }
}

// ── Démarrage ───────────────────────────────────────────────
async function init() {
  setupAppearance();
  I18N.init(onLanguageChange);
  bind();
  populateFormats('o-fmt', 'o-fmt-custom', store.get('format', 'gen9randombattle'));
  const lastFormat = store.get('format', '');
  populateFormats('tm-fmt', 'tm-fmt-custom', formatNeedsTeam(lastFormat) ? lastFormat : 'gen9ou');
  populateIntroPresets();
  setMode(store.get('mode', 'ladder'));
  $('o-team').dataset.auto = '1';
  I18N.apply();
  onLanguageChange();
  showPage(location.hash.slice(1) || store.get('page', 'training'));
  window.addEventListener('hashchange', () => showPage(location.hash.slice(1)));

  await refreshStatus();
  loadTeams(30);
  pollTrainLogs();
  pollOnlineLogs();
  loadHistory();

  setInterval(refreshStatus, 2000);
  setInterval(() => { if (S.page === 'training' || S.page === 'stream' || S.status?.training) pollTrainLogs(); }, 1500);
  setInterval(pollOnlineLogs, 1500);
  setInterval(() => { if (S.page === 'training' || S.page === 'stream') loadHistory(); }, 5000);
  setInterval(() => { if (S.page === 'stats') loadStats(); }, 4000);
  setInterval(() => { if (S.page === 'battle') loadBattle(); }, 1500);

  renderUpdate(await appInfo());
  updPoll = setInterval(async () => renderUpdate(await appInfo()), 60000);
}

document.addEventListener('DOMContentLoaded', init);
