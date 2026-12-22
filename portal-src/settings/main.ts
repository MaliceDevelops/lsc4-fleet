// The settings page (portal/settings.html): you, your files, the agents and their keys, the setup check, and the
// fleet's Start and Stop.
//
// It reads /api/settings and saves with POSTs (server.py refuses a POST without the X-Portal header callPortal sends).
// Its parts load on their own: each card says what it is reading until its read answers (shared/loading.ts), and the
// folder check, which takes seconds the first time, has a read of its own (/api/acl) that nothing else waits for.
// Keys go one way only: typed here, stored by the server in keys.json, never sent back. Each part of the page is its
// own module; this one draws the page from a settings view, saves, runs jobs, and keeps the page up to date.

import type { AclView, FleetAnswer, SettingsView } from '../shared/api-types.js';
import { byId, eventTarget, query, queryAll } from '../shared/dom.js';
import { arrived, stillWaiting } from '../shared/loading.js';
import { help, setUpHelp } from '../shared/help.js';
import { setUpDemo } from '../shared/demo.js';
import { callPortal, demo, messageOf } from '../shared/portal-api.js';
import { setSizeProgress, suggestedSizes } from '../shared/routing.js';
import { escapeHtml } from '../shared/text.js';
import { drawAgentForms, fillBrowser, fillStackCpu, fillTopFields, LAYOUT_FIELDS, newAgent, readForm } from './agent-forms.js';
import { anyJobRunning, drawFleetStatus } from './fleet-status.js';
import { showAntigravity } from './agy-sign-in.js';
import { drawMapSignIn, setUpMapSignIn } from './map-sign-in.js';
import { call, currentView, page } from './state.js';
import { setUpUpdate } from './update.js';
import { accessCheckFailed, drawAccess, drawWarnings, setUpWarnings } from './warnings.js';

const JOB_POLL_MS = 1500;       // while a job runs, its log is read this often
const REFRESH_MS = 10000;       // otherwise the page reads the settings this often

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

function showAccount(view: SettingsView): void {
  if (!demo) showAntigravity(view.settings.agents.some(a => a.connect === 'agy-cli' && a.enabled !== false));
}

/** Draws the whole page from a settings view, the form included. */
function draw(view: SettingsView): void {
  page.view = view;
  byId('me', HTMLElement).innerHTML = meHtml(view);
  fillTopFields(view.settings);
  fillBrowser(view);
  fillStackCpu(view);
  drawAgentForms(view);
  const links = view.settings.agents.map(a =>
    `<a href="#edit/${encodeURIComponent(a.name)}">${escapeHtml(a.name)} <small>${escapeHtml(a.api_model || a.connect)}</small></a>`);
  byId('agentLinks', HTMLElement).innerHTML = '<strong>Edit agent</strong>' + links.join('') + '<a href="#addAgent">+ Add agent</a>';
  drawLive(view);
  if (demo) {
    for (const button of document.querySelectorAll<HTMLButtonElement>(
      '.two button, #you button, [data-drop], [data-act]:not([data-act="remove"])')) {
      button.disabled = true;
      button.title = 'Live action disabled in the demo';
    }
    for (const input of document.querySelectorAll<HTMLInputElement>('.newkey, #paircode')) {
      input.disabled = true;
      input.placeholder = 'Disabled in demo';
    }
  }
}

/**
 * Draws what changes without touching the form: the warnings, the map sign-in, the fleet and the jobs. The agents
 * stay as the page holds them (maybe with unsaved changes); only who runs and the jobs come from `view`.
 */
function drawLive(view: SettingsView): void {
  setSizeProgress(view.sizes);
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
  saved.textContent = dirty ? 'Unsaved changes' : demo ? 'Demo saved in this tab' : 'All changes saved';
  saved.className = `small ${dirty ? 'mid' : 'muted'}`;
}

