'use strict';
// The Workers page: polls /api/workers (workers.py) every 3 s. All text from outside goes through esc().
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = n => (n ?? 0).toLocaleString();
const tok = n => n >= 1e9 ? (n / 1e9).toFixed(2) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(n || 0);
const dur = s => s == null ? '–' : s < 60 ? Math.round(s) + ' s' : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
const band = r => r >= 0.85 ? 'hi' : r >= 0.6 ? 'mid' : 'lo';
const many = (n, one, more) => `${num(n)} ${n === 1 ? one : more || one + 's'}`;

const STATES = [['running', 'Running', r => r.state === 'running' || r.state === 'stopped'], ['queued', 'Queue', r => r.state === 'queued'],
  ['exact', 'Exact', r => r.state === 'exact'], ['missed', 'Missed', r => r.state === 'missed'],
  ['error', 'Failed, will retry', r => r.state === 'error'], ['released', 'Handed back', r => r.state === 'released']];
// what a running row's worker does now: the last thing calls.jsonl or events.jsonl said about it
const PHASE = { ask: ['Thinking', 'cop', 'Waiting for the model’s reply'], reply: ['Compiling', 'ok', 'Compiling the reply and comparing it with the game'],
  failed: ['Retrying', 'amber', 'The last call failed; it waits, then asks again'], line: ['In line', '', 'Waits for another call of this key to end: the limit follows what the provider keeps up with'], hold: ['Spending limit', 'amber', 'Waiting until the last hour cost less than the limit'],
  quiet: ['Quiet', 'bad', 'Nothing logged for 20 minutes'], '': ['Working', 'cop', 'Between two logged steps'] };
const STATE = { stopped: ['Stopped', 'bad', 'The fleet of this agent does not run'], queued: ['Queued', '', 'Waits for a free worker'],
  exact: ['Exact', 'ok', ''], missed: ['Missed', 'bad', ''], error: ['Failed', 'amber', 'Its model call failed for good; the batch tries it again'],
  released: ['Handed back', '', 'Back on its issue for others'] };
const phase = r => r.state === 'running' ? PHASE[r.phase || ''] || PHASE[''] : STATE[r.state];
const ratio = r => r.best && r.best[1] ? r.best[0] / r.best[1] : -1;

// this start's pass for the portal, as app.js keeps it: without it the server answers nothing
const PASS = (h => { if (/^[\w-]{20,}$/.test(h)) { localStorage.setItem('portal-pass', h); history.replaceState(null, '', location.pathname + location.search); }
  return localStorage.getItem('portal-pass') || ''; })(location.hash.slice(1));
let refused = '';   // what the server said instead of the numbers
let D = null, paused = false, busy = false, lost = false, tab = 'running', sort = 'start', dir = 1, open = '';
const elapsed = r => r.secs ?? (r.start ? (r.state === 'running' ? D.now : r.last) - r.start : null);
const sumTok = r => (r.tok || [0, 0])[0] + (r.tok || [0, 0])[1];
// key, title, value to sort by, cell
const COLS = [
  ['addr', 'Function', r => r.addr, r => `<b class="mono">${esc(r.addr)}</b>`],
  ['bytes', 'Bytes', r => r.bytes, r => num(r.bytes)],
  ['worker', 'Worker', r => r.worker || r.agent, r => esc(r.worker || r.agent)],
  ['phase', 'Now', r => phase(r)[0], r => { const [t, c, why] = phase(r); return `<span class="w-pill ${c}" title="${esc(why)}">${t}${r.state === 'running' && r.phase && r.since ? ` <i>${dur(Math.max(0, D.now - r.since))}</i>` : ''}</span>`; }],
  ['best', 'Best match', ratio, r => { const q = ratio(r); return q < 0 ? '<span class="muted">–</span>'
    : `<div class="w-best" title="${r.best[0]} of ${r.best[1]} words equal"><div class="track slim"><div class="fill ${r.state === 'exact' ? 'ok' : band(q)}" style="width:${100 * q}%"></div></div><span>${r.best[0]}/${r.best[1]}</span></div>`; }],
  ['compiles', 'Compiles', r => r.compiles ?? -1, r => r.compiles == null ? '–' : num(r.compiles)],
  ['replies', 'Replies', r => r.replies ?? -1, r => r.replies == null ? '–' : num(r.replies)],
  ['failed', 'Failed calls', r => r.failed ?? -1, r => r.failed ? `<span class="amber">${num(r.failed)}</span>` : r.failed ?? '–'],
  ['tok', 'Tokens', sumTok, r => sumTok(r) ? tok(sumTok(r)) : '–'],
  ['start', 'Time', r => r.state === 'running' ? r.start || 0 : -(elapsed(r) ?? -1), r => dur(elapsed(r))],
  ['last', 'Last step', r => -(r.last || 0), r => r.last ? dur(Math.max(0, D.now - r.last)) + ' ago' : '–'],
];

