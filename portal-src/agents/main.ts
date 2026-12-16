// The Agents page (portal/agents.html): what the fleet's Overnight mode is doing, and its controls.
//
// Every 3 seconds it reads the fleet's view (/api/agents) and redraws: the header, the batch cards, the Functions
// table, the side cards and the activity log. The live worker view (/api/workers) and the slower collectors'
// state (/api/state) are read on their own timers. Each part of the page is its own module; this one holds the header,
// the buttons that change the fleet, and the timers.

import type { AgentsView, BatchRow, ConfirmAnswer, PortalState } from '../shared/api-types.js';
import { byId, eventTarget } from '../shared/dom.js';
import { isLive, loadAgents, sendControl, type Control } from '../shared/fleet-controls.js';
import { callPortal, messageOf, PortalError } from '../shared/portal-api.js';
import { capitalize, escapeHtml, formatClock, formatCount, scoreFraction } from '../shared/text.js';
import { arrived, stillWaiting } from '../shared/loading.js';
import { TierPanel } from '../shared/tiers.js';
import { renderSolvers, renderUsage, SOLVER_SWITCHES, type SolverSwitch } from './agent-activity.js';
import { renderHistory } from './batch-history.js';
import { renderProgress, setUpProgress } from './batch-progress.js';
import { renderTable, setUpTable } from './function-table.js';
import { renderMatchedSoFar } from './matched-so-far.js';
import { detailsOpen, renderDetails, setUpDetails } from './row-details.js';
import { ago, OPEN_STATUSES, page, rowId } from './state.js';
import { tickClocks } from './work-clock.js';
import { pollWorkers } from './workers-now.js';

const VIEW_POLL_MS = 3000;
const HIDDEN_VIEW_POLL_MS = 14000;   // a hidden tab reads less often
const STATE_POLL_MS = 60000;         // the collectors behind /api/state read every minute or slower

/** The order rows are listed in before any sort: what is being worked on first. */
const STATUS_ORDER = ['Active', 'Handoff', 'Queued', 'Exact', 'Miss', 'Excluded', 'Released'];
/** The solvers as the header names them, by the start of their workers' names. */
const SOLVER_NAMES: [workerPrefix: string, name: string][] = [['muse', 'Muse'], ['sonnet', 'Sonnet'], ['opus', 'Opus']];

const signal = byId('signal', HTMLElement);
const notice = byId('notice', HTMLElement);
const freezeButton = byId('freeze', HTMLButtonElement);
const toggleButton = byId('toggle', HTMLButtonElement);
const drainButton = byId('drain', HTMLButtonElement);
const killButton = byId('kill', HTMLButtonElement);
const tiers = new TierPanel(byId('tiers', HTMLElement), next => void change({ key: 'tiers', value: next }));

/** Shows a line under the page's title; none empties it (the line keeps its room, so the cards don't move). */
function say(text: string): void {
  notice.textContent = text;
}

/** What to tell the person when a call for the page's data failed. */
function failureText(error: unknown): string {
  if (error instanceof PortalError && error.status === 403) {
    return 'Open the portal from the fleet launcher to reconnect this browser.';
  }
  if (error instanceof PortalError) return error.message;
  return 'The portal could not load agent data. Trying again.';
}

/** Sorts the view's rows for the table, and counts each row's replies and builds from every solver's attempts. */
function prepareRows(view: AgentsView): BatchRow[] {
  const rows = (view.rows ?? []).sort((a, b) =>
    STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || b.batch - a.batch);
  const rowsById = new Map(rows.map(row => [rowId(row), row]));
  const totals = new Map<BatchRow, { turns: number; runs: number }>();
  for (const [batch, addr, , turns, builds, best] of view.attempts) {
    const row = rowsById.get(rowId({ batch, addr }));
    if (!row) continue;
    const total = totals.get(row) ?? { turns: 0, runs: 0 };
    total.turns += turns;
    total.runs += builds;
    totals.set(row, total);
    // an Active row's best so far may be in an attempt the fleet hasn't folded into the row yet
    if (row.status === 'Active' && best.score !== undefined && scoreFraction(best.score) > scoreFraction(row.score)) {
      row.score = best.score;
    }
  }
  for (const row of rows) {
    const total = totals.get(row);
    row.turns = Math.max(row.turns, total?.turns ?? 0);
    row.runs = Math.max(row.runs, total?.runs ?? 0);
  }
  return rows;
}