/** Saves the form as it is, and draws what the server saved. */
async function save(): Promise<SettingsView> {
  const settings = readForm(currentView());
  for (const agent of settings.agents) delete agent.followModel;
  const view = await call<SettingsView>('/api/settings', settings);
  draw(view);
  setDirty(false);
  showAccount(view);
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
      if (anyJobRunning(view)) continue;
      // done: a job that changed the settings (Find files fills in XDK folder and Game image) shows them, unless
      // this page holds unsaved edits
      if (!page.dirty && JSON.stringify(view.settings) !== JSON.stringify(page.view?.settings)) draw(view);
      break;
    }
  } catch {
    // the error shows at the page's top; the 10 s refresh carries on
  } finally {
    polling = false;
  }
}

/** Starts a job: check, setup, find (Find files), or an agent's test or dryrun. */
async function startJob(kind: 'check' | 'setup' | 'find' | 'test' | 'dryrun', agent?: string): Promise<void> {
  await saveIfDirty();
  drawLive(await call<SettingsView>('/api/job', agent === undefined ? { kind } : { kind, agent }));
  void pollJobs();
}

/** Start fleet, Stop fleet: saves first, and shows what the command printed. */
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
  document.body.innerHTML = '<main><h1>Fleet program stopped</h1><p>Every agent on this PC and these pages are off. ' +
    'Start it again from start.cmd (start.command on a Mac, start.sh on Linux).</p></main>';
}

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
function addAgent(presetKey: string, model?: string, alias?: string): void {
  const view = currentView();
  const preset = view.presets[presetKey];
  if (!preset) return;
  const settings = readForm(view);
  settings.agents.push(newAgent(presetKey, preset, new Set(settings.agents.map(a => a.name)), model, alias));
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
    const helpers = view.settings.agents.filter(a => a.helps === agent.name).map(a => a.name);
    const note = (helpers.length ? ` This will also disable its helpers (${helpers.join(', ')}).` : '') +
      (demo ? '' : ' Its keys stay in keys.json until you remove them.');
    if (!confirm(`Remove ${agent.name} and its routing assignments?${note}`)) return;
    view.settings = readForm(view);
    view.settings.agents.splice(index, 1);
    for (const other of view.settings.agents) {
      if (other.helps === agent.name) {
        delete other.helps;
        other.enabled = false;
      }
      for (const [band, route] of Object.entries(other.routes ?? {})) {
        if (route.first === agent.name) delete route.first;
        if (route.miss === agent.name) delete route.miss;
        if (!route.first && !route.miss) delete other.routes![band];
      }
    }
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
    if (button.closest('.routeEditor')) return;
    const preset = button.dataset.preset;
    if (preset !== undefined) {
      addAgent(preset, button.dataset.model, button.dataset.alias);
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
    if (!key || !(LAYOUT_FIELDS.includes(key) || key === 'api_model' || key === 'litellm_model')) return;
    const form = box.closest('.agent-form');
    if (!(form instanceof HTMLElement)) return;
    if (key === 'api_model' && box instanceof HTMLSelectElement) {
      const custom = query('[data-custom-model]', HTMLInputElement, form);
      custom.hidden = box.value !== '__custom__';
      if (!custom.hidden) {
        custom.focus();
        custom.select();
        return;
      }
    }
    const view = currentView();
    view.settings = readForm(view);
    const agent = view.settings.agents[Number(form.dataset.i)];
    if (agent?.followModel && (key === 'api_model' || key === 'connect')) {
      const defaults = suggestedSizes(view.presets[agent.connect], agent.api_model);
      if (defaults) agent.size_bands = defaults;
      else delete agent.size_bands;
    }
    if (key === 'name' && agent && form.dataset.name && agent.name !== form.dataset.name) {
      for (const other of view.settings.agents) {
        for (const route of Object.values(other.routes ?? {})) {
          if (route.first === form.dataset.name) route.first = agent.name;
          if (route.miss === form.dataset.name) route.miss = agent.name;
        }
        if (other.helps === form.dataset.name) other.helps = agent.name;
      }
    }
    if (key === 'helps' && box.value && agent && agent.close === undefined) agent.close = 5;   // a new helper: close misses
    draw(view);
  });
}

// ---- reading ----

