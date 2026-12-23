// The settings page's agent cards: one form per agent of settings.json, the "Add an agent" tile, and reading the
// forms back into settings. Each form shows only the fields its connection and its job (claims, or helps another
// agent) use; a change of those redraws the form (main.ts).

import type { AgentSettings, Connect, Preset, Settings, SettingsView } from '../shared/api-types.js';
import { baseName, defaultLabel, fieldDefaults, initialFields, matchesDefault } from './defaults.js';
import { help } from '../shared/help.js';
import { byId, query, queryAll } from '../shared/dom.js';
import { readRouting, routingHtml, setUpEditors, suggestedSizes } from '../shared/routing.js';
import { escapeHtml } from '../shared/text.js';

/** Each way an agent can connect, as the "How it connects" list names it. */
export const CONNECT_NAMES: Record<Connect, string> = {
  direct: 'API key, direct',
  litellm: 'LiteLLM',
  'claude-cli': 'Claude CLI',
  'codex-cli': 'Codex CLI',
  'opencode-cli': 'OpenCode CLI',
  'agy-cli': 'Antigravity CLI',
};

/** The fields whose boxes hold text or a number, by their settings.json name (data-k). */
const TEXT_FIELDS = [
  'name', 'base_url', 'api_model', 'litellm_model', 'model', 'helps', 'loop', 'effort', 'close', 'close_pct', 'group',
  'turns', 'keep', 'keep_week', 'keep_month', 'runs', 'early_stop', 'near_pct', 'near_priority', 'usd_per_hour',
  'max_tokens', 'jobs', 'ramp', 'batch', 'pr_rows', 'harness_profile', 'stack_search', 'claude_alias',
] as const satisfies readonly (keyof AgentSettings)[];
type TextField = typeof TEXT_FIELDS[number];

/** The fields shown as on/off switches. */
const SWITCH_FIELDS = [
  'enabled', 'share_near', 'stream', 'adaptive', 'rolling', 'cpu_preflight', 'cli_session', 'register_search',
] as const satisfies readonly (keyof AgentSettings)[];
type SwitchField = typeof SWITCH_FIELDS[number];

/** Changes to these fields change which fields the form shows: the form is redrawn after one. */
export const LAYOUT_FIELDS: readonly string[] = ['name', 'connect', 'enabled', 'adaptive', 'helps', 'close', 'rolling', 'loop', 'share_near',
  'claude_alias'];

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

/** The profiles that ask before they are chosen. Their ids stay as settings and logs have always had them. */
const ALPHA_PROFILES: readonly string[] = ['frontier', 'frontier-rust'];

export const BETA_WARNING = 'Combined matching (beta) adds experimental matching hints and, in Search mode, ' +
  'can try extra candidate shapes within the existing compile budget. It has not been shown to improve exact-match rates. ' +
  'Use it for this agent?';

export const ALPHA_WARNING = 'Extended context (alpha) sends the model more on every request, so it will increase ' +
  'your usage. It has not been intensively tested. If you try it, please share feedback in the #contributors ' +
  'Discord channel. Use it anyway?';

/** The choice the profile box shows: none saved, and the older `auto`, both run as Standard. */
function shownProfile(agent: AgentSettings): string {
  return !agent.harness_profile || agent.harness_profile === 'auto' ? 'standard' : agent.harness_profile;
}

/**
 * The profile box's `input` event: moving onto an experimental profile can ask first. A "no" puts the earlier choice back and
 * keeps the event from the page, which would otherwise count it as an unsaved change.
 */
export function chooseProfile(event: Pick<Event, 'stopPropagation'>, box: Pick<HTMLSelectElement, 'value' | 'dataset'>,
  ask: (question: string) => boolean): void {
  const before = box.dataset.chosen ?? '';
  const warning = box.value === 'combined-beta' && before !== 'combined-beta' ? BETA_WARNING :
    ALPHA_PROFILES.includes(box.value) && !ALPHA_PROFILES.includes(before) ? ALPHA_WARNING : '';
  if (warning && !ask(warning)) {
    box.value = before;
    event.stopPropagation();
  }
  box.dataset.chosen = box.value;
}

