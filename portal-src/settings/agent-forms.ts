// The settings page's agent cards: one form per agent of settings.json, the "Add an agent" tile, and reading the
// forms back into settings. Each form shows only the fields its connection and its job (claims, or helps another
// agent) use; a change of those redraws the form (main.ts).

import type { AgentSettings, Connect, Preset, Settings, SettingsView } from '../shared/api-types.js';
import { byId, queryAll } from '../shared/dom.js';
import { escapeHtml } from '../shared/text.js';

/** Each way an agent can connect, as the "How it connects" list names it. */
export const CONNECT_NAMES: Record<Connect, string> = {
  direct: 'API key, direct',
  litellm: 'API key or cloud login, through LiteLLM',
  'claude-cli': 'Claude subscription (claude CLI)',
  'codex-cli': 'ChatGPT subscription (codex CLI)',
  'opencode-cli': 'OpenCode free models (OpenCode app)',
  'agy-cli': 'Google AI subscription (Antigravity CLI)',
};

/** The fields whose boxes hold text or a number, by their settings.json name (data-k). */
const TEXT_FIELDS = [
  'name', 'base_url', 'api_model', 'litellm_model', 'model', 'helps', 'loop', 'effort', 'close', 'close_pct', 'group',
  'turns', 'keep', 'keep_week', 'runs', 'early_stop', 'near_pct', 'usd_per_hour', 'max_tokens', 'jobs', 'ramp', 'batch',
  'pr_rows', 'max_bytes',
] as const satisfies readonly (keyof AgentSettings)[];
type TextField = typeof TEXT_FIELDS[number];

/** The fields shown as on/off switches. */
const SWITCH_FIELDS = [
  'enabled', 'share_near', 'overnight', 'stream', 'adaptive', 'rolling',
] as const satisfies readonly (keyof AgentSettings)[];
type SwitchField = typeof SWITCH_FIELDS[number];

/** Changes to these fields change which fields the form shows: the form is redrawn after one. */
export const LAYOUT_FIELDS: readonly string[] = ['connect', 'adaptive', 'helps', 'close', 'rolling', 'pr_rows'];

/** The top-level settings the "You and your files" card edits, by their box's id. */
const TOP_FIELDS = ['files', 'xdk', 'image', 'cpp_repo', 'rust_repo', 'portal_port', 'max_prs'] as const;

function isTextField(key: string | undefined): key is TextField {
  return TEXT_FIELDS.some(field => field === key);
}

function isSwitchField(key: string | undefined): key is SwitchField {
  return SWITCH_FIELDS.some(field => field === key);
}

function isConnect(value: string): value is Connect {
  return Object.keys(CONNECT_NAMES).includes(value);
}

/** A provider's logo, or its first letter. */
export function logoHtml(preset: Preset | undefined): string {
  return preset?.logo
    ? `<div class="logo"><img src="logos/${escapeHtml(preset.logo)}" alt=""></div>`
    : `<div class="logo letter">${escapeHtml((preset?.label ?? '?').charAt(0))}</div>`;
}

/** A labeled text or number box for one of the agent's fields; `help` goes under it, `attributes` into the input. */
function fieldHtml(agent: AgentSettings, key: TextField, label: string, help: string, attributes = ''): string {
  return `<label class="f"><span>${label}</span>` +
    `<input data-k="${key}" value="${escapeHtml(agent[key] ?? '')}" ${attributes} spellcheck="false">` +
    (help ? `<small>${help}</small>` : '') + '</label>';
}

/** A labeled on/off switch for one of the agent's fields, with what it does under it. */
function switchHtml(agent: AgentSettings, key: SwitchField, label: string, help: string): string {
  return `<label class="f"><span>${label}</span>` +
    `<input type="checkbox" class="switch" data-k="${key}" ${agent[key] === true ? 'checked' : ''}>` +
    `<small>${help}</small></label>`;
}

/** A labeled drop-down for one of the agent's fields: each choice's value and name. */
function choiceHtml(agent: AgentSettings, key: TextField, label: string, choices: [string, string][], help = ''): string {
  const now = String(agent[key] ?? '');
  const options = choices.map(([value, name]) =>
    `<option value="${escapeHtml(value)}" ${now === value ? 'selected' : ''}>${escapeHtml(name)}</option>`).join('');
  return `<label class="f"><span>${label}</span><select data-k="${key}">${options}</select>` +
    (help ? `<small>${help}</small>` : '') + '</label>';
}

/** The Model box: a drop-down when the agent's provider lists its models (the CLI's default, and an id saved before, kept as
 *  choices), else a text box. */
