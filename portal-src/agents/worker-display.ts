// Log values used by the Functions table and Models now.
import type { BatchRow, WorkerPhase, WorkerRow } from '../shared/api-types.js';
import { escapeHtml, formatCount, scoreFraction } from '../shared/text.js';
import { rowId } from './state.js';
import { ageHtml, clockHtml } from './work-clock.js';

/** A running row's last logged step: its label, its style, and what it means. The steps are the fleet's call log's. */
const PHASES: Record<WorkerPhase, { label: string; style: string; meaning: string }> = {
  ask: { label: 'Thinking', style: '', meaning: 'Waiting for the model’s reply' },
  reply: { label: 'Compiling', style: '', meaning: 'Compiling the reply and comparing it with the game' },
  failed: { label: 'Retrying', style: 'nowWait', meaning: 'The last call failed; it waits, then asks again' },
  line: {
    label: 'In line', style: '',
    meaning: 'Waits for another call of this key to end: the limit follows what the provider keeps up with',
  },
  hold: { label: 'Spending limit', style: 'nowWait', meaning: 'Waiting until the last hour cost less than the limit' },
  quiet: { label: 'Quiet', style: 'nowBad', meaning: 'Nothing logged for 20 minutes' },
  '': { label: 'Working', style: '', meaning: 'Between two logged steps' },
};

/** A token count, short: 950, 12.3k, 4.5M, 1.20B. */
export function tokens(n: number): string {
  if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
  return String(n);
}

/** Tokens in and out of the row's conversation so far, together. */
export function totalTokens(row: WorkerRow): number {
  const [input, output] = row.tok ?? [0, 0];
  return input + output;
}

function workerPhase(row: BatchRow) {
  const worker = row.workerRow;
  if (row.status === 'Active') return PHASES[worker.phase ?? ''] ?? PHASES[''];
  const label = row.status === 'Released' ? 'Handed back' : row.status === 'Miss' ? 'Missed'
    : row.status === 'Retry' ? 'Failed' : row.status;
  return { label, style: '', meaning: row.status === 'Retry' ? 'Failed, will retry' : row.why || label };
}

/** One compact pill for the step and the time spent on it. */
function workerStatus(row: BatchRow): string {
  const phase = workerPhase(row);
  const worker = row.workerRow;
  const elapsed = row.status === 'Active' && worker.phase && worker.since != null
    ? ' ' + ageHtml(worker.since) : '';
  return `<span class="status s${row.status} ${phase.style}" title="${escapeHtml(phase.meaning)}">` +
    `${phase.label}${elapsed}</span>`;
}

const dash = '<span class="muted">–</span>';
const count = (n: number | null | undefined) => n == null ? dash : formatCount(n);
const workerName = (row: BatchRow) => row.workerRow.worker || row.model || row.agent;

function bestMatch(row: BatchRow): string {
  const ratio = scoreFraction(row.score);
  if (ratio < 0) return dash;
  const band = ratio >= 0.85 ? 'high' : ratio >= 0.6 ? 'mid' : 'low';
  return `<span class="match" title="Equal words / target words"><span class="track ${band}">` +
    `<i style="width:${Math.min(ratio * 100, 100)}%"></i></span>${escapeHtml(row.score)}</span>`;
}

function workerCell(row: BatchRow): string {
  const after = row.path.includes(row.agent) && row.path.indexOf(row.model) > row.path.indexOf(row.agent);
  const route = row.model === row.agent ? row.agent : `${row.model} · ${after ? 'After' : 'Before'} ${row.agent}`;
  const title = escapeHtml(`${workerName(row)} · ${route} · Batch ${row.batch}`);
  return `<span class="workerKey" title="${title}">${escapeHtml(workerName(row))}</span>`;
}

export interface Column {
  label: string;
  text?: boolean;
  value: (row: BatchRow) => string | number | null | undefined;
  cell: (row: BatchRow) => string;
}

export const columns: Column[] = [
  { label: 'Function', text: true, value: r => r.addr,
    cell: r => `<button data-row="${escapeHtml(rowId(r))}">${escapeHtml(r.addr)}</button>` },
  { label: 'Bytes', value: r => r.size, cell: r => count(r.size) },
  { label: 'Worker', text: true, value: workerName, cell: workerCell },
  { label: 'Now', text: true, value: r => workerPhase(r).label, cell: workerStatus },
  { label: 'Best match', text: true, value: r => r.workerRow.best?.[1] ? scoreFraction(r.score) : null,
    cell: bestMatch },
  { label: 'Compiles', value: r => r.workerRow.compiles, cell: r => count(r.workerRow.compiles) },
  { label: 'Replies', value: r => r.workerRow.replies, cell: r => count(r.workerRow.replies) },
  { label: 'Failed calls', value: r => r.workerRow.failed,
    cell: r => r.workerRow.failed
      ? `<span class="failures">${count(r.workerRow.failed)}</span>` : count(r.workerRow.failed) },
  { label: 'Tokens', value: r => r.workerRow.tok ? totalTokens(r.workerRow) : null,
    cell: r => r.workerRow.tok ? tokens(totalTokens(r.workerRow)) : dash },
  { label: 'Time', value: r => r.seconds, cell: r => clockHtml(r, true) },
  { label: 'Last step', value: r => r.workerRow.last,
    cell: r => r.workerRow.last == null ? dash : ageHtml(r.workerRow.last) + ' ago' },
];

export interface Sort { column: Column; ascending: boolean }

/** Unknown counters stay at the bottom in either direction. Sort by raw values before rounding for display. */
export function sortRows(rows: BatchRow[], { column, ascending }: Sort): void {
  rows.sort((a, b) => {
    const x = column.value(a), y = column.value(b);
    if (x == null || y == null) return Number(x == null) - Number(y == null);
    const order = typeof x === 'string' ? x.localeCompare(String(y)) : x - Number(y);
    return (ascending ? order : -order) || a.addr.localeCompare(b.addr);
  });
}

export function rowHtml(row: BatchRow): string {
  return '<tr>' + columns.map(c => `<td${c.text ? ' class="left"' : ''}>${c.cell(row)}</td>`).join('') + '</tr>';
}
