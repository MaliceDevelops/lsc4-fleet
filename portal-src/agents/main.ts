// One worker snapshot drives both claim modes, including work sent to other agents.
import type { PortalState, WorkersView } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { callPortal, demo, messageOf, PortalError } from '../shared/portal-api.js';
import { escapeHtml, formatClock } from '../shared/text.js';
import { arrived, stillWaiting } from '../shared/loading.js';
import { setUpHelp } from '../shared/help.js';
import { setUpDemo } from '../shared/demo.js';
import { renderRouting, setUpRouting } from './routing.js';
import { renderHistory } from './batch-history.js';
import { renderProgress, setUpProgress } from './batch-progress.js';
import { renderHeld } from './held-prs.js';
import { renderTable, setUpTable } from './function-table.js';
import { renderMatchedSoFar } from './matched-so-far.js';
import { detailsOpen, renderDetails, setUpDetails } from './row-details.js';
import { page } from './state.js';
import { tickClocks } from './work-clock.js';
import { fleetEvents, fleetRows } from './fleet-view.js';
import { pollWorkers } from './workers-now.js';
import { redrawUsage, renderUsage, setUpUsage } from './usage.js';

const STATE_POLL_MS = 60000;         // the collectors behind /api/state read every minute or slower

/** The order rows are listed in before any sort: what is being worked on first. */
const STATUS_ORDER = ['Active', 'Handoff', 'Queued', 'Retry', 'Stopped', 'Exact', 'Miss', 'Excluded', 'Released'];
const signal = byId('signal', HTMLElement);
const notice = byId('notice', HTMLElement);
const freezeButton = byId('freeze', HTMLButtonElement);
const toggleButton = byId('toggle', HTMLButtonElement);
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

const regularPause = byId('regularPause', HTMLButtonElement);
const finishAll = byId('finishAll', HTMLButtonElement);
let controlError = '';

function renderFleet(workers: WorkersView): void {
  const running = workers.agents.filter(a => a.up);
  const external = workers.astra?.workers.filter(r => r.status === 'running' && !r.stale).length ?? 0;
  const paused = workers.paused && !workers.draining;
  const finishing = workers.draining && running.length > 0;
  toggleButton.hidden = !workers.agents.length || running.length > 0 || paused;
  regularPause.hidden = !running.length && !paused;
  regularPause.textContent = paused ? 'Resume workers' : 'Pause workers';
  finishAll.hidden = !running.length;
  finishAll.disabled = regularPause.disabled = toggleButton.disabled = demo || page.frozen || page.saving || finishing || !page.connected;
  const active = page.rows.filter(r => r.status === 'Active').length;
  const queued = page.rows.filter(r => r.status === 'Queued').length;
  byId('mode', HTMLElement).textContent = finishing ? 'Finishing' : !running.length ? (external ? 'Fleet stopped' : 'Stopped')
    : paused ? 'Pausing assignments' : 'Running';
  byId('headline', HTMLElement).textContent = page.frozen ? 'Screen updates are frozen.'
    : external ? external + ' Astra / Codex workers reporting activity. Controls apply only to fleet-managed jobs.'
    : !workers.agents.length ? 'Add an agent in Settings to get started.'
    : !running.length ? 'Saved batches appear below. Start the fleet when ready.'
    : `${running.length} of ${workers.agents.length} agents running · ${active} active · ${queued} queued`;
  signal.className = page.connected ? 'live' : '';
  signal.textContent = page.frozen ? 'Frozen' : !page.connected ? 'Disconnected' : (demo ? 'Demo · ' : 'Live · ') + formatClock(workers.now);
  say(controlError || (!page.connected ? 'Worker data delayed. Trying again.' : paused ? 'Assignments paused. Active functions can finish.' : ''));
}

async function regularControl(finish: boolean): Promise<void> {
  const workers = page.workers;
  if (!workers || page.saving || page.frozen) return;
  if (finish && !confirm('Finish all claimed work and stop every agent, including routed work?')) return;
  page.saving = true;
  controlError = '';
  try {
    if (finish) {
      await callPortal('/api/fleet', { action: 'drain' });
      workers.draining = true;
      workers.paused = false;
    } else {
      const paused = !workers.paused;
      await callPortal('/api/regular/pause', { paused });
      workers.paused = paused;
    }
  } catch (error) {
    controlError = failureText(error);
  } finally {
    page.saving = false;
    render();
  }
}

function renderEvents(view: WorkersView): void {
  byId('events', HTMLElement).innerHTML = fleetEvents(view).map(([time, , addr, model, message]) =>
    `<li><small>${formatClock(time)} ${escapeHtml([model, addr].filter(Boolean).join(' · '))}</small>` +
    `${escapeHtml(message)}</li>`).join('') || '<li>Waiting for the first event.</li>';
}

function render(): void {
  const view = page.workers;
  if (!view) return;
  page.rows = fleetRows(view, page.sampledAt).sort((a, b) =>
    STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || b.batch - a.batch);
  renderRouting(view);
  renderProgress();
  renderFleet(view);
  renderEvents(view);
  renderTable();
  if (detailsOpen()) renderDetails();
  arrived('agents');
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
      renderHeld(state);
      renderUsage(state);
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

  setUpHelp();
  setUpRouting();
  setUpUsage();
  if (demo) {
    setUpDemo();
    byId('configure', HTMLButtonElement).click();
  }
  regularPause.onclick = () => void regularControl(false);
  finishAll.onclick = () => void regularControl(true);
  toggleButton.addEventListener('click', async () => {
    if (demo || page.saving || page.frozen) return;
    page.saving = toggleButton.disabled = true;
    controlError = '';
    try {
      await callPortal('/api/fleet', { action: 'up' });
    } catch (error) {
      controlError = failureText(error);
    } finally {
      page.saving = false;
      render();
    }
  });
  freezeButton.addEventListener('click', () => {
    page.frozen = !page.frozen;
    page.frozenAt = performance.now();
    freezeButton.textContent = page.frozen ? 'Unfreeze' : 'Freeze view';
    render();
    redrawUsage();
    if (page.frozen) signal.textContent = 'Frozen';
  });

  setInterval(tickClocks, 1000);
  void pollWorkers(render);
  void pollState();
}

setUp();