function modelHtml(agent: AgentSettings, preset: Preset | undefined, cli: boolean): string {
  if (!preset?.models || agent.connect !== preset.connect) {
    return fieldHtml(agent, 'api_model', 'Model id', cli ? "empty: the CLI's default" : 'exactly as the provider names it');
  }
  const now = agent.api_model ?? '';
  const saved: [string, string][] = now && !preset.models.some(([id]) => id === now) ? [[now, now]] : [];
  return choiceHtml(agent, 'api_model', 'Model', [['', "The CLI's default"], ...preset.models, ...saved],
    "uses your plan's limits: Haiku uses the least");
}

/** Whether the agent's fleet runs, as a pill: running, stopped, or off. */
function statePill(running: boolean, off: boolean): string {
  if (off) return '<span class="pill off">off</span>';
  if (running) return '<span class="pill working"><span class="still"></span>running</span>';
  return '<span class="pill">stopped</span>';
}

/** The agent's pill. A helper runs inside the fleet of the agent it helps, so its pill follows that one. */
export function agentPill(agent: AgentSettings, running: string[]): string {
  if (agent.helps && agent.enabled !== false) {
    return `<span class="pill ${running.includes(agent.helps) ? 'working' : ''}">helps ${escapeHtml(agent.helps)}</span>`;
  }
  return statePill(running.includes(agent.name), agent.enabled === false);
}

/** A helper's own few settings: which misses it takes, and how long it works on them. */
function helperFields(agent: AgentSettings): string {
  const close = Boolean(agent.close);
  const quota = agent.connect === 'codex-cli' || agent.connect === 'agy-cli';   // the CLIs with a usage quota to keep
  return [
    fieldHtml(agent, 'close', 'Close misses only: at most',
      'this many instructions short, after all the tries of the agent it helps. Empty: every miss, one at a time',
      'type="number" min="1" max="50"'),
    !close ? '' : fieldHtml(agent, 'close_pct', '... or at least matched (%)',
      'a bigger function goes to it this much matched, however many instructions are left. Empty: 95. ' +
      '0: only the count above', 'type="number" min="0" max="99"'),
    !close ? '' : fieldHtml(agent, 'group', 'Functions per conversation', 'Empty: 5', 'type="number" min="1" max="10"'),
    !close ? '' : fieldHtml(agent, 'turns', 'Replies per conversation',
      'at most. It ends sooner when four in a row bring nothing closer. Empty: 10', 'type="number" min="1" max="30"'),
    !close || !quota ? '' : fieldHtml(agent, 'keep', 'Quota to keep, 5 hours (%)',
      'no new conversation when this much or less is left. Empty: 20', 'type="number" min="0" max="95"'),
    !close || !quota ? '' : fieldHtml(agent, 'keep_week', 'Quota to keep, week (%)',
      'the same for the week. Empty: 10', 'type="number" min="0" max="95"'),
  ].join('');
}

/** A claiming agent's settings: how many functions at once, and how it claims them. */
function claimerFields(agent: AgentSettings, cli: boolean): string {
  const keyCount = (agent.keys ?? []).length;
  const rolling = agent.rolling === true;
  const overnightMuse = agent.overnight === true && agent.name === 'muse';
  return [
    !cli && agent.adaptive === true ? '' : fieldHtml(agent, 'jobs', 'Functions it works on at once',
      cli ? 'each function gets its own separate session (one CLI run, no sub-agents). This many run at the same ' +
          "time, each on a different function. All of them use your one plan's limits"
        : keyCount > 1 ? `side by side, for each key: with your ${keyCount} keys, up to ${keyCount} times as many`
        : 'side by side, for each key. More keys: more at once',
      'type="number" min="1" max="16"'),
    fieldHtml(agent, 'ramp', 'Ramp up on start, minutes',
      'after a start or restart, functions at the same time rise evenly to the full number over this many minutes' +
      `${cli ? '' : ', on every key alike'}${keyCount > 1 ? ` (your ${keyCount} keys each ramp their own share)` : ''}. Every function ` +
      'recompiles and asks the provider at once after a restart: with many at the same time that burst alone runs ' +
      'into rate limits (429s). 0: all at once. Empty: 5', 'type="number" min="0" max="60"'),
    cli ? '' : switchHtml(agent, 'adaptive', 'As many as the provider keeps up with', agent.adaptive === true
      ? 'on: functions at the same time rise while more of them bring more output, and drop when the provider refuses'
      : 'sets the functions at the same time by itself, from the replies that come back'),
    switchHtml(agent, 'rolling', 'Rolling claims',
      (overnightMuse ? 'not used while Overnight mode is on (it claims by itself). ' : '') + (rolling
        ? 'on: free slots get new functions while slow ones keep running'
        : 'off: a whole batch per claim, once half the slots are free. On: free slots get new functions while slow ' +
          'ones keep running. Ask the repo manager first: more, smaller claims')),
    rolling ? '' : fieldHtml(agent, 'batch', 'Functions per claim',
      agent.pr_rows ? 'claimed together, as one batch' : 'claimed together, as one batch with one PR',
      'type="number" min="1" max="200"'),
    fieldHtml(agent, 'pr_rows', 'Matches per PR',
      'a PR goes out for review at this many matches, while slow functions run on in a draft. It grows past that ' +
      `while your other open PRs reach the PR limit. Empty: ${rolling ? '20' : 'one PR per batch'}`,
      'type="number" min="1" max="200"'),
    fieldHtml(agent, 'max_bytes', 'Biggest function, bytes',
      'the agent claims none bigger, and the smallest first. Empty: 256. Bigger ones match less often and make ' +
      'longer prompts', 'type="number" min="1" max="100000"'),
  ].join('\n');
}