/**
 * Reads the settings. The first answer draws the page and starts the setup check the first time; later ones redraw
 * the form only when the settings changed elsewhere (a setup agent, another tab) and this page holds no unsaved
 * edits, else only what changes by itself.
 */
async function readSettings(): Promise<void> {
  let view: SettingsView;
  try {
    view = await call<SettingsView>('/api/settings');
  } catch (error) {
    stillWaiting('settings', `Could not read your settings: ${messageOf(error)}. Trying again in 10 seconds.`);
    return;
  }
  showAccount(view);
  if (!page.view) {
    draw(view);
    arrived('settings');
    if (location.hash.startsWith('#edit/') || location.hash === '#addAgent') {
      document.getElementById(location.hash.slice(1))?.scrollIntoView();
    }
    if (!demo && !view.jobs.check && !view.jobs.setup) void startJob('check').catch(() => undefined);   // the first time
    else if (anyJobRunning(view)) void pollJobs();
  } else if (!page.dirty && JSON.stringify(view.settings) !== JSON.stringify(page.view.settings)) {
    draw(view);
  } else {
    drawLive(view);
  }
}

/** Reads the folder check: who else on this PC can change the fleet's folders and programs. */
async function readAccess(): Promise<void> {
  try {
    drawAccess(await call<AclView>('/api/acl'));
  } catch (error) {
    accessCheckFailed(messageOf(error));
  }
}

// ---- start ----

function setUp(): void {
  byId('stuck', HTMLElement).remove();   // the scripts run: the "page is stuck" note isn't needed
  if (demo) {
    setUpDemo();
    byId('b-save', HTMLButtonElement).textContent = 'Save demo settings';
    byId('saved', HTMLElement).textContent = 'Demo settings';
    byId('accessCheck', HTMLElement).hidden = true;
    byId('headline', HTMLElement).textContent = 'Choose an agent to edit its model, work routing and run settings.';
    query('footer', HTMLElement).textContent = 'LSC4 Fleet · Demo settings are stored only in this tab.';
    query('.group-title small', HTMLElement).textContent = 'Key entry is disabled in the demo.';
  } else {
    setUpWarnings(draw);
    setUpMapSignIn(drawLive);
  }
  setUpUpdate();
  setUpHelp();
  for (const field of queryAll('#you .f', HTMLElement)) {
    const text = field.querySelector('small');
    const heading = field.querySelector('span');
    if (!text || !heading) continue;
    const input = field.querySelector('input');
    if (input && !input.hasAttribute('aria-label')) input.setAttribute('aria-label', heading.textContent ?? '');
    heading.insertAdjacentHTML('beforeend', help(text.textContent?.trim() ?? ''));
    if (text.dataset.default) text.textContent = 'Default \u00b7 ' + text.dataset.default;
    else text.remove();
  }
  setUpAgentCards();

  byId('b-save', HTMLButtonElement).addEventListener('click', () => void save().catch(() => undefined));
  byId('b-check', HTMLButtonElement).addEventListener('click', () => void startJob('check').catch(() => undefined));
  byId('b-setup', HTMLButtonElement).addEventListener('click', () => void startJob('setup').catch(() => undefined));
  byId('b-find', HTMLButtonElement).addEventListener('click', () => void startJob('find').catch(() => undefined));
  byId('b-up', HTMLButtonElement).addEventListener('click', () => void fleetAction('up'));
  byId('b-stop', HTMLButtonElement).addEventListener('click', () => void fleetAction('stop'));
  byId('b-kill', HTMLButtonElement).addEventListener('click', () => void killFleetProgram());
  // any typing marks the form unsaved, except a new key (which Add key saves by itself)
  query('main', HTMLElement).addEventListener('input', event => {
    // (the update channel saves itself: settings/update.ts)
    const own = '.newkey, #agy-code, #update-channel';
    if (!(event.target instanceof Element && event.target.matches(own))) setDirty(true);
  });

  // each part shows as soon as its own read answers; both are read again every 10 s
  void readSettings();
  if (demo) return;
  void readAccess();
  setInterval(() => {
    void readSettings();
    void readAccess();
  }, REFRESH_MS);
}

setUp();
