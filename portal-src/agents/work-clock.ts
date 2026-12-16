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

/** Seconds, short: 45 s, 12 min, 2 h 5 min; a dash for none. */
export function minutes(seconds: number | null): string {
  if (seconds === null) return '–';
  if (seconds < 60) return Math.floor(seconds) + ' s';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' min';
  return Math.floor(seconds / 3600) + ' h ' + Math.floor(seconds % 3600 / 60) + ' min';
}

function ageText(at: number): string {
  const now = page.workers?.now ?? at;
  return minutes(Math.max(0, now - at + sinceSample(page.sampledAt)));
}

/** Time since a step, using the fleet clock even if this computer's clock differs. */
export function ageHtml(at: number): string {
  return `<span data-age="${Number(at)}">${ageText(at)}</span>`;
}

function sinceSample(sample: number): number {
  const age = ((page.frozen ? page.frozenAt : performance.now()) - sample) / 1000;
  return Math.min(20, Math.max(0, age));
}

/** The row's work time now: what the fleet counted, plus the time since, while the row is Active and the fleet live. */
export function workTime(row: BatchRow): number | null {
  if (row.sampledAt !== undefined && row.status === 'Active' && row.seconds !== null) {
    return row.seconds + sinceSample(row.sampledAt);
  }
  return row.seconds;
}

/** The row's work time as a cell; an Active row's is marked to run on (tickClocks). */
export function clockHtml(row: BatchRow, compact = false): string {
  const running = row.status === 'Active' ? ` data-clock="${escapeHtml(rowId(row))}"` : '';
  const text = compact ? minutes(workTime(row)) : duration(workTime(row));
  return `<span class="${compact ? 'compactClock' : 'clock'}"${running}>${text}</span>`;
}

/** Moves every running clock on the page on to now: called each second. */
export function tickClocks(): void {
  if (!page.workers || !page.connected || page.frozen || document.hidden) return;
  const active = new Map(page.rows.filter(row => row.status === 'Active').map(row => [rowId(row), row]));
  for (const clock of queryAll('[data-clock]', HTMLElement)) {
    const row = active.get(clock.dataset.clock ?? '');
    if (!row) continue;
    const format = clock.classList.contains('compactClock') ? minutes : duration;
    const text = format(workTime(row));
    if (clock.textContent !== text) clock.textContent = text;
  }
  for (const age of queryAll('[data-age]', HTMLElement)) {
    const text = ageText(Number(age.dataset.age));
    if (age.textContent !== text) age.textContent = text;
  }
}
