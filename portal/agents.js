'use strict';
// Source of portal/agents.js: edit this file and run `npm run build` (CONTRIBUTING.md, "The portal's scripts").
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = n => Number(n).toLocaleString();
const time = (t, date = false) => new Date(t * 1000).toLocaleString([], { weekday: date ? 'short' : undefined, hour: '2-digit', minute: '2-digit' });
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : '—';
if (/^#[\w-]{20,}$/.test(location.hash)) {
    localStorage.setItem('portal-pass', location.hash.slice(1));
    history.replaceState(null, '', location.pathname);
}
const prUrl = n => 'https://github.com/' + esc(data.repo) + '/pull/' + Number(n); // the C++ repo of settings.json
let data, tab = 'Remaining', frozen = false, busy = false, rows = [], selected = '';
const headers = { 'X-Portal-Token': localStorage.getItem('portal-pass') || '', 'X-Portal': '1', 'Content-Type': 'application/json' };
async function api(payload, url) {
    const res = await fetch(url || ('/api/agents' + (payload ? '/control' : '')), { headers, cache: 'no-store', method: payload ? 'POST' : 'GET', body: payload ? JSON.stringify(payload) : undefined });
    if (res.status === 403)
        throw Error('Open the portal from the fleet launcher to reconnect this browser.');
    if (!res.ok)
        throw Error('The portal could not load agent data. Trying again.');
    const result = await res.json();
    if (result.error)
        throw Error(result.error);
    return result;
}
function notice(s) {
    const el = $('notice') || $('tierMessage');
    if (el) {
        el.hidden = !s;
        el.textContent = s || '';
    }
}
const tierInfo = [
    ['Simple', 'Straight line · up to 64 B'],
    ['Standard', 'Small branches or 2 calls'],
    ['Complex', 'Locals or multiple branches'],
    ['Expert', 'VMX, switches or over 200 B']
];
function setupTiers() {
    const style = document.createElement('style');
    style.textContent = panelStyles();
    document.head.append(style);
    $('tiers').innerHTML = '<div class="tier-title"><strong>Matching tiers</strong><span id="tierCount"></span><button id="tierAll" type="button">Enable all</button></div>' +
        '<div class="tier-options">' + tierInfo.map(([name, why], i) => '<button disabled type="button" role="switch" data-tier="' + (i + 1) + '" aria-checked="false"><b>T' + (i + 1) + ' · ' + name + '</b><span>' + why + '</span></button>').join('') +
        '</div><div id="tierMessage" role="status">Loading picker settings…</div>';
    $('tiers').onclick = e => {
        const btn = e.target.closest('button');
        if (!data || busy || !btn)
            return;
        const n = Number(btn.dataset.tier), active = data.policy.tiers;
        const next = btn.id === 'tierAll' ? [1, 2, 3, 4] : active.includes(n) ? active.filter(t => t !== n) : [...active, n].sort();
        change('tiers', next);
    };
}
function showTiers(p) {
    const allowed = p.tiers;
    if (!Array.isArray(allowed)) {
        $('tierMessage').textContent = 'Waiting for the updated fleet service.';
        return;
    }
    $('tierCount').textContent = allowed.length + ' / 4 enabled';
    for (const b of $('tiers').querySelectorAll('[data-tier]')) {
        b.disabled = frozen || busy;
        b.setAttribute('aria-checked', allowed.includes(Number(b.dataset.tier)));
    }
    $('tierAll').disabled = frozen || busy || allowed.length === 4;
    $('tierMessage').textContent = busy ? 'Saving…' : !allowed.length ? 'New claims are off. Existing work can finish. Enable a tier to allow new claims.' :
        p.mode === 'complete' ? 'Saved. Resume the fleet to scan the selected tiers.' : 'Saves automatically for new claims. Existing rows keep their budgets. The highest matching tier wins.';
}
async function change(key, value) {
    if (!data || busy || frozen)
        return;
    busy = true;
    showTiers(data.policy);
    let failure = '';
    try {
        const start = key === 'mode' && value === 'run' && !data.delayed && (!data.heartbeat || data.now - data.heartbeat >= 25);
        await api({ key, value, revision: data.policy.revision });
        if (start)
            await api({ action: 'up' }, '/api/fleet');
        data = await api();
        received = performance.now();
    }
    catch (e) {
        failure = e.message;
    }
    finally {
        busy = false;
        render();
        if (failure)
            notice(failure);
    }
}
// Sonnet and Opus wait until this PC's owner confirms the signed-in Claude account has paid usage credits off.
async function confirmUse() {
    if (!data || busy || frozen || !confirm('Confirm subscription-only use?\n\nOnly press OK if paid usage credits (extra usage) are turned off ' +
        'for the Claude account signed in to Claude Code on this PC. The fleet will then run Sonnet and Opus on that account\'s ' +
        'subscription limits.\n\nIf a different account signs in later, Sonnet and Opus stop until you confirm again.'))
        return;
    busy = true;
    for (const b of document.querySelectorAll('[data-consent]')) {
        b.disabled = true;
        b.textContent = 'Checking the signed-in account…';
    }
    let said;
    try {
        const r = await api({}, '/api/agents/confirm');
        said = 'Confirmed for this PC\'s Claude ' + cap(r.plan) + ' account. Sonnet and Opus can take work now.';
        data = await api();
        received = performance.now();
    }
    catch (e) {
        said = e.message;
    }
    finally {
        busy = false;
        render();
        alert(said);
    }
}
const symbols = {
    muse: '<path d="M2 15C2 9 5 5 7 5c5 0 8 14 12 14 5 0 3-14-2-14S8 19 5 19q-3 0-3-4Z"/>',
    sonnet: '<path d="M12 1v22M1 12h22M4 4l16 16M4 20 20 4M7 2l10 20M2 17l20-10M2 7l20 10M7 22 17 2"/>',
    opus: '<path d="M12 2 22 12 12 22 2 12Z M12 7l5 5-5 5-5-5Z"/>'
};
function model(m) {
    const provider = m === 'muse' ? 'muse' : 'claude';
    const active = rows.filter(x => x.status === 'Active' && x.model.toLowerCase().startsWith(m));
    const gate = data.solvers[m]?.gate || [];
    const disabled = !data.policy[provider] || (m === 'opus' && !data.policy.opus);
    const sharedBusy = m !== 'muse' && rows.some(r => r.status === 'Active' && ['sonnet', 'opus'].includes(r.model) && r.model !== m);
    const state = disabled ? 'Paused' : gate[0] ? gate[0] + (gate[1] ? ' · ' + time(gate[1], true) : '') :
        active.length ? fmt(active.length) + ' function' + (active.length === 1 ? '' : 's') + ' in progress' :
            sharedBusy ? 'Waiting for Claude slot' : data.policy.mode === 'pause' ? 'Paused' : 'Ready for work';
    const key = m === 'opus' ? 'opus' : provider;
    const ask = ['Confirm subscription-only usage', 'Account changed. Confirm usage credits are off'].includes(gate[0]) ?
        '<button class="primary consent" data-consent="1">Confirm subscription-only use</button>' : '';
    return '<div class="worker"><span class="icon ' + m + '"><svg viewBox="0 0 24 24" aria-hidden="true">' + symbols[m] + '</svg></span><div><strong>' + cap(m) + '</strong><span class="muted">' + esc(state) + '</span>' + alive(m) + ask + '</div>' +
        '<button data-key="' + key + '" aria-label="Toggle ' + cap(key) + '">' + (data.policy[key] ? 'Pause' : 'Resume') + (m === 'sonnet' ? ' Claude' : '') + '</button></div>';
}
// Is each worker alive: health from the fleet (overnight.health). Muse lists its keys, so a dead one has a name.
const ago = t => { const m = Math.floor((data.now - t) / 60); return m < 1 ? 'just now' : m < 60 ? m + 'm ago' : Math.floor(m / 60) + 'h ago'; };
const said = (w, h) => w + ': ' + { working: 'working on ' + fmt(h.busy), ready: 'ready', slow: 'oldest request started ' + ago(h.oldest || h.ok),
    failing: 'last call failed', dead: 'dead', blocked: 'blocked', unknown: 'no reply seen yet' }[h.state] + (h.why ? ' · ' + h.why : '') +
    (h.ok && h.state !== 'slow' ? ' · last reply ' + ago(h.ok) : '');
