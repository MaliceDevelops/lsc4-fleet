// The settings page (portal/settings.html): you, your files, the agents and their keys, the setup check, and the
// fleet's Start and Stop.
//
// It reads /api/settings and saves with POSTs (server.py refuses a POST without the X-Portal header callPortal sends).
// Keys go one way only: typed here, stored by the server in keys.json, never sent back. Each part of the page is its
// own module; this one draws the page from a settings view, saves, runs jobs, and keeps the page up to date.

import type { AgentsView, FleetAnswer, SettingsView } from '../shared/api-types.js';
import { byId, eventTarget, query, queryAll } from '../shared/dom.js';
import { loadAgents, sendControl } from '../shared/fleet-controls.js';
import { messageOf } from '../shared/portal-api.js';
import { escapeHtml } from '../shared/text.js';
import { TierPanel } from '../shared/tiers.js';
import { drawAgentForms, fillTopFields, LAYOUT_FIELDS, newAgent, readForm } from './agent-forms.js';
import { anyJobRunning, drawFleetStatus } from './fleet-status.js';
import { drawMapSignIn, setUpMapSignIn } from './map-sign-in.js';
import { call, currentView, page } from './state.js';
import { showWallpaper } from './wallpaper.js';
import { drawWarnings, setUpWarnings } from './warnings.js';

const JOB_POLL_MS = 1500;       // while a job runs, its log is read this often
const REFRESH_MS = 10000;       // otherwise the page reads the settings this often
const TIERS_POLL_MS = 10000;    // and the fleet's tiers this often
const LOADER_WAIT_MS = 1500;    // the loader waits at most this long for a slow wallpaper

const fleetOutput = byId('fleet-out', HTMLElement);
const agentsBox = byId('agents', HTMLElement);

// ---- drawing ----

/** Who gh is signed in as, and where batch branches go. */
function meHtml(view: SettingsView): string {
  if (!view.me) return '<span class="bad">not signed in: run <span class="mono">gh auth login</span></span>';
  const pushTo = view.push === null ? ''
    : ` <span class="small muted">· pushing to ${view.push
      ? `your fork <span class="mono">${escapeHtml(view.push)}</span>`
      : 'the C++ repo'}</span>`;
  return `<span class="dot on"></span> ${escapeHtml(view.me)}${pushTo}`;
}

/** Draws the whole page from a settings view, the form included. */
function draw(view: SettingsView): void {
  page.view = view;
  byId('me', HTMLElement).innerHTML = meHtml(view);
  fillTopFields(view.settings);
  drawAgentForms(view);
  drawLive(view);
}

/**
 * Draws what changes without touching the form: the warnings, the map sign-in, the fleet and the jobs. The agents
 * stay as the page holds them (maybe with unsaved changes); only who runs and the jobs come from `view`.
 */
function drawLive(view: SettingsView): void {
  const shown = currentView();
  shown.running = view.running;
  shown.jobs = view.jobs;
  drawWarnings(view);
  drawMapSignIn(view.map);
  drawFleetStatus(shown);
}

// ---- saving and jobs ----

function setDirty(dirty: boolean): void {
  page.dirty = dirty;
  const saved = byId('saved', HTMLElement);
  saved.textContent = dirty ? 'Unsaved changes' : 'All changes saved';
  saved.className = `small ${dirty ? 'mid' : 'muted'}`;
}

/** Saves the form as it is, and draws what the server saved. */
async function save(): Promise<SettingsView> {
  const view = await call<SettingsView>('/api/settings', readForm(currentView()));
  draw(view);
  setDirty(false);
  return view;
}

/** Saves unsaved changes first, so a job runs on what the page shows. */
async function saveIfDirty(): Promise<void> {
  if (page.dirty) await save();
}

let polling = false;
/** Reads the settings every 1.5 s while a job runs, so its log fills in. */
async function pollJobs(): Promise<void> {
  if (polling) return;
  polling = true;
  try {
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, JOB_POLL_MS));
      const view = await call<SettingsView>('/api/settings');
      drawLive(view);
      if (!anyJobRunning(view)) break;
    }
  } catch {
    // the error shows at the page's top; the 10 s refresh carries on
  } finally {
    polling = false;
  }
}

/** Starts a job: check, setup, or an agent's test or dryrun. */
async function startJob(kind: 'check' | 'setup' | 'test' | 'dryrun', agent?: string): Promise<void> {
  await saveIfDirty();
  drawLive(await call<SettingsView>('/api/job', agent === undefined ? { kind } : { kind, agent }));
  void pollJobs();
}

/** Start fleet, Stop fleet: saves first, and shows what the command printed. */
async function fleetAction(action: 'up' | 'stop'): Promise<void> {
  try {
    await saveIfDirty();
    fleetOutput.textContent = 'working…';
    const answer = await call<FleetAnswer>('/api/fleet', { action });
    fleetOutput.textContent = answer.output;
    drawLive(answer);
  } catch {
    fleetOutput.textContent = '';   // the error shows at the page's top
  }
}

// ---- the agent cards ----

/** A provider tile: a new agent with that provider's defaults, its name box focused. */
function addAgent(presetKey: string): void {
  const view = currentView();
  const preset = view.presets[presetKey];
  if (!preset) return;
  const settings = readForm(view);
  settings.agents.push(newAgent(presetKey, preset, new Set(settings.agents.map(agent => agent.name))));
  view.settings = settings;
  draw(view);
  setDirty(true);
  const forms = queryAll('.agent-form', HTMLElement);
  const added = forms[forms.length - 1];
  if (added) query('[data-k="name"]', HTMLInputElement, added).focus();
}

