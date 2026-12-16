// The Agents page's batch cards: for each batch the fleet holds, how far it got, its outcomes (each opens those rows
// in the Functions table), its PR, and its details on demand.

import type { BatchRow } from '../shared/api-types.js';
import { byId, eventTarget, focusedData, refocus, setHtml } from '../shared/dom.js';
import { escapeHtml, formatClock, formatCount } from '../shared/text.js';
import { setBatchChoices, switchTab } from './function-table.js';
import { batchId, inTab, OPEN_STATUSES, page, prUrl, TABS, type Tab } from './state.js';
import { demo } from '../shared/portal-api.js';
import { duration } from './work-clock.js';

/** The outcome buttons of a card: the tab each opens, and its name there. */
const OUTCOMES: [tab: Tab, label: string][] = [
  ['Remaining', 'Remaining'],
  ['Exact', 'Exact matches'],
  ['Released', 'Returned'],
  ['Miss', 'Misses'],
  ['Excluded', 'Excluded'],
];
/** Outcomes left off a card while it has none of them. */
const SHOWN_ONLY_WHEN_SOME: readonly Tab[] = ['Miss', 'Excluded'];

const cards = byId('progress', HTMLElement);
const expanded = new Set<string>();   // batches whose details are open

/** "part of whole" as a percent with one decimal, never rounded up to 100% (nor down to 0%) before it is. */
function progressPercent(part: number, whole: number): string {
  if (!whole) return '—';
  if (part === whole) return '100%';
  if (part && part / whole < 0.0005) return '<0.1%';
  return Math.min(99.9, Math.round(part * 1000 / whole) / 10) + '%';
}

function totalBytes(rows: BatchRow[]): number {
  return rows.reduce((n, row) => n + row.size, 0);
}