function alive(m) {
    const hs = Object.entries(data.health || {}).filter(([w]) => m === 'muse' ? !['sonnet', 'opus'].includes(w) : w === m);
    if (!hs.length)
        return '';
    if (m !== 'muse') {
        const h = hs[0][1];
        return '<span class="alive ' + h.state + '">' + (['working', 'ready', 'slow'].includes(h.state) ? 'Alive · ' : '') +
            esc(said('', h).slice(2)) + '</span>';
    }
    const up = hs.filter(([, h]) => ['working', 'ready', 'slow'].includes(h.state)).length;
    const down = hs.filter(([, h]) => ['dead', 'failing'].includes(h.state));
    return '<span class="alive ' + (down.length ? 'failing' : up ? 'ready' : 'unknown') + '">' + fmt(up) + ' of ' + fmt(hs.length) + ' keys alive' +
        (down.length ? ' · ' + esc(down.map(([w, h]) => w + ' ' + h.state).join(', ')) : '') + '</span>' +
        '<span class="keys">' + hs.map(([w, h]) => '<span class="' + h.state + '" title="' + esc(said(w, h)) + '">' + esc(w) + '</span>').join('') + '</span>';
}
function windowBar(w, i) {
    const expired = w?.reset && w.reset <= data.now;
    const n = expired ? null : w?.pct;
    const age = w ? Math.floor((data.now - w.at) / 60) : null;
    return '<div class="window"><div class="bar">' + (i ? 'Weekly' : 'Five-hour session') + '<b>' + (n == null ? 'Unknown' : n + '%') + '</b></div>' +
        '<div class="meter ' + (n == null ? 'unknown' : '') + '"><i class="' + (i ? 'week' : '') + '" style="width:' + (n || 0) + '%"></i></div><div class="bar muted"><small>' +
        (w && !expired ? esc(w.source) + ' · ' + (age < 1 ? 'just now' : age + 'm ago') + (age >= 5 ? ' · stale' : '') : 'Waiting for a reading') + '</small><small>' +
        (w?.reset && !expired ? 'Resets ' + time(w.reset, true) : '') + '</small></div></div>';
}
const id = r => r.batch + '-' + r.addr;
const meanings = {
    Remaining: 'Includes active, queued and handoff work. Select an address for details.',
    All: 'All claimed functions, including results recovered from earlier runs.',
    Active: 'A solver is working on the row, including time waiting for its reply.',
    Queued: 'Claimed and waiting for a worker or for the fleet to resume.',
    Handoff: 'Muse saved a candidate and queued it for Claude to review.',
    Exact: 'Every instruction matched in the row check. Publication is tracked separately.',
    Miss: 'The search ended without an exact match. The release is pending.',
    Excluded: 'The row failed eligibility checks and will be returned without a search.',
    Released: 'Returned to the issue without a match. Some functions were returned untried.'
};
const groups = ['Remaining', 'Active', 'Queued', 'Handoff', 'Exact', 'Released', 'Miss', 'Excluded', 'All'];
const tags = {
    'T1–T4': 'Simple, standard, complex and expert. Open an address for the classification reasons. A dash means unavailable.',
    'Work time': 'Total solver time across visits in this batch. Waiting in the queue and between solvers is excluded. Older rows show recorded time when available.',
    Best: 'Equal instruction words / target words. Only Exact passes verification.',
    'Turns / Builds': 'Model requests and compiled candidates. A turn can produce several builds.',
    Solver: 'Current worker or best candidate’s solver. Muse numbers identify workers. Sonnet and Opus share one slot.',
    'Processed': 'Every row outside Active, Queued and Handoff. Includes returns. Bytes measure the original functions.',
    'Pushed': 'Rows recorded as pushed to the batch branch. A PR link alone does not mean the PR merged.',
    'Live / Frozen': 'Live follows the service heartbeat. Freeze holds this screen while workers continue.',
    'Paused / Finishing': 'Pause checkpoints work after outstanding requests. Finish completes existing claims within budget and stops.',
    'Claims off / Complete': 'No tiers selected, or the picker finished its run. Enable tiers or resume to start picking again.',
    'Approval needed / Offline': 'Tools need review in Settings, or the worker heartbeat is stale.'
};
const openStates = ['Active', 'Queued', 'Handoff'];
const matches = (r, g) => g === 'Remaining' ? openStates.includes(r.status) : g === 'All' || r.status === g;
const amount = (a, key) => a.reduce((n, r) => n + (Number(r[key]) || 0), 0);
const pct = (a, b) => b ? a === b ? '100%' : a && a / b < 0.0005 ? '<0.1%' : Math.min(99.9, Math.round(a * 1000 / b) / 10) + '%' : '—';
const ratio = r => { const [n, d] = (r.score || '').split('/').map(Number); return d ? n / d : -1; };
const filters = ['filter', 'batchFilter', 'tierFilter', 'solverFilter', 'sizeFilter', 'sort'];
const choices = {};
let received = performance.now(), connected = false, freezeAt = 0;
function duration(n) {
    if (n == null)
        return '—';
    return [Math.floor(n / 3600), Math.floor(n / 60) % 60, Math.floor(n) % 60].map(v => String(v).padStart(2, '0')).join(':');
}
function elapsed(r) {
    if (r.seconds == null || r.status !== 'Active')
        return r.seconds;
    const age = data.now - data.heartbeat + ((frozen ? freezeAt : performance.now()) - received) / 1000;
    return r.seconds + (age < 25 ? Math.max(0, age) : 0);
}
function clockCell(r) {
    return '<span class="clock"' + (r.status === 'Active' ? ' data-clock="' + esc(id(r)) + '"' : '') + '>' + duration(elapsed(r)) + '</span>';
}
function tick() {
    if (!data || !connected || frozen || document.hidden)
        return;
    const active = new Map(rows.filter(r => r.status === 'Active').map(r => [id(r), r]));
    for (const el of document.querySelectorAll('[data-clock]')) {
        const r = active.get(el.dataset.clock);
        if (r)
            el.textContent = duration(elapsed(r));
    }
}
const expanded = new Set();
function renderProgress() {
    const batches = [...new Set(rows.map(r => r.batch))].sort((a, b) => b - a);
    const selector = $('batchFilter'), previous = selector.value;
    const options = '<option value="">All batches</option>' + batches.map(n => '<option value="' + Number(n) + '">Batch ' + Number(n) + '</option>').join('');
    if (selector.innerHTML !== options) {
        selector.innerHTML = options;
        selector.value = batches.includes(Number(previous)) ? previous : '';
    }
    const focus = document.activeElement.dataset.focus;
    const content = batches.map(n => {
        const group = rows.filter(r => r.batch === n), phase = data.phases?.[n] || {};
        const pick = g => group.filter(r => matches(r, g));
        const exact = pick('Exact'), left = pick('Remaining'), done = group.length - left.length;
        const pr = Number(group[0].pr), unknown = group.filter(r => !r.size).length;
        const bytes = amount(group, 'size'), processed = bytes - amount(left, 'size');
        const timed = group.filter(r => !openStates.includes(r.status) && r.seconds != null);
        const stats = [
            ['Bytes processed', fmt(processed) + ' / ' + fmt(bytes) + ' B (' + pct(processed, bytes) + ')'],
            ['Exact bytes', fmt(amount(exact, 'size')) + ' B (' + pct(amount(exact, 'size'), bytes) + ')'],
            ['Functions exact', pct(exact.length, group.length)], ['Pushed to branch', fmt(group.filter(r => r.pushed).length)],
            ['Model turns', fmt(amount(group, 'turns'))], ['Candidate builds', fmt(amount(group, 'runs'))],
            ['Avg. work time', timed.length ? duration(amount(timed, 'seconds') / timed.length) : '—'],
            ['Batch started', phase.started ? time(phase.started, true) : 'Unrecorded']
        ];
        const outcomes = [['Remaining', 'Remaining'], ['Exact', 'Exact matches'], ['Released', 'Returned'], ['Miss', 'Misses'], ['Excluded', 'Excluded']];
        const state = phase.settled ? 'Settled' : !left.length ? 'Finishing publication' : phase.final ? 'Finishing last functions' : 'In progress';
        return '<section class="batchCard"><div class="batchTitle"><h2>Batch ' + Number(n) + '</h2>' +
            '<span>' + state + '</span>' + (pr ? '<a class="link" target="_blank" rel="noopener" href="' + prUrl(pr) + '">PR #' + pr + ' ↗</a>' : '') + '</div>' +
            '<div class="scales"><div class="total"><b>' + fmt(done) + '</b> of ' + fmt(group.length) + ' functions processed<strong>' + esc(pct(done, group.length)) + '</strong></div>' +
            '<progress value="' + done + '" max="' + group.length + '" aria-label="Functions processed in batch ' + Number(n) + '"></progress></div>' +
            '<div class="outcomes">' + outcomes.map(([key, label]) => {
            const subset = pick(key);
            if (!subset.length && ['Miss', 'Excluded'].includes(key))
                return '';
            return '<button class="outcome o' + key + '" data-focus="' + Number(n) + key + '" data-scope="' + Number(n) + '" data-group="' + key + '"><span>' + label + '</span><b>' + fmt(subset.length) + '</b><small>' + fmt(amount(subset, 'size')) + ' B</small></button>';
        }).join('') + '</div>' +
            '<div class="batchFoot"><span>Processed includes functions returned without a match.</span><button data-focus="stats' + Number(n) + '" data-stats="' + Number(n) + '" aria-expanded="' + expanded.has(n) + '">' + (expanded.has(n) ? 'Hide details −' : 'Batch details +') + '</button></div>' +
            (expanded.has(n) ? '<dl class="facts">' + stats.map(([k, v]) => '<div><dt>' + k + '</dt><dd>' + esc(v) + '</dd></div>').join('') + '</dl>' : '') +
            (unknown ? '<small>' + unknown + ' unknown sizes omitted from bytes.</small>' : '') + '</section>';
    }).join('') || '<section class="noBatch">No batch to display yet. New claims will appear here.</section>';
    if ($('progress').innerHTML !== content)
        $('progress').innerHTML = content;
    if (focus)
        document.querySelector('[data-focus="' + CSS.escape(focus) + '"]')?.focus({ preventScroll: true });
}
function switchTab(next, scope) {
    choices[tab] = Object.fromEntries(filters.map(f => [f, $(f).value]));
    tab = next;
    for (const f of filters)
        $(f).value = scope ? '' : choices[tab]?.[f] || '';
    if (scope && $('batchFilter').options.length > 2)
        $('batchFilter').value = scope;
    renderJobs();
    document.querySelector('.scroll').scrollTop = 0;
}
function renderJobs() {
    const q = $('filter').value.trim().toLowerCase().replace(/^0x/, '');
    const [, batch, tier, solver, size, sort] = filters.map(f => $(f).value);
    const list = rows.filter(r => matches(r, tab) && (!batch || Number(batch) === r.batch) && (!tier || Number(tier) === r.tier) &&
        (!solver || r.model.toLowerCase().startsWith(solver)) && (!size || r.size > 0 && Number(size) === (r.size <= 64 ? 1 : r.size <= 128 ? 2 : r.size <= 256 ? 3 : 4)) &&
        [r.addr, r.model, r.why].join(' ').toLowerCase().includes(q));
    const value = r => sort === 'age' ? elapsed(r) ?? -1 : sort === 'score' ? ratio(r) : r[sort] || 0;
    if (sort)
        list.sort((a, b) => value(b) - value(a));
    $('tabNote').textContent = meanings[tab];
    $('shown').textContent = fmt(list.length) + ' shown · ' + fmt(amount(list, 'size')) + ' B';
    const count = filters.filter(f => $(f).value).length;
    $('filterToggle').textContent = 'Filters' + (count ? ' (' + count + ')' : '');
    $('empty').textContent = count ? 'No functions match these filters.' : tab === 'Remaining' ? 'No functions left in this batch. Select All to see the results.' : 'No functions in this view.';
    $('empty').hidden = !!list.length;
    for (const b of $('tabs').children) {
        b.setAttribute('aria-pressed', b.dataset.tab === tab);
        const name = b.dataset.tab, total = rows.filter(r => matches(r, name)).length;
        b.hidden = !total && name !== tab && ['Handoff', 'Miss', 'Excluded'].includes(name);
        const label = (name === 'Released' ? 'Returned' : name) + ' <span>' + fmt(total) + '</span>';
        if (b.innerHTML !== label)
            b.innerHTML = label;
    }
    const before = document.activeElement.dataset.row;
    const html = list.map(r => {
        const fraction = ratio(r);
        const score = fraction < 0 ? '—' : '<span class="score">' + esc(r.score) + '</span><span class="track"><i style="width:' + Math.min(fraction * 100, 100) + '%"></i></span>';
        return '<tr><td><button data-row="' + esc(id(r)) + '">' + esc(r.addr) + '</button><small>' + (r.tier ? 'T' + r.tier + ' · ' : '') + fmt(r.size) + ' B · #' + fmt(r.batch) + '</small></td>' +
            '<td>' + esc(cap(r.model)) + '</td><td>' + clockCell(r) + '</td><td title="Equal words / target words">' + score + '</td>' +
            '<td>' + fmt(r.runs) + '<small>' + fmt(r.turns) + ' turns' + (window.agentsNow?.rowTokens(r) ? ' · ' + window.agentsNow.rowTokens(r) : '') + '</small></td>' +
            '<td>' + (r.status === 'Active' && window.agentsNow?.status(r) || '<span class="status s' + esc(r.status) + '">' + esc(r.status === 'Released' ? 'Returned' : r.status) + '</span>') + '</td></tr>';
    }).join('');
    if ($('jobs').innerHTML !== html) {
        $('jobs').innerHTML = html;
        if (before)
            document.querySelector('[data-row="' + CSS.escape(before) + '"]')?.focus({ preventScroll: true });
    }
}
function details() {
    const r = rows.find(r => id(r) === selected);
    if (!r) {
        $('detail').textContent = 'This batch has left the live queue.';
        return;
    }
    const attempts = data.attempts.filter(([b, a]) => b === r.batch && a === r.addr);
    $('detail').innerHTML = '<div class="eyebrow">BATCH ' + r.batch + ' · ' + esc(r.status) + '</div><h3>' + esc(r.addr) + '</h3><p>' + esc(r.why) + '</p>' +
        '<p>Work time ' + clockCell(r) + ' · ' + fmt(r.turns) + ' turns · ' + fmt(r.runs) + ' builds</p><p>Best ' + esc(r.score || 'pending') + (r.pushed ? ' · Pushed' : '') + '</p><p>' + esc(r.path.map(cap).join(' → ')) + '</p>' +
        (r.pr ? '<a class="link" target="_blank" rel="noopener" href="' + prUrl(r.pr) + '">View PR #' + Number(r.pr) + ' ↗</a>' : '') +
        attempts.map(([, , m, t, n, x]) => '<h4>' + esc(cap(m)) + ' · ' + t + ' replies · ' + n + ' builds</h4><pre>' + esc((x.ledger || []).join('\n') || 'Awaiting feedback') + '</pre>' +
            (x.diff?.length ? '<p>Candidate | Target</p><pre>' + esc(x.diff.join('\n')) + '</pre>' : '')).join('') +
        (!attempts.length && r.diff.length ? '<pre>' + esc(r.diff.join('\n')) + '</pre>' : '') +
        (window.agentsNow?.details(r) || []).map(line => '<p>' + esc(line) + '</p>').join('') +
        '<div id="saved"></div>';
    drawSaved();
}
const sources = new Map();
function drawSaved() {
    if (!$('saved'))
        return;
    const list = sources.get(selected);
    $('saved').innerHTML = !list ? '<button id="loadSource">Show saved candidates</button>' :
        list.length ? list.map(x => '<h4>' + esc(cap(x.model)) + ' · ' + time(x.at, true) + '</h4><pre>' + esc(x.source) + '</pre>').join('') : 'No saved candidate yet.';
}
if ($('detail'))
    $('detail').onclick = async (e) => {
        if (e.target.id !== 'loadSource')
            return;
        const key = selected;
        try {
            const { sources: list } = await api(null, '/api/agents/source/' + key.split('-')[1]);
            sources.set(key, list);
            if (selected === key)
                drawSaved();
        }
        catch (err) {
            e.target.textContent = 'No saved candidate available';
        }
    };