/** A button of an agent's card: remove a key, add a key, test, dry-run claim, restart, remove the agent. */
async function agentButton(button: HTMLButtonElement, form: HTMLElement): Promise<void> {
  const view = currentView();
  const index = Number(form.dataset.i);
  const agent = view.settings.agents[index];
  if (!agent) return;
  const typedName = () => query('[data-k="name"]', HTMLInputElement, form).value.trim().toLowerCase();
  const action = button.dataset.act;
  const dropKey = button.dataset.drop;

  if (dropKey !== undefined) {
    await save();
    draw(await call<SettingsView>('/api/key', { agent: agent.name, drop: dropKey }));
  } else if (action === 'key') {
    const key = query('.newkey', HTMLInputElement, form).value;
    if (!key.trim()) return;
    const name = typedName();   // the agent may be new: its key goes with the name it is saved under
    await save();
    draw(await call<SettingsView>('/api/key', { agent: name, value: key }));
  } else if (action === 'remove') {
    if (!confirm(`Remove ${agent.name}? Its keys stay in keys.json until you remove them.`)) return;
    view.settings = readForm(view);
    view.settings.agents.splice(index, 1);
    draw(view);
    await save();
  } else if (action === 'test' || action === 'dryrun') {
    await startJob(action, typedName());
  } else if (action === 'restart') {
    await save();
    fleetOutput.textContent = (await call<FleetAnswer>('/api/fleet', { action: 'restart', agent: agent.name })).output;
  }
}

function setUpAgentCards(): void {
  agentsBox.addEventListener('click', event => {
    const button = eventTarget(event, 'button', HTMLButtonElement);
    if (!button) return;
    const preset = button.dataset.preset;
    if (preset !== undefined) {
      addAgent(preset);
      return;
    }
    const form = button.closest('.agent-form');
    if (form instanceof HTMLElement) void agentButton(button, form).catch(() => undefined);   // shown at the top
  });

  // a field that changes what the card shows (how it connects, its job ...) redraws the cards from the form
  agentsBox.addEventListener('change', event => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement || box instanceof HTMLSelectElement)) return;
    const key = box.dataset.k;
    if (key === undefined || !LAYOUT_FIELDS.includes(key)) return;
    const form = box.closest('.agent-form');
    if (!(form instanceof HTMLElement)) return;
    const view = currentView();
    view.settings = readForm(view);
    const agent = view.settings.agents[Number(form.dataset.i)];
    if (key === 'helps' && box.value && agent && agent.close === undefined) agent.close = 5;   // a new helper: close misses
    draw(view);
  });
}

// ---- the tiers ----

/** The "Matching tiers" switches: the fleet's policy, read from /api/agents, changed as on the Agents page. */
function setUpTiers(): void {
  let agents: AgentsView | null = null;
  let saving = false;
  const show = () => {
    if (agents) panel.show(agents.policy, { frozen: false, saving });
  };
  const panel = new TierPanel(byId('tiers', HTMLElement), next => {
    if (!agents || saving) return;
    saving = true;
    show();
    let failure = '';
    void sendControl({ key: 'tiers', value: next }, agents.policy.revision)
      .then(loadAgents)
      .then(view => { agents = view; })
      .catch((error: unknown) => { failure = messageOf(error); })
      .finally(() => {
        saving = false;
        show();
        if (failure) panel.say(failure);
      });
  });
  const read = () => {
    if (saving) return;
    loadAgents().then(view => {
      agents = view;
      show();
    }).catch((error: unknown) => panel.say(`Could not read the tiers: ${messageOf(error)}`));
  };
  read();
  setInterval(read, TIERS_POLL_MS);
}

// ---- start ----

function setUp(): void {
  byId('stuck', HTMLElement).remove();   // the scripts run: the "page is stuck" note isn't needed
  setUpWarnings(draw);
  setUpMapSignIn(drawLive);
  setUpAgentCards();
  setUpTiers();

  byId('b-save', HTMLButtonElement).addEventListener('click', () => void save().catch(() => undefined));
  byId('b-check', HTMLButtonElement).addEventListener('click', () => void startJob('check').catch(() => undefined));
  byId('b-setup', HTMLButtonElement).addEventListener('click', () => void startJob('setup').catch(() => undefined));
  byId('b-up', HTMLButtonElement).addEventListener('click', () => void fleetAction('up'));
  byId('b-stop', HTMLButtonElement).addEventListener('click', () => void fleetAction('stop'));
  // any typing marks the form unsaved, except a new key (which Add key saves by itself)
  query('main', HTMLElement).addEventListener('input', event => {
    if (!(event.target instanceof Element && event.target.classList.contains('newkey'))) setDirty(true);
  });

  // The loader covers the page until the settings are drawn and the wallpaper is in (at most 1.5 s for a slow
  // image), so it all appears at once; a failed load lifts it too, to show the error.
  const firstLoad = call<SettingsView>('/api/settings').then(view => {
    draw(view);
    if (!view.jobs.check && !view.jobs.setup) void startJob('check').catch(() => undefined);   // the first time
    else if (anyJobRunning(view)) void pollJobs();
  });
  const wallpaper = Promise.race([showWallpaper(), new Promise(resolve => setTimeout(resolve, LOADER_WAIT_MS))]);
  void Promise.all([firstLoad, wallpaper]).catch(() => undefined).finally(() => byId('loader', HTMLElement).classList.add('done'));

  // A setup agent (or another tab) changed the settings: show them, unless this page holds unsaved edits of its own.
  setInterval(() => {
    call<SettingsView>('/api/settings').then(view => {
      const changed = JSON.stringify(view.settings) !== JSON.stringify(page.view?.settings);
      if (!page.dirty && changed) draw(view);
      else if (page.view) drawLive(view);
    }).catch(() => undefined);
  }, REFRESH_MS);
}

setUp();
