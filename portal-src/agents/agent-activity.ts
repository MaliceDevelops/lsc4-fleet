// The Agents page's side cards about its three solvers: "Agent activity" (what Muse, Sonnet and Opus each do, whether
// their workers are alive, and their Pause/Resume buttons) and "Claude usage" (the subscription's two usage windows).

import type { AgentsView, Gate, UsageWindow, WorkerHealth } from '../shared/api-types.js';
import { byId, focusedData, refocus } from '../shared/dom.js';
import { capitalize, escapeHtml, formatClock, formatCount } from '../shared/text.js';
import { ago, page } from './state.js';

/** The page's three solvers. Sonnet and Opus run on this PC's Claude subscription; Muse is every Muse key. */
type Solver = 'muse' | 'sonnet' | 'opus';
const SOLVERS: readonly Solver[] = ['muse', 'sonnet', 'opus'];
const CLAUDE_SOLVERS: readonly string[] = ['sonnet', 'opus'];

/** The policy switch each solver's Pause/Resume button sets: Sonnet's pauses all of Claude. */
export type SolverSwitch = 'muse' | 'claude' | 'opus';
export const SOLVER_SWITCHES: readonly string[] = ['muse', 'claude', 'opus'] satisfies SolverSwitch[];

/** The gates under which Sonnet and Opus wait for this PC's owner to confirm the Claude account (Confirm button). */
const CONSENT_GATES: readonly string[] = ['Confirm subscription-only usage', 'Account changed. Confirm usage credits are off'];

/** Health states in which a worker answers. */
const ANSWERING: readonly WorkerHealth['state'][] = ['working', 'ready', 'slow'];

const ICONS: Record<Solver, string> = {
  muse: '<path d="M2 15C2 9 5 5 7 5c5 0 8 14 12 14 5 0 3-14-2-14S8 19 5 19q-3 0-3-4Z"/>',
  sonnet: '<path d="M12 1v22M1 12h22M4 4l16 16M4 20 20 4M7 2l10 20M2 17l20-10M2 7l20 10M7 22 17 2"/>',
  opus: '<path d="M12 2 22 12 12 22 2 12Z M12 7l5 5-5 5-5-5Z"/>',
};

/** A worker's health in words: "working on 3 · last reply 2m ago". */
function healthText(health: WorkerHealth): string {
  const meaning: Record<WorkerHealth['state'], string> = {
    working: 'working on ' + formatCount(health.busy),
    ready: 'ready',
    slow: 'oldest request started ' + ago(health.oldest ?? health.ok ?? 0),
    failing: 'last call failed',
    dead: 'dead',
    blocked: 'blocked',
    unknown: 'no reply seen yet',
  };
  return meaning[health.state] + (health.why ? ' · ' + health.why : '') +
    (health.ok && health.state !== 'slow' ? ' · last reply ' + ago(health.ok) : '');
}

/** Whether a solver's workers answer: one line for Sonnet or Opus; for Muse, how many keys are alive and each key. */
function aliveHtml(solver: Solver, view: AgentsView): string {
  const workers = Object.entries(view.health)
    .filter(([worker]) => solver === 'muse' ? !CLAUDE_SOLVERS.includes(worker) : worker === solver);
  const first = workers[0];
  if (!first) return '';
  if (solver !== 'muse') {
    const health = first[1];
    return `<span class="alive ${health.state}">${ANSWERING.includes(health.state) ? 'Alive · ' : ''}` +
      `${escapeHtml(healthText(health))}</span>`;
  }
  const up = workers.filter(([, health]) => ANSWERING.includes(health.state)).length;
  const down = workers.filter(([, health]) => health.state === 'dead' || health.state === 'failing');
  const summary = `${formatCount(up)} of ${formatCount(workers.length)} keys alive` +
    (down.length ? ' · ' + escapeHtml(down.map(([worker, health]) => `${worker} ${health.state}`).join(', ')) : '');
  const keys = workers.map(([worker, health]) =>
    `<span class="${health.state}" title="${escapeHtml(worker + ': ' + healthText(health))}">${escapeHtml(worker)}</span>`);
  return `<span class="alive ${down.length ? 'failing' : up ? 'ready' : 'unknown'}">${summary}</span>` +
    `<span class="keys">${keys.join('')}</span>`;
}