/** The header, the run-settings texts and the notice: what the fleet does now, and what its buttons will do. */
function renderHeader(view: AgentsView): void {
  const policy = view.policy;
  const live = isLive(view);
  const neverRan = view.heartbeat === undefined;   // no agent has run in Overnight mode on this PC
  const held = view.hold ?? [];
  const rustOnly = held.length === 1 && held[0] === 'rust';
  const rows = page.rows;
  const active = rows.filter(row => row.status === 'Active');
  const solvers = SOLVER_NAMES
    .map(([key, name]) => ({ name, count: active.filter(row => row.model.toLowerCase().startsWith(key)).length }))
    .filter(solver => solver.count > 0);
  const [onlySolver] = solvers;
  const activity = solvers.length === 1 && onlySolver
    ? `${onlySolver.name} is working on ${formatCount(active.length)} function${active.length === 1 ? '' : 's'}.`
    : solvers.map(solver => `${solver.name} on ${formatCount(solver.count)}`).join(' · ');
  const limits = view.museLimits;

  byId('effort', HTMLElement).textContent = limits
    ? `Muse · T1–2 ${limits[0].join(' turns / ')} builds · T3–4 ${limits[1].join(' turns / ')} builds maximum` : '';
  byId('headline', HTMLElement).textContent =
    !live ? 'Showing the last worker snapshot.'
    : page.frozen ? 'Screen updates are frozen. The fleet is unchanged.'
    : policy.mode === 'pause' ? 'New requests are paused.'
    : rustOnly ? 'Current work can finish. New claims need Rust tools approval.'
    : held.length ? 'Waiting for tool approval.'
    : active.length ? activity
    : policy.mode === 'complete' ? 'Run complete.'
    : policy.mode === 'drain' ? 'Finishing current claims.'
    : !policy.tiers.length ? 'New claims are off.'
    : 'No functions are running right now.';
  byId('slotCount', HTMLElement).textContent = `${solvers.length} of 3 working`;
  byId('mode', HTMLElement).textContent =
    neverRan ? 'Off'
    : !live ? 'Offline'
    : policy.mode === 'pause' ? 'Paused'
    : rustOnly ? 'Claims on hold'
    : held.length ? 'Approval needed'
    : policy.mode === 'drain' ? 'Finishing batch'
    : policy.mode === 'complete' ? 'Complete'
    : !policy.tiers.length ? 'Claims off'
    : 'Running';

  signal.className = live && !view.delayed ? 'live' : '';
  signal.textContent = view.delayed ? 'Delayed · ' + ago(view.heartbeat ?? view.now)
    : live ? 'Live · ' + formatClock(view.now)
    : 'Last snapshot';
  toggleButton.textContent = !live ? 'Start overnight' : policy.mode === 'run' ? 'Pause fleet' : 'Resume fleet';
  toggleButton.disabled = page.frozen;
  drainButton.disabled = !live || policy.mode === 'drain' || !policy.muse || page.frozen;
  drainButton.title = !policy.muse ? 'Resume Muse before finishing the batch.'
    : 'Stop taking new claims, finish held work within budget and publish the results.';

  say(view.delayed ? 'Worker updates are delayed. Showing the last snapshot while reconnecting.'
    : neverRan ? 'Overnight mode is off: no agent has run in it on this PC. Turn it on for the muse agent in Settings ' +
      '(More options), then restart the fleet.'
    : !live ? 'Worker heartbeat is offline. Check the fleet in Settings.'
    : held.length ? `Review the ${held.join(' and ')} tools update in Settings.`
    : view.note || (policy.mode === 'drain' ? 'Finishing held work. No new claims. Resume fleet to cancel.' : ''));

  // Muse finishing a batch: no row waits in the queue, some still run, and slots stand idle until the next claim
  const remaining = rows.filter(row => OPEN_STATUSES.includes(row.status)).length;
  const queued = rows.filter(row => row.status === 'Queued').length;
  const museWorking = rows.filter(row => row.status === 'Active' && row.model.startsWith('muse')).length;
  const finishing = !queued && remaining > 0 && museWorking < (view.slots ?? 0);
  const capacity =
    neverRan ? 'Overnight mode is off on this PC.'
    : !live ? 'Waiting for a live worker heartbeat.'
    : !policy.muse ? 'Muse paused.'
    : policy.mode === 'pause' ? 'Paused. Outstanding requests can finish.'
    : finishing ? 'No rows waiting for Muse. Spare slots wait for the next claim while the last rows finish.'
    : 'One Muse slot works on one function. Available slots depend on provider pacing and the size of each claim.';
  byId('capacity', HTMLElement).textContent = `${formatCount(view.slots ?? 0)} Muse slots configured. ${capacity}`;
  byId('routing', HTMLElement).textContent =
    !policy.muse ? 'Muse paused. New claims are off.'
    : finishing ? 'Muse is finishing this batch. Idle slots wait for the next claim.'
    : 'Muse handles the queue. Sonnet and Opus share one slot for difficult functions.';
}