/** The "More options" fields: models, the search loop, near misses, Overnight mode, effort, limits. */
function moreFields(agent: AgentSettings, preset: Preset | undefined, cli: boolean, effort: string): string {
  const helper = Boolean(agent.helps);
  const closeHelper = helper && Boolean(agent.close);
  return [
    agent.connect === 'litellm' ? fieldHtml(agent, 'litellm_model', 'LiteLLM model', 'provider/model, as LiteLLM names it') : '',
    agent.connect === 'litellm' ? fieldHtml(agent, 'base_url', 'API address', 'empty unless the provider needs one') : '',
    fieldHtml(agent, 'model', 'Model in your Agent line', 'empty: the model id'),
    closeHelper ? '' : choiceHtml(agent, 'loop', 'Search loop',
      [['', 'One file per reply'], ['search', 'Several variants per reply']],
      "several variants: more compiles per reply, best with the Docker sandbox's open containers"),
    closeHelper ? '' : fieldHtml(agent, 'runs', 'Tries per function',
      "compiles of the model's code, with several variants per reply. Empty: 20, 24 or 30 by size. More tries hold " +
      "a hard function's slot longer", 'type="number" min="1" max="1000"'),
    helper ? '' : fieldHtml(agent, 'early_stop', 'Stop early after',
      'with several variants per reply: a function below 80% of its instructions right is released after this many ' +
      'tries without a better score, or after 100 tries in all (this many, if more), and any function after 5 hours. ' +
      'Empty: never', 'type="number" min="0" max="1000"'),
    helper ? '' : switchHtml(agent, 'share_near', 'Share near misses',
      'the best code for functions that used all their tries and got at least the percent below of the instructions ' +
      "right goes in the C++ repo's near-misses folder, with its PRs"),
    helper ? '' : fieldHtml(agent, 'near_pct', 'Share near misses at or above',
      'percent of instructions right a miss needs to be shared. Empty: 80', 'type="number" min="1" max="100" step="1"'),
    agent.name === 'muse' && !helper ? switchHtml(agent, 'overnight', 'Overnight mode',
      'the Agents page runs this agent: rows sorted into tiers, and the hard ones handed to one Claude subscription ' +
      '(Sonnet, Opus) through the Claude CLI, after you confirm its usage credits are off. ' +
      "Off: the fleet's own loop, no Claude") : '',
    helper ? '' : effort,
    cli ? '' : switchHtml(agent, 'stream', 'Stream replies', 'for a provider that drops long requests'),
    preset?.usage_url ? fieldHtml(agent, 'usd_per_hour', 'Spending limit, dollars an hour',
      'of the whole account, whoever uses it. 0: no limit', 'type="number" min="0" step="any"') : '',
    cli ? '' : fieldHtml(agent, 'max_tokens', 'Max tokens per reply',
      'empty: 24000. Lower it if the provider refuses; 0 sends none', 'type="number" min="0"'),
  ].join('');
}

/** How the agent signs in when it takes no key: said instead of the key boxes. */
function noKeyText(agent: AgentSettings, cli: boolean): string {
  if (agent.connect === 'opencode-cli') {
    return "No key: OpenCode's free models, through the OpenCode app on this PC. Its daily free limit applies. Its agent " +
      "can't run commands, edit files, fetch web pages or read your files here, and none of your own OpenCode " +
      'settings, plugins or MCP servers load.';
  }
  if (cli) return 'Uses the subscription the CLI is signed in to on this PC; its usage limits apply.';
  return 'No key: it signs in with <span class="mono">aws login</span>.';
}