/** One solver's line in "Agent activity". */
function solverHtml(solver: Solver, view: AgentsView): string {
  const policy = view.policy;
  const account: 'muse' | 'claude' = solver === 'muse' ? 'muse' : 'claude';
  const working = page.rows.filter(row => row.status === 'Active' && row.model.toLowerCase().startsWith(solver));
  const gate: Gate | undefined = solver === 'muse' ? undefined : view.solvers[solver].gate;
  const paused = !policy[account] || (solver === 'opus' && !policy.opus);
  // Sonnet and Opus share one Claude slot: one waits while the other works
  const otherClaudeWorks = solver !== 'muse' && page.rows.some(row =>
    row.status === 'Active' && CLAUDE_SOLVERS.includes(row.model) && row.model !== solver);
  const state = paused ? 'Paused'
    : gate?.[0] ? gate[0] + (gate[1] ? ' · ' + formatClock(gate[1], true) : '')
    : working.length ? `${formatCount(working.length)} function${working.length === 1 ? '' : 's'} in progress`
    : otherClaudeWorks ? 'Waiting for Claude slot'
    : policy.mode === 'pause' ? 'Paused'
    : 'Ready for work';
  const key: SolverSwitch = solver === 'opus' ? 'opus' : account;
  const confirm = gate && CONSENT_GATES.includes(gate[0])
    ? '<button class="primary consent" data-consent="1">Confirm subscription-only use</button>' : '';
  return `<div class="worker"><span class="icon ${solver}"><svg viewBox="0 0 24 24" aria-hidden="true">` +
    `${ICONS[solver]}</svg></span><div><strong>${capitalize(solver)}</strong>` +
    `<span class="muted">${escapeHtml(state)}</span>${aliveHtml(solver, view)}${confirm}</div>` +
    `<button data-key="${key}" aria-label="Toggle ${capitalize(key)}">` +
    `${policy[key] ? 'Pause' : 'Resume'}${solver === 'sonnet' ? ' Claude' : ''}</button></div>`;
}

/** Redraws "Agent activity"; its buttons can't be used while the view is frozen. */
export function renderSolvers(view: AgentsView): void {
  const list = byId('models', HTMLElement);
  const focused = focusedData('key');
  list.innerHTML = SOLVERS.map(solver => solverHtml(solver, view)).join('');
  for (const button of list.querySelectorAll('button')) button.disabled = page.frozen;
  refocus('key', focused);
}

/** One usage window: its meter, where the reading came from, and when it resets. */
function windowHtml(usage: UsageWindow | null, week: boolean, now: number): string {
  const expired = usage?.reset != null && usage.reset <= now;   // a reading from before the reset says nothing now
  const percent = usage && !expired ? usage.pct : null;
  const minutesOld = usage ? Math.floor((now - usage.at) / 60) : 0;
  const reading = usage && !expired
    ? escapeHtml(usage.source) + ' · ' + (minutesOld < 1 ? 'just now' : minutesOld + 'm ago') + (minutesOld >= 5 ? ' · stale' : '')
    : 'Waiting for a reading';
  const resets = usage?.reset != null && !expired ? 'Resets ' + formatClock(usage.reset, true) : '';
  return '<div class="window">' +
    `<div class="bar">${week ? 'Weekly' : 'Five-hour session'}<b>${percent === null ? 'Unknown' : percent + '%'}</b></div>` +
    `<div class="meter ${percent === null ? 'unknown' : ''}"><i class="${week ? 'week' : ''}" style="width:${percent ?? 0}%"></i></div>` +
    `<div class="bar muted"><small>${reading}</small><small>${resets}</small></div></div>`;
}

/** Redraws "Claude usage": both windows, the plan, and what happens while Claude can't work. */
export function renderUsage(view: AgentsView): void {
  const [fiveHour, week] = view.windows;
  byId('bars', HTMLElement).innerHTML = windowHtml(fiveHour, false, view.now) + windowHtml(week, true, view.now);
  byId('plan', HTMLElement).textContent = capitalize(view.plan) + ' · 1 shared slot';
  const policy = view.policy;
  const claudeWaits = view.solvers.sonnet.gate[0] !== '' && view.solvers.opus.gate[0] !== '';
  const rustOnly = view.hold?.length === 1 && view.hold[0] === 'rust';
  byId('quotaFoot', HTMLElement).textContent =
    view.hold?.length && !rustOnly ? 'Waiting for local tool approval'
    : policy.mode === 'pause' ? 'Fleet paused'
    : claudeWaits && policy.muse ? 'Claude unavailable · Muse continues'
    : !policy.muse ? 'Muse paused · no new claims'
    : 'Included usage only · Muse continues at Claude limits';
}
