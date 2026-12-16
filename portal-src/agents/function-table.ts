// The Agents page's Functions table: every row of the batches the fleet holds, by tab (status), with filters, a sort,
// and the guide that explains each word. A row's address opens its details (row-details.ts).

import type { BatchRow } from '../shared/api-types.js';
import { byId, eventTarget, focusedData, query, queryAll, refocus, setHtml } from '../shared/dom.js';
import { capitalize, escapeHtml, formatCount, scoreFraction } from '../shared/text.js';
import { batchId, inTab, page, rowId, TABS, type Tab } from './state.js';
import { clockHtml, workTime } from './work-clock.js';
import { workerStatus, workerTokens } from './workers-now.js';

/** What each tab shows: the line under the tabs. */
const TAB_NOTES: Record<Tab, string> = {
  Remaining: 'Includes active, queued and handoff work. Select an address for details.',
  All: 'All claimed functions, including results recovered from earlier runs.',
  Active: 'A solver is working on the row, including time waiting for its reply.',
  Queued: 'Claimed and waiting for a worker or for the fleet to resume.',
  Handoff: 'The next agent in the route is taking over.',
  Exact: 'Every instruction matched in the row check. Publication is tracked separately.',
  Miss: 'The search ended without an exact match. The release is pending.',
  Excluded: 'The row failed eligibility checks and will be returned without a search.',
  Released: 'Returned to the issue without a match. Some functions were returned untried.',
};

/** The guide's other words. */
const GUIDE: Record<string, string> = {
  'Work time': 'Total solver time across visits in this batch. Waiting in the queue and between solvers is excluded. ' +
    'Older rows show recorded time when available.',
  Best: 'Equal instruction words / target words. Only Exact passes verification.',
  'Turns / Builds': 'Model requests and compiled candidates. A turn can produce several builds.',
  Solver: 'The agent working on this function. Open the address to see its route.',
  Processed: 'Every row outside Active, Queued and Handoff. Includes returns. Bytes measure the original functions.',
  Pushed: 'Rows recorded as pushed to the batch branch. A PR link alone does not mean the PR merged.',
  'Live / Frozen': 'Live follows the service heartbeat. Freeze holds this screen while workers continue.',
  'Paused / Finishing': 'Pause checkpoints work after outstanding requests. ' +
    'Finish completes existing claims within budget and stops.',
  'Claims off': 'No sizes selected. Current work can finish. Choose sizes in Work routing to take new claims.',
  'Approval needed / Offline': 'Tools need review in Settings, or the worker heartbeat is stale.',
};

/** Tabs hidden while they would be empty. */
const HIDDEN_WHEN_EMPTY: readonly Tab[] = ['Handoff', 'Miss', 'Excluded'];

/** The filter boxes, by id: the search box and the five choices. */
const FILTER_IDS = ['filter', 'batchFilter', 'solverFilter', 'sizeFilter', 'sort'] as const;
type FilterId = typeof FILTER_IDS[number];
type Filters = Record<FilterId, string>;

/** What the sort box offers; '' keeps the queue's order. */
type SortKey = 'age' | 'score' | 'size' | 'runs' | 'turns';
const SORT_KEYS: readonly string[] = ['age', 'score', 'size', 'runs', 'turns'] satisfies SortKey[];

const filterBoxes: Record<FilterId, HTMLInputElement | HTMLSelectElement> = {
  filter: byId('filter', HTMLInputElement),
  batchFilter: byId('batchFilter', HTMLSelectElement),
  solverFilter: byId('solverFilter', HTMLSelectElement),
  sizeFilter: byId('sizeFilter', HTMLSelectElement),
  sort: byId('sort', HTMLSelectElement),
};
const batchChoice = byId('batchFilter', HTMLSelectElement);
const tabsBar = byId('tabs', HTMLElement);
const body = byId('jobs', HTMLTableSectionElement);
const empty = byId('empty', HTMLElement);
const scroller = query('.scroll', HTMLElement);

/** Each tab's filters as last left there: switching back brings them back. */
const filtersByTab: Partial<Record<Tab, Filters>> = {};

