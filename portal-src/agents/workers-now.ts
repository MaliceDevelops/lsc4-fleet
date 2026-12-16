// The live worker view, from /api/workers (lsc4fleet/portal/worker_view.py, the same data the map board's Workers
// card gets): what each running row's worker is doing right now, its tokens and failed calls, and how each model
// answers. It draws the "Models now" card, and gives the Functions table and the row details their live parts.

import type { AgentNow, BatchRow, WorkerPhase, WorkerRow, WorkersView } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { arrived, stillWaiting } from '../shared/loading.js';
import { callPortal, messageOf } from '../shared/portal-api.js';
import { countOf, escapeHtml, formatCount } from '../shared/text.js';
import { page, rowId } from './state.js';

/** How often to read /api/workers: the workers' logs move every few seconds. Three times slower in a hidden tab. */
const POLL_MS = 5000;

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

let view: WorkersView | null = null;            // the last /api/workers answer
const workerRows = new Map<string, WorkerRow>(); // rowId() -> that row's worker data

/** A worker row's state as the batch cards and the Functions table name it. */
const ROW_STATUS: Record<WorkerRow['state'], BatchRow['status']> = {
  running: 'Active', queued: 'Queued', exact: 'Exact', missed: 'Miss',
  stopped: 'Released', released: 'Released', error: 'Miss',
};

/**
 * The fleet's current batch as batch rows, from the worker view: for a run outside Overnight mode, whose rows the
 * Agents view (/api/agents) doesn't carry (billy 12-16: the page said "No batch" while a batch ran).
 */
export function workerBatchRows(): BatchRow[] {
  const now = view?.now ?? Date.now() / 1000;
  return (view?.rows ?? []).map(row => ({
    batch: row.batch, addr: row.addr, size: row.bytes ?? 0, tier: 0, why: '', status: ROW_STATUS[row.state],
    model: row.worker ?? row.agent ?? '', score: row.best ? row.best.join('/') : '', runs: row.compiles ?? 0,
    turns: row.replies ?? 0,
    seconds: row.secs ?? (row.start ? (row.state === 'running' ? now : row.last ?? now) - row.start : null),
    pushed: false, pr: null, path: [], diff: [],
  }));
}

/** A token count, short: 950, 12.3k, 4.5M, 1.20B. */
function tokens(n: number): string {
  if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
  return String(n);
}

/** Seconds, short: 45 s, 12 min, 2 h 5 min; a dash for none. */
function minutes(seconds: number | null): string {
  if (seconds === null) return '–';
  if (seconds < 60) return Math.round(seconds) + ' s';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' min';
  return Math.floor(seconds / 3600) + ' h ' + Math.floor(seconds % 3600 / 60) + ' min';
}

/** Tokens in and out of the row's conversation so far, together. */
function totalTokens(row: WorkerRow): number {
  const [input, output] = row.tok ?? [0, 0];
  return input + output;
}

/**
 * The Status cell of an Active row: what its worker does now and for how long, and its failed calls if any; '' when no
 * worker reports on it (the table then shows "Active"). A row the fleet counts as active can still wait in a worker's
 * queue: that says so.
 */
export function workerStatus(row: BatchRow): string {
  const worker = workerRows.get(rowId(row));
  if (worker?.state === 'queued') return '<span class="status sQueued" title="Waits for a free worker">Waiting</span>';
  if (!worker || worker.state !== 'running' || !view) return '';
  const phase = PHASES[worker.phase ?? ''] ?? PHASES['']; // (a step this page doesn't know yet: "Working")
  const since = worker.since === undefined ? '' : ' ' + minutes(Math.max(0, view.now - worker.since));
  const failed = worker.failed ? ` · <span class="nowWait">${countOf(worker.failed, 'failed call')}</span>` : '';
  return `<span class="status sActive ${phase.style}" title="${escapeHtml(phase.meaning)}">${phase.label}</span>` +
    `<small>${since}${failed}</small>`;
}

/** The tokens the row's conversation used so far, for under its builds; '' when none are known. */
export function workerTokens(row: BatchRow): string {
  const worker = workerRows.get(rowId(row));
  return worker && totalTokens(worker) ? tokens(totalTokens(worker)) + ' tokens' : '';
}

/** Lines about the row's worker for its details: tokens, restarts, the last failed call, when the try began. */
export function workerDetails(row: BatchRow): string[] {
  const worker = workerRows.get(rowId(row));
  if (!worker) return [];
  const lines: string[] = [];
  const [input, output] = worker.tok ?? [0, 0];
  if (input + output) lines.push(`${formatCount(input)} tokens in, ${formatCount(output)} out.`);
  const counts = [
    worker.restarts ? countOf(worker.restarts, 'fresh start') : '',
    worker.listings ? countOf(worker.listings, 'different listing') : '',
    worker.local ? countOf(worker.local, 'compiler-barrier try', 'compiler-barrier tries') + ' without the model' : '',
    worker.empty ? countOf(worker.empty, 'empty reply', 'empty replies') : '',
  ].filter(Boolean);
  if (counts.length) lines.push(counts.join(' · '));
  if (worker.why) lines.push('Last failed call: ' + worker.why);
  if (worker.start) lines.push(`This try began at ${new Date(worker.start * 1000).toLocaleTimeString()}.`);
  return lines;
}