function render() {
    showTiers(data.policy);
    if (!$('jobs'))
        return;
    const d = data, p = d.policy, live = d.delayed || (d.heartbeat && d.now - d.heartbeat < 25);
    const never = !d.heartbeat; // no agent has run in Overnight mode on this PC: nothing writes the heartbeat
    const rustOnly = d.hold?.length === 1 && d.hold[0] === 'rust';
    const order = ['Active', 'Handoff', 'Queued', 'Exact', 'Miss', 'Excluded', 'Released'];
    rows = (d.rows || []).sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status) || b.batch - a.batch);
    const index = new Map(rows.map(r => [id(r), r]));
    const counts = new Map();
    for (const [b, a, m, t, n, best] of d.attempts) {
        const r = index.get(b + '-' + a);
        if (!r)
            continue;
        const tally = counts.get(r) || { turns: 0, runs: 0 };
        tally.turns += t;
        tally.runs += n;
        counts.set(r, tally);
        if (r.status === 'Active' && best && ratio(best) > ratio(r))
            r.score = best.score;
    }
    for (const r of rows) {
        const x = counts.get(r);
        r.turns = Math.max(r.turns || 0, x?.turns || 0);
        r.runs = Math.max(r.runs || 0, x?.runs || 0);
    }
    renderProgress();
    $('effort').textContent = d.museLimits ? 'Muse · T1–2 ' + d.museLimits[0].join(' turns / ') + ' builds · T3–4 ' + d.museLimits[1].join(' turns / ') + ' builds maximum' : '';
    const active = rows.filter(r => r.status === 'Active');
    const agents = [['muse', 'Muse'], ['sonnet', 'Sonnet'], ['opus', 'Opus']].map(([key, name]) => {
        const count = active.filter(r => r.model.toLowerCase().startsWith(key)).length;
        return count ? { name, count } : null;
    }).filter(Boolean);
    const activity = agents.length === 1 ? agents[0].name + ' is working on ' + fmt(active.length) + ' function' + (active.length === 1 ? '' : 's') + '.' :
        agents.map(a => a.name + ' on ' + fmt(a.count)).join(' · ');
    $('headline').textContent = !live ? 'Showing the last worker snapshot.' : frozen ? 'Screen updates are frozen. The fleet is unchanged.' :
        p.mode === 'pause' ? 'New requests are paused.' : rustOnly ? 'Current work can finish. New claims need Rust tools approval.' : d.hold?.length ? 'Waiting for tool approval.' :
            active.length ? activity :
                p.mode === 'complete' ? 'Run complete.' : p.mode === 'drain' ? 'Finishing current claims.' : !p.tiers?.length ? 'New claims are off.' : 'No functions are running right now.';
    $('slotCount').textContent = agents.length + ' of 3 working';
    $('mode').textContent = never ? 'Off' : !live ? 'Offline' : p.mode === 'pause' ? 'Paused' : rustOnly ? 'Claims on hold' : d.hold?.length ? 'Approval needed' : p.mode === 'drain' ? 'Finishing batch' : p.mode === 'complete' ? 'Complete' : !p.tiers?.length ? 'Claims off' : 'Running';
    $('signal').className = live && !d.delayed ? 'live' : '';
    const sums = d.summary?.counts || [];
    const recent = [['New exact matches', d.summary?.wins || 0], ['Candidate builds', sums.reduce((n, x) => n + x[2], 0)], ...sums.map(([model, n]) => [cap(model) + ' turns', n])];
    $('recap').innerHTML = d.summary ? recent.map(([k, n]) => '<div><b>' + fmt(n) + '</b><small>' + esc(k) + '</small></div>').join('') : 'No recent totals available.';
    $('signal').textContent = d.delayed ? 'Delayed · ' + ago(d.heartbeat) : live ? 'Live · ' + time(d.now) : 'Last snapshot';
    $('toggle').textContent = !live ? 'Start overnight' : p.mode === 'run' ? 'Pause fleet' : 'Resume fleet';
    $('toggle').disabled = frozen;
    $('drain').disabled = !live || p.mode === 'drain' || !p.muse || frozen;
    $('drain').title = !p.muse ? 'Resume Muse before finishing the batch.' : 'Stop taking new claims, finish held work within budget and publish the results.';
    notice(d.delayed ? 'Worker updates are delayed. Showing the last snapshot while reconnecting.' : never ? 'Overnight mode is off: no agent has run in it on this PC. Turn it on for the muse agent in Settings (More options), then restart the fleet.' : !live ? 'Worker heartbeat is offline. Check the fleet in Settings.' : d.hold?.length ? 'Review the ' + d.hold.join(' and ') + ' tools update in Settings.' : d.note ||
        (p.mode === 'drain' ? 'Finishing held work. No new claims. Resume fleet to cancel.' : ''));
    const remaining = rows.filter(r => openStates.includes(r.status));
    const pool = rows.filter(r => r.status === 'Queued').length;
    const working = rows.filter(r => r.status === 'Active' && r.model.startsWith('muse')).length;
    $('capacity').textContent = never ? 'Overnight mode is off on this PC.' : !live ? 'Waiting for a live worker heartbeat.' : !p.muse ? 'Muse paused.' :
        p.mode === 'pause' ? 'Paused. Outstanding requests can finish.' :
            !pool && remaining.length && working < d.slots ? 'No rows waiting for Muse. Spare slots wait for the next claim while the last rows finish.' :
                'One Muse slot works on one function. Available slots depend on provider pacing and the size of each claim.';
    $('routing').textContent = !p.muse ? 'Muse paused. New claims are off.' :
        !pool && remaining.length && working < d.slots ? 'Muse is finishing this batch. Idle slots wait for the next claim.' :
            'Muse handles the queue. Sonnet and Opus share one slot for difficult functions.';
    $('capacity').textContent = fmt(d.slots || 0) + ' Muse slots configured. ' + $('capacity').textContent;
    const focus = document.activeElement.dataset.key;
    $('models').innerHTML = ['muse', 'sonnet', 'opus'].map(model).join('');
    for (const b of $('models').querySelectorAll('button'))
        b.disabled = frozen;
    if (focus)
        document.querySelector('[data-key="' + CSS.escape(focus) + '"]')?.focus({ preventScroll: true });
    $('bars').innerHTML = d.windows.map(windowBar).join('');
    $('plan').textContent = cap(d.plan) + ' · 1 shared slot';
    const waiting = Object.values(d.solvers).every(s => s.gate[0]);
    $('quotaFoot').textContent = p.mode === 'pause' ? 'Fleet paused' : waiting && p.muse ? 'Claude unavailable · Muse continues' : !p.muse ? 'Muse paused · no new claims' : 'Included usage only · Muse continues at Claude limits';
    if (d.hold?.length && !rustOnly)
        $('quotaFoot').textContent = 'Waiting for local tool approval';
    $('events').innerHTML = d.events.map(([t, b, a, m, s]) => '<li><small>' + time(t) + ' ' + esc([m, a].filter(Boolean).join(' · ')) + '</small>' + esc(s) + '</li>').join('') || '<li>Waiting for the first event.</li>';
    renderJobs();
    if (document.querySelector('dialog').open)
        details();
}
setupTiers();
if ($('jobs')) {
    $('tabs').innerHTML = groups.map(g => '<button data-tab="' + g + '">' + g + '</button>').join('');
    $('definitions').innerHTML = Object.entries({ ...meanings, ...tags }).map(([k, v]) => '<dt>' + esc(k === 'Released' ? 'Returned' : k) + '</dt><dd>' + esc(v) + '</dd>').join('');
    $('tabs').onclick = e => {
        const button = e.target.closest('[data-tab]');
        if (button)
            switchTab(button.dataset.tab);
    };
    for (const [key, target] of [['configure', 'controls'], ['filterToggle', 'facets'], ['legendToggle', 'legend']]) {
        $(key).onclick = () => {
            $(target).hidden = !$(target).hidden;
            $(key).setAttribute('aria-expanded', !$(target).hidden);
        };
    }
    $('progress').onclick = e => {
        const el = e.target.closest('button');
        if (!el)
            return;
        if (el.dataset.stats) {
            const n = Number(el.dataset.stats);
            if (expanded.has(n))
                expanded.delete(n);
            else
                expanded.add(n);
            renderProgress();
        }
        if (el.dataset.scope) {
            switchTab(el.dataset.group, el.dataset.scope);
            $('functions').scrollIntoView({ block: 'nearest' });
            document.querySelector('#tabs [aria-pressed=true]').focus({ preventScroll: true });
        }
    };
    $('facets').oninput = () => { renderJobs(); document.querySelector('.scroll').scrollTop = 0; };
    $('reset').onclick = () => { for (const f of filters)
        $(f).value = ''; renderJobs(); document.querySelector('.scroll').scrollTop = 0; };
    setInterval(tick, 1000);
    $('models').onclick = e => { const key = e.target.dataset.key; if (key)
        change(key, !data.policy[key]); if (e.target.dataset.consent)
        confirmUse(); };
    $('toggle').onclick = () => data && change('mode', data.policy.mode === 'run' && (data.delayed || data.heartbeat && data.now - data.heartbeat < 25) ? 'pause' : 'run');
    $('drain').onclick = () => change('mode', 'drain');
    $('freeze').onclick = () => {
        frozen = !frozen;
        freezeAt = performance.now();
        $('freeze').textContent = frozen ? 'Unfreeze' : 'Freeze view';
        if (data)
            render();
        if (frozen)
            $('signal').textContent = 'Frozen';
    };
    $('jobs').onclick = e => { if (e.target.dataset.row) {
        selected = e.target.dataset.row;
        details();
        document.querySelector('dialog').showModal();
    } };
    $('close').onclick = () => document.querySelector('dialog').close();
}
async function poll() {
    if (!busy && !frozen)
        try {
            const d = await api();
            if (!busy && !frozen && (!data || data.now <= d.now)) {
                data = d;
                received = performance.now();
                connected = true;
                render();
            }
        }
        catch (e) {
            connected = false;
            notice(e.message);
            if ($('signal'))
                $('signal').textContent = 'Disconnected';
        }
    setTimeout(poll, document.hidden ? 14000 : $('jobs') ? 3000 : 10000);
}
poll();
// ---- matched so far: your matches on C++ main, the project's, and each size (the portal rereads these every 5 min)
const bytes = n => n >= 1e6 ? (n / 1e6).toFixed(2) + ' MB' : n >= 1e3 ? Math.round(n / 1e3) + ' KB' : fmt(n) + ' B';
const share = (a, b) => b ? (100 * a / b).toFixed(1) + '%' : '—';
const parts = [['matched', 'Matched', 'Matched on C++ main'], ['yours', 'Yours now', 'A fleet batch runs it, a first-list queues it, or you claimed it'],
    ['open', 'Open to you', 'Free for you to claim now, tried before or not'], ['others', 'Held by others', "Someone else's live claim, or another manager's hand-out"],
    ['out', 'Not available', 'Network (not handed out yet), named in an open pull request, or SDK-supplied / not here yet']];