/** "Last 12 hours": new exact matches, builds, and each solver's replies. */
function renderRecap(view: AgentsView): void {
  const counts = view.summary.counts;
  const figures: [label: string, value: number][] = [
    ['New exact matches', view.summary.wins],
    ['Candidate builds', counts.reduce((n, [, , builds]) => n + builds, 0)],
    ...counts.map(([model, turns]): [string, number] => [capitalize(model) + ' turns', turns]),
  ];
  byId('recap', HTMLElement).innerHTML = figures
    .map(([label, value]) => `<div><b>${formatCount(value)}</b><small>${escapeHtml(label)}</small></div>`).join('');
}

/** "Recent activity": the fleet's log, newest first. */
function renderEvents(view: AgentsView): void {
  byId('events', HTMLElement).innerHTML = view.events.map(([time, , addr, model, message]) =>
    `<li><small>${formatClock(time)} ${escapeHtml([model, addr].filter(Boolean).join(' · '))}</small>` +
    `${escapeHtml(message)}</li>`).join('') || '<li>Waiting for the first event.</li>';
}

/** Redraws everything from page.view. */
function render(): void {
  const view = page.view;
  if (!view) return;
  tiers.show(view.policy, { frozen: page.frozen, saving: page.saving });
  page.rows = prepareRows(view);
  renderProgress();
  renderHeader(view);
  renderRecap(view);
  renderSolvers(view);
  renderUsage(view);
  renderEvents(view);
  renderTable();
  if (detailsOpen()) renderDetails();
}

/** Reads the view again after a change, and redraws. */
async function reload(): Promise<void> {
  page.view = await loadAgents();
  page.receivedAt = performance.now();
}

/**
 * Saves one change from the page's buttons, then shows the view after it. Resuming a fleet that isn't running
 * starts it as well ("Start overnight").
 */
async function change(control: Control): Promise<void> {
  const view = page.view;
  if (!view || page.saving || page.frozen) return;
  page.saving = true;
  tiers.show(view.policy, { frozen: page.frozen, saving: true });
  let failure = '';
  try {
    const startFleet = control.key === 'mode' && control.value === 'run' && !isLive(view);
    await sendControl(control, view.policy.revision);
    if (startFleet) await callPortal('/api/fleet', { action: 'up' });
    await reload();
  } catch (error) {
    failure = failureText(error);
  } finally {
    page.saving = false;
    render();
    if (failure) say(failure);
  }
}

/**
 * Sonnet and Opus wait until this PC's owner confirms that the signed-in Claude account has paid usage credits off,
 * so the fleet only ever spends the subscription's own limits.
 */
async function confirmSubscriptionUse(): Promise<void> {
  if (!page.view || page.saving || page.frozen) return;
  const ok = confirm('Confirm subscription-only use?\n\nOnly press OK if paid usage credits (extra usage) are turned off ' +
    'for the Claude account signed in to Claude Code on this PC. The fleet will then run Sonnet and Opus on that ' +
    "account's subscription limits.\n\nIf a different account signs in later, Sonnet and Opus stop until you confirm again.");
  if (!ok) return;
  page.saving = true;
  for (const button of byId('models', HTMLElement).querySelectorAll('button[data-consent]')) {
    if (!(button instanceof HTMLButtonElement)) continue;
    button.disabled = true;
    button.textContent = 'Checking the signed-in account…';
  }
  let result: string;
  try {
    const answer = await callPortal<ConfirmAnswer>('/api/agents/confirm', {});
    result = `Confirmed for this PC's Claude ${capitalize(answer.plan)} account. Sonnet and Opus can take work now.`;
    await reload();
  } catch (error) {
    result = messageOf(error);
  } finally {
    page.saving = false;
    render();
  }
  alert(result);
}