/** The agent's keys (saved or empty, each with its Remove), and the box to add one. Never a key itself. */
function keysHtml(agent: AgentSettings): string {
  const chips = (agent.keys ?? []).map((key, n) =>
    `<span class="chip ${key.set ? 'hi' : 'lo'}">key ${n + 1} ${key.set ? 'saved' : 'empty'}` +
    `<button class="x" data-drop="${escapeHtml(key.name)}" title="Remove key ${n + 1}" aria-label="Remove key ${n + 1}">✕</button>` +
    '</span>').join('');
  return `<div class="key-chips">${chips || '<span class="chip lo">no key yet</span>'}</div>\n` +
    '<div class="keyrow"><input type="password" class="newkey" placeholder="Paste an API key" autocomplete="off" ' +
    `aria-label="New API key for ${escapeHtml(agent.name)}"><button data-act="key">Add key</button></div>`;
}

/** One agent's card: its head, its fields, More options, its keys, and its buttons. `index`: its place in settings. */
function agentFormHtml(agent: AgentSettings, index: number, view: SettingsView): string {
  const preset = agent.preset ? view.presets[agent.preset] : undefined;
  const cli = agent.connect.endsWith('-cli');
  const noKey = preset?.nokey === true || cli;
  // the agents a helper can help: those that claim, and the one it helps now even if that one is gone
  const claimers = view.settings.agents.filter(other => other.name && other.name !== agent.name && !other.helps)
    .map(other => other.name);
  if (agent.helps && !claimers.includes(agent.helps)) claimers.push(agent.helps);
  // claude's --effort also takes xhigh (codex takes max as its xhigh)
  const levels = agent.connect === 'claude-cli' ? ['', 'low', 'medium', 'high', 'xhigh', 'max'] : ['', 'low', 'medium', 'high', 'max'];
  const effortChoices: [string, string][] = levels.map(level => [level, level || 'not sent']);
  const effort = cli && agent.connect !== 'codex-cli' && agent.connect !== 'claude-cli' ? '' : choiceHtml(agent, 'effort', 'Reasoning effort', effortChoices,
    agent.helps || cli ? '' : 'the several-variants loop asks for max on near misses and low after an unusable reply');
  const connectChoices = Object.entries(CONNECT_NAMES)
    .map(([value, name]) => `<option value="${value}" ${agent.connect === value ? 'selected' : ''}>${name}</option>`).join('');
  const helpsChoices = claimers.map(name =>
    `<option value="${escapeHtml(name)}" ${agent.helps === name ? 'selected' : ''}>Helps ${escapeHtml(name)}</option>`).join('');
  const helpsNote = agent.helps
    ? `claims nothing: it takes over functions ${escapeHtml(agent.helps)} missed, and its matches go in ` +
      `${escapeHtml(agent.helps)}'s PRs. Restart ${escapeHtml(agent.helps)} after a change here`
    : 'or takes over functions another agent missed';
  const running = view.running.includes(agent.name);

  const head = `<div class="a-head">${logoHtml(preset)}\n` +
    `<div><div class="a-name">${escapeHtml(agent.name || 'new agent')}</div>` +
    `<div class="a-model">${escapeHtml(agent.api_model || preset?.label || 'Custom')}</div></div>\n` +
    `${agentPill(agent, view.running)}\n` +
    `<input type="checkbox" class="switch" data-k="enabled" ${agent.enabled === false ? '' : 'checked'} title="Enabled" ` +
    `aria-label="${escapeHtml(agent.name)} enabled"></div>`;
  const fields = [
    fieldHtml(agent, 'name', 'Name', 'Lowercase. Names your claims, branches and PRs.'),
    `<label class="f"><span>How it connects</span><select data-k="connect">${connectChoices}</select></label>`,
    agent.connect === 'direct' ? fieldHtml(agent, 'base_url', 'API address', 'base URL, before /chat/completions') : '',
    modelHtml(agent, preset, cli),
    '<label class="f"><span>Its job</span><select data-k="helps"><option value="">Claims functions of its own</option>' +
      `${helpsChoices}</select><small>${helpsNote}</small></label>`,
    agent.helps ? effort + helperFields(agent) : claimerFields(agent, cli),
  ].join('\n');
  const signIn = noKey ? `<span class="small muted">${noKeyText(agent, cli)}</span>` : keysHtml(agent);
  const buttons = [
    '<button data-act="test" title="One tiny request through the same code the fleet uses">Test</button>',
    `<button data-act="dryrun" ${agent.helps ? 'hidden' : ''} title="nextbatch picks rows for this agent and posts nothing">` +
      'Dry-run claim</button>',
    `<button data-act="restart" ${running ? '' : 'hidden'}>Restart</button>`,
    '<button data-act="remove" class="quiet">Remove</button>',
  ].join('\n');
  return `<div class="agent agent-form${agent.enabled === false ? ' offline' : ''}" data-i="${index}" ` +
    `data-name="${escapeHtml(agent.name)}">\n` +
    `${head}\n` +
    `<div class="fields">\n${fields}\n</div>\n` +
    `<details class="more"><summary>More options</summary><div class="fields">${moreFields(agent, preset, cli, effort)}</div></details>\n` +
    `<div class="row">${signIn}</div>\n` +
    `<div class="a-foot">${buttons}</div>\n` +
    `<div class="joblog" data-log="${escapeHtml(agent.name)}"></div></div>`;
}