/** A provider's logo, or its first letter. */
export function logoHtml(preset: Preset | undefined): string {
  return preset?.logo
    ? `<div class="logo"><img src="logos/${escapeHtml(preset.logo)}" alt=""></div>`
    : `<div class="logo letter">${escapeHtml((preset?.label ?? '?').charAt(0))}</div>`;
}

const hints: Record<TextField | SwitchField | 'connect', string> = {
  name: 'Identifies this agent in claims, branches and routes. Use a unique name starting with a lowercase letter.',
  connect: 'Choose the local CLI or API that runs this model. CLI agents use the account signed in on this computer.',
  enabled: 'Include this agent when the fleet starts. Disabled agents are skipped when routing work.',
  api_model: 'The model that receives requests. Use an ID available to your account. Saved size choices stay in place when you switch.',
  base_url: 'The provider’s API endpoint before /chat/completions. Only enter an address you trust with this agent’s key.',
  litellm_model: 'The provider/model route LiteLLM uses to send requests. It does not change the harness profile.',
  model: 'Overrides the name shown on claims and PRs. It does not change which model runs.',
  helps: 'Claim functions and accept routed work, or work only on another agent’s misses. The original agent owns the PR.',
  claude_alias: 'To use another Claude account, enter the command you start it with, such as claude-work, or its config ' +
    'folder. Each account has its own usage limits. Save settings and restart the fleet to apply.',
  effort: 'Controls how much reasoning the model uses. Higher effort can take more time and use more of your plan.',
  harness_profile: 'Standard is the default. Extended context (alpha) adds examples and related fixes and uses more ' +
    'input tokens. All profiles reuse near misses. Rust retrieval adds a Rust function when available and also uses ' +
    'more input tokens. Combined matching (beta) is experimental. Use Multiple variants per reply for its extra ' +
    'candidate variants. Save settings and restart the fleet to apply.',
  jobs: 'How many functions can run at once per API key or CLI login. More sessions share the same provider limits.',
  adaptive: 'Increase parallel jobs while throughput improves and reduce them when the provider limits requests.',
  rolling: 'Refill individual slots as they open. When off, claim a new batch once the queue is empty and half the slots are free.',
  batch: 'Maximum functions requested in one claim. Large functions may fill the byte budget before this count is reached.',
  pr_rows: 'Send a PR for review after this many exact matches. Unfinished work continues in a draft.',
  ramp: 'Minutes to build up to full concurrency after a restart. Set 0 to start all jobs immediately.',
  loop: 'Choose whether the model sends one code file per reply or several versions to compile and compare.',
  cpu_preflight: 'On a close source, try other ways to write the same C++ (the C++ repo\'s reword.py): up to 60 ' +
    'compiles before the first model reply and 60 after the last. On by default; needs the Docker sandbox. ' +
    'Uses no model calls and does not reduce the compile budget.',
  stack_search: 'When the model gives up on a function, try thousands of small code changes on its best version, using ' +
    'only this PC. No model calls. Quick finds about 7 in 10 of what Standard finds, for a third of the work. Thorough ' +
    'runs Standard twice, in another order. The CPU share is set under You and your files.',
  register_search: 'After a miss where only saved registers (r14 to r31) are swapped, search again in a way that ' +
    'follows how the compiler picks registers. No model calls; at most four minutes, on the CPU share set under You ' +
    'and your files and at least two cores. Windows only, and not in the Docker sandbox.',
  cli_session: 'Keep one Claude chat open per function instead of sending the whole conversation again for every reply. ' +
    'Claude sees the same messages, and most of them are billed as cached input. Claude Code saves each chat on this PC ' +
    'while the function runs; Fleet deletes it afterwards.',
  runs: 'Maximum code variants compiled per function. Leave blank to use a budget based on the function size.',
  early_stop: 'Release a function below 80% matched after this many tries without improvement. Leave blank to disable.',
  share_near: 'Include the best code from qualifying misses in the PR so others can build on it.',
  near_priority: 'Order new claims by shared near misses: put functions with a near miss first, leave them in the ' +
    'normal order, or put functions without a near miss first.',
  near_pct: 'Minimum percentage of matching instructions needed to share a near miss.',
  stream: 'Receive replies in chunks to avoid timeouts on long requests.',
  usd_per_hour: 'Pause work when the provider reports this spend over the past hour for the entire account. Set 0 for no limit.',
  max_tokens: 'Limit the length of one model reply. Set 0 to let the provider choose the limit.',
  close: 'Retry functions within this many instructions of an exact match. Clear the field to retry every miss.',
  close_pct: 'Also retry functions that reach this match percentage even if they miss more instructions. Set 0 to ignore.',
  group: 'Maximum number of close misses to work on in the same conversation.',
  turns: 'Maximum replies per conversation. The helper also stops after four replies without progress.',
  keep: 'Pause this helper when the remaining five-hour quota reaches this percentage.',
  keep_week: 'Pause this helper when the remaining weekly quota reaches this percentage.',
  keep_month: 'Pause this helper when the remaining monthly quota reaches this percentage.',
};

