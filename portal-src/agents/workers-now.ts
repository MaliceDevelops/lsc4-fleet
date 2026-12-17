// The live worker view, from /api/workers (lsc4fleet/portal/worker_view.py, the same data the map board's Workers
// card gets): what each running row's worker is doing right now, its tokens and failed calls, and how each model
// answers. It draws the "Models now" card, and gives the Functions table and the row details their live parts.

import type { AgentNow, BatchRow, WorkerRow, WorkersView } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { arrived, stillWaiting } from '../shared/loading.js';
import { callPortal, messageOf } from '../shared/portal-api.js';
import { countOf, escapeHtml, formatCount } from '../shared/text.js';
import { minutes } from './work-clock.js';
import { tokens, totalTokens } from './worker-display.js';
import { page } from './state.js';
import { renderAstra } from './astra.js';

/** How often to read /api/workers: the workers' logs move every few seconds. Three times slower in a hidden tab. */
const POLL_MS = 5000;

/** Lines about the row's worker for its details: tokens, restarts, the last failed call, when the try began. */
export function workerDetails(row: BatchRow): string[] {
  const worker = row.workerRow;
  const lines: string[] = [];
  if (worker.returned) lines.push('Returned to the issue.');
  if (!worker.start && !worker.replies) {
    lines.push(worker.state === 'queued' ? 'No worker has started yet.' : 'No steps recorded.');
  }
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
  const about = agent.mode + ' · ' + escapeHtml(agent.model ?? '') + (agent.batch ? ' · batch ' + agent.batch : '') +
    (agent.loop === 'search' ? ' · search loop' : '');
  const latest = agent.activity?.[0];
  return `<div class="nowAgent"><strong><span class="dot ${agent.up ? 'on' : 'off'}"></span>${escapeHtml(agent.name)}</strong>` +
    `<small>${about}</small><p>${facts.join(' · ')}</p>` +
    (latest ? `<p class="muted">${escapeHtml(latest)}</p>` : '') + '</div>';
}

/** The "Models now" card: totals for the rows in hand, then one line per agent. */
function draw(current: WorkersView): void {
  renderAstra(byId('astra', HTMLElement), current.astra);
  const rows = current.rows;
  const count = (state: WorkerRow['state']) => rows.filter(row => row.state === state).length;
  const sum = (part: (row: WorkerRow) => number | null | undefined) => rows.reduce((n, row) => n + (part(row) ?? 0), 0);
  const slots = current.agents.filter(agent => agent.up).reduce((n, agent) => n + (agent.slots ?? 0), 0);
  const finished = count('exact') + count('missed');
  const tile = (label: string, big: string, under: string) =>
    `<div><b>${big}</b><small>${escapeHtml(label)}${under ? ' · ' + under : ''}</small></div>`;
  byId('nowKpis', HTMLElement).innerHTML =
    tile('workers busy', `${formatCount(count('running'))} / ${formatCount(slots)}`,
      formatCount(count('queued') + count('handoff') + count('error')) + ' waiting') +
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
export async function pollWorkers(redraw: () => void): Promise<void> {
  if (!document.hidden && !page.frozen) {
    try {
      const snapshot = await callPortal<WorkersView>('/api/workers');
      if (page.frozen) return void setTimeout(() => void pollWorkers(redraw), POLL_MS);
      page.connected = true;
      page.workers = snapshot;
      page.sampledAt = performance.now();
      draw(snapshot);
      redraw();
      arrived('workers');
    } catch (error) {
      page.connected = false;
      redraw();
      stillWaiting('agents', `Could not read agent data: ${messageOf(error)}. Trying again.`);
      // the page's own notice says when the portal stops answering; a card still waiting says it here too
      stillWaiting('workers', `Could not read the workers: ${messageOf(error)}. Trying again.`);
    }
  }
  setTimeout(() => void pollWorkers(redraw), document.hidden ? 3 * POLL_MS : POLL_MS);
}