/** One batch's card. */
function cardHtml(key: string): string {
  const rows = page.rows.filter(row => batchId(row) === key);
  const first = rows[0]!;
  const batch = escapeHtml(key);
  const agent = page.workers?.agents.find(a => a.name === first.agent);
  const phase = first;
  const pick = (tab: Tab) => rows.filter(row => inTab(row, tab));
  const exact = pick('Exact');
  const left = pick('Remaining');
  const done = rows.length - left.length;
  const pr = rows[0]?.pr ?? null;
  const unknownSizes = rows.filter(row => !row.size).length;
  const bytes = totalBytes(rows);
  const processed = bytes - totalBytes(left);
  const timed = rows.filter(row => !OPEN_STATUSES.includes(row.status) && row.seconds !== null);
  const timedSeconds = timed.reduce((n, row) => n + (row.seconds ?? 0), 0);
  const facts: [string, string][] = [
    ['Bytes processed', `${formatCount(processed)} / ${formatCount(bytes)} B (${progressPercent(processed, bytes)})`],
    ['Exact bytes', `${formatCount(totalBytes(exact))} B (${progressPercent(totalBytes(exact), bytes)})`],
    ['Functions exact', progressPercent(exact.length, rows.length)],
    ['Pushed to branch', formatCount(rows.filter(row => row.pushed).length)],
    ['Model turns', formatCount(rows.reduce((n, row) => n + row.turns, 0))],
    ['Candidate builds', formatCount(rows.reduce((n, row) => n + row.runs, 0))],
    ['Avg. work time', timed.length ? duration(timedSeconds / timed.length) : '—'],
    ['Batch started', phase?.started ? formatClock(phase.started, true) : 'Unrecorded'],
  ];
  const state = agent && !agent.up ? 'Last snapshot'
    : phase?.settled ? 'Settled'
    : !left.length ? 'Finishing publication'
    : phase?.final ? 'Finishing last functions'
    : 'In progress';
  const outcomes = OUTCOMES.map(([tab, label]) => {
    const subset = pick(tab);
    if (!subset.length && SHOWN_ONLY_WHEN_SOME.includes(tab)) return '';
    return `<button class="outcome o${tab}" data-focus="${batch}${tab}" data-scope="${batch}" data-group="${tab}">` +
      `<span>${label}</span><b>${formatCount(subset.length)}</b><small>${formatCount(totalBytes(subset))} B</small></button>`;
  }).join('');
  const open = expanded.has(key);
  const slots = agent?.slots ?? 0;
  const free = Math.max(0, slots - page.rows.filter(r => r.agent === first.agent && r.status === 'Active').length);
  const refill = Math.max(1, Math.min(Math.floor(slots / 2), Math.max(20, Math.floor(slots / 6))));
  const routed = rows.filter(r => r.path.some(name => name !== r.agent)).length;
  const notes = [
    routed ? `${routed} routed to another agent` : '',
    agent?.mode === 'Rolling' && agent.up && !first.final && slots ? `${free} of ${slots} slots free · refill threshold ${refill}` : '',
    agent?.prRows ? `${rows.filter(r => r.pushed).length} pushed · target ${agent.prRows} matches per PR` : '',
  ].filter(Boolean);
  const sizeCount = agent?.rules.size_bands.length ?? 0;
  const label = agent ? `${escapeHtml(agent.name)} · ${agent.mode}` : escapeHtml(first.agent);
  return '<section class="batchCard">' +
    `<div class="batchTitle"><h2>${label} · Batch ${first.batch}</h2><span>${state}</span>` +
    `<button class="routeLink" data-route-agent="${escapeHtml(first.agent)}" aria-label="Work routing for ${escapeHtml(first.agent)}">` +
    (sizeCount ? `${sizeCount} ${sizeCount === 1 ? 'size' : 'sizes'}` : 'Claims off') + ' ↗</button>' +
    (pr && demo ? `<span>${first.draft ? 'Draft ' : ''}PR #${Number(pr)}</span>`
      : pr ? `<a class="link" target="_blank" rel="noopener" href="${prUrl(pr)}">` +
        `${first.draft ? 'Draft ' : ''}PR #${Number(pr)} ↗</a>` : '') + '</div>' +
    (notes.length ? `<p class="refill">${notes.join(' · ')}</p>` : '') +
    '<div class="scales">' +
    `<div class="total"><b>${formatCount(done)}</b> of ${formatCount(rows.length)} functions processed` +
    `<strong>${escapeHtml(progressPercent(done, rows.length))}</strong></div>` +
    `<progress value="${done}" max="${rows.length}" aria-label="Functions processed in batch ${batch}"></progress></div>` +
    `<div class="outcomes">${outcomes}</div>` +
    '<div class="batchFoot"><span>Processed includes functions returned without a match.</span>' +
    `<button data-focus="stats${batch}" data-stats="${batch}" aria-expanded="${open}">` +
    `${open ? 'Hide details −' : 'Batch details +'}</button></div>` +
    (open ? '<dl class="facts">' +
      facts.map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join('') + '</dl>' : '') +
    (unknownSizes ? `<small>${unknownSizes} unknown sizes omitted from bytes.</small>` : '') +
    '</section>';
}

/** Redraws the batch cards, newest batch first. */
export function renderProgress(): void {
  const batches = [...new Set([...page.rows].sort((a, b) => b.batch - a.batch).map(batchId))];
  setBatchChoices(batches);
  const focused = focusedData('focus');
  setHtml(cards, batches.map(batch => cardHtml(batch)).join('') ||
    '<section class="noBatch">No batch to display yet. New claims will appear here.</section>');
  refocus('focus', focused);
}

/** Makes the cards' buttons work: details open and close; an outcome shows its rows in the Functions table. */
export function setUpProgress(): void {
  cards.addEventListener('click', event => {
    const button = eventTarget(event, 'button', HTMLButtonElement);
    if (!button) return;
    if (button.dataset.stats) {
      const batch = button.dataset.stats;
      if (expanded.has(batch)) expanded.delete(batch);
      else expanded.add(batch);
      renderProgress();
    }
    const tab = TABS.find(t => t === button.dataset.group);
    if (button.dataset.scope && tab) {
      switchTab(tab, button.dataset.scope);
      byId('functions', HTMLElement).scrollIntoView({ block: 'nearest' });
      const pressedTab = document.querySelector('#tabs [aria-pressed=true]');
      if (pressedTab instanceof HTMLElement) pressedTab.focus({ preventScroll: true });
    }
  });
}