function field(key: TextField | SwitchField | 'connect', label: string, control: string): string {
  return `<label class="f"><span>${label}${help(hints[key])}</span>${control}<small class="defaultHint"></small></label>`;
}

function fieldHtml(agent: AgentSettings, key: TextField, label: string, attributes = ''): string {
  return field(key, label, `<input aria-label="${label}" data-k="${key}" value="${escapeHtml(agent[key] ?? '')}" ` +
    `${attributes} spellcheck="false">`);
}

function switchHtml(agent: AgentSettings, key: SwitchField, label: string): string {
  return field(key, label, `<input aria-label="${label}" type="checkbox" class="switch" data-k="${key}" ` +
    `${agent[key] === true ? 'checked' : ''}>`);
}

function choiceHtml(agent: AgentSettings, key: TextField | 'connect', label: string, choices: [string, string][]): string {
  const now = String(agent[key] ?? '');
  const options = choices.map(([value, name]) =>
    `<option value="${escapeHtml(value)}" ${now === value ? 'selected' : ''}>${escapeHtml(name)}</option>`).join('');
  return field(key, label, `<select aria-label="${label}" data-k="${key}">${options}</select>`);
}

/** The Model box: a drop-down when the agent's provider lists its models (the CLI's default, and an id saved before, kept as
 *  choices), else a text box. */
export function harnessProfileHtml(agent: AgentSettings): string {
  return choiceHtml({ ...agent, harness_profile: shownProfile(agent) }, 'harness_profile', 'Harness profile',
    [['standard', 'Standard'], ['standard-rust', 'Standard (rust retrieval)'],
      ['frontier', 'Extended context (alpha)'], ['frontier-rust', 'Extended context + rust retrieval (alpha)'],
      ['combined-beta', 'Combined matching (beta)']]);
}