const gauge = (v, max, label) => '<div class="gauge" role="meter" aria-valuemin="0" aria-valuemax="' + max + '" aria-valuenow="' + v + '" aria-label="' + label + '"><i style="width:' + (max ? 100 * v / max : 0) + '%"></i></div>';
const stTile = (label, value, sub, g) => '<div class="stTile"><span>' + label + '</span><b>' + value + '</b><small>' + sub + '</small>' + (g || '') + '</div>';
function renderStanding(S) {
    const Z = S.sizes, me = S.mycpp, ago = k => S.err?.[k] ? 'could not read: ' + S.err[k].slice(0, 90) : S.at?.[k] ? 'read ' + Math.max(0, Math.round((S.now - S.at[k]) / 60)) + 'm ago' : 'reading…';
    $('standing').hidden = !(Z?.length || me);
    if ($('standing').hidden)
        return;
    const sum = k => (Z || []).reduce((n, r) => n + r[k], 0), fns = sum('total'), done = sum('matched'), code = sum('bytes'), doneCode = sum('matched_bytes');
    $('standingAge').textContent = 'Sizes ' + ago('sizes') + ' · yours ' + ago('mycpp') + (S.err?.holders ? ' · who holds rows could not be read: ' + S.err.holders.slice(0, 90) : '');
    $('stTiles').innerHTML =
        stTile('Your matches', me ? fmt(me.fns) : '…', me ? bytes(me.bytes) + ' of code' + (done ? ' · ' + share(me.fns, done) + ' of all matches' : '') : 'reading…', me && done ? gauge(me.fns, done, 'Your share of all matched functions') : '') +
            stTile('Project functions matched', Z ? share(done, fns) : '…', Z ? fmt(done) + ' of ' + fmt(fns) + ' functions' : 'reading…', Z ? gauge(done, fns, 'Functions matched') : '') +
            stTile('Project code matched', Z ? share(doneCode, code) : '…', Z ? bytes(doneCode) + ' of ' + bytes(code) : 'reading…', Z ? gauge(doneCode, code, 'Code matched') : '');
    $('sizeLegend').innerHTML = parts.map(([k, name, why]) => '<span title="' + esc(why) + '"><i class="sw s-' + k + '"></i>' + name + '</span>').join('');
    $('sizeRows').innerHTML = (Z || []).map(r => {
        const h = r.held, n = { matched: r.matched }; // Object.assign adds who holds the rest
        if (h)
            Object.assign(n, { yours: h.yours || 0, open: h.open || 0, others: (h.handout || 0) + (h.claimed || 0), out: (h.network || 0) + (h.pr || 0) + (h.not_out || 0) });
        const rest = Math.max(0, r.total - Object.values(n).reduce((a, b) => a + b, 0)), m = r.muse;
        const segs = parts.filter(([k]) => n[k]).map(([k, name]) => [k, name, n[k]]).concat(rest ? [['rest', h ? 'Not sorted' : 'Who holds these is still loading', rest]] : []);
        return '<div class="sizeRow"><b>' + esc(r.label) + '</b>' +
            '<div class="segbar" role="img" aria-label="' + esc(r.label + ': ' + segs.map(s => s[1] + ' ' + fmt(s[2])).join(', ')) + '">' +
            segs.map(([k, name, v]) => '<i class="seg s-' + k + '" style="flex-grow:' + v + '" title="' + esc(name + ': ' + fmt(v) + ' of ' + fmt(r.total) + ' (' + share(v, r.total) + ')') + '"></i>').join('') + '</div>' +
            '<span class="pctv">' + share(r.matched, r.total) + '</span>' +
            '<span class="sub">' + fmt(r.total - r.matched) + ' left' + (h ? ' · <b>' + fmt(n.open) + '</b> open to you' : '') + '</span>' +
            '<span class="sub" title="' + (m ? esc('Latest try per row: ' + fmt(m.exact) + ' exact of ' + fmt(m.tried) + ' tried; typical ' + m.compiles + ' compiles' + (m.minutes == null ? '' : ', ' + m.minutes + ' min')) : '') + '">' +
            (m ? 'Muse <b>' + share(m.exact, m.tried) + '</b> of ' + fmt(m.tried) + ' tried' : 'Muse: not tried') + '</span></div>' +
            (r.hi === 512 ? '<div class="capLine">Muse takes rows up to 512 B</div>' : '');
    }).join('');
}
async function pollStanding() {
    if (!frozen && !document.hidden)
        try {
            const S = await api(null, '/api/state');
            renderStanding(S);
            window.agentsHistory?.(S);
        }
        catch (e) { }
    setTimeout(pollStanding, 60000);
}
pollStanding();
function panelStyles() {
    return [
        '#tiers{padding:16px 20px;margin:0 0 16px;--on:var(--mint,var(--fg-cash));font:14px/1.5 "Segoe UI",system-ui,sans-serif}',
        '#tiers .tier-title{display:flex;align-items:center;gap:12px;margin-bottom:12px}',
        '#tiers strong{font-size:16px;letter-spacing:-.3px}',
        '#tiers #tierCount,#tiers #tierMessage{font-size:12px;color:var(--muted)}',
        '#tiers #tierMessage{margin-top:10px}',
        '#tiers #tierAll{margin-left:auto;padding:3px 9px;font-size:12px}',
        '#tiers .tier-options{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}',
        '#tiers button[role=switch]{display:block;position:relative;padding:10px 12px;text-align:left;border:1px solid var(--line);background:#10151b;color:var(--muted);border-radius:9px;line-height:1.5;white-space:normal}',
        '#tiers button[role=switch][aria-checked=true]{border-color:color-mix(in srgb,var(--on) 32%,transparent);color:var(--on);background:color-mix(in srgb,var(--on) 5%,#13191d)}',
        '#tiers button[role=switch]:focus-visible{outline:2px solid var(--on);outline-offset:3px}',
        '#tiers button[role=switch]:hover{border-color:var(--on)}',
        '#tiers button[role=switch] b{font-size:14px;display:block;margin-right:34px}',
        '#tiers button[role=switch] span{display:block;color:#abb6c3;font-size:12px;font-weight:400;margin-top:3px}',
        '#tiers button[role=switch]::before,#tiers button[role=switch]::after{content:"";position:absolute;top:13px;right:11px;width:30px;height:16px;border-radius:18px;background:#59636e}',
        '#tiers button[role=switch]::after{width:12px;height:12px;top:15px;right:27px;background:#fff}',
        '#tiers button[aria-checked=true]::before{background:var(--on)}',
        '#tiers button[aria-checked=true]::after{right:13px;background:#113028}',
        '@media(max-width:960px){#tiers .tier-options{grid-template-columns:repeat(2,minmax(0,1fr))}}',
        '@media(max-width:540px){#tiers{padding:12px}#tiers .tier-title{gap:6px;flex-wrap:wrap}#tiers button[role=switch]{padding:8px}#tiers button[role=switch] b{font-size:12px}#tiers .tier-options{gap:6px}}'
    ].join('\n');
}
