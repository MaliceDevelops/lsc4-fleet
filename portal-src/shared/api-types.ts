// What each /api route of the portal answers, as server.py and the Python behind it send it. Each type names the
// function that builds it: change the two together. Times are Unix seconds unless a name says otherwise.

/** The exact rows from the progress table, keyed by a stable size range in settings. */
export type Bands = Record<string, [min: number, max: number | null, label: string]>;
export interface Route { first?: string; miss?: string }
export interface Routing {
  size_bands: string[];
  routes: Record<string, Route>;
  min_bytes?: number | null;
  max_bytes?: number | null;
}

export type RowStatus = 'Active' | 'Queued' | 'Handoff' | 'Retry' | 'Stopped'
  | 'Exact' | 'Miss' | 'Excluded' | 'Released';

/** One function of a batch the fleet holds. */
export interface BatchRow {
  workerRow: WorkerRow;    // keep the original log counters, including missing values
  agent: string;
  started?: number | null;
  sampledAt?: number;
  draft?: boolean;
  settled?: boolean;
  final?: boolean;
  batch: number;
  addr: string;            // the function's address: 8 hex digits
  size: number;            // its code in bytes; 0 when unknown
  why: string;
  status: RowStatus;
  model: string;           // the worker on it now, or the solver of its best candidate ('' when none)
  score: string;           // its best: "equal words/target words"; '' when none yet
  runs: number;            // candidates compiled
  turns: number;           // model requests
  seconds: number | null;  // work time so far, every visit together; null when never timed
  pushed: boolean;         // its match is on the batch's branch
  pr: number | null;       // the batch's PR
  path: string[];          // the solvers it went through, in order
  diff: string[];          // the first lines of its best candidate's differences from the game's code
}

/** One line of the fleet's activity log: time, batch (0: none), address ('' : none), solver ('' : none), message. */
export type FleetEvent = [time: number, batch: number, addr: string, model: string, message: string];

/** /api/agents/source/<address>: the candidates its solvers saved last, newest first. */
export interface SavedSources {
  sources: { model: string; source: string; at: number }[];
}

// ---- /api/workers: the live worker view (worker_view.view) ----

/** What a worker does with a row now (worker_view.fold, batch_rows). */
export type WorkerPhase = '' | 'ask' | 'reply' | 'failed' | 'line' | 'hold' | 'quiet';

/** One row of an agent's current batch, from its workers' own logs (worker_view.batch_rows). */
export interface WorkerRow {
  issue?: string | number | null;
  agent: string;
  bytes: number;
  route?: Route;
  path?: string[];
  started?: number | null;
  worker?: string | null;
  actor?: string | null;
  pr?: number | null;
  best?: [number, number] | null;
  secs?: number | null;
  pushed: boolean;
  draft: boolean;
  settled: boolean;
  final: boolean;
  returned: boolean;
  addr: string;
  batch: number;
  state: 'running' | 'queued' | 'handoff' | 'exact' | 'missed' | 'stopped' | 'released' | 'error';
  // The rest come from the worker's log of its latest try, so a row no worker has touched yet has none of them.
  phase?: WorkerPhase;
  since?: number;                  // when its phase began
  last?: number;
  start?: number;                  // when this try began
  failed?: number | null;          // failed calls; null when its worker keeps no call log yet
  why?: string;                    // the last failed call's error
  tok?: [input: number, output: number] | null;
  compiles?: number;
  replies?: number | null;
  restarts?: number;               // fresh conversations
  listings?: number | null;        // different listings shown to the model
  local?: number | null;           // compiler-barrier tries made without the model
  empty?: number;                  // empty replies
}

/** How an agent's model answered over the last `span` seconds (worker_view.provider). */
export interface ProviderStats {
  replies: number;
  rpm: number;                     // replies a minute
  empty: number;
  codes: Record<string, number>;   // failed calls by HTTP code (or 'no answer')
  compiles: number;
  out_tpm: number | null;          // output tokens a minute; null before a reply
  median: number | null;           // seconds a reply takes, typically
  known: boolean;                  // the agent keeps a call log
}

/** One key's adaptive limit (provider.Pace's file). */
export interface KeyPace {
  limit?: number;     // calls at once, at most
  running?: number;   // calls at once, now
}

/** What the agent's account spent in the last hour; only for an agent with a spending limit. */
export interface Spending {
  usd: number;
  limit: number;      // dollars an hour, every key together
  at: number | null;  // when the provider last said; null: never yet
}