function modelHtml(agent: AgentSettings, preset: Preset | undefined): string {
  if (!preset?.models || agent.connect !== preset.connect) {
    return fieldHtml(agent, 'api_model', 'Model ID');
  }
  const id = agent.api_model ?? '';
  const custom = !!id && !preset.models.some(([value]) => id === value);
  const choice = choiceHtml(custom ? { ...agent, api_model: '__custom__' } : agent, 'api_model', 'Model',
    [['', 'CLI default'], ...preset.models, ['__custom__', 'Custom model ID...']]);
  return `<div class="modelChoice">${choice}<input data-custom-model data-k="api_model" aria-label="Custom model ID" ` +
    `placeholder="Model ID" spellcheck="false" value="${custom ? escapeHtml(id) : ''}" ${custom ? '' : 'hidden'}></div>`;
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
  const quota = ['claude-cli', 'codex-cli', 'agy-cli', 'opencode-cli'].includes(agent.connect);   // subscription CLIs
  return [
    fieldHtml(agent, 'close', 'Max missed instructions', 'type="number" min="1" max="50"'),
    !close ? '' : fieldHtml(agent, 'close_pct', 'Or matched at least (%)', 'type="number" min="0" max="99"'),
    !close ? '' : fieldHtml(agent, 'group', 'Functions per conversation', 'type="number" min="1" max="10"'),
    !close ? '' : fieldHtml(agent, 'turns', 'Reply limit', 'type="number" min="1" max="30"'),
    !close || !quota ? '' : fieldHtml(agent, 'keep', '5-hour reserve (%)', 'type="number" min="0" max="95"'),
    !close || !quota ? '' : fieldHtml(agent, 'keep_week', 'Weekly reserve (%)', 'type="number" min="0" max="95"'),
    !close || agent.connect !== 'opencode-cli' ? '' : fieldHtml(agent, 'keep_month', 'Monthly reserve (%)', 'type="number" min="0" max="95"'),
  ].join('');
}

function claimerFields(agent: AgentSettings, cli: boolean): string {
  return [
    !cli && agent.adaptive ? '' : fieldHtml(agent, 'jobs', cli ? 'Parallel functions' : 'Parallel jobs per key',
      'type="number" min="1" max="16"'),
    cli ? '' : switchHtml(agent, 'adaptive', 'Auto-adjust jobs'),
    switchHtml(agent, 'rolling', 'Rolling claims'),
    agent.rolling ? '' : fieldHtml(agent, 'batch', 'Functions per claim', 'type="number" min="1" max="200"'),
    choiceHtml(agent, 'near_priority', 'Near-miss priority', [
      ['near', 'Near misses first'], ['normal', 'No preference'], ['no_near', 'Functions without a near miss first'],
    ]),
    fieldHtml(agent, 'pr_rows', 'Matches per PR', 'type="number" min="1" max="200"'),
    fieldHtml(agent, 'ramp', 'Ramp-up (minutes)', 'type="number" min="0" max="60"'),
  ].join('');
}

function runSettings(agent: AgentSettings, preset: Preset | undefined, cli: boolean): string {
  const helper = Boolean(agent.helps);
  const loop = !helper || !agent.close;
  const variants = loop && agent.loop === 'search';
  const fields = [
    helper ? helperFields(agent) : claimerFields(agent, cli),
    loop ? choiceHtml(agent, 'loop', 'Search mode', [['', 'One file per reply'], ['search', 'Multiple variants per reply']]) : '',
    loop ? switchHtml(agent, 'cpu_preflight', 'Reword close misses') : '',
    loop ? choiceHtml({ ...agent, stack_search: agent.stack_search || 'standard' }, 'stack_search', 'Deep search on misses', [
      ['off', 'Off'], ['quick', 'Quick (1,000 compiles)'], ['standard', 'Standard (3,000 compiles)'],
      ['thorough', 'Thorough (Standard twice, other order)'],
    ]) : '',
    loop ? switchHtml(agent, 'register_search', 'Register search on misses') : '',
    agent.connect === 'claude-cli' && loop ? switchHtml(agent, 'cli_session', 'One chat per function (beta)') : '',
    variants ? fieldHtml(agent, 'runs', 'Compile limit per function', 'type="number" min="1" max="1000"') : '',
    variants && !helper ? fieldHtml(agent, 'early_stop', 'Stop after stalled tries', 'type="number" min="0" max="1000"') : '',
    helper ? '' : switchHtml(agent, 'share_near', 'Share near misses'),
    helper || !agent.share_near ? '' : fieldHtml(agent, 'near_pct', 'Minimum match (%)', 'type="number" min="1" max="100"'),
    cli ? '' : switchHtml(agent, 'stream', 'Stream replies'),
    !cli && (agent.metered || preset?.usage_url)
      ? fieldHtml(agent, 'usd_per_hour', 'Hourly spend limit ($)', 'type="number" min="0" step="any"') : '',
    cli ? '' : fieldHtml(agent, 'max_tokens', 'Reply token limit', 'type="number" min="0"'),
  ].join('');
  return '<details class="runOptions"><summary>Run settings' +
    `<small>${helper ? 'Helper' : agent.rolling ? 'Rolling' : 'Standard'}</small>` +
    '<span class="runStatus" aria-live="polite"></span></summary>' +
    `<div class="fields">${fields}</div></details>`;
}