function currentFilters(): Filters {
  return {
    filter: filterBoxes.filter.value,
    batchFilter: filterBoxes.batchFilter.value,
    solverFilter: filterBoxes.solverFilter.value,
    sizeFilter: filterBoxes.sizeFilter.value,
    sort: filterBoxes.sort.value,
  };
}

function setFilters(values: Partial<Filters>): void {
  for (const id of FILTER_IDS) filterBoxes[id].value = values[id] ?? '';
}

function isSortKey(value: string): value is SortKey {
  return SORT_KEYS.includes(value);
}

function sizeClass(bytes: number): string | undefined {
  return Object.entries(page.workers?.bands ?? {}).find(([, [lo, hi]]) => bytes >= lo && (hi === null || bytes <= hi))?.[0];
}

/** What a row is sorted by: the larger first. */
function sortValue(row: BatchRow, key: SortKey): number {
  switch (key) {
    case 'age': return workTime(row) ?? -1;
    case 'score': return scoreFraction(row.score);
    case 'size': return row.size;
    case 'runs': return row.runs;
    case 'turns': return row.turns;
  }
}

/** The rows the tab and the filters let through, sorted as chosen. */
function shownRows(filters: Filters): BatchRow[] {
  const search = filters.filter.trim().toLowerCase().replace(/^0x/, '');
  const rows = page.rows.filter(row =>
    inTab(row, page.tab)
    && (!filters.batchFilter || filters.batchFilter === batchId(row))
    && (!filters.solverFilter || [row.agent, row.model, ...row.path].includes(filters.solverFilter))
    && (!filters.sizeFilter || (row.size > 0 && filters.sizeFilter === sizeClass(row.size)))
    && [row.addr, row.agent, row.model, ...row.path, row.why].join(' ').toLowerCase().includes(search));
  const sort = filters.sort;
  if (isSortKey(sort)) rows.sort((a, b) => sortValue(b, sort) - sortValue(a, sort));
  return rows;
}

/** One row of the table. */
function rowHtml(row: BatchRow): string {
  const fraction = scoreFraction(row.score);
  const score = fraction < 0 ? '—'
    : `<span class="score">${escapeHtml(row.score)}</span>` +
      `<span class="track"><i style="width:${Math.min(fraction * 100, 100)}%"></i></span>`;
  const rowTokens = workerTokens(row);
  const after = row.path.includes(row.agent) && row.path.indexOf(row.model) > row.path.indexOf(row.agent);
  const status = (row.status === 'Active' && workerStatus(row)) ||
    `<span class="status s${escapeHtml(row.status)}">${escapeHtml(row.status === 'Released' ? 'Returned' : row.status)}</span>`;
  return '<tr>' +
    `<td><button data-row="${escapeHtml(rowId(row))}">${escapeHtml(row.addr)}</button>` +
    `<small>${formatCount(row.size)} B · #${formatCount(row.batch)}</small></td>` +
    `<td>${escapeHtml(capitalize(row.model))}` +
    (row.model !== row.agent ? `<small>${after ? 'After' : 'Before'} ${escapeHtml(row.agent)}</small>` : '') + '</td>' +
    `<td>${clockHtml(row)}</td>` +
    `<td title="Equal words / target words">${score}</td>` +
    `<td>${formatCount(row.runs)}<small>${formatCount(row.turns)} turns${rowTokens ? ' · ' + rowTokens : ''}</small></td>` +
    `<td>${status}</td></tr>`;
}