/** One agent (worker_view.view). An agent without a batch yet has only name, model, up and activity. */
export interface AgentNow {
  connect?: Connect;
  account?: string;            // an extra Claude account's config folder; '': the usual sign-in
  mode: 'Standard' | 'Rolling';
  rules: Routing;
  suggested?: string[] | null;
  prRows?: number | null;
  name: string;
  model: string | null;
  up: boolean;
  activity: [string, number] | null;   // its latest status lines, newest first
  batch?: number;
  loop?: string;               // 'search': several variants per reply; 'rounds': one file per reply
  slots?: number;
  pace?: KeyPace[] | null;
  spending?: Spending | null;
  provider?: ProviderStats;
}

/** /api/workers. */
export interface WorkersView {
  bands: Bands;
  targets: string[];
  repo: string;
  paused: boolean;
  draining: boolean;
  now: number;
  agents: AgentNow[];
  rows: WorkerRow[];
  machine: { cpu: number | null; free: number; total: number } | null;   // CPU %, free and total RAM in GB
  span: number;   // seconds ProviderStats covers
}

// ---- /api/state: what the portal's collectors read (page_state.LATEST) ----

/** Who holds the unmatched functions of a size (holders.py's kinds). */
export type HolderKind = 'yours' | 'open' | 'handout' | 'claimed' | 'pr'
  | 'network' | 'not_out';   // older portal snapshots only

/** Every function of one size range (standing.by_size). */
export interface SizeRow {
  label: string;
  hi: number | null;   // its largest size in bytes; null for the last, open-ended one
  total: number;
  bytes: number;
  matched: number;
  matched_bytes: number;
  sdk: number;         // not matched, but the SDK or the linker supplies it (sdk_supplied.csv): no C++ to write
  sdk_bytes: number;
  held: Partial<Record<HolderKind, number>> | null;   // null until holders.py has been read
  /** Muse's latest try on each row it tried: how many, how many exact, typical compiles and minutes. */
  muse: { tried: number; exact: number; compiles: number; minutes: number | null } | null;
}

/** One finished batch (batch_views.batch_history). */
export interface DoneBatch {
  num: number;
  pr: number | null;
  rows: number;
  exact: number;
  bytes: number;
  exact_bytes: number;
  released: number;
  started: number | null;   // older batches didn't record it
}

/** A miss of the current batch that got closer than every earlier try of the same row (batch_views.batch_history). */
export interface NearMiss {
  addr: string;
  bytes: number;
  score: string;
  before: string | null;   // the best score before this batch; null: its first try
}

/** One of your PRs (pr_alerts.prs). held: on an open one, the newest comment by someone else since its last commit. */
export interface PrRow {
  number: number;
  title: string;
  state: 'OPEN' | 'MERGED' | 'CLOSED';
  url: string;
  held?: { text: string; url: string } | null;
}

/** The subscription CLIs with usage limits (cli_limits.WINDOWS). */
export type SubscriptionId = 'claude-cli' | 'codex-cli' | 'agy-cli' | 'opencode-cli';
export type UsageWindowId = 'five' | 'week' | 'month';
export type UsageCutoffs = Partial<Record<SubscriptionId, Partial<Record<UsageWindowId, number>>>>;

/** One usage window of a subscription: what is left (percent), when it resets, and the stop cutoff. */
export interface UsageWindow {
  id: UsageWindowId;
  label: string;
  left: number | null;      // remaining percent; null when a reading is unavailable
  resets: number;           // Unix seconds; 0 when unknown
  limited: boolean;         // the provider reported this window as rate-limited
  cutoff: number;           // stop when remaining is at or below this percent (0: only when exhausted)
  stale: boolean;           // the reading predates its reset and says nothing now
}

/** One subscription account as the Agents page shows it (usage_limits.usage). */
export interface SubscriptionUsage {
  id: SubscriptionId;
  name: string;
  plan: string | null;
  src: string;
  at: number;               // Unix seconds of the reading
  windows: UsageWindow[];
  cutoffs: Partial<Record<UsageWindowId, number>>;
  paused: string;           // the CLI's pause message, or ''
  error: string;            // why its usage could not be read, or ''
}

/** /api/state usage: subscription meters and every CLI's saved stop cutoffs. */
export interface UsageState {
  subscriptions: SubscriptionUsage[];
  cutoffs: UsageCutoffs;
}