/** How the agent signs in when it takes no key: said instead of the key boxes. */
function noKeyText(agent: AgentSettings, cli: boolean): string {
  if (cli) {
    const login = agent.connect === 'opencode-cli' ? 'Uses OpenCode with tools restricted.' :
      agent.connect === 'claude-cli' ? 'Agents on the same Claude account share its login.' :
        'Models on this CLI share one login.';
    const each = agent.connect === 'claude-cli' ? 'account' : 'CLI';
    return login + ` The fleet sends one request at a time per ${each}.` +
      ' After a sign-in pause, resolve it in the CLI and press Test.';
  }
  return 'Uses your AWS login.';
}

/** The agent's keys (saved or empty, each with its Remove), and the box to add one. Never a key itself. */
function keysHtml(agent: AgentSettings): string {
  const chips = (agent.keys ?? []).map((key, n) =>
    `<span class="chip ${key.set ? 'hi' : 'lo'}">key ${n + 1} ${key.set ? 'saved' : 'empty'}` +
    `<button class="x" data-drop="${escapeHtml(key.name)}" title="Remove key ${n + 1}" aria-label="Remove key ${n + 1}">✕</button>` +
    '</span>').join('');
  return `<span class="keyLabel">API keys${help('Each key adds a worker. Keys stay on this computer and cannot be displayed again.')}</span>` +
    `<div class="key-chips">${chips || '<span class="chip lo">no key yet</span>'}</div>\n` +
    '<div class="keyrow"><input type="password" class="newkey" placeholder="Paste an API key" autocomplete="off" ' +
    `aria-label="New API key for ${escapeHtml(agent.name)}"><button data-act="key">Add key</button></div>`;
}

function moreModels(agent: AgentSettings, preset?: Preset): string {
  if (!preset?.models) return '';
  const buttons = preset.models.filter(([id]) => id !== agent.api_model).map(([id, label]) =>
    `<button type="button" data-preset="${escapeHtml(agent.connect)}" data-model="${escapeHtml(id)}" ` +
    `data-alias="${escapeHtml(agent.claude_alias ?? '')}">${escapeHtml(label)}</button>`).join('');
  if (!buttons) return '';
  return '<details class="addModel"><summary>Add another model on this login</summary>' +
    '<p>Each model gets its own sizes and routes. Choose None for routed work only.</p>' +
    `<div>${buttons}</div></details>`;
}