const LEFT = new Set(['addr', 'worker', 'phase', 'best']);   // text columns

function details(r) {
  const out = [], t = r.tok || [0, 0];
  if (!r.start && !r.replies) out.push(r.state === 'queued' ? 'No worker has had it yet.' : 'Its log has no steps to show.');
  if (sumTok(r)) out.push(`${num(t[0])} tokens in, ${num(t[1])} out.`);
  const n = [r.restarts && many(r.restarts, 'fresh start'), r.listings && many(r.listings, 'different listing'),
    r.local && many(r.local, 'compiler-barrier try', 'compiler-barrier tries') + ' without the model', r.empty && many(r.empty, 'empty reply', 'empty replies')].filter(Boolean);
  if (n.length) out.push(n.join(' · '));
  if (r.why) out.push('Last failed call: ' + r.why);
  if (r.start) out.push('This try began at ' + new Date(r.start * 1000).toLocaleTimeString() + '.');
  out.push(`Batch ${r.batch}${r.issue ? ', issue #' + r.issue : ''}.`);
  return out;
}

const kpi = (title, big, sub) => `<div class="card kpi"><span class="muted small">${title}</span><b>${big}</b><small class="muted">${sub}</small></div>`;

function draw() {
  if (!D) return;
  const who = $('#agent').value, q = $('#find').value.trim().toUpperCase().replace(/^0X/, '');
  const of = D.rows.filter(r => !who || r.agent === who), A = D.agents.filter(a => !who || a.name === who);
  const sum = f => of.reduce((n, r) => n + (f(r) || 0), 0), is = s => of.filter(r => r.state === s).length;
  const run = is('running'), exact = is('exact'), done = exact + is('missed');
  $('#kpis').innerHTML = kpi('Workers busy', num(run), `of ${num(A.filter(a => a.up).reduce((n, a) => n + (a.slots || 0), 0))} · ${num(is('queued') + is('error'))} rows waiting`)
    + kpi('Exact', num(exact), done ? `${Math.round(100 * exact / done)}% of ${num(done)} finished` : 'none finished yet')
    + kpi('Compiles', num(sum(r => r.compiles)), `${num(sum(r => r.replies))} replies`)
    + kpi('Tokens', tok(sum(sumTok)), `${tok(sum(r => r.tok?.[0]))} in · ${tok(sum(r => r.tok?.[1]))} out`)
    + (of.some(r => r.failed != null) ? kpi('Failed calls', num(sum(r => r.failed)), 'retried by themselves') : kpi('Failed calls', '–', 'counted once the agent restarts'));

  $('#span').textContent = `last ${D.span / 60} min`;
  $('#providers').innerHTML = A.map(a => {
    const p = a.provider || {}, bad = Object.entries(p.codes || {}), s = a.spending;
    const facts = !a.up ? ['not running'] : [`${p.rpm ?? 0} replies/min`, `${many(p.compiles || 0, 'compile')}`,
      p.median != null && `${dur(p.median)} a reply`, p.out_tpm != null && `${tok(p.out_tpm)} tokens out/min`,
      ...(a.pace || []).map((x, i) => `<span title="${esc(x.note || '')}. It rises while the provider keeps up.">${a.pace.length > 1 ? `key ${i + 1}: ` : ''}${num(x.running)} of at most ${num(x.limit)} calls at once</span>`),
      p.empty && `<span class="amber">${many(p.empty, 'empty reply', 'empty replies')}</span>`,
      bad.length ? `<span class="amber">failed: ${bad.map(([c, n]) => `${num(n)} × ${esc(c)}`).join(', ')}</span>` : p.known && 'no failed calls',
      s && `<span class="${s.usd >= s.limit ? 'amber' : ''}" title="The whole account, whoever else uses the key">${s.at ? `$${s.usd.toFixed(2)} of $${s.limit} in the last hour` : `limit $${s.limit} an hour, nothing read yet`}</span>`];
    return `<div class="w-prov"><span class="dot ${a.up ? 'on' : 'off'}"></span><b>${esc(a.name)}</b><span class="muted small">${esc(a.model || '')}${a.batch ? ` · batch ${a.batch}` : ''}${a.loop === 'search' ? ' · search loop' : ''}</span>
      <span class="w-facts num">${facts.filter(Boolean).join(' · ')}</span>${a.activity ? `<span class="small w-act">${esc(a.activity[0])}</span>` : ''}</div>`;
  }).join('') || '<p class="muted">No agent has a batch yet. Add one under Settings and start the fleet.</p>';

  const rows = of.filter(r => !q || r.addr.includes(q));
  $('#states').innerHTML = STATES.map(([k, n, f]) => [k, n, rows.filter(f).length]).filter(([k, , c]) => c || k === tab || !['error', 'released'].includes(k))
    .map(([k, n, c]) => `<button data-tab="${k}" aria-pressed="${k === tab}">${n} <i>${num(c)}</i></button>`).join('');
  const col = COLS.find(c => c[0] === sort), val = col[2];
  const list = rows.filter(STATES.find(s => s[0] === tab)[2]).sort((a, b) => {
    const x = val(a), y = val(b);
    return dir * (typeof x === 'string' ? x.localeCompare(y) : x - y) || a.addr.localeCompare(b.addr);
  });
  $('#head').innerHTML = COLS.map(([k, t]) => `<th scope="col"${LEFT.has(k) ? ' class="l"' : ''} aria-sort="${k === sort ? dir > 0 ? 'ascending' : 'descending' : 'none'}"><button data-sort="${k}">${t}${k === sort ? dir > 0 ? ' ↑' : ' ↓' : ''}</button></th>`).join('');
  const focus = document.activeElement?.dataset?.row;
  $('#body').innerHTML = list.map(r => {
    const id = r.agent + r.addr, on = id === open;
    return `<tr class="w-row${on ? ' open' : ''}" data-row="${esc(id)}" tabindex="0" aria-expanded="${on}">${COLS.map(c => `<td class="num${LEFT.has(c[0]) ? ' l' : ''}">${c[3](r)}</td>`).join('')}</tr>`
      + (on ? `<tr class="w-more"><td colspan="${COLS.length}">${details(r).map(l => `<p>${esc(l)}</p>`).join('')}</td></tr>` : '');
  }).join('') || `<tr><td class="muted w-none" colspan="${COLS.length}">No rows here.</td></tr>`;
  if (focus) document.querySelector(`[data-row="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
  $('#count').textContent = many(list.length, 'row');
  const m = D.machine;
  $('#machine').textContent = m ? `${m.cpu == null ? '' : `CPU ${m.cpu}% · `}${m.free} GB RAM free` : '';
  $('#clock').textContent = new Date(D.now * 1000).toLocaleTimeString();
}

function status() {
  $('#pulse').className = 'dot ' + (lost ? 'off' : paused || !D ? '' : 'on');
  $('#notice').hidden = !lost;
  $('#notice').textContent = refused || (D ? 'The portal does not answer. These are the last numbers it gave; trying again.' : 'The portal does not answer; trying again.');
}

async function poll() {
  if (paused || busy || document.hidden) return;
  busy = true;
  try {
    const r = await fetch('/api/workers', { cache: 'no-store', headers: { 'X-Portal-Token': PASS }, signal: AbortSignal.timeout(15000) });
    refused = '';
    const got = await r.json();
    if (!r.ok) { refused = got.error || ''; throw Error(r.status); }
    D = got;
    lost = false;
    const names = D.agents.map(a => a.name), sel = $('#agent'), was = sel.value;
    if (sel.dataset.names !== names.join()) {
      sel.dataset.names = names.join();
      sel.length = 1;
      for (const n of names) sel.add(new Option(n, n));
      sel.value = names.includes(was) ? was : '';
    }
    draw();
  } catch { lost = true; } finally { busy = false; status(); }
}

$('#states').onclick = e => { const b = e.target.closest('button'); if (b) { tab = b.dataset.tab; open = ''; draw(); } };
$('#head').onclick = e => { const k = e.target.closest('button')?.dataset.sort; if (k) { dir = k === sort ? -dir : ['addr', 'worker', 'phase', 'start', 'last'].includes(k) ? 1 : -1; sort = k; draw(); } };
$('#body').onclick = e => { const id = e.target.closest('tr')?.dataset.row; if (id) { open = open === id ? '' : id; draw(); } };
$('#body').onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.target.click(); } };
$('#find').oninput = $('#agent').onchange = draw;
$('#pause').onclick = () => { paused = !paused; $('#pause').setAttribute('aria-pressed', paused); $('#pause').textContent = paused ? 'Resume' : 'Pause'; status(); poll(); };
document.addEventListener('visibilitychange', poll);
fetch('walls/walls.json').then(r => r.ok ? r.json() : []).then(w => { if (w.length) $('#bg').style.backgroundImage = `url("walls/${encodeURI(w[+(localStorage.getItem('portal-wall') || 0) % w.length])}")`; }).catch(() => {});
poll();
setInterval(poll, 3000);