/** KILL FLEET PROGRAM: every agent on this PC, then the portal itself, off until start.cmd starts it again. */
async function killFleetProgram(): Promise<void> {
  if (!confirm('KILL FLEET PROGRAM?\n\nThis stops every agent on this PC and shuts down this page too. It stays off until ' +
    'you start it again from start.cmd (start.command on a Mac, start.sh on Linux).')) return;
  try {
    await callPortal('/api/quit', {});
  } catch (error) {
    alert('The fleet program did not stop: ' + messageOf(error));
    return;
  }
  document.body.innerHTML = '<main><h1>Fleet program stopped</h1><p>Every agent on this PC and this page are off. ' +
    'Start it again from start.cmd (start.command on a Mac, start.sh on Linux).</p></main>';
}

function isSolverSwitch(key: string | undefined): key is SolverSwitch {
  return key !== undefined && SOLVER_SWITCHES.includes(key);
}

/** Reads the fleet's view every few seconds and redraws, unless a change is being saved or the view is frozen. */
async function pollView(): Promise<void> {
  if (!page.saving && !page.frozen) {
    try {
      const view = await loadAgents();
      // (an answer can overtake an older one: keep the newest)
      if (!page.saving && !page.frozen && (!page.view || page.view.now <= view.now)) {
        page.view = view;
        page.receivedAt = performance.now();
        page.connected = true;
        render();
        arrived('agents');
      }
    } catch (error) {
      page.connected = false;
      say(failureText(error));
      stillWaiting('agents', failureText(error));
      signal.textContent = 'Disconnected';
    }
  }
  setTimeout(() => void pollView(), document.hidden ? HIDDEN_VIEW_POLL_MS : VIEW_POLL_MS);
}

let stateRead = false;
/** Reads the collectors' state every minute for "Matched so far" and the history cards
 * (the first time even in a hidden tab). */
async function pollState(): Promise<void> {
  if (!page.frozen && (!document.hidden || !stateRead)) {
    try {
      const state = await callPortal<PortalState>('/api/state');
      stateRead = true;
      renderMatchedSoFar(state);
      renderHistory(state);
      arrived('state');
    } catch (error) {
      // cards already shown keep their last reading; the ones still waiting say why
      const why = `Could not read the fleet's counts: ${messageOf(error)}. Trying again in a minute.`;
      stillWaiting('state', why);
      stillWaiting('counts', why);
    }
  }
  setTimeout(() => void pollState(), STATE_POLL_MS);
}

/** A button that shows and hides a panel, and says which (aria-expanded). */
function makeToggle(buttonId: string, panelId: string): void {
  const button = byId(buttonId, HTMLButtonElement);
  const panel = byId(panelId, HTMLElement);
  button.addEventListener('click', () => {
    panel.hidden = !panel.hidden;
    button.setAttribute('aria-expanded', String(!panel.hidden));
  });
}

function setUp(): void {
  byId('stuck', HTMLElement).remove();   // the scripts run: the note for when they don't goes
  setUpTable();
  setUpProgress();
  setUpDetails();
  makeToggle('configure', 'controls');
  makeToggle('filterToggle', 'facets');
  makeToggle('legendToggle', 'legend');

  byId('models', HTMLElement).addEventListener('click', event => {
    const key = eventTarget(event, 'button[data-key]', HTMLButtonElement)?.dataset.key;
    const policy = page.view?.policy;
    if (policy && isSolverSwitch(key)) void change({ key, value: !policy[key] });
    if (eventTarget(event, 'button[data-consent]', HTMLButtonElement)) void confirmSubscriptionUse();
  });
  toggleButton.addEventListener('click', () => {
    const view = page.view;
    if (view) void change({ key: 'mode', value: view.policy.mode === 'run' && isLive(view) ? 'pause' : 'run' });
  });
  drainButton.addEventListener('click', () => void change({ key: 'mode', value: 'drain' }));
  killButton.addEventListener('click', () => void killFleetProgram());
  freezeButton.addEventListener('click', () => {
    page.frozen = !page.frozen;
    page.frozenAt = performance.now();
    freezeButton.textContent = page.frozen ? 'Unfreeze' : 'Freeze view';
    render();
    if (page.frozen) signal.textContent = 'Frozen';
  });

  setInterval(tickClocks, 1000);
  void pollView();
  void pollWorkers();
  void pollState();
}

setUp();