/** The "Add an agent" tile: one button per provider preset. */
function addTileHtml(view: SettingsView): string {
  const providers = Object.entries(view.presets).map(([key, preset]) =>
    `<button class="prov" data-preset="${escapeHtml(key)}">${logoHtml(preset)}<span>${escapeHtml(preset.label)}</span></button>`)
    .join('');
  return '<div class="add-agent"><h3>Add an agent</h3>' +
    '<p class="muted small">Pick what you have. Each API key runs as its own worker.</p>' +
    `<div class="providers">${providers}</div></div>`;
}

/** Draws every agent's card, and the "Add an agent" tile after them. */
export function drawAgentForms(view: SettingsView): void {
  byId('agents', HTMLElement).innerHTML =
    view.settings.agents.map((agent, index) => agentFormHtml(agent, index, view)).join('') + addTileHtml(view);
}

/** One agent as its card says now: what was saved, with every field of the card on top. */
function readAgent(form: HTMLElement, saved: AgentSettings): AgentSettings {
  const agent: AgentSettings = { ...saved };
  for (const box of queryAll('[data-k]', HTMLElement, form)) {
    const key = box.dataset.k;
    if (box instanceof HTMLInputElement && box.type === 'checkbox') {
      if (isSwitchField(key)) agent[key] = box.checked;
    } else if (box instanceof HTMLInputElement || box instanceof HTMLSelectElement) {
      const value = box.value.trim();
      if (key === 'connect' && isConnect(value)) agent.connect = value;
      else if (isTextField(key)) agent[key] = value;
    }
  }
  if (!agent.model) delete agent.model;   // empty: the Agent line names the model id
  return agent;
}

/** The settings as the page's form says now: the top card's fields, and each agent's card. */
export function readForm(view: SettingsView): Settings {
  const settings: Settings = { ...view.settings };
  for (const id of TOP_FIELDS) settings[id] = byId(id, HTMLInputElement).value;
  settings.report_to_map = byId('report_to_map', HTMLInputElement).checked;
  settings.held_popups = byId('held_popups', HTMLInputElement).checked;
  settings.agents = queryAll('.agent-form', HTMLElement).flatMap(form => {
    const saved = view.settings.agents[Number(form.dataset.i)];
    return saved ? [readAgent(form, saved)] : [];
  });
  return settings;
}

/** Fills the top card's fields from the settings. */
export function fillTopFields(settings: Settings): void {
  for (const id of TOP_FIELDS) byId(id, HTMLInputElement).value = String(settings[id] ?? '');
  byId('report_to_map', HTMLInputElement).checked = settings.report_to_map;
  byId('held_popups', HTMLInputElement).checked = settings.held_popups;
}

/** A new agent with a provider's defaults, named after it (muse, muse2 ...) so the name isn't taken. */
export function newAgent(presetKey: string, preset: Preset, taken: Set<string>): AgentSettings {
  const base = presetKey.replace(/[^a-z0-9]/g, '');
  let name = base;
  for (let n = 2; taken.has(name); n++) name = base + n;
  const cli = preset.connect.endsWith('-cli');
  return {
    name,
    preset: presetKey,
    connect: preset.connect,
    base_url: preset.base_url ?? '',
    api_model: preset.api_model ?? '',
    ...(preset.litellm_model === undefined ? {} : { litellm_model: preset.litellm_model }),
    ...(preset.litellm_params === undefined ? {} : { litellm_params: preset.litellm_params }),
    jobs: cli ? 1 : 3,
    batch: cli ? 20 : 60,
    enabled: true,
    keys: [],
    ...preset.defaults,
  };
}
