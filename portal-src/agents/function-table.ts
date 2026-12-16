// The Agents page's Functions table: every row of the batches the fleet holds, by tab (status), with filters, a sort,
// and the guide that explains each word. A row's address opens its details (row-details.ts).

import type { BatchRow } from '../shared/api-types.js';
import { byId, eventTarget, focusedData, query, queryAll, refocus, setHtml } from '../shared/dom.js';
import { escapeHtml, formatCount } from '../shared/text.js';
import { batchId, inTab, page, TABS, type Tab } from './state.js';
import { columns, rowHtml, sortRows, type Sort } from './worker-display.js';

const LABELS: Record<Tab, string> = {
  Active: 'Running', Queued: 'Queue', Exact: 'Exact', Miss: 'Missed', Retry: 'Failed, will retry',
  Released: 'Handed back', Handoff: 'Handoff', Excluded: 'Excluded', Remaining: 'Remaining', All: 'All',
};

/** What each tab shows: the line under the tabs. */
const TAB_NOTES: Record<Tab, string> = {
  Remaining: 'All unfinished functions, including retries and handoffs.',
  All: 'All claimed functions, including results recovered from earlier runs.',
  Active: 'Running and interrupted attempts. Select a row for details or a column to sort.',
  Queued: 'Claimed and waiting for a worker or for the fleet to resume.',
  Retry: 'The worker failed. The batch will try again.',
  Handoff: 'The next agent in the route is taking over.',
  Exact: 'Every instruction matched in the row check. Publication is tracked separately.',
  Miss: 'The worker finished without an exact match. The release is pending.',
  Excluded: 'The row failed eligibility checks and will be returned without a search.',
  Released: 'Returned to the issue, including misses and untried functions.',
};

/** The guide's other words. */
const GUIDE: Record<string, string> = {
  Worker: 'The worker key, or the assigned agent when no key is logged. Open a row for its route and batch.',
  Now: 'The latest step and how long it has been in progress.',
  'Best match': 'Equal instruction words / target words. Only Exact passes verification.',
  Compiles: 'Candidates compiled. One reply can produce several candidates.',
  Replies: 'Model replies received for this function.',
  'Failed calls': 'Unsuccessful calls during the latest attempt. A dash means no count was recorded.',
  Tokens: 'Input and output tokens combined. Open the row for the breakdown.',
  Time: 'Elapsed work time. The details show hours, minutes and seconds.',
  'Last step': 'Time since the worker last logged activity on this function.',
  Processed: 'Finished functions, including those returned to the issue.',
  Pushed: 'Rows recorded as pushed to the batch branch. A PR link alone does not mean the PR merged.',
  'Live / Frozen': 'Live follows the service heartbeat. Freeze holds this screen while workers continue.',
  'Paused / Finishing': 'Pause checkpoints work after outstanding requests. ' +
    'Finish completes existing claims within budget and stops.',
  'Claims off': 'No sizes selected. Current work can finish. Choose sizes in Work routing to take new claims.',
  'Approval needed / Offline': 'Tools need review in Settings, or the worker heartbeat is stale.',
};

/** Tabs hidden while they would be empty. */
const HIDDEN_WHEN_EMPTY: readonly Tab[] = ['Handoff', 'Retry', 'Excluded'];
const FILTER_IDS = ['filter', 'batchFilter', 'solverFilter', 'sizeFilter'] as const;
type FilterId = typeof FILTER_IDS[number];
type Filters = Record<FilterId, string>;

const defaultSort: Sort = { column: columns.find(c => c.label === 'Compiles')!, ascending: false };
const sorts: Partial<Record<Tab, Sort | null>> = { Active: defaultSort };
const head = byId('jobHead', HTMLTableRowElement);
const filterBoxes: Record<FilterId, HTMLInputElement | HTMLSelectElement> = {
  filter: byId('filter', HTMLInputElement),
  batchFilter: byId('batchFilter', HTMLSelectElement),
  solverFilter: byId('solverFilter', HTMLSelectElement),
  sizeFilter: byId('sizeFilter', HTMLSelectElement),
};
const batchChoice = byId('batchFilter', HTMLSelectElement);
const tabsBar = byId('tabs', HTMLElement);
const body = byId('jobs', HTMLTableSectionElement);
const empty = byId('empty', HTMLElement);
const scroller = query('#functions .scroll', HTMLElement);

function currentFilters(): Filters {
  return {
    filter: filterBoxes.filter.value,
    batchFilter: filterBoxes.batchFilter.value,
    solverFilter: filterBoxes.solverFilter.value,
    sizeFilter: filterBoxes.sizeFilter.value,
  };
}

function resetFilters(): void {
  for (const id of FILTER_IDS) filterBoxes[id].value = '';
}

