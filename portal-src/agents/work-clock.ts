// Each row's work time. An Active row's clock keeps running every second between the fleet's answers, counted on from
// the fleet's last heartbeat, and stops where it is while the view is frozen or the fleet stops answering.

import type { BatchRow } from '../shared/api-types.js';
import { queryAll } from '../shared/dom.js';
import { escapeHtml } from '../shared/text.js';
import { page, rowId } from './state.js';

/** Seconds as hh:mm:ss; a dash when there is no time. */
export function duration(seconds: number | null): string {
  if (seconds === null) return '—';
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, Math.floor(seconds) % 60]
    .map(part => String(part).padStart(2, '0'))
    .join(':');
}

/** The row's work time now: what the fleet counted, plus the time since, while the row is Active and the fleet live. */
export function workTime(row: BatchRow): number | null {
  if (row.sampledAt !== undefined && row.status === 'Active' && row.seconds !== null) {
    const age = ((page.frozen ? page.frozenAt : performance.now()) - row.sampledAt) / 1000;
    return row.seconds + Math.min(20, Math.max(0, age));
  }
  return row.seconds;
}

/** The row's work time as a cell; an Active row's is marked to run on (tickClocks). */
export function clockHtml(row: BatchRow): string {
  const running = row.status === 'Active' ? ` data-clock="${escapeHtml(rowId(row))}"` : '';
  return `<span class="clock"${running}>${duration(workTime(row))}</span>`;
}

/** Moves every running clock on the page on to now: called each second. */
export function tickClocks(): void {
  if (!page.workers || !page.connected || page.frozen || document.hidden) return;
  const active = new Map(page.rows.filter(row => row.status === 'Active').map(row => [rowId(row), row]));
  for (const clock of queryAll('[data-clock]', HTMLElement)) {
    const row = active.get(clock.dataset.clock ?? '');
    if (row) clock.textContent = duration(workTime(row));
  }
}
