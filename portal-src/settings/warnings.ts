// The warning boxes at the settings page's top. Each needs your OK on this page, which the LSC4 map can't give:
//   - what the map asked this PC to do that could send the work elsewhere or run something here (map asks);
//   - the team's changed tools/ (or compiler flags), which the fleet runs on this PC (tools);
//   - folders, code or keys of this app that other accounts on this PC can change, and the AI CLIs whose
//     machine-wide settings others could change (access).
// Each OK carries what the box showed: the server refuses it if that changed since, so an OK never covers more.
// The access box has its own read (/api/acl), which takes seconds the first time; a line under the page's title says
// what it found, or that it is still checking.
// Each box is redrawn only when what it says changed, so a box isn't replaced while it is being read or clicked.

import type { AclView, MapAsk, SettingsView, ToolsChange } from '../shared/api-types.js';
import { byId, eventTarget } from '../shared/dom.js';
import { escapeHtml } from '../shared/text.js';
import { CONNECT_NAMES } from './agent-forms.js';
import { call, page, showError } from './state.js';

/** Redraws the page from a settings view (main.ts's draw). */
type Redraw = (view: SettingsView) => void;

const mapBox = byId('mapwait', HTMLElement);
const toolsBox = byId('toolswait', HTMLElement);
const accessBox = byId('aclwarn', HTMLElement);
const accessLine = byId('accessCheck', HTMLElement);
const fixLog = byId('aclfix-log', HTMLElement);

// The line's "see the note below": the access box sits below the first cards (it comes seconds after them, so it
// doesn't push them down). The link scrolls there without changing the page's address, whose # is the portal's pass.
const toAccessBox = document.createElement('a');
toAccessBox.href = '#aclwarn';
toAccessBox.textContent = 'see the note below';
toAccessBox.addEventListener('click', (event) => {
  event.preventDefault();
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  accessBox.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' });
});

// ---- the map's asks ----

/** The kinds of asks, by the name they are filed under (map_commands). */
type AskKind = 'repo' | 'path' | 'add' | 'lm' | 'pair' | 'cli' | 'drop' | 'port' | 'addkey' | 'model' | 'url';

function askKind(name: string): AskKind {
  if (/^(cpp|rust)_repo$/.test(name)) return 'repo';
  if (name === 'portal_port') return 'port';
  const prefixes: [prefix: string, kind: AskKind][] = [
    ['addkey_', 'addkey'], ['model_', 'model'], ['path_', 'path'], ['add_', 'add'], ['pair_', 'pair'], ['lm_', 'lm'],
    ['cli_', 'cli'], ['drop_', 'drop'],
  ];
  return prefixes.find(([prefix]) => name.startsWith(prefix))?.[1] ?? 'url';
}

const mono = (text: string | null | undefined) => `<span class="mono">${escapeHtml(text)}</span>`;