/** /api/state. Each collector's part is missing until it has read once. */
export interface PortalState {
  now: number;
  at: Record<string, number>;    // when each collector last read
  err: Record<string, string>;   // each collector's last failure, while it fails
  sizes?: SizeRow[];
  mycpp?: { fns: number; bytes: number };          // your functions on C++ main (standing.my_cpp_code)
  batches?: Record<string, { repo: string; done: DoneBatch[]; near: NearMiss[] }>;   // by agent
  prs?: Record<string, { repo: string; prs: PrRow[] }>;   // by repo: 'cpp', 'rust'
  usage?: UsageState;
}

// ---- /api/settings: the settings page (settings_api.settings_view) ----

/** How an agent reaches its model. */
export type Connect = 'direct' | 'litellm' | 'claude-cli' | 'codex-cli' | 'opencode-cli' | 'agy-cli';

/**
 * One agent of settings.json. The number fields hold numbers as saved, and the text typed into their boxes after the
 * page reads its form (settings_api turns that text back into numbers).
 */
export interface AgentSettings {
  followModel?: boolean;  // unsaved cards only, until the first manual routing change
  demoId?: string;   // ties renamed sample agents to their original mock batches
  name: string;
  connect: Connect;
  preset?: string;
  enabled?: boolean;
  keys?: { name: string; set: boolean }[];   // each key's name in keys.json, and whether it holds one: never the key
  base_url?: string;
  api_model?: string;
  litellm_model?: string;
  litellm_params?: Record<string, unknown>;  // passed through to LiteLLM as they are
  model?: string;
  helps?: string;
  loop?: string;
  cpu_preflight?: boolean;
  stack_search?: string;   // 'off' | 'quick' | 'standard' | 'thorough' (stack_search.LEVELS)
  register_search?: boolean;   // stack.py --registers after a miss (default off)
  cli_session?: boolean;
  claude_alias?: string;   // an extra Claude account: its command, or its config folder (claude_accounts.py)
  harness_profile?: string;
  effort?: string;
  share_near?: boolean;
  near_priority?: string;   // 'near' | 'normal' | 'no_near'
  size_bands?: string[];
  routes?: Record<string, Route>;
  min_bytes?: number | string;
  stream?: boolean;
  adaptive?: boolean;
  rolling?: boolean;
  close?: number | string;
  close_pct?: number | string;
  group?: number | string;
  turns?: number | string;
  keep?: number | string;
  keep_week?: number | string;
  keep_month?: number | string;
  runs?: number | string;
  early_stop?: number | string;
  near_pct?: number | string;
  usd_per_hour?: number | string;
  metered?: boolean;   // a saved provider can still report spending after its preset is retired
  max_tokens?: number | string;
  jobs?: number | string;
  ramp?: number | string;
  batch?: number | string;
  pr_rows?: number | string;
  max_bytes?: number | string;
}

/** settings.json, as far as the page reads or sets it (the rest goes back to the server as it came). */
export interface Settings {
  files?: string;   // the one downloads folder Find files looks in (game_files)
  xdk: string;
  image: string;
  cpp_repo: string;
  rust_repo: string;
  portal_port: number | string;
  max_prs: number | string;
  report_to_map: boolean;
  held_popups: boolean;
  record_fixes?: boolean;   // each match leaves a record of what closed it (default on)
  stack_cpu?: string;   // the share of this PC's cores a deep search uses: 'auto' | '25' | '50' | '75'
  browser?: string;   // where start.cmd's window opens a page (browsers.NAMES); '': the default browser
  usage_cutoffs?: UsageCutoffs;
  update_channel?: UpdateChannel;   // what Settings > Update follows (default stable)
  agents: AgentSettings[];
}

/** A provider the "Add an agent" tiles offer (config.PRESETS). */
export interface Preset {
  label: string;
  connect: Connect;
  base_url?: string;
  api_model?: string;
  litellm_model?: string;
  litellm_params?: Record<string, unknown>;
  logo?: string;        // a file name in portal/logos/ (the map board gets the bare name too)
  usage_url?: string;   // where it tells what the account spent: offers a spending limit
  nokey?: boolean;      // signs in another way
  size_defaults?: [match: string, bands: string[]][];
  models?: [string, string][];   // the models it offers, each id and its name: the Model box becomes a drop-down
  defaults?: Partial<AgentSettings>;
}

/** A long job the settings page started (settings_api.job): its log grows while it runs. */
export interface Job {
  running: boolean;
  started: number;
  log: string[];
}

/**
 * Something the LSC4 map asked this PC to do that waits for an OK here (map_commands.shown). The key it is filed under
 * says the kind (settings/warnings.ts askKind), and each kind has some of these fields.
 */