/** One agent's line in "Models now": how its model is answering. */
function agentHtml(agent: AgentNow): string {
  const stats = agent.provider;
  const failed = Object.entries(stats?.codes ?? {});
  const spending = agent.spending;
  const pace = agent.pace ?? [];
  const facts = !agent.up ? ['not running'] : [
    `${stats?.rpm ?? 0} replies/min`,
    countOf(stats?.compiles ?? 0, 'compile'),
    stats?.median != null ? minutes(stats.median) + ' a reply' : '',
    stats?.out_tpm != null ? tokens(stats.out_tpm) + ' tokens out/min' : '',
    ...pace.map((key, i) => (pace.length > 1 ? `key ${i + 1}: ` : '') +
      `${formatCount(key.running ?? 0)} of at most ${formatCount(key.limit ?? 0)} calls at once`),
    stats?.empty ? `<span class="nowWait">${countOf(stats.empty, 'empty reply', 'empty replies')}</span>` : '',
    failed.length
      ? `<span class="nowWait">failed: ${failed.map(([code, n]) => `${formatCount(n)} × ${escapeHtml(code)}`).join(', ')}</span>`
      : stats?.known ? 'no failed calls' : '',
    !spending ? ''
      : spending.at ? `$${spending.usd.toFixed(2)} of $${spending.limit} in the last hour`
      : `limit $${spending.limit} an hour`,
  ].filter(Boolean);
  const about = escapeHtml(agent.model ?? '') + (agent.batch ? ' · batch ' + agent.batch : '') +
    (agent.loop === 'search' ? ' · search loop' : '');
  const latest = agent.activity?.[0];
  return `<div class="nowAgent"><strong><span class="dot ${agent.up ? 'on' : 'off'}"></span>${escapeHtml(agent.name)}</strong>` +
    `<small>${about}</small><p>${facts.join(' · ')}</p>` +
    (latest ? `<p class="muted">${escapeHtml(latest)}</p>` : '') + '</div>';
}

/** The "Models now" card: totals for the rows in hand, then one line per agent. */
function draw(current: WorkersView): void {
  const rows = current.rows;
  const count = (state: WorkerRow['state']) => rows.filter(row => row.state === state).length;
  const sum = (part: (row: WorkerRow) => number | null | undefined) => rows.reduce((n, row) => n + (part(row) ?? 0), 0);
  const slots = current.agents.filter(agent => agent.up).reduce((n, agent) => n + (agent.slots ?? 0), 0);
  const finished = count('exact') + count('missed');
  const tile = (label: string, big: string, under: string) =>
    `<div><b>${big}</b><small>${escapeHtml(label)}${under ? ' · ' + under : ''}</small></div>`;
  byId('nowKpis', HTMLElement).innerHTML =
    tile('workers busy', `${formatCount(count('running'))} / ${formatCount(slots)}`,
      formatCount(count('queued') + count('error')) + ' waiting') +
    tile('exact', formatCount(count('exact')),
      finished ? `${Math.round(100 * count('exact') / finished)}% of ${formatCount(finished)}` : 'none finished') +
    tile('compiles', formatCount(sum(row => row.compiles)), formatCount(sum(row => row.replies)) + ' replies') +
    tile('tokens', tokens(sum(totalTokens)), formatCount(sum(row => row.failed)) + ' failed calls');
  byId('nowAgents', HTMLElement).innerHTML =
    current.agents.map(agentHtml).join('') || '<p class="muted">No agent has a batch yet.</p>';
  const machine = current.machine;
  byId('nowMachine', HTMLElement).textContent = !machine ? ''
    : (machine.cpu === null ? '' : `CPU ${machine.cpu}% · `) + `${machine.free} GB RAM free`;
  byId('nowFoot', HTMLElement).textContent = `Replies and failed calls over the last ${current.span / 60} minutes.`;
}

/** Reads /api/workers and redraws, again and again, while the tab is shown and the view isn't frozen. */
export async function pollWorkers(): Promise<void> {
  if (!document.hidden && !page.frozen) {
    try {
      view = await callPortal<WorkersView>('/api/workers');
      workerRows.clear();
      for (const row of view.rows) workerRows.set(rowId(row), row);
      draw(view);
      arrived('workers');
    } catch (error) {
      // the page's own notice says when the portal stops answering; a card still waiting says it here too
      stillWaiting('workers', `Could not read the workers: ${messageOf(error)}. Trying again.`);
    }
  }
  setTimeout(() => void pollWorkers(), document.hidden ? 3 * POLL_MS : POLL_MS);
}