/** What an ask asks, in words, with when to OK it. `name`: what it is filed under (agent asks end with the agent). */
const ASK_TEXT: Record<AskKind, (name: string, ask: MapAsk) => string> = {
  repo: (name, ask) =>
    `<b>The LSC4 map asks this PC to work in the GitHub repo ${mono(ask.value)} ` +
    `(${name === 'cpp_repo' ? 'C++ repo' : 'Rust repo'}).</b> The fleet runs that repo's own tools on this PC. ` +
    'OK it only if you typed that repo on the map yourself.',
  path: (name, ask) =>
    `<b>The LSC4 map asks to set this PC's ${name === 'path_xdk' ? 'XDK folder' : 'game image'} to ${mono(ask.value)}.</b> ` +
    (name === 'path_xdk' ? "The fleet runs that folder's compiler on this PC." : 'The fleet shows the AI words from that file.') +
    ' OK it only if you typed that path on the map yourself.',
  add: (_name, ask) =>
    `<b>The LSC4 map asks to add ${escapeHtml(ask.label)}: an AI app that runs on this PC.</b> ` +
    'OK it only if you pressed that on the map yourself.',
  lm: (name, ask) => {
    const agent = escapeHtml(name.slice('lm_'.length));
    const route = ('route' in ask ? ask.route : ask.litellm_model) || '(none)';
    return `<b>The LSC4 map asks to ${ask.connect ? `switch ${agent} to LiteLLM, sending its work` : `send ${agent}'s work through LiteLLM`} ` +
      `as ${mono(route)}.</b> That name picks the provider it goes to. OK it only if you typed it on the map yourself.`;
  },
  pair: (_name, ask) =>
    `<b>Another PC was paired with the map as you at ${escapeHtml(new Date((ask.at ?? 0) * 1000).toLocaleString())}.</b> ` +
    'It gets nothing until you OK it here. ' +
    (ask.fp
      ? `Its lock reads ${mono(ask.fp)}: the new PC's own settings page shows its lock under <b>Show my board on the LSC4 ` +
        "map</b>. OK it only if they're the same and you just paired that PC yourself."
      : 'It sent no lock to compare. OK it only if you just paired another PC of yours yourself.') +
    " If you didn't, press No, and press <b>Sign out</b> on the map's board: someone has a copy of your sign-in there.",
  cli: (name, ask) =>
    `<b>The LSC4 map asks to switch ${escapeHtml(name.slice('cli_'.length))} to ` +
    `${escapeHtml(ask.connect ? CONNECT_NAMES[ask.connect] : '')}: an AI app that runs on this PC.</b> ` +
    'OK it only if you chose that on the map yourself.',
  drop: (_name, ask) =>
    `<b>The LSC4 map asks to remove ${escapeHtml(ask.agent)}'s key ${escapeHtml(ask.key)}.</b> ` +
    'It is gone for good from this PC once removed. OK it only if you pressed that on the map yourself.',
  port: (_name, ask) =>
    `<b>The LSC4 map asks to move this settings page to port ${mono(ask.value)}.</b> start.cmd opens it there, with its ` +
    'pass. OK it only if you set that port on the map yourself.',
  addkey: (_name, ask) =>
    `<b>The LSC4 map sent a new API key for ${escapeHtml(ask.agent)}, to be used with the model ` +
    `${mono(ask.model || '(none)')} at ${mono(ask.to)}.</b> It stays locked until you OK it. A copy of your sign-in ` +
    `could add a key of its own, so that ${escapeHtml(ask.agent)}'s work goes on its account: OK it only if you typed ` +
    'that key on the map yourself.',
  model: (name, ask) =>
    `<b>The LSC4 map asks to switch ${escapeHtml(name.slice('model_'.length))}, which has keys, from the model ` +
    `${mono(ask.was || '(none)')} to ${mono(ask.api_model || '(none)')}.</b> Its keys are spent on that model. ` +
    'OK it only if you chose it on the map yourself.',
  url: (name, ask) =>
    `<b>The LSC4 map asks to send ${escapeHtml(name)}'s work to ${mono(ask.base_url)}.</b> ` +
    `Everything ${escapeHtml(name)} is asked goes there. OK it only if you typed that address on the map yourself.`,
};

let mapShown = '';
function drawMapAsks(asks: Record<string, MapAsk>): void {
  const now = JSON.stringify(asks);
  if (now === mapShown) return;
  mapShown = now;
  const entries = Object.entries(asks);
  mapBox.hidden = !entries.length;
  // the ask as shown goes with the OK (data-seen): if the map changed it since, the OK is refused
  mapBox.innerHTML = entries.map(([name, ask]) =>
    `<div class="warn mapwait">${ASK_TEXT[askKind(name)](name, ask)}\n` +
    `<span class="btns"><button class="primary" data-wait="${escapeHtml(name)}" data-seen="${escapeHtml(JSON.stringify(ask))}" ` +
    `data-ok="1">OK, use it</button><button data-wait="${escapeHtml(name)}">No</button></span></div>`).join('');
}

// ---- the team's changed tools ----

