// What each /api route of the portal answers, as server.py and the Python behind it send it. Each type names the
// function that builds it: change the two together. Times are Unix seconds unless a name says otherwise.

// ---- /api/agents: the Agents page (overnight.snapshot, the fleet's view from night_routes.watch_night) ----

/** What the Agents page's buttons set (overnight.current_policy). */
export interface Policy {
  /** run: claims and works; pause: no new requests; drain: finishes what it holds, then stops; complete: the run ended. */
  mode: 'run' | 'pause' | 'drain' | 'complete';
  muse: boolean;     // Muse may work
  claude: boolean;   // Sonnet may work (and Opus, if `opus` too)
  opus: boolean;
  /** Bumped by every change: a change sent with an older revision is refused, so two pages can't overwrite each other. */
  revision: number;
  /** The tiers new claims may pick from, 1 to 4, ascending; empty: no new claims. */
  tiers: number[];
}

/** A row's place in its batch (night_routes.batch_view). */
export type RowStatus = 'Active' | 'Queued' | 'Handoff' | 'Exact' | 'Miss' | 'Excluded' | 'Released';

/** One function of a batch the fleet holds (night_routes.batch_view). */
export interface BatchRow {
  batch: number;
  addr: string;            // the function's address: 8 hex digits
  size: number;            // its code in bytes; 0 when unknown
  tier: number;            // 1 to 4; 0 when not sorted into one
  why: string;             // why it has its tier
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

/** A batch's progress (night_routes.watch_night's `phases`). */
export interface BatchPhase {
  settled: boolean;         // finished: matches published, misses returned
  started: number | null;
  final: boolean;           // its last rows are being finished
}

/** A solver's best try at a row, as the attempts table keeps it. Empty before the first build. */
export interface AttemptBest {
  score?: string;
  ledger?: string[];   // what the solver was told after each build
  diff?: string[];     // candidate | target lines
}

/** One solver's try at one row: batch, address, solver, replies, builds, its best (overnight._snapshot). */
export type Attempt = [batch: number, addr: string, model: string, turns: number, builds: number, best: AttemptBest];

/** One line of the fleet's activity log: time, batch (0: none), address ('' : none), solver ('' : none), message. */
export type FleetEvent = [time: number, batch: number, addr: string, model: string, message: string];

/** A Claude usage window as last read (overnight.observe); null before the first reading. */
export interface UsageWindow {
  pct: number;            // percent used, 0 to 100
  reset: number | null;   // when it starts again
  at: number;             // when it was read
  source: string;         // what it was read from
}

/** Why a Claude model can't take work now, and until when (0: until something changes); '' when it can. */
export type Gate = [reason: string, until: number];

/** Is a worker alive (overnight.health). */
export interface WorkerHealth {
  state: 'working' | 'ready' | 'slow' | 'failing' | 'dead' | 'blocked' | 'unknown';
  why: string | null;      // what failed or blocks it
  ok: number | null;       // its last good reply
  busy: number;            // rows it works on now
  calls: number;           // requests waiting for an answer
  oldest: number | null;   // when the oldest of those was sent
}

/** The last 12 hours: exact matches, and each solver's replies and builds. */
export interface RecentTotals {
  wins: number;
  counts: [model: string, turns: number, builds: number][];
}

/**
 * /api/agents. The fields the fleet writes (rows to slots) are missing until an agent has run in Overnight mode on
 * this PC; the rest the portal always reads from the fleet's database.
 */
export interface AgentsView {
  now: number;
  heartbeat?: number;   // the fleet's last write: a fleet that wrote in the last 25 s is live
  delayed?: boolean;    // the database was busy: this is the last snapshot read
  rows?: BatchRow[];
  phases?: Record<string, BatchPhase>;   // by batch number
  slots?: number;                         // Muse rows worked on at once
  /** Muse's [replies, builds] at most per row: tiers 1-2, then tiers 3-4. */
  museLimits?: [[number, number], [number, number]];
  note?: string;     // the fleet's own latest status line
  hold?: string[];   // the repos ('cpp', 'rust') whose new tools wait for your OK on the settings page
  policy: Policy;
  plan: string;      // the Claude plan this PC's Claude Code is signed in to
  windows: [fiveHour: UsageWindow | null, week: UsageWindow | null];
  solvers: { sonnet: { gate: Gate }; opus: { gate: Gate } };
  health: Record<string, WorkerHealth>;   // by worker: Muse's keys (muse, muse2 ...), sonnet, opus
  summary: RecentTotals;
  events: FleetEvent[];      // newest first
  attempts: Attempt[];       // newest first
  repo: string;              // the C++ repo, for PR links
}

/** /api/agents/source/<address>: the candidates its solvers saved last, newest first. */
export interface SavedSources {
  sources: { model: string; source: string; at: number }[];
}

/** /api/agents/confirm: the Claude plan the OK was given for. */
export interface ConfirmAnswer {
  plan: string;
}

// ---- /api/workers: the live worker view (worker_view.view) ----

/** What a worker does with a row now (worker_view.fold, batch_rows). */
export type WorkerPhase = '' | 'ask' | 'reply' | 'failed' | 'line' | 'hold' | 'quiet';

/** One row of an agent's current batch, from its workers' own logs (worker_view.batch_rows). */
export interface WorkerRow {
  addr: string;
  batch: number;
  state: 'running' | 'queued' | 'exact' | 'missed' | 'stopped' | 'released' | 'error';
  // The rest come from the worker's log of its latest try, so a row no worker has touched yet has none of them.
  phase?: WorkerPhase;
  since?: number;                  // when its phase began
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
  // Its batch's own facts (worker_view.batch_rows), and its result once it ends.
  bytes?: number;
  agent?: string;
  worker?: string | null;
  last?: number;                   // when its worker last logged
  best?: [equal: number, total: number];
  secs?: number | null;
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
  name: string;
  model: string | null;
  up: boolean;
  activity: string[] | null;   // its latest status lines, newest first
  batch?: number;
  loop?: string;               // 'search': several variants per reply; 'rounds': one file per reply
  slots?: number;
  pace?: KeyPace[] | null;
  spending?: Spending | null;
  provider?: ProviderStats;
}

/** /api/workers. */
export interface WorkersView {
  now: number;
  agents: AgentNow[];
  rows: WorkerRow[];
  machine: { cpu: number | null; free: number; total: number } | null;   // CPU %, free and total RAM in GB
  span: number;   // seconds ProviderStats covers
}

// ---- /api/state: what the portal's collectors read (page_state.LATEST) ----

/** Who holds the unmatched functions of a size (holders.py's kinds). */
export type HolderKind = 'yours' | 'open' | 'handout' | 'claimed' | 'network' | 'pr' | 'not_out';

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

/** /api/state. Each collector's part is missing until it has read once. */
export interface PortalState {
  now: number;
  at: Record<string, number>;    // when each collector last read
  err: Record<string, string>;   // each collector's last failure, while it fails
  sizes?: SizeRow[];
  mycpp?: { fns: number; bytes: number };          // your functions on C++ main (standing.my_cpp_code)
  batches?: Record<string, { repo: string; done: DoneBatch[]; near: NearMiss[] }>;   // by agent
  prs?: Record<string, { repo: string; prs: PrRow[] }>;   // by repo: 'cpp', 'rust'
}

// ---- /api/settings: the settings page (settings_api.settings_view) ----

/** How an agent reaches its model. */
export type Connect = 'direct' | 'litellm' | 'claude-cli' | 'codex-cli' | 'opencode-cli' | 'agy-cli';

/**
 * One agent of settings.json. The number fields hold numbers as saved, and the text typed into their boxes after the
 * page reads its form (settings_api turns that text back into numbers).
 */
export interface AgentSettings {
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
  effort?: string;
  share_near?: boolean;
  overnight?: boolean;
  stream?: boolean;
  adaptive?: boolean;
  rolling?: boolean;
  close?: number | string;
  close_pct?: number | string;
  group?: number | string;
  turns?: number | string;
  keep?: number | string;
  keep_week?: number | string;
  runs?: number | string;
  early_stop?: number | string;
  near_pct?: number | string;
  usd_per_hour?: number | string;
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
 * own because it takes seconds the first time, and the answer of /api/acl-ok and /api/hide.
 */
export interface AclView {
  open: [path: string, who: string[]][];   // what others may change, and who
  ok: boolean;                              // you OK'd running anyway
  home: string;                             // your profile folder, where the fix moves the app
  policy: Record<string, string>;           // a CLI's machine-wide settings that block it: why, then the fix
  keys: Record<string, string>;             // each box's key: what Hide hides is the box as it says now
  hidden: string[];                         // the boxes you hid
  fix?: string[];                           // Fix it for me (/api/acl-fix): its plan in words, or what it did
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
  settings: Settings;
  presets: Record<string, Preset>;
  me: string | null;      // the GitHub account gh is signed in to
  push: string | null;    // where batch branches go: '' the C++ repo, else your fork; null: unknown
  jobs: Record<string, Job>;   // check, setup, test:<agent>, dryrun:<agent>
  running: string[];      // the agents whose fleet runs
  wait: Record<string, MapAsk>;
  tools: Partial<Record<'cpp' | 'rust', ToolsChange>>;
  map: MapState;
}

/** What /api/fleet and /api/settings' fleet buttons answer: the view, and what the command printed. */
export interface FleetAnswer extends SettingsView {
  output: string;
}
