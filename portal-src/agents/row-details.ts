// A row's details, in the drawer its address opens: why it has its tier, its work so far, what each solver was told
// after each build, and the candidates its solvers saved (read only when asked for: they can be long).

import type { BatchRow, SavedSources } from '../shared/api-types.js';
import { byId, eventTarget, query } from '../shared/dom.js';
import { callPortal } from '../shared/portal-api.js';
import { capitalize, escapeHtml, formatClock, formatCount } from '../shared/text.js';
import { page, prUrl, rowId } from './state.js';
import { clockHtml } from './work-clock.js';
import { workerDetails } from './workers-now.js';

const drawer = query('dialog', HTMLDialogElement);
const detail = byId('detail', HTMLElement);
/** Each row's saved candidates, once read: rowId() -> newest first. */
const savedSources = new Map<string, SavedSources['sources']>();

/** The row's details as HTML, with a place for its saved candidates at the end. */
function detailsHtml(row: BatchRow): string {
  const attempts = (page.view?.attempts ?? []).filter(([batch, addr]) => batch === row.batch && addr === row.addr);
  const tries = attempts.map(([, , model, turns, builds, best]) =>
    `<h4>${escapeHtml(capitalize(model))} · ${turns} replies · ${builds} builds</h4>` +
    `<pre>${escapeHtml((best.ledger ?? []).join('\n') || 'Awaiting feedback')}</pre>` +
    (best.diff?.length ? `<p>Candidate | Target</p><pre>${escapeHtml(best.diff.join('\n'))}</pre>` : '')).join('');
  return `<div class="eyebrow">BATCH ${row.batch} · ${escapeHtml(row.status)}</div>` +
    `<h3>${escapeHtml(row.addr)}</h3><p>${escapeHtml(row.why)}</p>` +
    `<p>Work time ${clockHtml(row)} · ${formatCount(row.turns)} turns · ${formatCount(row.runs)} builds</p>` +
    `<p>Best ${escapeHtml(row.score || 'pending')}${row.pushed ? ' · Pushed' : ''}</p>` +
    `<p>${escapeHtml(row.path.map(capitalize).join(' → '))}</p>` +
    (row.pr ? `<a class="link" target="_blank" rel="noopener" href="${prUrl(row.pr)}">View PR #${row.pr} ↗</a>` : '') +
    tries +
    (!attempts.length && row.diff.length ? `<pre>${escapeHtml(row.diff.join('\n'))}</pre>` : '') +
    workerDetails(row).map(line => `<p>${escapeHtml(line)}</p>`).join('') +
    '<div class="saved"></div>';
}

/** The selected row's saved candidates, or the button that reads them. */
function drawSaved(): void {
  const place = detail.querySelector('.saved');
  if (!place) return;
  const sources = savedSources.get(page.selected);
  place.innerHTML = !sources ? '<button class="loadSource">Show saved candidates</button>'
    : !sources.length ? 'No saved candidate yet.'
    : sources.map(saved => `<h4>${escapeHtml(capitalize(saved.model))} · ${formatClock(saved.at, true)}</h4>` +
      `<pre>${escapeHtml(saved.source)}</pre>`).join('');
}

/** Redraws the open drawer: called with every new view while it is open. */
export function renderDetails(): void {
  const row = page.rows.find(r => rowId(r) === page.selected);
  if (!row) {
    detail.textContent = 'This batch has left the live queue.';
    return;
  }
  detail.innerHTML = detailsHtml(row);
  drawSaved();
}

/** Whether the drawer is open. */
export function detailsOpen(): boolean {
  return drawer.open;
}

/** Makes a row's address open its details, the drawer's Close button close it, and Show saved candidates work. */
export function setUpDetails(): void {
  byId('jobs', HTMLTableSectionElement).addEventListener('click', event => {
    const id = eventTarget(event, 'button[data-row]', HTMLButtonElement)?.dataset.row;
    if (!id) return;
    page.selected = id;
    renderDetails();
    drawer.showModal();
  });
  byId('close', HTMLButtonElement).addEventListener('click', () => drawer.close());
  detail.addEventListener('click', async event => {
    const button = eventTarget(event, '.loadSource', HTMLButtonElement);
    if (!button) return;
    const id = page.selected;
    const addr = id.split('-')[1] ?? '';
    try {
      const { sources } = await callPortal<SavedSources>('/api/agents/source/' + encodeURIComponent(addr));
      savedSources.set(id, sources);
      if (page.selected === id) drawSaved();
    } catch {
      button.textContent = 'No saved candidate available';
    }
  });
}
