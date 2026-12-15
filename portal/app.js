'use strict';
// Polls /api/state (server.py) every 3 s and draws every panel from it. All text from outside goes through esc().
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = n => (n ?? 0).toLocaleString();
const ms = t => t == null ? NaN : typeof t === 'number' ? (t > 1e12 ? t : t * 1000) : Date.parse(t);
const ago = t => {
  const s = Math.max(0, (Date.now() - ms(t)) / 1000);
  if (!isFinite(s)) return '?';
  return s < 60 ? Math.round(s) + ' s ago' : s < 3600 ? Math.round(s / 60) + ' min ago' : s < 86400 ? (s / 3600).toFixed(1) + ' h ago' : Math.round(s / 86400) + ' d ago';
};
const until = t => {
  const s = (ms(t) - Date.now()) / 1000;
  if (!isFinite(s)) return '?';
  if (s <= 0) return 'now';
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
};
const kb = b => b >= 1048576 ? (b / 1048576).toFixed(2) + ' MB' : b >= 1024 ? (b / 1024).toFixed(1) + ' KB' : (b || 0) + ' B';
const tok = n => n >= 1e9 ? (n / 1e9).toFixed(2) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(n || 0);
const band = r => r >= 0.85 ? 'hi' : r >= 0.6 ? 'mid' : 'lo';
const pct = r => Math.round(r * 100) + '%';
const days = t => (Date.now() - ms(t)) / 86400000;

const LOGO = { Codex: 'openai.svg', Claude: 'claude-code.svg' };
// an agent's provider logo when its preset has one (server sends it), else its initial
const logo = (n, src) => (src = src || LOGO[n] || LOGO[String(n).split(' ')[0]]) ? `<span class="logo"><img src="${esc(src)}" alt=""></span>`
  : `<span class="logo letter">${esc(String(n || '?')[0].toUpperCase())}</span>`;
const EVERY = { me: 300, agents: 5, fleet: 3, feed: 60, prs: 60, usage: 60, mycpp: 1800, near: 600, sizes: 300 };
const REPO = { cpp: 'C++', rust: 'Rust' };

// ---- wallpaper: images in portal/walls/, listed in walls/walls.json; add your own or empty the list ----
let WALLS = [], wall = +(localStorage.getItem('portal-wall') || 0);
const setWall = () => { if (!WALLS.length) return; wall %= WALLS.length; $('#bg').style.backgroundImage = `url("walls/${encodeURI(WALLS[wall])}")`; localStorage.setItem('portal-wall', wall); };
fetch('walls/walls.json').then(r => r.ok ? r.json() : []).then(w => { WALLS = w; $('#btn-wall').hidden = !w.length; setWall(); }).catch(() => {});
$('#btn-wall').onclick = () => { wall++; setWall(); };