/** One repo's part of the tools box. */
function toolsChangeHtml(repo: string, change: ToolsChange): string {
  const what = change.flags_only ? 'matches.csv' : 'tools/ folder or HOW-TO-MATCH.md';
  const since = change.since
    ? `changed since you OK'd ${change.flags_only ? 'it' : 'them'}`
    : "is not OK'd on this PC yet";
  const commits = change.commits.length
    ? '<ul>' + change.commits.map(([sha, date, subject]) =>
      `<li><a href="https://github.com/${escapeHtml(change.repo ?? '')}/commit/${escapeHtml(sha)}" target="_blank" ` +
      `rel="noopener">${mono(sha)}</a> ${escapeHtml(date)} ${escapeHtml(subject)}</li>`).join('') +
      (change.commits.length >= 5 ? '<li>and maybe more</li>' : '') + '</ul>'
    : '';
  const plural = (n: number) => (n > 1 ? 's' : '');
  const odd = change.odd.length
    ? `<p>${change.flags_only ? 'It' : 'Its matches.csv also'} has ${change.odd.length} row${plural(change.odd.length)} ` +
      "whose compiler flags aren't /O1, /O2 or /O2 /GR. match.py puts a row's flags on cl's command line on this PC. " +
      'Every one, exactly as the file has it (the OK is for these):</p>' +
      '<ul class="oddrows">' + change.odd.map(([addr, flags]) =>
        `<li class="mono">${escapeHtml(addr)} ${escapeHtml(JSON.stringify(flags))}</li>`).join('') + '</ul>'
    : '';
  const never = change.never.length
    ? `<p><b>Its matches.csv has ${change.never.length} row${plural(change.never.length)} no OK can pass</b> ` +
      `(the team has to fix ${change.never.length > 1 ? 'them' : 'it'}):</p>` +
      '<ul class="oddrows">' + change.never.map(([addr, flags, why]) =>
        `<li>${mono(`${addr} ${JSON.stringify(flags)}`)}: ${escapeHtml(why)}</li>`).join('') + '</ul>'
    : '';
  return `The ${repo === 'cpp' ? 'C++' : 'Rust'} repo's ${what} ${since}${change.commits.length ? ':' : '.'}\n` +
    commits + odd + never;
}

let toolsShown = '';
function drawTools(tools: SettingsView['tools']): void {
  const now = JSON.stringify(tools);
  if (now === toolsShown) return;
  toolsShown = now;
  const held = Object.entries(tools).filter((entry): entry is [string, ToolsChange] => entry[1] !== undefined);
  toolsBox.hidden = !held.length;
  if (!held.length) {
    toolsBox.innerHTML = '';
    return;
  }
  // the OK is for the trees shown: sent back with it
  const trees = JSON.stringify(Object.fromEntries(held.map(([repo, change]) => [repo, change.tree])));
  const okButton = held.some(([, change]) => change.never.length) ? ''
    : `<span class="btns"><button class="primary" data-tools="${escapeHtml(trees)}">` +
      `${held.every(([, change]) => change.flags_only) ? 'OK, use these flags' : 'OK, run the new tools'}</button></span>`;
  toolsBox.innerHTML = '<div class="warn mapwait"><b>The fleet has stopped claiming and compiling.</b> ' +
    held.map(([repo, change]) => toolsChangeHtml(repo, change)).join(' ') +
    '\nThe fleet runs those tools on this PC and tells the AI what HOW-TO-MATCH.md says: look at the changes on ' +
    "GitHub, and OK them only if they're the team's own work.\n" + okButton + '</div>';
}

// ---- what other accounts on this PC can change ----

/** The CLIs whose machine-wide settings can stop them, as the box names them. */
const POLICY_NAMES: Record<string, string> = { codex: 'Codex', opencode: 'OpenCode', agy: 'The Antigravity CLI' };

let accessShown = '';
let accessListShown: AclView['open'] = [];       // what an OK is for: the server refuses it if the list changed since
let boxKeys: Record<string, string> = {};        // what each box said, as shown: Hide and Show go with it

/** A hidden box, folded to one line with its Show link. */
function foldedHtml(box: string, text: string): string {
  return `<p class="muted small fold">${text} <a href="#" data-show="${escapeHtml(box)}">Show</a></p>`;
}