export interface MapAsk {
  value?: string;          // repo, path, port: the value asked for
  label?: string;          // add: the app's name
  connect?: Connect;       // lm, cli: the connection asked for
  route?: string | null;   // lm: the LiteLLM route
  litellm_model?: string;  // lm
  at?: number;             // pair: when the other PC was paired
  fp?: string;             // pair: the other PC's lock
  agent?: string;          // drop, addkey
  key?: string;            // drop: the key's name
  model?: string;          // addkey
  to?: string;             // addkey: the address the key is for
  was?: string;            // model: the model before
  api_model?: string;      // model: the model asked for
  base_url?: string;       // url
}

/** A repo's tools/ (or matches.csv flags) that changed since you OK'd them (board_payload.tools_change). */
export interface ToolsChange {
  repo: string | null;
  tree: string;          // what the OK is for: sent back with it
  since: number;         // when you last OK'd them; 0: never
  commits: [sha: string, date: string, subject: string][];
  odd: [addr: string, flags: string][];                 // rows with flags other than /O1, /O2 or /O2 /GR
  never: [addr: string, flags: string, why: string][];  // rows no OK can pass
  flags_only: boolean;   // only matches.csv's flags changed
}

/**
 * The warning boxes about what other accounts on this PC could change (settings_api.acl_view): /api/acl, read on its
 * own because it takes seconds the first time, and returned by the approval and Hide endpoints.
 */
export interface AclView {
  open: [path: string, who: string[]][];   // what others may change, and who
  programs: [path: string, reasons: string[]][];       // pending program and compiler approvals
  policy_changes: [path: string, reasons: string[]][]; // pending machine-wide CLI settings approvals
  policy: Record<string, string>;           // a CLI's machine-wide settings that block it: why, then the fix
  keys: Record<string, string>;             // each box's key: what Hide hides is the box as it says now
  hidden: string[];                         // the boxes you hid
}

/** This PC's sign-in to the LSC4 map (map_pairing.map_state): never its token. */
export interface MapState {
  login: string | null;
  paired: boolean;
  waiting: boolean;     // paired, but another PC of yours has to OK this one
  out: string | null;   // why it was signed out
  fp: string;           // this PC's lock, as people compare it
}

/** /api/settings, and the answer of every settings POST. */
export interface SettingsView {
  bands: Bands;
  sizes?: SizeRow[];
  settings: Settings;
  presets: Record<string, Preset>;
  me: string | null;      // the GitHub account gh is signed in to
  push: string | null;    // where batch branches go: '' the C++ repo, else your fork; null: unknown
  jobs: Record<string, Job>;   // check, setup, test:<agent>, dryrun:<agent>
  running: string[];      // the agents whose fleet runs
  wait: Record<string, MapAsk>;
  tools: Partial<Record<'cpp' | 'rust', ToolsChange>>;
  stack_cores?: Record<string, number>;   // this PC's cores ('have') and how many each stack_cpu choice uses
  registers_off?: string;   // why a register search can't run on this PC (stack_search.registers_off), or ''
  browsers?: BrowserChoice[];   // the popular browsers found on this PC (browsers.found)
  map: MapState;
}

/** A browser "Open pages in" offers: its settings name and what the list shows. */
export interface BrowserChoice {
  name: string;
  label: string;
}

/** Stable follows the latest GitHub release, Beta follows main. */
export type UpdateChannel = 'stable' | 'beta';

/** /api/update (updater.check): this copy's version against the newest on its channel. */
export interface UpdateView {
  channel: UpdateChannel;
  current: string | null;   // the commit this copy runs; null: unknown (unpacked from a zip, never updated here)
  tag: string | null;       // the release tag this copy runs, if any
  git: boolean;             // a git clone: Update now updates with git
  // the latest release (stable) or main's newest commit (beta); missing when there is none or GitHub couldn't be asked
  newest?: { sha: string; date: string; tag?: string; title?: string; notes?: string };
  note?: string;            // stable with no release yet: what to do instead
  commits: string[];        // the titles of the commits from `current` to `newest`, newest first
  more: number;             // commits past those listed
  error?: string;           // why GitHub couldn't be asked (offline, its hourly limit)
  last: { sha?: string; at?: number; log?: string[] };   // what the last Update now did
}

/** What /api/fleet and /api/settings' fleet buttons answer: the view, and what the command printed. */
export interface FleetAnswer extends SettingsView {
  output: string;
}