/** One agent's card: its head, its fields, run settings, its keys, and its buttons. `index`: its place in settings. */
function agentFormHtml(agent: AgentSettings, index: number, view: SettingsView): string {
  const preset = providerPreset(agent, view);
  const cli = agent.connect.endsWith('-cli');
  const noKey = cli || (preset?.connect === agent.connect && preset.nokey === true);
  // the agents a helper can help: those that claim, and the one it helps now even if that one is gone
  const claimers = view.settings.agents.filter(other => other.name && other.name !== agent.name && !other.helps)
    .map(other => other.name);
  if (agent.helps && !claimers.includes(agent.helps)) claimers.push(agent.helps);
  // Codex maps max to xhigh. Antigravity also supports none.
  const levels = agent.connect === 'agy-cli' ? ['', 'none', 'low', 'medium', 'high', 'xhigh', 'max'] :
    agent.connect === 'claude-cli' ? ['', 'low', 'medium', 'high', 'xhigh', 'max'] : ['', 'low', 'medium', 'high', 'max'];
  const effortChoices: [string, string][] = levels.map(level => [level, level || 'Default']);
  const effort = cli && agent.connect === 'opencode-cli' ? '' :
    choiceHtml(agent, 'effort', 'Reasoning effort', effortChoices);
  const cliPreset = cli ? view.presets[agent.connect] : undefined;
  const suggested = suggestedSizes(cliPreset, agent.api_model);
  const helpsChoices: [string, string][] = claimers.map(name => [name, `Helps ${name}`]);
  const running = view.running.includes(agent.name);

  const head = `<div class="a-head">${logoHtml(preset)}\n` +
    `<div><div class="a-name">${escapeHtml(agent.name || 'new agent')}</div>` +
    `<div class="a-model">${escapeHtml(agent.api_model || preset?.label || 'Custom')}</div></div>\n` +
    `${agentPill(agent, view.running)}\n` + help(hints.enabled + ' Enabled by default.') +
    `<input type="checkbox" class="switch" data-k="enabled" ${agent.enabled === false ? '' : 'checked'} title="Enabled" ` +
    `aria-label="${escapeHtml(agent.name)} enabled"></div>`;
  const fields = [
    fieldHtml(agent, 'name', 'Agent name', 'maxlength="16"'),
    choiceHtml(agent, 'connect', 'Connection', Object.entries(CONNECT_NAMES)),
    cli ? '' : fieldHtml(agent, 'base_url', 'API base URL', ''),
    agent.connect === 'claude-cli'
      ? fieldHtml(agent, 'claude_alias', 'Claude account', 'placeholder="claude" maxlength="260"') : '',
    modelHtml(agent, cliPreset ?? preset), effort,
    agent.connect === 'litellm' ? fieldHtml(agent, 'litellm_model', 'LiteLLM model') : '',
    agent.model ? fieldHtml(agent, 'model', 'Display name') : '',
    harnessProfileHtml(agent),
    claimers.length ? choiceHtml(agent, 'helps', 'Role', [['', 'Claim or receive work'], ...helpsChoices]) : '',
  ].join('\n');
  const min = Number(agent.min_bytes || 1);
  const max = Number(agent.max_bytes || 256);
  const selected = agent.size_bands ?? Object.entries(view.bands)
    .filter(([, [lo, hi]]) => lo <= max && (hi === null || hi >= min)).map(([id]) => id);
  const targets = view.settings.agents.filter(a => a.enabled !== false && !a.helps && a.name).map(a => a.name);
  const routing = agent.helps ? '' : routingHtml(agent.name, view.bands, {
    size_bands: selected, routes: agent.routes ?? {}, min_bytes: min, max_bytes: max,
  }, targets, false, Object.fromEntries(view.settings.agents.map(a => [a.name, a.api_model])), suggested);
  const signIn = noKey ? `<span class="small muted">${noKeyText(agent, cli)}</span>` : keysHtml(agent);
  const buttons = [
    '<button data-act="test" title="One tiny request through the same code the fleet uses">Test</button>',
    `<button data-act="dryrun" ${agent.helps ? 'hidden' : ''} title="nextbatch picks rows for this agent and posts nothing">` +
      'Dry-run claim</button>',
    `<button data-act="restart" ${running ? '' : 'hidden'}>Restart</button>`,
    '<button data-act="remove" class="quiet">Remove</button>',
  ].join('\n');
  return `<div id="edit/${escapeHtml(agent.name)}" class="agent agent-form${agent.enabled === false ? ' offline' : ''}" data-i="${index}" ` +
    `data-name="${escapeHtml(agent.name)}">\n` +
    `${head}\n` +
    `<div class="fields">\n${fields}\n</div>\n` +
    moreModels(agent, cliPreset) + routing +
    runSettings({ share_near: initialFields(agent.connect, preset).share_near,
                  near_priority: initialFields(agent.connect, preset).near_priority, ...agent }, preset, cli) +
    `<div class="row">${signIn}</div>\n` +
    `<div class="a-foot">${buttons}</div>\n` +
    `<div class="joblog" data-log="${escapeHtml(agent.name)}"></div></div>`;
}