/** A CLI that won't run while others could change its machine-wide settings: why, and the fix. */
function policyHtml(cli: string, said: string, hidden: Set<string>): string {
  const name = POLICY_NAMES[cli] ?? cli;
  if (hidden.has(cli)) return foldedHtml(cli, `${escapeHtml(name)} stays off on this PC until an admin runs lock-ai-settings.cmd.`);
  const [why = '', ...fix] = said.split('\n');
  const reason = /haven't OK'd/.test(why)
    ? "its machine-wide settings folder holds files you haven't OK'd."
    : 'other accounts on this PC could change the settings it obeys.';
  return '<div class="warn mapwait">\n' +
    `<b>${escapeHtml(name)} won't run on this PC yet:</b> ${reason}\n` +
    `<details class="fix"><summary>Show the fix</summary><p>${escapeHtml(why)}</p><p>${escapeHtml(fix.join(' '))}\n` +
    '<a href="/lock-ai-settings.cmd" target="_blank" rel="noopener">Read what lock-ai-settings.cmd does</a></p></details>\n' +
    `<span class="btns"><button data-hide="${escapeHtml(cli)}">Hide</button></span></div>`;
}

/** The paths other accounts can change, who can, and what to do about it. */
function openPathsHtml(access: AclView, hidden: Set<string>): string {
  const open = access.open;
  // the accounts named (a changed file's hash shows as "(changed ...)" instead of an account)
  const others = [...new Set(open.flatMap(([, who]) => who)
    .filter(who => !who.startsWith('('))
    .map(who => who.replace(/ \((owner|may make it: .*)\)$/, '')))];
  const changed = open.some(([, who]) => who.some(w => w.startsWith('(')));   // a program or compiler file's hash changed
  if (hidden.has('acl')) {
    return foldedHtml('acl', others.length ? "You OK'd running while other accounts can change this app." : "You OK'd the changed programs.");
  }
  const title = (others.length ? 'Other accounts on this PC can change this app' : 'A program the fleet runs changed') +
    (access.ok ? ''
      : others.length ? ": the fleet won't start or run checks until that's fixed or you OK it"
      : ": the fleet won't run it, or compile, until you OK it");
  const fix = others.length
    ? '<b>Fix:</b> press <b>Fix it for me</b>. It shows what it will change and asks first, then takes write ' +
      `access to these away from ${escapeHtml(others.join(' and '))} and makes you the owner where another account ` +
      'is. The permissions as they were are saved first, so they can be put back.\n' +
      '<details class="fix"><summary>Or by hand</summary><p>Move this app\'s folder under your own profile, for ' +
      `example ${mono(access.home + '\\lsc4-fleet')}, and run start.cmd from there; for the rest, in each ` +
      "folder's Properties &gt; Security, take Modify and Write away from those accounts, and make yourself the " +
      'owner where an owner is listed.</p></details>'
    : '';
  const changedNote = changed
    ? 'A program or compiler file marked changed: if you updated it yourself, OK it, and the fleet runs it as it is now.'
    : '';
  const buttons = access.ok
    ? '<span class="muted">You OK\'d starting anyway.</span> <span class="btns"><button data-hide="acl">Hide</button></span>'
    : `<span class="btns">${others.length ? '<button data-aclfix class="primary">Fix it for me</button>' : ''}` +
      '<button data-acl>OK, start anyway (asks once)</button></span>';
  return `<div class="warn mapwait"><b>${title}.</b>\n` +
    'Anyone who signs in to this PC could then change what the fleet runs, read your keys, or change what it goes by ' +
    "(settings, state/, the Python it runs on, the XDK's compiler and headers, the game image, the programs it starts " +
    'from PATH). A folder above one counts too: whoever may rename it can put a folder of their own, with their own ' +
    `files, in its place. Every one, and who may change it${access.ok ? '' : ' (the OK is for these)'}:\n` +
    '<ul class="oddrows">' + open.map(([path, who]) => `<li>${mono(path)}: ${escapeHtml(who.join(', '))}</li>`).join('') +
    `</ul>\n${fix}\n${changedNote} This page checks again by itself.\n${buttons}</div>`;
}

/** The folder check's result, in one line under the page's title. */
function drawAccessLine(access: AclView): void {
  if (!access.open.length && !Object.keys(access.policy).length) {
    accessLine.className = 'ok muted';
    accessLine.textContent = "Only your account can change the fleet's folders and the programs it runs.";
  } else if (access.open.length && access.ok) {
    accessLine.className = 'muted';
    accessLine.textContent = "You OK'd running with what the folder check found.";
  } else {
    accessLine.className = 'mid';
    accessLine.replaceChildren('The folder check found something to look at: ', toAccessBox, '.');
  }
}