// ---- alerts: Done.json for a merge, Fail.json (the same without confetti, red, a cross) for a close or a give-up ----
const queue = [];
let playing = false;
function playNext() {
  if (playing || !queue.length || document.hidden) return;  // a hidden tab draws no frames: wait until it is looked at
  playing = true;
  const a = queue.shift(), ok = a.kind === 'merged';
  const head = ok ? 'Merged' : a.kind === 'gaveup' ? 'Row given up' : a.kind === 'held' ? 'PR held: read the comment' : 'Closed without merging';
  $('#ov-text').innerHTML = `${head}<small>${a.n ? esc((REPO[a.repo] || '') + ' #' + a.n + ' · ') : ''}${esc(a.title)}</small>`;
  $('#overlay').dataset.kind = ok ? 'pass' : 'fail';
  $('#overlay').hidden = false;
  const anim = lottie.loadAnimation({ container: $('#anim'), renderer: 'svg', loop: false, autoplay: true, path: ok ? 'Done.json' : 'Fail.json' });
  let over = false;
  const end = () => {
    if (over) return;
    over = true;
    anim.destroy();
    $('#overlay').hidden = true;
    playing = false;
    setTimeout(playNext, 400);
  };
  anim.addEventListener('complete', () => setTimeout(end, 700));
  $('#overlay').onclick = end;
  setTimeout(end, 9000);  // a file that fails to load still lets the queue move on
}
function raise(a) {
  queue.push(a);
  if (notifyOn() && document.hidden) new Notification(a.kind === 'merged' ? 'PR merged' : a.kind === 'gaveup' ? 'Row given up' : a.kind === 'held' ? 'PR held: read the comment' : 'PR closed',
    { body: (a.n ? `${REPO[a.repo] || ''} #${a.n}: ` : '') + a.title, icon: 'claude-code.svg' });
  playNext();
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) setTimeout(playNext, 400); });
const notifyOn = () => 'Notification' in window && Notification.permission === 'granted' && localStorage.getItem('portal-notify') === '1';
const drawNotify = () => $('#btn-notify').setAttribute('aria-pressed', notifyOn());
$('#btn-notify').onclick = async () => {
  if (notifyOn()) localStorage.setItem('portal-notify', '0');
  else if ('Notification' in window && await Notification.requestPermission() === 'granted') localStorage.setItem('portal-notify', '1');
  drawNotify();
};
drawNotify();
$('#btn-kill').onclick = async () => {   // billy 12-15: the whole fleet program off; only start.cmd brings it back
  if (!confirm('KILL FLEET PROGRAM?\n\nThis stops every agent on this PC and shuts down this dashboard too. It stays off until you start it again from start.cmd (start.command on a Mac).')) return;
  const r = await fetch('/api/quit', { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json', 'X-Portal': '1', 'X-Portal-Token': PASS } }).catch(e => ({ ok: false, statusText: e.message }));
  if (!r.ok) return alert('The dashboard did not stop: ' + (r.statusText || r.status));
  document.body.innerHTML = '<main class="wrap"><div class="card"><h1>Fleet program stopped</h1><p class="muted">Every agent on this PC and this dashboard are off. Start it again from start.cmd (start.command on a Mac).</p></div></main>';
};
$('#btn-test').onclick = () => {
  raise({ kind: 'merged', repo: 'cpp', n: 0, title: 'Test: this is how a merged PR looks' });
  raise({ kind: 'closed', repo: 'rust', n: 0, title: 'Test: this is how a PR closed without merging looks' });
};

// The first reading only marks what already happened; alerts are for what happens while the portal is open (or since its last visit).
function checkAlerts(S) {
  const al = S.alerts || [];
  const seen = localStorage.getItem('portal-alert');
  if (seen === null) localStorage.setItem('portal-alert', Math.max(0, ...al.map(a => a.id)));
  else for (const a of al) if (a.id > +seen) { raise(a); localStorage.setItem('portal-alert', a.id); }
  const gave = (S.feed?.mine || []).filter(e => e.k === 'gaveup');
  const g = localStorage.getItem('portal-gaveup');
  const newest = gave.reduce((m, e) => Math.max(m, ms(e.t)), +(g || 0));
  if (g !== null) for (const e of gave) if (ms(e.t) > +g) raise({ kind: 'gaveup', repo: '', n: e.n, title: e.x });
  localStorage.setItem('portal-gaveup', newest);
}

// ---- panels ----
function drawAges(S) {
  document.querySelectorAll('.age[data-at]').forEach(el => {
    const k = el.dataset.at, at = S.at?.[k], err = S.err?.[k];
    el.classList.toggle('stale', !!err || (at && (S.now - at) > 3 * EVERY[k] + 15));
    el.textContent = err ? 'error: ' + err.slice(0, 120) : at ? 'read ' + ago(at) : 'reading…';
    el.title = err || '';
  });
}

function drawSizes(Z) {
  $('#sizes-sec').hidden = !(Z && Z.length);
  if (!Z || !Z.length) return;
  const pc = (a, b) => b ? 100 * a / b : 0;
  $('#sizes').innerHTML = `<table class="sizes"><thead><tr><th scope="col">Size</th><th scope="col" class="w">Matched</th>
    <th scope="col">Done</th><th scope="col">Left</th><th scope="col" title="Free for you to claim now, tried before or not">Open to you</th><th scope="col" title="A fleet batch runs it, a first-list queues it for the next claim, or you claimed it">Yours now</th><th scope="col" title="The network system: not handed out yet (JOIN.md section 7)">Network</th><th scope="col" title="In another manager's hand-out table: ask its owner first">Others' hand-outs</th><th scope="col" title="Someone else's live claim (under 7 days old)">Claimed by others</th><th scope="col" title="Named in an open pull request, or SDK-supplied / not here yet">Other</th><th scope="col">Total</th><th scope="col">Muse tried</th>
    <th scope="col">Muse matched</th><th scope="col">Typical compiles</th><th scope="col">Typical time a row</th></tr></thead><tbody>` +
    Z.map(r => {
      const p = pc(r.matched, r.total), m = r.muse, h = r.held, hc = k => h ? num(h[k] || 0) : '…';
      return `<tr${r.hi === 256 ? ' class="cap"' : ''}><th scope="row">${esc(r.label)}</th>
        <td class="w" title="${kb(r.matched_bytes)} of ${kb(r.bytes)} of code matched"><div class="track slim"><div class="fill" style="width:${p}%"></div></div><span class="num small">${p.toFixed(1)}%</span></td>
        <td class="num ok">${num(r.matched)}</td><td class="num">${num(r.total - r.matched)}</td>
        <td class="num"><b>${hc('open')}</b></td><td class="num">${hc('yours')}</td><td class="num muted">${hc('network')}</td>
        <td class="num muted">${hc('handout')}</td><td class="num muted">${hc('claimed')}</td>
        <td class="num muted" title="${h ? `${num(h.pr || 0)} named in open pull requests, ${num(h.not_out || 0)} SDK or not here yet` : ''}">${h ? num((h.pr || 0) + (h.not_out || 0)) : '…'}</td>
        <td class="num muted">${num(r.total)}</td>
        ${m ? `<td class="num">${num(m.tried)}</td><td class="num">${Math.round(pc(m.exact, m.tried))}%</td><td class="num">${num(m.compiles)}</td>
        <td class="num">${m.minutes == null ? '–' : m.minutes + ' min'}</td>` : '<td colspan="4" class="muted">not tried</td>'}</tr>`;
    }).join('') + '</tbody></table>';
}

function drawTeam(F, mine) {
  if (!F) return;
  const T = F.team;
  $('#team-sub').textContent = `${num(T.functions)} functions · ${kb(T.bytes)} of game code · from the live page's feed, generated ${ago(F.generated_at)}`;
  const bytes = `<dl class="kv team-bytes">
      <dt>Whole game</dt><dd><b>${num(T.bytes)}</b> bytes <span class="muted">(${kb(T.bytes)})</span></dd>
      <dt>Matched in C++, whole team</dt><dd><b>${num(T.cpp[3])}</b> bytes <span class="muted">(${T.cpp[2]}%)</span></dd>
      <dt>Matched in C++, yours</dt><dd>${mine ? `<b>${num(mine.bytes)}</b> bytes <span class="muted">(${(100 * mine.bytes / T.bytes).toFixed(2)}%)</span>` : '…'}</dd>
    </dl>`;
  const rows = [['Written in Rust', T.rust, 'rust'], ['Proven', T.proven, 'proven'], ['Matched in C++', T.cpp, 'cpp']].map(([name, v, k]) =>
    `<div class="bar-row ${k}"><div class="bar-top"><b>${name}</b><span class="num">${num(v[0])} fns · <b>${v[1]}%</b> of functions · <b>${v[2]}%</b> of code</span></div>
     <div class="track"><div class="fill" style="width:${v[1]}%"></div><div class="fill code" style="width:${v[2]}%" title="${v[2]}% of the code"></div></div></div>`);
  $('#team-bars').innerHTML = bytes + rows.slice(0, 2).join('');   // the bytes, the Rust rows, then the Rust bar by state, then C++
  $('#team-cpp').innerHTML = rows[2];
  $('#team-stack').innerHTML = T.groups.map((g, i) => `<i style="width:${100 * g[1] / T.functions}%;background:var(--g${i})" title="${esc(g[0])}: ${num(g[1])} functions, ${kb(g[2])}"></i>`).join('');
  $('#team-legend').innerHTML = T.groups.map((g, i) => `<span style="--c:var(--g${i})">${esc(g[0])} <b class="num">${num(g[1])}</b></span>`).join('');
  const me = F.me, p14 = me.prs14 || [], top = Math.max(1, ...p14);
  $('#me').innerHTML = `<div class="big num">${num(me.cpp_fns)}</div>
    <div class="muted">C++ functions matched${me.cpp_rank ? ` · #${me.cpp_rank} of ${me.cpp_people} people` : ''} · ${me.cpp_share}% of the team's C++</div>
    <dl class="kv">
      <dt>Code size of my C++ matches</dt><dd>${mine ? `<b>${kb(mine.bytes)}</b> <span class="muted">(${num(mine.bytes)} bytes)</span>` : '…'}</dd>
      <dt>Share of all game code</dt><dd>${mine ? (100 * mine.bytes / T.bytes).toFixed(2) + '%' : '…'}</dd>
      <dt>Rust code written</dt><dd>${kb(me.rust_bytes)}</dd>
      <dt>Rust code proven</dt><dd>${kb(me.proven_bytes)}</dd>
      <dt>PRs merged, last 14 days</dt><dd>${num(p14.reduce((a, b) => a + b, 0))}</dd>
    </dl>
    <div class="spark" title="PRs merged per day, today on the right">${p14.map(x => `<i class="${x ? '' : 'z'}" style="height:${Math.max(8, 100 * x / top)}%" title="${x}"></i>`).join('')}</div>`;
}

const spinner = '<span class="spinner"><span class="double-bounce1"></span><span class="double-bounce2"></span></span>';
const pill = st => `<span class="pill ${st}">${st === 'working' ? spinner : '<span class="still"></span>'}${st[0].toUpperCase() + st.slice(1)}</span>`;

// "round 3 of 8 · pass 2 of 2": harness.py logs one event per round and restarts the round count at 1 for each pass
function roundsText(c, compiles) {
  if (!c || !c.rounds) return `${compiles.length} round${compiles.length === 1 ? '' : 's'}`;
  const last = compiles[compiles.length - 1], pass = Math.max(1, compiles.filter(x => x[0] === 1).length);
  return `round ${last ? last[0] : 0} of ${c.rounds}${c.passes > 1 ? ` · pass ${pass} of ${c.passes}` : ''}`;
}

function harnessRows(a) {
  const rows = a.active.slice(0, 3).map(r => {
    const comp = r.compiles.filter(c => c[3] === 'compile'), last = r.compiles[r.compiles.length - 1];
    const top = Math.max(0, ...comp.map(c => c[1] / c[2]));
    const chips = r.compiles.map(c => c[3] === 'compile'
      ? `<span class="chip ${band(c[1] / c[2])}${c[1] / c[2] === top ? ' best' : ''}" title="round ${c[0]}, ${ago(c[4])}">${c[1]}/${c[2]}</span>`
      : `<span class="chip lo" title="round ${c[0]}: nothing compiled">${esc(c[3])}</span>`).join('');
    const at = a.claim?.rowof?.[r.addr];  // fleet rows: place in the batch, the same cell the timeline shows
    return `<div class="row"><div class="row-h"><span><b>${at ? `Row ${at} of ${a.claim.total}` : r.n && r.n !== '-' ? 'Row ' + esc(r.n) : 'Past the table'}</b> · <span class="mono">0x${esc(r.addr)}</span> · #${esc(r.issue)}</span>
      <span>best <b class="${band(r.best)}">${pct(r.best)}</b></span></div>
      <div class="chips">${chips || '<span class="muted small">waiting for the first compile…</span>'}</div>
      <div class="small muted">${last ? 'last compile ' + ago(last[4]) : 'started ' + ago(r.started)} · ${roundsText(a.claim, r.compiles)}${r.seed > 0 ? ' · seeded at ' + pct(r.seed) : ''}</div></div>`;
  });
  if (a.active.length > 3) rows.push(`<div class="small muted">and ${a.active.length - 3} more rows in progress</div>`);
  if (!rows.length) {
    const r = a.recent[0];
    rows.push(r ? `<div class="row a-line"><b>last row</b><span class="mono">0x${esc(r.addr)}</span> <span class="tag ${r.exact ? 'EXACT' : 'miss'}">${r.exact ? 'EXACT' : 'miss'}</span> ${esc((r.score || []).join('/'))} · ${ago(r.done)}</div>`
      : `<div class="row small muted">No rows logged yet. The per-compile log starts with the next harness run.</div>`);
  }
  return rows.join('');
}

function agentCard(a) {
  let head = `${a.name}${a.lane ? ` <span class="muted">· ${esc(a.lane)}</span>` : ''}`, body = '', foot = [];
  if (a.kind === 'harness') {
    const c = a.claim, at = c && Math.min(c.total, c.done + c.running);  // the furthest row it has started
    const miss = c && c.done - c.exact;
    const took = c && c.mine && c.done + c.running;
    const claim = c && c.mine ? `<div class="claim"><div class="row-h small"><span>${c.batch ? `batch <b>${c.batch}</b> · ` : ''}took <b>${took}</b> of ${c.total} rows (${Math.round(100 * took / c.total)}%) · ${c.running} running</span>
      <span><span class="ok">${c.exact} exact</span>${miss ? ` · <span class="bad">${miss} missed</span>` : ''}</span></div>
      <div class="strip slim">${[...(c.cells || '')].map(k => `<i class="${k}"></i>`).join('') || '<i></i>'}</div></div>`
      : c && c.total ? `<div class="claim"><div class="row-h small"><span>${c.batch ? `batch <b>${c.batch}</b> · ` : ""}row <b>${at}</b> of <b>${c.total}</b> claimed · ${c.done} done · ${c.running} running</span>
      <span class="ok">${c.exact} exact</span></div>
      <div class="track slim" title="${c.done} of ${c.total} rows finished"><div class="fill" style="width:${100 * c.done / c.total}%"></div></div></div>` : '';
    const doing = c && c.activity ? `<div class="claim small"><span class="doing">⏳ ${esc(c.activity)}</span> <span class="muted">· for ${ago(c.since * 1000).replace(' ago', '')}</span></div>` : '';
    body = `<div class="a-model">${esc(a.model)}${a.port ? ` · proxy :${esc(a.port)} ${a.proxy ? '<span class="ok">up</span>' : '<span class="bad">down</span>'}` : ''}</div>` + doing + claim + harnessRows(a);
    foot = [`today ${a.today.rows} rows · <span class="ok">${a.today.exact} exact</span>`, `week ${a.week.exact} exact of ${a.week.rows}`,
      `tokens today ${tok(a.today.tok[0])} in / ${tok(a.today.tok[1])} out`, a.last ? 'last event ' + ago(a.last) : 'no events yet'];
  } else if (a.kind === 'codex') {
    body = `<div class="a-model">${esc(a.model || '')}</div>` + (a.threads.length ? a.threads.map(t => `<div class="row">
      <div class="row-h"><b>${esc(t.name || (t.cwd || '').split('\\').pop() || 'thread')}</b><span class="${t.working ? 'ok' : 'muted'}">${t.working ? 'working' : 'idle'} · ${ago(Date.now() / 1000 - t.age)}</span></div>
      <div class="a-line"><b>started in</b><span class="mono">${esc(t.cwd)}</span></div>
      ${t.cmd ? `<div class="a-line"><b>ran</b><span class="mono">${esc(t.cmd)}</span></div>` : ''}
      ${t.result ? `<div class="a-line"><b>result</b><span class="mono">${esc(t.result)}</span></div>` : ''}
      ${t.said ? `<div class="a-line"><b>said</b>${esc(t.said)}</div>` : ''}</div>`).join('')
      : '<div class="row small muted">No Codex thread in the last 6 hours.</div>');
    const t = a.threads[0]?.tokens;
    if (t) foot = [`newest thread: ${tok(t[0])} in (${tok(t[1])} cached) · ${tok(t[2])} out`];
  } else {
    body = `<div class="a-model">${esc(a.model || '')}</div>
      ${a.tool ? `<div class="row a-line"><b>doing</b>${esc(a.tool)}</div>` : ''}
      ${a.said ? `<div class="a-line"><b>said</b>${esc(a.said)}</div>` : ''}`;
    foot = [`session ${tok(a.tokens[0])} in · ${tok(a.tokens[1])} cache reads · ${tok(a.tokens[2])} out`, 'last ' + ago(a.last)];
  }
  return `<div class="agent ${a.state}"><div class="a-head">${logo(a.name, a.logo)}<div><div class="a-name">${head}</div></div>${pill(a.state)}</div>
    ${body}<div class="a-foot">${foot.map(f => `<span>${f}</span>`).join('')}</div></div>`;
}

// uTorrent-style strip per fleet agent: one cell per row of the batch headed to its next PR, lowest address on the left
// elapsed h:mm:ss from epoch seconds t0 to t1 (or now)
const clock = (t0, t1) => {
  const d = Math.max(0, Math.floor((t1 || Date.now() / 1000) - t0)), p = n => String(n).padStart(2, '0');
  return `⏱ ${Math.floor(d / 3600)}:${p(Math.floor(d / 60) % 60)}:${p(d % 60)}`;
};
// settings stop_at: when the fleet stops starting rows (Muse: an hour before its free period ends)
const stopText = s => {
  const h = (s - Date.now() / 1000) / 3600;
  return h <= 0 ? '<b class="bad">stopped: starts no more rows</b>'
    : `starts no rows after <b>${new Date(s * 1000).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</b> (in ${h >= 1 ? Math.floor(h) + ' h' : Math.ceil(h * 60) + ' min'})`;
};
let FLEET = [];
function drawFleet(F) {
  FLEET = F || [];
  $('#fleet-sec').hidden = !(F && F.length);
  if (!F || !F.length) return;
  const name = { e: 'exact', m: 'missed', r: 'running', q: 'waiting' };
  $('#fleet').innerHTML = F.map((t, ti) => {
    const n = k => t.cells.split(k).length - 1, done = n('e') + n('m');
    return `<div class="tl"><div class="row-h small"><span><b>${esc(t.agent[0].toUpperCase() + t.agent.slice(1))}</b> · batch <b>${t.batch}</b>${t.issue ? ' · #' + esc(t.issue) : ''} · ${t.pr ? 'in PR #' + esc(t.pr) : 'goes into the next PR'}${t.started ? ` · <span class="timer${t.ended ? ' done' : ''}" data-t0="${t.started}" data-t1="${t.ended || ''}" title="${t.ended ? 'first row started to last row finished' : 'time since its first row started'}">${clock(t.started, t.ended)}</span>` : ''}${t.activity ? ` · <span class="doing">${esc(t.activity)}</span>` : ''}</span>
      <span><b class="ok">${num(t.exact_bytes)}</b> / ${num(t.bytes)} bytes · <b>${done}</b> of <b>${t.cells.length}</b> rows · <span class="ok">${n('e')} exact</span> · <span class="bad">${n('m')} missed</span> · <span class="mid">${n('r')} running</span> · ${n('q')} waiting</span></div>
      ${t.keys ? `<div class="small muted fleet-cfg">${t.keys} keys × ${t.jobs} jobs = <b>${num(t.keys * t.jobs)}</b> rows at once${t.adaptive ? ' (as many as the provider keeps up with)' : ''} · claims of up to ${num(t.claim)} rows (fewer as rows get bigger, at least ${num(t.keys * t.jobs)}) · <b>${num(t.pace)}</b> rows an hour over the last 30 min (<span class="ok">${num(t.pace_exact)} exact</span>)${t.stop_at ? ' · ' + stopText(t.stop_at) : ''}</div>` : ''}
      <div class="strip">${[...t.cells].map((k, i) => `<i class="${k}" data-t="${ti}:${i}"></i>`).join('')}</div></div>`;
  }).join('');
}

// One styled tooltip for the whole page: timeline cells build theirs from FLEET, anything else uses its title
const TIP = document.body.appendChild(Object.assign(document.createElement('div'), { id: 'tip' }));
const STATE_NAME = { e: 'exact', m: 'missed', r: 'running', q: 'waiting' };
function tipFor(el) {
  if (el.dataset.t) {
    const [ti, i] = el.dataset.t.split(':').map(Number), t = FLEET[ti], k = t?.cells[i], tip = t?.tips?.[i];
    if (!tip) return null;
    const [addr, size, key, score] = tip;
    return `<div class="tip-h"><span class="sw ${k}"></span>Row ${i + 1} of ${t.cells.length} · <b>${STATE_NAME[k]}</b></div>
      <div class="tip-addr">0x${esc(addr)}</div>
      <div class="tip-sub">${size} bytes${key ? ' · ' + esc(key) : ''}${score ? ' · ' + esc(score) : ''}</div>`;
  }
  if (el.hasAttribute('title')) { el.dataset.title = el.title; el.removeAttribute('title'); }  // keeps the browser's own tooltip away
  return el.dataset.title ? esc(el.dataset.title) : null;
}
document.addEventListener('mouseover', e => {
  const el = e.target.closest?.('[data-t],[title],[data-title]'), h = el && tipFor(el);
  TIP.classList.toggle('on', !!h);
  if (h) TIP.innerHTML = h;
});
document.addEventListener('mousemove', e => {
  if (!TIP.classList.contains('on')) return;
  const w = TIP.offsetWidth, hgt = TIP.offsetHeight;
  TIP.style.left = Math.min(innerWidth - w - 8, e.clientX + 14) + 'px';
  TIP.style.top = (e.clientY + 18 + hgt > innerHeight ? e.clientY - hgt - 12 : e.clientY + 18) + 'px';
});
addEventListener('scroll', () => TIP.classList.remove('on'), { passive: true });

function drawPRs(P, gates) {
  if (!P) return;
  const slot = (key, p) => {
    const g = key === 'rust' && gates?.[p.number];
    return `<div class="slot"><div><a href="${esc(p.url)}" target="_blank" rel="noopener">#${p.number}</a> ${p.isDraft ? '<span class="chip mid">draft</span>' : ''}</div>
      <div class="t">${esc(p.title)}</div>
      ${p.held ? `<div class="bad small">Held by ${esc(p.held.by)}: ${esc(p.held.text)} <a href="${esc(p.held.url)}" target="_blank" rel="noopener">Read it</a></div>` : ''}
      <div class="chips">${p.issues.map(i => `<span class="chip">#${i}</span>`).join('')}</div>
      <div class="muted small">open ${ago(p.createdAt)}${g ? ` · gate: ${esc(g[1])} ${ago(g[0])}` : ''}</div></div>`;
  };
  let slots = '', claims = [], past = [];
  for (const key of ['cpp', 'rust']) {
    const R = P[key];
    if (!R) continue;
    const all = R.prs.filter(p => p.state === 'OPEN').sort((a, b) => a.createdAt < b.createdAt ? -1 : 1);
    const draft = all.find(p => p.isDraft), open = all.filter(p => p !== draft);   // one draft is free; a second counts toward the 3
    const cells = [0, 1, 2].map(i => open[i] ? slot(key, open[i]) : '<div class="slot free">Free slot</div>').concat(open.slice(3).map(p => slot(key, p)))
      .concat(draft ? slot(key, draft) : '<div class="slot free">Free draft slot<span class="small">for one stuck PR</span></div>');
    slots += `<div class="repo"><div class="repo-h"><b>${REPO[key]} repo</b><span class="${open.length >= 3 ? 'bad' : 'muted'}">${open.length} of 3 open &middot; ${draft ? 1 : 0} of 1 draft</span></div><div class="slots">${cells.join('')}</div></div>`;
    claims.push(...R.claims.map(c => ({ ...c, key })));
    past.push(...R.prs.filter(p => p.state !== 'OPEN').map(p => ({ ...p, key })));
  }
  $('#slots').innerHTML = slots;
  $('#claims').innerHTML = claims.length ? '<div class="list">' + claims.map(c => `<div class="li"><span class="tag">${REPO[c.key]}</span>
    <a href="${esc(c.url)}" target="_blank" rel="noopener">#${c.number} ${esc(c.title)}</a><span class="${days(c.updatedAt) >= 6 ? 'bad' : 'muted'}">${ago(c.updatedAt)}</span></div>`).join('') + '</div>'
    : '<div class="small muted">No open issues assigned to you.</div>';
  past.sort((a, b) => (b.mergedAt || b.closedAt) > (a.mergedAt || a.closedAt) ? 1 : -1);
  $('#past').innerHTML = '<div class="list">' + past.slice(0, 14).map(p => `<div class="li"><span class="tag ${p.state}">${p.state.toLowerCase()}</span>
    <a href="${esc(p.url)}" target="_blank" rel="noopener">${REPO[p.key]} #${p.number} ${esc(p.title)}</a><span class="muted">${ago(p.mergedAt || p.closedAt)}</span></div>`).join('') + '</div>';
}

const gauge = (label, w) => !w || w.pct == null ? '' : `<div class="gauge"><span>${label}</span><div class="track"><div class="fill${w.pct >= 90 ? ' hot' : ''}" style="width:${Math.min(100, w.pct)}%"></div></div>
  <span class="num">${Math.round(w.pct)}% · ${w.resets == null ? 'not started' : 'resets in ' + until(w.resets)}</span></div>`;

function drawUsage(U) {
  if (!U) return;
  const box = (name, title, tag, inner) => `<div class="u"><div class="u-h">${logo(name, (U.agents || []).find(a => a.name === name)?.logo)}<b>${title}</b>${tag ? `<span class="tag">${esc(tag)}</span>` : ''}</div>${inner}</div>`;
  const err = e => `<div class="small err">${esc(e.err)}</div>${e.hint ? `<div class="small muted">Sign it in once: <span class="mono">${esc(e.hint)}</span></div>` : ''}`;
  let h = '';
  for (const k of Object.keys(U).filter(k => k.startsWith('Claude'))) {
    const C = U[k], old = Date.now() - ms(C.read) > 3600e3;
    h += box('Claude', k, C.plan && C.plan + ' plan', C.err ? err(C) : gauge('5 hours', C.windows[0]) + gauge('Week', C.windows[1]) +
      `<div class="small ${old ? 'mid' : 'muted'}">${C.cost != null ? `this session $${C.cost.toFixed(2)} at API prices (your plan covers it) · ` : ''}` +
      `as of ${ago(C.read)}${C.src === 'cache' ? ', when Claude Code last started' : ', from the status line'}</div>`);
  }
  for (const k of Object.keys(U).filter(k => k.startsWith('Codex'))) {
    const X = U[k];
    h += box('Codex', k, X.plan && X.plan + ' plan', X.err ? err(X) : gauge('5 hours', X.windows[0]) + gauge('Week', X.windows[1]) +
      `<div class="small ${X.reached ? 'bad' : 'muted'}">${X.reached ? 'Limit reached · ' : ''}credits: ${esc(X.credits?.unlimited ? 'unlimited' : X.credits?.balance ?? '0')}</div>`);
  }
  for (const M of U.agents || []) {   // one box per agent in the settings
    const A = M.aws, free = M.free_until && ms(M.free_until) > Date.now();
    const rl = Object.entries(M.rl || {}).filter(([, v]) => v);
    const title = `${M.name[0].toUpperCase() + M.name.slice(1)} (${M.keys > 1 ? M.keys + ' API keys' : M.connect.endsWith('-cli') ? 'subscription' : M.connect === 'litellm' ? 'via LiteLLM' : 'API key'})`;
    h += box(M.name, title, M.model, (A ? (A.err ? err(A) : `<div class="gauge"><span>Credits</span>
      <b class="num ${A.credits < 20 ? 'bad' : 'ok'}" style="grid-column:span 2">$${(+A.credits).toFixed(2)} ${esc(A.unit || '')} left · plan ends ${esc((A.expires || '').slice(0, 10))}</b></div>`) : '') +
      (M.free_until ? `<div class="small ${free ? 'ok' : ''}">${free ? `muse-ember-1.1 is free until Dec 15, 11:59 PM PT (${until(M.free_until)} left)` : `this week $${M.cost_week.toFixed(2)} at $0.07 / $0.35 per 1M tokens`}</div>` : '') +
      `<div class="small muted">tokens today ${tok(M.today[0])} in / ${tok(M.today[1])} out · week ${tok(M.week[0])} / ${tok(M.week[1])}</div>` +
      rl.map(([w, v]) => `<div class="small muted">${esc(w)} per-minute room: ${esc(Object.entries(v).filter(([k]) => k.includes('remaining')).map(([k, x]) => k.replace(/.*remaining-/, '') + ' ' + x).join(', '))}</div>`).join('') +
      (M.billing ? `<div class="small muted"><a href="${esc(M.billing)}" target="_blank" rel="noopener">billing page</a></div>` : ''));
  }
  $('#usage').innerHTML = h || '<div class="small muted">No agents yet: add one on the <a href="settings.html">settings page</a>.</div>';
}

function drawActivity(S) {
  const items = [];
  for (const a of S.alerts || []) items.push({ t: ms(a.t), tag: a.kind, text: `${REPO[a.repo] || ''} #${a.n} ${a.title}` });
  for (const a of S.agents || []) for (const r of a.recent || [])
    items.push({ t: ms(r.done), tag: r.exact ? 'EXACT' : 'miss', text: `${a.name}${a.lane ? ' ' + a.lane : ''}: ${r.n && r.n !== '-' ? 'row ' + r.n + ' ' : ''}0x${r.addr} ${(r.score || []).join('/')}` });
  for (const e of S.feed?.mine || []) items.push({ t: ms(e.t), tag: e.k, text: (e.n ? '#' + e.n + ' ' : '') + (e.x || '') });
  items.sort((a, b) => b.t - a.t);
  $('#activity').innerHTML = items.length ? '<div class="list">' + items.slice(0, 30).map(i => `<div class="li"><span class="tag ${esc(i.tag)}">${esc(i.tag)}</span>
    <span>${esc(i.text)}</span><span class="muted">${ago(i.t)}</span></div>`).join('') + '</div>' : '<div class="small muted">Nothing yet. PR merges and closes since the portal started, your events in the live feed, and harness compiles land here.</div>';
}

function drawNear(N) {
  if (!N) return;
  $('#near').innerHTML = '<div class="list">' + N.map(r => `<div class="li"><span class="mono">0x${esc(r[0])}</span>
    <span><b class="${band(r[1])}">${pct(r[1])}</b> <span class="muted">${esc(r[2])} · ${esc(r[3])}${r[4] && r[4] !== '-' ? ' · row ' + esc(r[4]) : ''}</span></span><span></span></div>`).join('') + '</div>';
}

function drawWarnings(S) {
  const w = [];
  for (const [k, R] of Object.entries(S.prs || {})) {
    const all = R.prs.filter(p => p.state === 'OPEN'), open = all.length - (all.some(p => p.isDraft) ? 1 : 0);
    if (open >= 3) w.push(`${REPO[k]} repo: all 3 PR slots are full. No new PR there until one merges.`);
    for (const c of R.claims) if (days(c.updatedAt) >= 6) w.push(`${REPO[k]} #${c.number} has had no activity for ${Math.floor(days(c.updatedAt))} days. At 7, others may take it.`);
  }
  const acts = Object.values(S.prs || {}).flatMap(R => R.prs.flatMap(p => [p.createdAt, p.mergedAt, p.closedAt])).filter(Boolean).map(ms);
  if (acts.length && (Date.now() - Math.max(...acts)) / 86400000 >= 12) w.push('No PR activity for 12 days: hand-outs close after 14 days without a claim, comment, push or PR.');
  for (const [k, X] of Object.entries(S.usage || {})) if (k.startsWith('Codex') && X.reached) w.push(`${k} has hit a usage limit. The 5-hour window resets in ${until(X.windows?.[0]?.resets)}.`);
  for (const M of S.usage?.agents || []) {
    const A = M.aws;
    if (A && A.credits != null && A.credits < 20) w.push(`AWS credits are down to $${(+A.credits).toFixed(2)}: ${M.name} runs on them.`);
    if (M.free_until && ms(M.free_until) > Date.now() && ms(M.free_until) - Date.now() < 2 * 86400000) w.push(`Muse Ember stops being free in ${until(M.free_until)} (${M.name}).`);
  }
  if (S.agents && !S.agents.some(a => a.kind === 'harness')) w.push('No agents set up yet: open Settings (top right) to add one.');
  $('#warn').hidden = !w.length;
  $('#warn').innerHTML = w.map(x => `<div>${esc(x)}</div>`).join('');
}

// this start's pass for the portal (start.cmd opens this page with it after '#'): kept for this portal's own pages only
const PASS = (h => { if (/^[\w-]{20,}$/.test(h)) { localStorage.setItem('portal-pass', h); history.replaceState(null, '', location.pathname + location.search); }
  return localStorage.getItem('portal-pass') || ''; })(location.hash.slice(1));
async function overnightSummary() {
  try {
    const res = await fetch('/api/agents', {cache:'no-store',headers:{'X-Portal-Token':PASS}});
    const d = await res.json();
    const count = state => (d.rows || []).filter(x=>x.status===state).length;
    $('#overnight').textContent = !d.heartbeat ? 'Off: no agent has run in Overnight mode on this PC' : d.now-d.heartbeat>25 ? 'Fleet offline' :
      [d.hold.length?'Tools approval needed':({run:'Running',drain:'Draining',pause:'Paused',complete:'Complete'})[d.policy.mode],
       count('Active')+' active',count('Queued')+' queued',count('Exact')+' verified','Claude '+d.windows.map(w=>w&&w.reset>d.now?w.pct+'%':'—').join(' / ')+' (5h / week)'].join('   ·   ');
  } catch { $('#overnight').textContent='Worker status unavailable'; }
}
overnightSummary();
setInterval(overnightSummary,10000);
// ---- loop ----
async function tick() {
  let S;
  try {
    const r = await fetch('/api/state', { cache: 'no-store', headers: { 'X-Portal-Token': PASS } });
    S = await r.json();
    if (!r.ok) throw new Error(S.error);
    $('#pulse').className = 'dot on';
  } catch (e) {
    $('#pulse').className = 'dot off';
    $('#pulse').title = S?.error ? 'The portal says ' + S.error : 'The portal server is not answering. Start it with start.cmd.';
    return;
  }
  if (S.me) $('#me-name').textContent = S.me;
  const draw = [() => drawAges(S), () => drawTeam(S.feed, S.mycpp), () => drawSizes(S.sizes), () => drawFleet(S.fleet), () => { if (S.agents) $('#agents').innerHTML = S.agents.map(agentCard).join(''); },
    () => drawPRs(S.prs, S.feed?.gates), () => drawUsage(S.usage), () => drawActivity(S), () => drawNear(S.near), () => drawWarnings(S), () => checkAlerts(S)];
  for (const f of draw) try { f(); } catch (e) { console.error(e); }  // one broken panel never blanks the rest
}
setInterval(() => {
  $('#clock').textContent = new Date().toLocaleTimeString();
  for (const el of document.querySelectorAll('.timer:not(.done)')) el.textContent = clock(+el.dataset.t0);  // batch clocks tick between polls
}, 1000);
tick();
setInterval(tick, 3000);