/** The "Add an agent" tile: one button per provider preset. */
function addTileHtml(view: SettingsView): string {
  const providers = Object.entries(view.presets).map(([key, preset]) =>
    `<button class="prov" data-preset="${escapeHtml(key)}">${logoHtml(preset)}<span>${escapeHtml(preset.label)}</span></button>`)
    .join('');
  return '<div class="add-agent" id="addAgent"><h3>Add an agent</h3>' +
    '<p class="muted small">Pick what you have. Each API key runs as its own worker.</p>' +
    `<div class="providers">${providers}</div></div>`;
}

function providerPreset(agent: AgentSettings, view: SettingsView): Preset | undefined {
  const preset = view.presets[agent.preset ?? ''];
  return preset?.connect === agent.connect ? preset : view.presets[agent.connect];
}

function updateRunStatus(form: HTMLElement): void {
  const changed = Array.from(form.querySelectorAll<HTMLInputElement | HTMLSelectElement>('.runOptions [data-k]'))
    .some(box => !matchesDefault(box.dataset.k!, box instanceof HTMLInputElement && box.type === 'checkbox'
      ? box.checked : box.value, box.dataset.default!));
  const status = query('.runStatus', HTMLElement, form);
  status.textContent = changed ? 'Customized' : 'Default';
  status.classList.toggle('customized', changed);
}

function describeFields(form: HTMLElement, agent: AgentSettings, view: SettingsView): void {
  const defaults = fieldDefaults(agent, providerPreset(agent, view));
  for (const label of queryAll('.f', HTMLLabelElement, form)) {
    const box = query('[data-k]', HTMLElement, label);
    const key = box.dataset.k as keyof AgentSettings;
    const value = defaults[key];
    box.dataset.default = String(value ?? '');
    const option = box instanceof HTMLSelectElement
      ? Array.from(box.options).find(item => item.value === box.dataset.default)?.textContent : undefined;
    const prefix = key === 'api_model' && agent.connect.endsWith('-cli') ? 'Preset default' : 'Default';
    query('.defaultHint', HTMLElement, label).textContent =
      prefix + ' \u00b7 ' + defaultLabel(agent, key, value, option ?? undefined);
  }
  const registers = form.querySelector<HTMLInputElement>('[data-k="register_search"]');
  if (registers && view.registers_off) {   // (its saved choice stays: a disabled box keeps its tick)
    registers.disabled = true;
    query('.defaultHint', HTMLElement, registers.closest<HTMLElement>('.f')!).textContent = view.registers_off;
  }
  updateRunStatus(form);
  query('.runOptions', HTMLElement, form).addEventListener('input', () => updateRunStatus(form));
}

/** Draws every agent's card, and the "Add an agent" tile after them. */
export function drawAgentForms(view: SettingsView): void {
  const root = byId('agents', HTMLElement);
  const open = queryAll('.agent-form details[open]', HTMLDetailsElement, root)
    .map(box => [box.closest('.agent-form')?.querySelector<HTMLInputElement>('[data-k="name"]')?.value.trim(), box.className]);
  root.innerHTML = view.settings.agents.map((agent, index) => agentFormHtml(agent, index, view)).join('') + addTileHtml(view);
  for (const box of queryAll('.agent-form details', HTMLDetailsElement, root)) {
    if (open.some(([name, kind]) => name === box.closest('.agent-form')?.getAttribute('data-name') && kind === box.className)) {
      box.open = true;
    }
  }
  for (const form of queryAll('.agent-form', HTMLElement, root)) {
    describeFields(form, view.settings.agents[Number(form.dataset.i)]!, view);
    const profile = query('select[data-k="harness_profile"]', HTMLSelectElement, form);
    profile.dataset.chosen = profile.value;
    profile.addEventListener('input', event => chooseProfile(event, profile, question => confirm(question)));
  }
  setUpEditors(root);
}

