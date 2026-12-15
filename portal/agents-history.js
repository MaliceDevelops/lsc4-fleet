'use strict';
// Source of portal/agents-history.js: edit this file and run `npm run build` (CONTRIBUTING.md, "The portal's scripts").
// The Agents page's two history cards, from /api/state's `batches` (batch_views.batch_history, read once a minute):
//   Completed batches: each agent's last settled batches, newest first, with the PR and how they did.
//   Closest misses:    the current batch's misses that got closer than any earlier try of the same row.
//
// Loaded after agents.js and uses its helpers ($, esc, fmt, time). agents.js calls window.agentsHistory(state) each
// time it reads /api/state, so the rest of the page keeps working if this file fails to load.
(() => {
    const DONE_SHOWN = 10, NEAR_SHOWN = 10;
    const kb = n => n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : fmt(n) + ' B';
    const percent = (a, b) => b ? (100 * a / b).toFixed(1) + '%' : '—';
    const ratio = score => { const [eq, total] = String(score || '').split('/').map(Number); return total ? eq / total : 0; };
    function completed(history, repo, several) {
        const list = Object.entries(history).flatMap(([agent, h]) => h.done.map(b => ({ agent, ...b })))
            .sort((a, b) => (b.started || 0) - (a.started || 0) || b.num - a.num) // older batches have no start time: last
            .slice(0, DONE_SHOWN);
        $('history').hidden = !list.length;
        $('historyList').innerHTML = list.map(b => '<li><b>Batch ' + fmt(b.num) + (several ? ' <small>' + esc(b.agent) + '</small>' : '') + '</b>' +
            (b.pr ? '<a class="link" target="_blank" rel="noopener" href="https://github.com/' + esc(repo) + '/pull/' + Number(b.pr) + '">PR #' + Number(b.pr) + ' ↗</a>'
                : '<span class="muted">no PR</span>') +
            '<span><b>' + fmt(b.exact) + '</b> exact of ' + fmt(b.rows) + ' · ' + percent(b.exact, b.rows) + '</span>' +
            '<span>' + kb(b.exact_bytes) + ' of ' + kb(b.bytes) + '</span>' +
            '<span>' + fmt(b.released) + ' returned</span>' +
            '<small>' + (b.started ? time(b.started, true) : '') + '</small></li>').join('');
    }
    function closest(history) {
        const list = Object.values(history).flatMap(h => h.near)
            .sort((a, b) => ratio(b.score) - ratio(a.score)).slice(0, NEAR_SHOWN);
        $('near').hidden = !list.length;
        $('nearList').innerHTML = list.map(m => '<li><span class="addr">' + esc(m.addr) + '</span><span class="track"><i style="width:' + 100 * ratio(m.score) + '%"></i></span>' +
            '<b>' + esc(m.score) + '</b><small>' + (m.before ? 'was ' + esc(m.before) : 'first try') + ' · ' + fmt(m.bytes) + ' B</small></li>').join('');
    }
    window.agentsHistory = state => {
        const history = state.batches || {};
        const repo = Object.values(history)[0]?.repo || 'LSC4Team/large-steal-car-4-cpp';
        completed(history, repo, Object.keys(history).length > 1);
        closest(history);
    };
})();