/** Redraws the table, its tabs and its counts. */
export function renderTable(): void {
  const filters = currentFilters();
  const rows = shownRows(filters);
  const bytes = rows.reduce((n, row) => n + row.size, 0);
  const filtersSet = FILTER_IDS.filter(id => filters[id]).length;
  byId('tabNote', HTMLElement).textContent = TAB_NOTES[page.tab];
  byId('shown', HTMLElement).textContent = `${formatCount(rows.length)} shown · ${formatCount(bytes)} B`;
  byId('filterToggle', HTMLButtonElement).textContent = 'Filters' + (filtersSet ? ` (${filtersSet})` : '');
  empty.textContent = filtersSet ? 'No functions match these filters.'
    : !page.rows.length ? 'Functions will appear when an agent claims work.'
    : page.tab === 'Remaining' ? 'No functions left in this batch. Select All to see the results.'
    : 'No functions in this view.';
  empty.hidden = rows.length > 0;

  for (const button of queryAll('button[data-tab]', HTMLButtonElement, tabsBar)) {
    const tab = TABS.find(t => t === button.dataset.tab);
    if (!tab) continue;
    const total = page.rows.filter(row => inTab(row, tab)).length;
    button.setAttribute('aria-pressed', String(tab === page.tab));
    button.hidden = !total && tab !== page.tab && HIDDEN_WHEN_EMPTY.includes(tab);
    setHtml(button, `${tab === 'Released' ? 'Returned' : tab} <span>${formatCount(total)}</span>`);
  }

  const focused = focusedData('row');
  const html = rows.map(rowHtml).join('');
  if (body.innerHTML !== html) {
    body.innerHTML = html;
    refocus('row', focused);
  }
}

/** Shows a tab: with its own filters as last left, or, from a batch card, with only that batch's rows. */
export function switchTab(next: Tab, batch?: string): void {
  filtersByTab[page.tab] = currentFilters();
  page.tab = next;
  setFilters(batch === undefined ? filtersByTab[next] ?? {} : {});
  // (with one batch only, "All batches" already is that batch)
  if (batch !== undefined && batchChoice.options.length > 2) batchChoice.value = String(batch);
  renderTable();
  scroller.scrollTop = 0;
}

/** Offers each batch the rows come from in the batch filter, newest first, keeping the choice made if it's still there. */
export function setBatchChoices(batches: string[]): void {
  const sizes = filterBoxes.sizeFilter;
  const ranges = '<option value="">All sizes</option>' + Object.entries(page.workers?.bands ?? {}).map(([id, [, , label]]) =>
    `<option value="${escapeHtml(id)}">${escapeHtml(label)}</option>`).join('');
  if (sizes.innerHTML !== ranges) {
    const selected = sizes.value;
    sizes.innerHTML = ranges;
    sizes.value = selected;
  }
  const solver = filterBoxes.solverFilter;
  const previous = solver.value;
  const names = [...new Set(page.rows.flatMap(row => [row.agent, row.model, ...row.path]).filter(Boolean))].sort();
  const choices = '<option value="">All agents</option>' +
    names.map(name => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join('');
  if (solver.innerHTML !== choices) {
    solver.innerHTML = choices;
    solver.value = names.includes(previous) ? previous : '';
  }
  const chosen = batchChoice.value;
  const options = '<option value="">All batches</option>' +
    batches.map(n => `<option value="${escapeHtml(n)}">${escapeHtml(n.replace('-', ' · Batch '))}</option>`).join('');
  if (batchChoice.innerHTML !== options) {
    batchChoice.innerHTML = options;
    batchChoice.value = batches.includes(chosen) ? chosen : '';
  }
}

/** Draws the tabs and the guide, and makes the tabs and filters work. */
export function setUpTable(): void {
  tabsBar.innerHTML = TABS.map(tab => `<button data-tab="${tab}">${tab}</button>`).join('');
  const words = { ...TAB_NOTES, ...GUIDE };
  byId('definitions', HTMLElement).innerHTML = Object.entries(words)
    .map(([word, meaning]) => `<dt>${escapeHtml(word === 'Released' ? 'Returned' : word)}</dt><dd>${escapeHtml(meaning)}</dd>`)
    .join('');

  tabsBar.addEventListener('click', event => {
    const tab = TABS.find(t => t === eventTarget(event, '[data-tab]', HTMLElement)?.dataset.tab);
    if (tab) switchTab(tab);
  });
  byId('facets', HTMLElement).addEventListener('input', () => {
    renderTable();
    scroller.scrollTop = 0;
  });
  byId('reset', HTMLButtonElement).addEventListener('click', () => {
    setFilters({});
    renderTable();
    scroller.scrollTop = 0;
  });
}