function sizeClass(bytes: number): string | undefined {
  return Object.entries(page.workers?.bands ?? {}).find(([, [lo, hi]]) => bytes >= lo && (hi === null || bytes <= hi))?.[0];
}

// Keep filters across tabs so the counts describe exactly what opening each tab will show.
function filteredRows(filters: Filters): BatchRow[] {
  const search = filters.filter.trim().toLowerCase().replace(/^0x/, '');
  return page.rows.filter(row =>
    (!filters.batchFilter || filters.batchFilter === batchId(row))
    && (!filters.solverFilter || [row.agent, row.model, ...row.path].includes(filters.solverFilter))
    && (!filters.sizeFilter || (row.size > 0 && filters.sizeFilter === sizeClass(row.size)))
    && (!search || [row.addr, row.workerRow.worker, row.agent, row.model, ...row.path, row.why]
      .join(' ').toLowerCase().includes(search)));
}

function showSort(sort: Sort | null | undefined): void {
  for (const [i, th] of Array.from(head.cells).entries()) {
    const active = sort && sort.column === columns[i];
    th.setAttribute('aria-sort', active ? sort.ascending ? 'ascending' : 'descending' : 'none');
  }
  byId('queueOrder', HTMLButtonElement).setAttribute('aria-pressed', String(!sort));
}

/** Redraws the table, its tabs and its counts. */
export function renderTable(): void {
  const filters = currentFilters();
  const matches = filteredRows(filters);
  const rows = matches.filter(row => inTab(row, page.tab));
  const sort = sorts[page.tab];
  if (sort) sortRows(rows, sort);
  showSort(sort);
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
    const total = matches.filter(row => inTab(row, tab)).length;
    button.setAttribute('aria-pressed', String(tab === page.tab));
    button.hidden = !total && tab !== page.tab && HIDDEN_WHEN_EMPTY.includes(tab);
    setHtml(button, `${LABELS[tab]} <span>${formatCount(total)}</span>`);
  }

  const focused = focusedData('row');
  // Live time cells change every poll. Skip serializing thousands of old cells before replacing them.
  body.innerHTML = rows.map(rowHtml).join('');
  refocus('row', focused);
}

export function switchTab(next: Tab, batch?: string): void {
  page.tab = next;
  if (batch !== undefined) {
    resetFilters();
    if (batchChoice.options.length > 2) batchChoice.value = batch;
  }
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
    batches.map(n =>
      `<option value="${escapeHtml(n)}">${escapeHtml(n.replace(/-(?=\d+$)/, ' · Batch '))}</option>`).join('');
  if (batchChoice.innerHTML !== options) {
    batchChoice.innerHTML = options;
    batchChoice.value = batches.includes(chosen) ? chosen : '';
  }
}

/** Draws the tabs and the guide, and makes the tabs and filters work. */
export function setUpTable(): void {
  tabsBar.innerHTML = TABS.map(tab => `<button data-tab="${tab}">${tab}</button>`).join('');
  const words = { ...Object.fromEntries(TABS.map(tab => [LABELS[tab], TAB_NOTES[tab]])), ...GUIDE };
  byId('definitions', HTMLElement).innerHTML = Object.entries(words)
    .map(([word, meaning]) => `<dt>${escapeHtml(word)}</dt><dd>${escapeHtml(meaning)}</dd>`)
    .join('');

  tabsBar.addEventListener('click', event => {
    const tab = TABS.find(t => t === eventTarget(event, '[data-tab]', HTMLElement)?.dataset.tab);
    if (tab) switchTab(tab);
  });
  head.innerHTML = columns.map((c, i) =>
    `<th scope="col"${c.text ? ' class="left"' : ''}><button data-sort="${i}">${c.label}</button></th>`).join('');
  function redraw(): void {
    renderTable();
    scroller.scrollTop = 0;
  }
  head.addEventListener('click', event => {
    const button = eventTarget(event, '[data-sort]', HTMLButtonElement);
    const column = columns[Number(button?.dataset.sort)];
    if (!column) return;
    const old = sorts[page.tab];
    const ascending = old?.column === column ? !old.ascending : !!column.text && column.label !== 'Best match';
    sorts[page.tab] = { column, ascending };
    redraw();
  });
  for (const box of Object.values(filterBoxes)) box.addEventListener('input', redraw);
  byId('queueOrder', HTMLButtonElement).addEventListener('click', () => {
    sorts[page.tab] = null;
    redraw();
  });
  byId('reset', HTMLButtonElement).addEventListener('click', () => {
    resetFilters();
    sorts[page.tab] = page.tab === 'Active' ? defaultSort : null;
    redraw();
  });
}
