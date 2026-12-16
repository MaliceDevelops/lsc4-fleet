// The selected function's owner, route, progress and saved candidates.
import type { BatchRow, SavedSources } from '../shared/api-types.js';
import { byId, eventTarget, query } from '../shared/dom.js';
import { callPortal, demo } from '../shared/portal-api.js';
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
  return `<div class="eyebrow">${escapeHtml(row.agent)} · Batch ${row.batch} · ${escapeHtml(row.status)}</div>` +
    `<h3>${escapeHtml(row.addr)}</h3><p>${escapeHtml(row.why)}</p>` +
    `<p>Worker ${escapeHtml(row.workerRow.worker || row.model)} · ${formatCount(row.size)} bytes` +
    (row.workerRow.issue ? ` · Issue #${escapeHtml(row.workerRow.issue)}` : '') + '</p>' +
    `<p>Time ${clockHtml(row)}` +
    (row.workerRow.replies == null ? '' : ` · ${formatCount(row.turns)} replies`) +
    (row.workerRow.compiles == null ? '' : ` · ${formatCount(row.runs)} compiles`) + '</p>' +
    `<p>Best ${escapeHtml(row.score || 'pending')}${row.pushed ? ' · Pushed' : ''}</p>` +
    `<p>${escapeHtml(row.path.map(capitalize).join(' → '))}</p>` +
    (row.pr && !demo ? `<a class="link" target="_blank" rel="noopener" href="${prUrl(row.pr)}">View PR #${row.pr} ↗</a>` : '') +
    (row.diff.length ? `<pre>${escapeHtml(row.diff.join('\n'))}</pre>` : '') +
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

/** Makes a row open its details, the drawer's Close button close it, and Show saved candidates work. */
export function setUpDetails(): void {
  byId('jobs', HTMLTableSectionElement).addEventListener('click', event => {
    const row = eventTarget(event, 'tr', HTMLTableRowElement);
    const id = row?.querySelector<HTMLButtonElement>('[data-row]')?.dataset.row;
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
    const addr = id.split('-').pop() ?? '';
    try {
      const { sources } = await callPortal<SavedSources>('/api/agents/source/' + encodeURIComponent(addr));
      savedSources.set(id, sources);
      if (page.selected === id) drawSaved();
    } catch {
      button.textContent = 'No saved candidate available';
    }
  });
}
