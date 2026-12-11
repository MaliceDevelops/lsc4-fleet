'use strict';
// The settings page: reads /api/settings, saves with POSTs that carry X-Portal (server.py refuses any other). Keys go
// one way only: typed here, stored by the server, never sent back.
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const CONNECT = { direct: 'API key, direct', litellm: 'API key or cloud login, through LiteLLM', 'claude-cli': 'Claude subscription (claude CLI)', 'codex-cli': 'ChatGPT subscription (codex CLI)' };
let V = null;   // the last /api/settings answer

async function api(path, body) {
  const r = await fetch(path, body === undefined ? { cache: 'no-store' } : {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Portal': '1' }, body: JSON.stringify(body) });
  const o = await r.json().catch(() => ({ error: 'the portal answered ' + r.status }));
  $('#err').hidden = !o.error;
  $('#err').textContent = o.error || '';
  if (o.error) throw new Error(o.error);
  return o;
}

const field = (a, k, label, help, attrs = '') => `<label>${label}<input data-k="${k}" value="${esc(a[k] ?? '')}" ${attrs} spellcheck="false">${help ? `<small>${help}</small>` : ''}</label>`;

function agentForm(a, i) {
  const p = V.presets[a.preset] || {}, cli = a.connect.endsWith('-cli'), nokey = p.nokey || cli;
  const run = V.running.includes(a.name);
  const keys = (a.keys || []).map((k, n) => `<span class="chip ${k.set ? '' : 'lo'}">key ${n + 1} ${k.set ? 'saved' : 'empty'} <a href="#" data-drop="${esc(k.name)}" title="Remove this key">✕</a></span>`).join(' ');
  return `<div class="agent-form" data-i="${i}">
    <div class="row-h"><b>${esc(a.name || 'new agent')}</b> <span class="muted small">${esc(p.label || 'custom')}${run ? ' · <span class="ok">running</span>' : ''}</span>
      <label class="inline small"><input type="checkbox" data-k="enabled" ${a.enabled === false ? '' : 'checked'}> enabled</label></div>
    <div class="form two">
      ${field(a, 'name', 'Name', 'lowercase, no spaces: it names your claims, branches and PRs (yourlogin/<b>name</b>)')}
      <label>How it connects<select data-k="connect">${Object.entries(CONNECT).map(([k, v]) => `<option value="${k}" ${a.connect === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      ${a.connect === 'direct' || a.connect === 'litellm' ? field(a, 'base_url', 'API address', a.connect === 'direct' ? 'the provider\'s OpenAI-compatible base URL, ending before /chat/completions' : 'leave empty unless the provider needs one') : ''}
      ${field(a, 'api_model', 'Model id', cli ? 'empty for the CLI\'s default' : 'exactly as the provider names it')}
      ${a.connect === 'litellm' ? field(a, 'litellm_model', 'LiteLLM model', 'provider/model, as LiteLLM names it (docs.litellm.ai/docs/providers)') : ''}
      ${field(a, 'model', 'Model name in your Agent line', 'empty: the model id')}
      ${field(a, 'jobs', 'Rows at once, per key', 'how many rows each key works on together', 'type="number" min="1" max="16"')}
      ${field(a, 'batch', 'Rows per claim', 'a batch, one PR; nextbatch hands out the smallest rows first', 'type="number" min="1" max="200"')}
      ${cli ? '' : field(a, 'max_tokens', 'Max tokens per reply', 'lower it if the provider refuses 24000; 0 sends none', 'type="number" min="0"')}
    </div>
    ${nokey ? `<div class="small muted">${cli ? 'Uses the subscription the CLI is signed in to on this PC. Its usage limits apply.' : 'No key: it signs in another way (for Bedrock, run aws login).'}</div>`
      : `<div class="keys">${keys || '<span class="small bad">no key yet</span>'} <input type="password" class="newkey" placeholder="paste an API key" autocomplete="off"> <button data-act="key">Add key</button></div>`}
    <div class="btns"><button data-act="test" title="One tiny request through the same code the fleet uses">Test</button>
      <button data-act="dryrun" title="nextbatch picks rows for this agent and posts nothing">Dry-run claim</button>
      ${run ? '<button data-act="restart">Restart</button>' : ''}<button data-act="remove" class="quiet">Remove</button></div>
    <div class="joblog" data-log="${esc(a.name)}"></div></div>`;
}

function readForm() {
  const s = { ...V.settings };
  for (const k of ['xdk', 'image', 'cpp_repo', 'rust_repo', 'portal_port', 'max_prs']) s[k] = $('#' + k).value;
  s.agents = [...document.querySelectorAll('.agent-form')].map(el => {
    const a = { ...V.settings.agents[+el.dataset.i] };
    for (const inp of el.querySelectorAll('[data-k]')) a[inp.dataset.k] = inp.type === 'checkbox' ? inp.checked : inp.value.trim();
    if (!a.model) delete a.model;
    return a;
  });
  return s;
}

function draw(o) {
  V = o;
  const s = o.settings;
  $('#me').textContent = o.me || 'not signed in: run  gh auth login';
  for (const k of ['xdk', 'image', 'cpp_repo', 'rust_repo', 'portal_port', 'max_prs']) $('#' + k).value = s[k] ?? '';
  $('#agents').innerHTML = s.agents.length ? s.agents.map(agentForm).join('') : '<p class="small muted">No agents yet. Pick a provider below and press Add agent.</p>';
  $('#preset').innerHTML = Object.entries(o.presets).map(([k, p]) => `<option value="${k}">${esc(p.label)}</option>`).join('');
  drawLive(o);
}

function drawLive(o) {
  V.running = o.running;
  V.jobs = o.jobs;
  $('#running').innerHTML = o.running.length ? `Running: <b class="ok">${o.running.map(esc).join(', ')}</b>` : '<span class="muted">No fleet running.</span>';
  const log = (name, el) => {
    const j = o.jobs[name];
    if (!j || !el) return;
    el.innerHTML = (j.running ? '<div class="doing">⏳ working…</div>' : '') + j.log.map(l =>
      `<div class="${/^ok /.test(l) ? 'ok' : /^NO |^error/.test(l) ? 'bad' : ''}">${esc(l)}</div>`).join('');
  };
  log(o.jobs.setup && (!o.jobs.check || o.jobs.setup.started > o.jobs.check.started) ? 'setup' : 'check', $('#check'));
  for (const el of document.querySelectorAll('[data-log]')) {
    const a = el.dataset.log, last = ['test', 'dryrun'].map(k => k + ':' + a).filter(k => o.jobs[k]).sort((x, y) => o.jobs[y].started - o.jobs[x].started)[0];
    if (last) log(last, el);
  }
}

async function save() {
  const o = await api('/api/settings', readForm());
  draw(o);
  $('#saved').textContent = 'saved ' + new Date().toLocaleTimeString();
  return o;
}

async function job(kind, agent) {
  await save();
  drawLive(await api('/api/job', { kind, agent }));
  poll();
}

let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    for (;;) {
      await new Promise(r => setTimeout(r, 1500));
      const o = await api('/api/settings');
      drawLive(o);
      if (!Object.values(o.jobs).some(j => j.running)) break;
    }
  } finally { polling = false; }
}

$('#b-save').onclick = () => save().catch(() => {});
$('#b-check').onclick = () => job('check').catch(() => {});
$('#b-setup').onclick = () => job('setup').catch(() => {});
$('#b-add').onclick = () => {
  const k = $('#preset').value, p = V.presets[k], s = readForm(), taken = new Set(s.agents.map(a => a.name));
  let name = k.replace(/[^a-z0-9]/g, '');
  for (let n = 2; taken.has(name); n++) name = k.replace(/[^a-z0-9]/g, '') + n;
  s.agents.push({ name, preset: k, connect: p.connect, base_url: p.base_url || '', api_model: p.api_model || '', litellm_model: p.litellm_model,
    litellm_params: p.litellm_params, jobs: p.connect.endsWith('-cli') ? 1 : 3, batch: p.connect.endsWith('-cli') ? 20 : 60, enabled: true, keys: [] });
  V.settings = s;
  draw(V);
};
$('#agents').onclick = async e => {
  const el = e.target.closest('.agent-form');
  if (!el) return;
  const a = V.settings.agents[+el.dataset.i], act = e.target.dataset.act, drop = e.target.dataset.drop;
  try {
    if (drop) { e.preventDefault(); await save(); draw(await api('/api/key', { agent: a.name, drop })); }
    else if (act === 'key') {
      const v = el.querySelector('.newkey').value;
      if (!v.trim()) return;
      const name = el.querySelector('[data-k="name"]').value.trim().toLowerCase();
      await save();
      draw(await api('/api/key', { agent: name, value: v }));
    } else if (act === 'remove') {
      if (!confirm(`Remove ${a.name}? Its keys stay in keys.json until you remove them.`)) return;
      V.settings = readForm(); V.settings.agents.splice(+el.dataset.i, 1); draw(V); await save();
    } else if (act === 'test' || act === 'dryrun') await job(act, el.querySelector('[data-k="name"]').value.trim().toLowerCase());
    else if (act === 'restart') { await save(); $('#fleet-out').textContent = (await api('/api/fleet', { action: 'restart', agent: a.name })).output; }
  } catch (err) { /* shown in #err */ }
};
// a change of connection shows that connection's fields
$('#agents').onchange = e => { if (e.target.dataset.k === 'connect') { V.settings = readForm(); draw(V); } };
const fleet = action => async () => {
  try {
    await save();
    $('#fleet-out').textContent = 'working…';
    const o = await api('/api/fleet', { action });
    $('#fleet-out').textContent = o.output;
    drawLive(o);
  } catch (err) { $('#fleet-out').textContent = ''; }
};
$('#b-up').onclick = fleet('up');
$('#b-stop').onclick = fleet('stop');

api('/api/settings').then(o => { draw(o); if (Object.values(o.jobs).some(j => j.running)) poll(); });
setInterval(() => api('/api/settings').then(drawLive).catch(() => {}), 10000);
