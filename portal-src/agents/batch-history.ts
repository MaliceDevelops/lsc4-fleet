// The Agents page's two history cards, from /api/state's `batches` (batch_views.batch_history, read once a minute):
//   Completed batches: each agent's last settled batches, newest first, with the PR and how they did.
//   Closest misses:    the current batch's misses that got closer than any earlier try of the same row.

import type { DoneBatch, PortalState } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { escapeHtml, formatClock, formatCount, percentOf, scoreFraction } from '../shared/text.js';

const DONE_SHOWN = 10;
const NEAR_SHOWN = 10;
const DEFAULT_REPO = 'LSC4Team/large-steal-car-4-cpp';   // the C++ repo, for PR links before any batch says its own

/** Bytes, short: 950 B, 12.5 KB. */
function kilobytes(n: number): string {
  return n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : formatCount(n) + ' B';
}

/** "Completed batches": each agent's settled batches together, newest first; the agent is named when there are several. */
function renderCompleted(history: NonNullable<PortalState['batches']>, repo: string): void {
  const several = Object.keys(history).length > 1;
  const batches: (DoneBatch & { agent: string })[] = Object.entries(history)
    .flatMap(([agent, record]) => record.done.map(batch => ({ agent, ...batch })))
    .sort((a, b) => (b.started ?? 0) - (a.started ?? 0) || b.num - a.num)   // older batches have no start time: last
    .slice(0, DONE_SHOWN);
  byId('historyList', HTMLElement).innerHTML = batches.map(batch =>
    `<li><b>Batch ${formatCount(batch.num)}${several ? ` <small>${escapeHtml(batch.agent)}</small>` : ''}</b>` +
    (batch.pr
      ? `<a class="link" target="_blank" rel="noopener" href="https://github.com/${escapeHtml(repo)}/pull/${batch.pr}">` +
        `PR #${batch.pr} ↗</a>`
      : '<span class="muted">no PR</span>') +
    `<span><b>${formatCount(batch.exact)}</b> exact of ${formatCount(batch.rows)} · ${percentOf(batch.exact, batch.rows)}</span>` +
    `<span>${kilobytes(batch.exact_bytes)} of ${kilobytes(batch.bytes)}</span>` +
    `<span>${formatCount(batch.released)} returned</span>` +
    `<small>${batch.started ? formatClock(batch.started, true) : ''}</small></li>`).join('') ||
    '<li class="none">No completed batches yet.</li>';
}

/** "Closest misses": the current batch's misses that improved, closest first. */
function renderClosest(history: NonNullable<PortalState['batches']>): void {
  const misses = Object.values(history)
    .flatMap(record => record.near)
    .sort((a, b) => scoreFraction(b.score) - scoreFraction(a.score))
    .slice(0, NEAR_SHOWN);
  byId('nearList', HTMLElement).innerHTML = misses.map(miss =>
    `<li><span class="addr">${escapeHtml(miss.addr)}</span>` +
    `<span class="track"><i style="width:${100 * Math.max(0, scoreFraction(miss.score))}%"></i></span>` +
    `<b>${escapeHtml(miss.score)}</b>` +
    `<small>${miss.before ? 'was ' + escapeHtml(miss.before) : 'first try'} · ${formatCount(miss.bytes)} B</small></li>`)
    .join('') || '<li class="none">No miss in this batch has come closer yet.</li>';
}

/** Redraws both cards; one with nothing to show says so. */
export function renderHistory(state: PortalState): void {
  const history = state.batches ?? {};
  const repo = Object.values(history)[0]?.repo ?? DEFAULT_REPO;
  renderCompleted(history, repo);
  renderClosest(history);
}
