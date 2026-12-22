# Working on the fleet

Several people change this repo at once. These rules keep PRs small and out of each other's way.

## Run the tests

```
python -m unittest discover -s tests
```

That runs every test file in `tests/` and each module's built-in `--selftest` (those moved out of
their module are `tests/<module>_checks.py`). It takes about 3 minutes, needs no GitHub login, keys, XDK or game image, and must pass before
you open a PR. GitHub runs the same command on every PR.

Tests that swap the fleet's functions for stubs do it on the module that has them (`patch.object(claiming, 'claim_rows',
...)`, or `fleetparts.swap(claim_rows=...)`, which finds it): a stub set on `fleet` would change nothing.

One file: `python -I tests/test_portal.py`.

## A change, start to finish

1. Branch from `main`. One feature or fix per branch.
2. New logic gets a test in `tests/` that fails without your change.
3. Run the tests. Open a PR to `main` with what changed and why.
4. Never commit `settings.json`, `keys.json`, `state/` or anything with a key, token, email address or a path of your PC.

## Don't edit a running fleet

The fleet imports modules while it runs. Stop it before updating so a process uses one version throughout.
Run `python -I fleet.py --stop`, pull, `python -I fleet.py --up`.

## Writing code here

- Comments say *why* the code is the way it is. What changed when, and who asked, goes in the commit message.
- Lines you write or change stay under 120 characters, one statement per line. Don't rewrap or reformat lines you
  aren't changing: it puts everyone's open PRs in conflict. No line goes over 160 (`tests/test_line_length.py`).
- Names say what a thing is: `state_dir`, not `T`.

## The portal's scripts

The portal's pages run TypeScript from `portal-src/`, compiled to `portal/js/`, which isn't in the repo: `start.cmd`
builds it with Node.js when a `.ts` file changed, and the portal serves no script while the build is older than its
source. While you work on one, in `portal-src/`: `npm ci` once, then `npm run build` after each change (or `npx tsc
-p . --watch`), and reload the page. Commit only the `.ts`. GitHub fails a PR with a type error.

The types are strict (`portal-src/tsconfig.json`): no `any`, no `@ts-` comments, and no casts of page elements. Look
an element up with `dom.ts`'s `byId` or `query`, which check its type. What the portal's API answers is typed once,
in `shared/api-types.ts`, next to the Python function that builds it: change both together.

| Folder | What it holds |
|---|---|
| `shared/` | What both pages use: the API's types, calls to the portal (`portal-api.ts`), the page helpers (`dom.ts`, `text.ts`), the tier switches |
| `agents/` | The Agents page, one part of it per file; `main.ts` draws the header and runs the timers |
| `settings/` | The settings page: the agent cards, the warning boxes, the map sign-in, the fleet card; `main.ts` saves and runs the jobs |

## Where things are

The fleet, `lsc4fleet/`, one job per file, in six folders. Each names another's things in full (`common.LOCK`,
`claiming.claim_rows`).

### `core/`: what every part uses

| File | What it does |
|---|---|
| `common.py` | What every part shares: settings, the agents and their batches, the lock, the log, git and gh |
| `function_sizes.py` | The ten size ranges and the rules that determine claims and routing |
| `config.py` | Settings, keys, workers, GitHub sign-in and the fleet's clones, the setup check |
| `runner.py` | Running programs with a time limit on the whole process tree; `match.py`'s compiles |
| `pinning.py` | Which programs the fleet runs: found once, recorded by path and hash, checked before every use |
| `acls.py` | Who besides you may change the folders the fleet runs from or keeps secrets in |
| `browsers.py` | The browser start.cmd's window opens a page in (Settings: Open pages in), else the default one |
| `source_rules.py` | What a reply's C++ may hold before it is compiled or committed |

### `matching/`: one function, from the prompt to the verdict

| File | What it does |
|---|---|
| `harness.py` | Matching one row: the model writes C++, `tools/match.py` compiles it, the verdict goes back |
| `model_calls.py`, `cli_agents.py` | Asking the model: over HTTP, or through the Codex, OpenCode and Antigravity CLIs |
| `claude_accounts.py` | Extra Claude accounts: from an agent's `claude_alias` to the config folder its CLI runs with |
| `claude_usage.py` | Claude's 5-hour and weekly use, from Claude Code's own `/usage` |
| `provider.py` | What some model providers need beyond one plain request |
| `litellm_proxies.py` | The LiteLLM proxies some workers need, in a venv of their own |
| `compile_compare.py`, `harness_feedback.py` | A compile's verdict, what lines up with the game, and the feedback the model gets |
| `siblings.py` | Find a matched example sharing a long instruction sequence anywhere in the batch index |
| `seeds.py` | Starting a row from earlier work: a kept best source or a shared near miss |
| `row_commit.py` | An exact row into the worktree, in one commit |
| `search.py` | The other way to match a row (an agent's `loop: search`): several compiles out of each reply |
| `stack_search.py` | The last try at a miss: the C++ repo's `tools/stack.py`, without a model |
| `helper.py` | Close-miss helpers: a strong model takes the rows another agent came close on |
| `sandbox.py` | Compiles inside a Docker container (the `sandbox` setting) |

### `batches/`: a batch from claim to merged PR

| File | What it does |
|---|---|
| `claiming.py` | How many rows to claim, the picker, and the batch a claim becomes |
| `rolling_claims.py` | The `rolling` setting: PRs open with the rows done so far |
| `checks.py` | The full check of main (`match.py --all`) a PR's base must pass |
| `commits.py` | A batch's commits, main merged into its branch, a moved branch taken over |
| `pull_requests.py` | A batch's PR from opening to merged |
| `pr_text.py` | The title and text of a PR |
| `releases.py` | Rows handed back on the claim issue |
| `idle_release.py` | Claims left 48 hours, released when the app is next opened |
| `near_share.py` | Near misses shared in a PR's `near-misses/` |
| `holds.py` | When the fleet waits for an OK (tools/ or the compiler changed on main) |
| `tools_hold.py` | The team's `tools/` on main, run only once this PC has OK'd that exact tree |
| `holders.py` | Who holds each unmatched function: you, a claim, an open PR |

### `fleet/`: the processes

| File | What it does |
|---|---|
| `fleet.py` | The command line, each agent's workers and the minute-by-minute loop (`tick`) |
| `lifecycle.py` | Starting, stopping and watching the processes: `--up`, `--stop`, `--status`, `--portal` |
| `routing.py` | First tries, retries, worker limits and recovery for routed work |

### `portal/`: the portal's server

| File | What it does |
|---|---|
| `server.py` | The portal on 127.0.0.1: its pass, its routes, and `main`, which starts the collectors |
| `page_state.py` | What the portal's parts share: the state `/api/state` returns, the collector threads, `run` |
| `sessions.py` | The agents at work on this PC: harness workers, Codex and Claude Code sessions (the `agents` collector) |
| `batch_views.py` | The fleet's batches as the pages show them: timeline, the last batches, closest misses |
| `standing.py` | What is matched so far: your functions on C++ main, every function by size |
| `pr_alerts.py` | The fleet's PRs on both repos, and a desktop alert when one is merged, closed or held |
| `usage_limits.py` | Subscription usage meters (Claude, Codex, Antigravity, OpenCode), the AWS plan, Muse's tokens and price |
| `settings_api.py` | The settings page's API: settings and keys saved, OKs, the long jobs, starting or stopping the fleet |
| `demo.py` | Sample data for both claim modes and work routing on `agents.html?demo` |
| `worker_view.py` | `/api/workers`: every row of each agent's current batch, live (the Agents page, the map board) |
| `updater.py` | Settings > Update: this copy against the latest release (or main, on Beta), and Update now |
| `portal_build.py` | Builds the pages' scripts when their TypeScript changed (`start.cmd`), and tells the portal when the build is old |

### `map/`: the LSC4 map board

| File | What it does |
|---|---|
| `report.py` | The board on the LSC4 map (off unless `report_to_map` is on): the loop that posts it |
| `board_payload.py` | What goes on that board, and what never does (keys, paths) |
| `map_pairing.py`, `map_keylock.py` | This PC's mailbox token; keys typed on the map, locked to this PC |
| `map_commands.py` | What the board may ask this PC to do, each through the portal's own API |

`sandbox/` holds what runs inside the Docker container (`sandbox_worker.py`, `sandbox.sh`).
The portal's pages are in `portal/`, and it serves nothing else: the two pages, `css/` (`base.css`, the look both
pages share; `agents.css` and `settings.css`, each page's own; `routing.css`, the work routing panel on both), `logos/` (the
providers' logos) and `js/` (built). Their scripts' TypeScript is in `portal-src/`.
`fleet.py` in the top folder and the commands in `scripts/` (`config.py`, `harness.py` ...) only start the module of
the same name; `scripts/` also holds `lock-ai-settings.cmd` and `xbox-cl.sh`.