/** One agent as its card says now: what was saved, with every field of the card on top. */
function readAgent(form: HTMLElement, saved: AgentSettings): AgentSettings {
  const agent: AgentSettings = { ...saved };
  for (const box of queryAll('[data-k]', HTMLElement, form)) {
    if (box.hidden || (box instanceof HTMLSelectElement && box.value === '__custom__')) continue;
    const key = box.dataset.k;
    if (box instanceof HTMLInputElement && box.type === 'checkbox') {
      if (isSwitchField(key)) agent[key] = box.checked;
    } else if (box instanceof HTMLInputElement || box instanceof HTMLSelectElement) {
      const value = box.value.trim() || (key === 'jobs' || key === 'batch' ? box.dataset.default ?? '' : '');
      if (key === 'connect' && isConnect(value)) agent.connect = value;
      else if (isTextField(key)) agent[key] = value;
    }
  }
  const editor = form.querySelector<HTMLElement>('.routeEditor[data-edited]');
  if (editor) {
    Object.assign(agent, readRouting(editor));
    delete agent.followModel;
    delete agent.max_bytes;
    delete agent.min_bytes;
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
  settings.record_fixes = byId('record_fixes', HTMLInputElement).checked;
  settings.browser = byId('browser', HTMLSelectElement).value;
  settings.stack_cpu = byId('stack_cpu', HTMLSelectElement).value;
  settings.update_channel = byId('update-channel', HTMLSelectElement).value === 'beta' ? 'beta' : 'stable';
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
  byId('record_fixes', HTMLInputElement).checked = settings.record_fixes ?? true;
  byId('update-channel', HTMLSelectElement).value = settings.update_channel ?? 'stable';
}

/** The "CPU for deep search" list, each share with the cores it means on this PC. */
export function fillStackCpu(view: SettingsView): void {
  const cores = view.stack_cores ?? {};
  const shares: [string, string][] = [['auto', 'Automatic'], ['25', '25%'], ['50', '50%'], ['75', '75%']];
  const box = byId('stack_cpu', HTMLSelectElement);
  box.innerHTML = shares.map(([value, label]) => {
    const count = cores[value] ? ` (${cores[value]} of ${cores.have} cores)` : '';
    return `<option value="${value}">${label}${count}</option>`;
  }).join('');
  box.value = view.settings.stack_cpu ?? 'auto';
}

/** The "Open pages in" list: the default browser, then each one found on this PC, and the saved one if it is gone. */
export function fillBrowser(view: SettingsView): void {
  const saved = view.settings.browser ?? '';
  const choices = [{ name: '', label: 'Default browser' }, ...(view.browsers ?? [])];
  if (saved && !choices.some(c => c.name === saved)) {
    choices.push({ name: saved, label: saved + ' (not found: the default opens)' });
  }
  const box = byId('browser', HTMLSelectElement);
  box.innerHTML = choices.map(c => `<option value="${escapeHtml(c.name)}">${escapeHtml(c.label)}</option>`).join('');
  box.value = saved;
}

/** Start with the chosen model's suggested sizes. Each entry has its own name and can override every band. */
export function newAgent(presetKey: string, preset: Preset, taken: Set<string>, extraModel?: string,
  alias?: string): AgentSettings {
  const model = extraModel ?? preset.api_model ?? '';
  const initial = suggestedSizes(preset, model);
  const base = baseName(presetKey, model);
  let name = base;
  for (let n = 2; taken.has(name); n++) name = base.slice(0, 16 - String(n).length) + n;
  return {
    name,
    preset: presetKey,
    connect: preset.connect,
    base_url: preset.base_url ?? '',
    api_model: model,
    ...(alias ? { claude_alias: alias } : {}),
    ...(preset.litellm_model === undefined ? {} : { litellm_model: preset.litellm_model }),
    ...(preset.litellm_params === undefined ? {} : { litellm_params: preset.litellm_params }),
    keys: [],
    ...initialFields(preset.connect, preset),
    ...(initial ? { size_bands: initial, followModel: true } : {}),
  };
}
