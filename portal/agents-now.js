'use strict';
// Source of portal/agents-now.js: edit this file and run `npm run build` (CONTRIBUTING.md, "The portal's scripts").
// The Agents page's live worker view, from /api/workers (lsc4fleet/worker_view.py, the same data the map board's Workers card
// gets): what each running row's worker is doing right now, its tokens and failed calls, and how each model answers.
//
// Loaded after agents.js and uses its helpers ($, esc, fmt, headers, frozen). agents.js reaches this file only through
// window.agentsNow, so the rest of the page keeps working if this file fails to load.
(() => {
    // A running row's last logged step -> [label, style, what it means]. The labels match the fleet's call log (calls.jsonl).
    const PHASE = {
        ask: ['Thinking', '', 'Waiting for the model’s reply'],
        reply: ['Compiling', '', 'Compiling the reply and comparing it with the game'],
        failed: ['Retrying', 'nowWait', 'The last call failed; it waits, then asks again'],
        line: ['In line', '', 'Waits for another call of this key to end: the limit follows what the provider keeps up with'],
        hold: ['Spending limit', 'nowWait', 'Waiting until the last hour cost less than the limit'],
        quiet: ['Quiet', 'nowBad', 'Nothing logged for 20 minutes'],
        '': ['Working', '', 'Between two logged steps'],
    };
    const POLL_MS = 5000; // the workers' logs move every few seconds; slower when the tab is hidden
    let view = null; // the last /api/workers answer
    const byRow = new Map(); // 'batch-address' (agents.js's id()) -> that row's worker data
    const tokens = n => n >= 1e9 ? (n / 1e9).toFixed(2) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M'
        : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(n || 0);
    const minutes = s => s == null ? '–' : s < 60 ? Math.round(s) + ' s' : s < 3600 ? Math.floor(s / 60) + ' min'
        : Math.floor(s / 3600) + ' h ' + Math.floor(s % 3600 / 60) + ' min';
    const many = (n, one, more) => fmt(n) + ' ' + (n === 1 ? one : more || one + 's');
    const totalTokens = w => (w.tok || [0, 0])[0] + (w.tok || [0, 0])[1];
    // The Status cell of an Active row: what its worker does now and for how long, plus failed calls if any.
    // A row the fleet counts as active can still wait in a worker's queue: say so instead of "Active".
    function status(r) {
        const w = byRow.get(r.batch + '-' + r.addr);
        if (w?.state === 'queued')
            return '<span class="status sQueued" title="Waits for a free worker">Waiting</span>';
        if (!w || w.state !== 'running')
            return '';
        const [label, style, why] = PHASE[w.phase || ''] || PHASE[''];
        const since = w.since ? ' ' + minutes(Math.max(0, view.now - w.since)) : '';
        return '<span class="status sActive ' + style + '" title="' + esc(why) + '">' + label + '</span><small>' + since +
            (w.failed ? ' · <span class="nowWait">' + many(w.failed, 'failed call') + '</span>' : '') + '</small>';
    }
    // Under a row's builds: the tokens its conversation used so far.
    function rowTokens(r) {
        const w = byRow.get(r.batch + '-' + r.addr);
        return w && totalTokens(w) ? tokens(totalTokens(w)) + ' tokens' : '';
    }
    // Extra lines for a row's details drawer.
    function details(r) {
        const w = byRow.get(r.batch + '-' + r.addr);
        if (!w)
            return [];
        const t = w.tok || [0, 0], out = [];
        if (totalTokens(w))
            out.push(fmt(t[0]) + ' tokens in, ' + fmt(t[1]) + ' out.');
        const counts = [w.restarts && many(w.restarts, 'fresh start'), w.listings && many(w.listings, 'different listing'),
            w.local && many(w.local, 'compiler-barrier try', 'compiler-barrier tries') + ' without the model',
            w.empty && many(w.empty, 'empty reply', 'empty replies')].filter(Boolean);
        if (counts.length)
            out.push(counts.join(' · '));
        if (w.why)
            out.push('Last failed call: ' + w.why);
        if (w.start)
            out.push('This try began at ' + new Date(w.start * 1000).toLocaleTimeString() + '.');
        return out;
    }
    // The "Models now" card: totals for the rows in hand, then one line per agent on how its model is answering.
    function draw() {
        const card = $('now');
        if (!card || !view)
            return;
        card.hidden = false;
        const rows = view.rows, count = s => rows.filter(w => w.state === s).length;
        const sum = f => rows.reduce((n, w) => n + (f(w) || 0), 0);
        const slots = view.agents.filter(a => a.up).reduce((n, a) => n + (a.slots || 0), 0);
        const finished = count('exact') + count('missed');
        const tile = (label, big, sub) => '<div><b>' + big + '</b><small>' + esc(label) + (sub ? ' · ' + sub : '') + '</small></div>';
        $('nowKpis').innerHTML =
            tile('workers busy', fmt(count('running')) + ' / ' + fmt(slots), fmt(count('queued') + count('error')) + ' waiting') +
                tile('exact', fmt(count('exact')), finished ? Math.round(100 * count('exact') / finished) + '% of ' + fmt(finished) : 'none finished') +
                tile('compiles', fmt(sum(w => w.compiles)), fmt(sum(w => w.replies)) + ' replies') +
                tile('tokens', tokens(sum(totalTokens)), fmt(sum(w => w.failed)) + ' failed calls');
        $('nowAgents').innerHTML = view.agents.map(a => {
            const p = a.provider || {}, failed = Object.entries(p.codes || {}), spend = a.spending;
            const facts = !a.up ? ['not running'] : [
                (p.rpm ?? 0) + ' replies/min', many(p.compiles || 0, 'compile'),
                p.median != null && minutes(p.median) + ' a reply',
                p.out_tpm != null && tokens(p.out_tpm) + ' tokens out/min',
                ...(a.pace || []).map((x, i) => (a.pace.length > 1 ? 'key ' + (i + 1) + ': ' : '') + fmt(x.running) + ' of at most ' + fmt(x.limit) + ' calls at once'),
                p.empty && '<span class="nowWait">' + many(p.empty, 'empty reply', 'empty replies') + '</span>',
                failed.length ? '<span class="nowWait">failed: ' + failed.map(([code, n]) => fmt(n) + ' × ' + esc(code)).join(', ') + '</span>'
                    : p.known && 'no failed calls',
                spend && (spend.at ? '$' + spend.usd.toFixed(2) + ' of $' + spend.limit + ' in the last hour' : 'limit $' + spend.limit + ' an hour'),
            ].filter(Boolean);
            return '<div class="nowAgent"><strong><span class="dot ' + (a.up ? 'on' : 'off') + '"></span>' + esc(a.name) + '</strong>' +
                '<small>' + esc(a.model || '') + (a.batch ? ' · batch ' + a.batch : '') + (a.loop === 'search' ? ' · search loop' : '') + '</small>' +
                '<p>' + facts.join(' · ') + '</p>' + (a.activity ? '<p class="muted">' + esc(a.activity[0]) + '</p>' : '') + '</div>';
        }).join('') || '<p class="muted">No agent has a batch yet.</p>';
        const m = view.machine;
        $('nowMachine').textContent = m ? (m.cpu == null ? '' : 'CPU ' + m.cpu + '% · ') + m.free + ' GB RAM free' : '';
        $('nowFoot').textContent = 'Replies and failed calls over the last ' + view.span / 60 + ' minutes.';
    }
    async function poll() {
        if (!document.hidden && !frozen) {
            try {
                const res = await fetch('/api/workers', { headers, cache: 'no-store' });
                if (res.ok) {
                    view = await res.json();
                    byRow.clear();
                    for (const w of view.rows)
                        byRow.set(w.batch + '-' + w.addr, w);
                    draw();
                }
            }
            catch { /* the page's own notice already says when the portal stops answering */ }
        }
        setTimeout(poll, document.hidden ? 3 * POLL_MS : POLL_MS);
    }
    window.agentsNow = { status, rowTokens, details };
    poll();
})();