/** The access box and the line under the title, from the folder check (/api/acl). */
export function drawAccess(access: AclView): void {
  drawAccessLine(access);
  const now = JSON.stringify(access);
  if (now === accessShown) return;
  accessShown = now;
  accessListShown = access.open;
  boxKeys = access.keys;
  const hidden = new Set(access.hidden);
  const policies = Object.entries(access.policy);   // each only while an enabled agent uses that CLI
  accessBox.hidden = !access.open.length && !policies.length;
  accessBox.innerHTML = policies.map(([cli, said]) => policyHtml(cli, said, hidden)).join('') +
    (access.open.length ? openPathsHtml(access, hidden) : '');
}

/** The folder check didn't answer: until it has once, the line under the title says why. */
export function accessCheckFailed(text: string): void {
  if (accessShown) return;   // a result shown already stays; the error shows at the page's top
  accessLine.className = 'wait failed';
  accessLine.textContent = `Could not check who can change the fleet's folders: ${text}. Trying again.`;
}

/** Redraws the map's asks and the tools box from a settings view (the access box has its own read: drawAccess). */
export function drawWarnings(view: SettingsView): void {
  drawMapAsks(view.wait);
  drawTools(view.tools);
}

/** Makes the boxes' OK, No, Hide and Show work: each answer redraws what it returns (the page, or the access box). */
export function setUpWarnings(redraw: Redraw): void {
  /** Sends an answer and redraws with what comes back; a refused one redraws as it was (its error shows at the top). */
  const answer = async (path: string, body: object) => {
    const view = await call<SettingsView>(path, body).catch(() => page.view);
    if (view) redraw(view);
  };

  accessBox.addEventListener('click', event => {
    // Hide a box, or Show it again: kept on this PC for what it says now (a box that changes shows again by itself)
    const toggle = eventTarget(event, '[data-hide], [data-show]', HTMLElement);
    if (toggle) {
      event.preventDefault();
      const box = toggle.dataset.hide ?? toggle.dataset.show ?? '';
      call<AclView>('/api/hide', { box, key: boxKeys[box], hide: toggle.dataset.hide !== undefined })
        .then(drawAccess).catch(() => undefined);   // refused: its error shows at the page's top
      return;
    }
    const fixing = Boolean(eventTarget(event, 'button[data-aclfix]', HTMLButtonElement));
    if (!fixing && !eventTarget(event, 'button[data-acl]', HTMLButtonElement)) return;
    void (async () => {
      try {
        if (fixing) {   // the plan first, in words; the fix only on your OK to it
          const plan = (await call<AclView>('/api/acl-fix', { seen: accessListShown })).fix ?? [];
          if (!plan.length) {
            throw new Error('Nothing here that Fix it for me can change: what is left needs OK, start anyway.');
          }
          if (!confirm('Fix it for me will change these (the permissions as they are now are saved first):\n\n' +
            plan.join('\n'))) return;
          const access = await call<AclView>('/api/acl-fix', { seen: accessListShown, apply: true });
          fixLog.textContent = (access.fix ?? []).join('\n');
          drawAccess(access);
          return;
        }
        drawAccess(await call<AclView>('/api/acl-ok', { seen: accessListShown }));
      } catch (error) {
        // refused: the list changed since it was shown. Show the list as it is now, with why, to look at again
        const access = await call<AclView>('/api/acl').catch(() => null);
        if (access) drawAccess(access);
        showError(error instanceof Error ? error.message : String(error));
      }
    })();
  });

  toolsBox.addEventListener('click', event => {
    const button = eventTarget(event, 'button[data-tools]', HTMLButtonElement);
    if (button) void answer('/api/tools-ok', { trees: JSON.parse(button.dataset.tools ?? '{}') as unknown });
  });

  mapBox.addEventListener('click', event => {
    const button = eventTarget(event, 'button[data-wait]', HTMLButtonElement);
    if (!button) return;
    const seen = button.dataset.seen;
    void answer('/api/map-wait', {
      agent: button.dataset.wait,
      ok: button.dataset.ok !== undefined,
      seen: seen ? JSON.parse(seen) as unknown : null,
    });
  });
}
