# lsc4-fleet: audit and refactor plan

Status: **proposal, nothing removed yet.** Written 2026-12-15 against `main` at 2855172.
Every removal and move below waits for the team's OK. Items marked **risky** break something someone may use.

## 1. Summary

lsc4-fleet runs AI agents that byte-match GTA4 functions for the C++ repo: it claims rows on the hand-out issue,
has models write C++, compiles it, opens PRs and releases misses. A local web portal shows and sets it up.

It works, but it is hard to change as a team:

- **Five files hold most of the code.** `fleet.py` (3,126 lines), `config.py` (2,779), `harness.py` (2,010),
  `portal/server.py` (1,872) and `report.py` (1,279) are 11,066 of the 14,202 lines of Python. Every PR touches
  one of them, so PRs collide: 6 are open right now (#23, #24, #25, #28, #29, #30) and most touch `fleet.py`,
  `config.py` or `portal/server.py`.
- **About 3,400 of those lines are tests living inside production files** (`selftest*()` functions), next to
  2,693 more lines of `test_*.py` files. There are two test systems and no single command that runs both.
- **Files are named by history, not by job.** `config.py` is about 10% settings; the rest is compiler pinning,
  folder ACL checks, git/gh, the Rust clone, the tools-OK hold, process control and the LiteLLM installer.
- **Several features do the same job in different ways** (three batch-sizing modes, two search loops, two portal
  pages for the same numbers).
- **Some mechanisms are fragile in ways that bite in practice.** For example, the fleet edits the team's picker
  by text replacement. Editing one file on disk while the fleet runs breaks claims. And on 12-15 a settings default
  silently turned overnight mode off for the live fleet (section 4).

The plan: agree on what to cut (section 5), then move code into small single-purpose folders without changing what
it does (section 6), one module per PR so each review is "same code, new place". Behaviour fixes come after, each in
its own PR.

## 2. Inventory

### 2.1 Programs you run

| Entry point | What it does | Who uses it |
|---|---|---|
| `start.cmd` / `start.command` | Windows / macOS double-click: makes `.venv`, installs pinned deps, signs gh in, starts the portal, opens the settings page and the map | everyone; macOS from alliebyte's #10 |
| `fleet.py --up / --stop / --restart / --status / --portal [--open]` | starts and stops the per-agent fleet processes and the portal | everyone |
| `fleet.py --fleet name=keys...` | one fleet process (started by `--up`, not by hand) | internal |
| `portal/server.py` | the local portal on 127.0.0.1:8787 | everyone |
| `harness.py --rows ...` | matches one TSV of rows by hand, outside a fleet | debugging |
| `config.py --gh-login / --selftest` | gh sign-in check from `start.cmd`; selftests | internal |
| `holders.py` | prints who holds each unmatched row; the portal's By size table runs it | portal |
| `lock-ai-settings.cmd` | admin-only: locks Codex / OpenCode / Antigravity settings files | CLI-agent users |
| `xbox-cl.sh`, `sandbox.sh`, `sandbox_worker.py` | Docker compile sandbox | sandbox users (vexel-ac's #4, #25) |

### 2.2 Python modules

| Module | Lines | Inline selftests | What it holds |
|---|---:|---:|---|
| `fleet.py` | 3,126 | 665 | CLI (`--up`...), process supervision, batch lifecycle, claims and picker patching, PRs, releases, near-miss sharing, overnight routing, full checks |
| `config.py` | 2,779 | 901 | settings/keys files, presets, portal token, compiler and program pinning (hashes, signers, USN journal), folder ACL checks, git/gh, repo setup, tools-OK hold, Rust clone staging, process trees, LiteLLM install |
| `harness.py` | 2,010 | 633 | one row: prompt, model calls (HTTP and 4 CLIs), quotas, source checks, compile, feedback, near-miss seeding, commit |
| `portal/server.py` | 1,872 | 567 | HTTP handler, 20 routes, 10 collector threads, settings save/validation, job runner, process listing, usage limits |
| `report.py` | 1,279 | 452 | the LSC4 map's fleet board: pairing, encryption, posting, running the map's commands |
| `overnight.py` | 623 | 0 | SQLite control plane: run policy, tiers, Claude usage admission, telemetry, the Agents page snapshot |
| `search.py` | 469 | 0 | the "search" loop: several compiles per reply |
| `helper.py` | 435 | 0 | close-miss helper agents |
| `sandbox.py` | 408 | 117 | Docker compiles, warm containers |
| `harness_feedback.py` | 376 | 0 | pure feedback helpers |
| `portal/workers.py` | 292 | 49 | the Workers page's data (also sent to the map board) |
| `provider.py` | 285 | 0 | streaming, spend limit, adaptive concurrency |
| `gx.py` | 103 | 0 | reads the game's instruction words |
| `holders.py` | 95 | 24 | see 2.1 |
| `sandbox_worker.py` | 50 | 0 | runs inside the sandbox container |

Import cycles: `config ↔ harness`, `config ↔ sandbox`, `harness ↔ search`, `search → overnight → harness`,
`helper → harness`. They work only because the imports sit inside functions. `portal/server.py` imports all of
`fleet.py` just to borrow `fleet.RN_LOCK` and `fleet.flock`.

### 2.3 Portal pages

| Page | Files | Reads | Shows |
|---|---|---|---|
| **Overview** `index.html` | `app.js` (418), `style.css`, `vendor/lottie_light.min.js` (164 KB), `Done.json` (512 KB), `Fail.json` | `/api/state` (agents, alerts, feed, fleet, me, mycpp, near, prs, sizes, usage), `/api/agents` | team progress, you, by size, batch timeline, overnight matching, pull requests (with held-PR comments), usage and limits, activity, closest misses, merge animations |
| **Agents** `agents.html` | `agents.js` (488), `agents.css` | `/api/agents`, `/api/agents/control`, `/api/agents/confirm`, `/api/agents/source/`, `/api/state` (mycpp, sizes only), `/api/fleet` | matched so far, by size, functions table, last 12 hours, agent activity, Claude usage, recent activity, run controls |
| **Settings** `settings.html` | `settings.js` (416) **and `agents.js`** | `/api/settings`, `/api/key`, `/api/job`, `/api/fleet`, `/api/acl-ok`, `/api/hide`, `/api/tools-ok`, `/api/map-pc`, `/api/map-wait` | setup check, fleet, you and your files, agents |
| **Workers** `workers.html` | `workers.js` (147), `portal/workers.py` | `/api/workers` | every row of each agent's current batch, live |

**Phase 1 (12-15) removed the Overview and Workers pages.** `/`, `/index.html` and `/workers.html` now redirect to
`/agents.html`. The Agents page gained three cards: *Models now* (what each worker is doing, from `/api/workers`),
*Closest misses* (this batch's misses that got closer than any earlier try) and *Completed batches* (the last 10, with
PR link and numbers). `/api/workers` and `portal/workers.py` stay: the Agents page and the map board read them.

All 20 server routes are used by some page or by `report.py`. The background wallpapers (`portal/walls/`, 3.5 MB of
JPGs) are used by Overview, Settings and Workers (removed 12-15, with `style.css`: Settings wears the Agents
page's look).

**Important coupling:** the map board (`report.py`) posts the same `/api/state` data the Overview draws (`KEEP` in
`report.py`: me, agents, fleet, usage, prs, alerts, near, mycpp, sizes), plus the Workers data. Deleting the Overview
*page* is safe. Deleting its *collectors* breaks the map board for anyone who has it on (it is on by default for new
installs).

### 2.4 Features and settings

"Us" is MaliceDevelops' current settings. "Team" means the merged PRs show someone built it for their own use.

| Feature | Setting | Us | Team |
|---|---|---|---|
| Direct OpenAI-format API agents (Muse, DeepSeek, OpenAI, Gemini, OpenRouter, Groq, xAI, Mistral, OpenCode, custom) | `connect: direct`, 11 presets | Muse | yes |
| LiteLLM proxy agents (Claude API key, Amazon Bedrock/Ergo) + 3,815-line hash-pinned `litellm-requirements.txt` | `connect: litellm` | Ergo, now off | yes |
| Subscription CLIs (Claude, Codex, OpenCode free, Antigravity) + `lock-ai-settings.cmd` | `connect: *-cli` | Claude via overnight mode only | vexel-ac (helpers) |
| Overnight mode: tiers, SQLite control plane, Claude usage admission, the Agents page | `overnight: true` (agent named `muse` only) | yes | PVCPC's #8, #17 |
| Search loop | `loop: search` | forced on in overnight mode | vexel-ac #4, #5 |
| Rolling claims (one batch goes on, a PR every ~20 matches) | `rolling` | no | vexel-ac #5 |
| Startup ramp | `ramp` | default | alliebyte #20 |
| Close-miss helpers | `helps`, `close`, `close_pct`, `group`, `turns`, `keep` | no | vexel-ac #9, #19 |
| Near-miss sharing | `share_near`, `near_pct` | yes | vexel-ac #5 |
| Docker compile sandbox | `sandbox`, `sandbox_warm` | no | vexel-ac #4, #25 |
| Provider extras: streaming, spend cap, adaptive concurrency | `stream`, `usd_per_hour`, `adaptive` | no | Mikus preset |
| Map fleet board | `report_to_map` | **off** | PVCPC #1, #7 |
| Fork pushes | automatic | yes | PVCPC #12, vexel-ac #14 |
| Program pinning, folder ACL checks, tools-OK hold | always on | yes | PVCPC #3 (security review) |

### 2.5 Docs

| Doc | State |
|---|---|
| `README.md`, `SETUP-AGENT.md` | current; long; the setup guide for people and for agents |
| `docs/AGENTS-OVERNIGHT-DESIGN.md` (326 lines) | a design doc written before the build; partly outdated |
| `docs/DOCKER.md`, `HELPERS.md`, `ROLLING.md`, `SEARCH-LOOP.md`, `MIKUS-PROXY.md` | short feature guides, current as far as checked |
| `docs/superpowers/plans/2026-12-12-muse-small-first.md`, `specs/...-design.md` | **stale**: describe a 256 B Muse cap later removed; working notes, not docs |

## 3. Findings

### 3.1 Dead code

A scan of every top-level function, class and constant found **none referenced nowhere**. Code was removed as
features changed, but whole features stayed. So the cuts here are features (section 5), not orphan functions.
Inside the JS files and inside long functions I did not check line by line (section 8).

Things that are dead or will be:

- `docs/superpowers/` plan and spec: stale working notes.
- If Overview goes: `index.html`, `app.js`, `vendor/lottie_light.min.js`, `Done.json`, `Fail.json` and the parts
  of `style.css` only the Overview uses (about 720 KB).
- Presets nobody on the team has shown using (DeepSeek, Gemini, Groq, xAI, Mistral): cheap to keep, but each one
  is UI and validation to maintain. Usage unverified.

### 3.2 Redundant

- **Two pages for the same numbers.** Overview and Agents both show matched totals, by size, agent activity, Claude
  usage and recent activity, from different endpoints and different code.
- **Three ways to size batches.** `rolling` (vexel-ac), overnight refill (`refill_capacity`, ours) and the startup
  `ramp` (alliebyte) each decide when to claim and how many rows, with 30 `routed(ag)` checks in `fleet.py`
  choosing between them.
- **Two matching loops.** `harness.py`'s own loop and `search.py`'s. Overnight mode forces search on every Muse key.
- **Two test systems.** Inline `--selftest` in 8 modules plus 9 `test_*.py` unittest files. Tests swap module
  globals (`T`, `RN`, `WT`, `sh`, `doing`) to run.
- **One name, different jobs** (24 names are defined in two modules). `policy` is folder ACLs in `config.py` and the
  run policy in `overnight.py`. `moved` is "PR from a lost fork" in `fleet.py` and "instruction moved" in
  `harness_feedback.py`. `near_misses` picks misses to share in `fleet.py` and is a page collector in `server.py`. Also
  `check`, `classify`, `pick`, `run`, `tick`, `work_row`, `load`, `save`, `git`.
- **Several readers of the same state file**: `fleet.status()`, `batch_views.fleet_state()`, `portal/workers.py`, and
  `report.py` through the portal.

### 3.3 Things that don't make sense, or break easily

1. **The fleet edits the team's picker by text replacement.** `picker_source`, `guard_picker` and `tier_picker`
   find exact lines of `tools/nextbatch.py` from the Rust repo and splice in new code. When the team changes those
   lines, claims stop ("Picker filter changed. Claims stopped."). The clean fix is command-line options in
   `nextbatch.py` itself, which the team's tools owners would have to accept.
2. **Editing `overnight.py` on disk while the fleet runs breaks claims.** `tier_picker` sends
   `inspect.getsource(night.classify)` into that patched picker, and `getsource` reads the file as it is now, not
   the code that was loaded.
3. **Overnight mode depends on the agent's name and a setting that defaults to off.** `routed()` requires
   `name == 'muse'` and `overnight: true`. Our older code turned it on for every Muse agent, main's code reads the
   setting, and on 12-15 the merge silently switched the live fleet to the plain loop: no Agents page heartbeat, no
   tiers, no rolling claims.
4. **The whole fleet state is one JSON file, rewritten on every finished row under the one global lock.** It is
   74 MB today. Batch ends took about 8 minutes and starved the Agents page heartbeat until `save()` was sped up
   (12-15). It still grows without limit.
5. **The portal imports the whole fleet module** (`import fleet`) to share one lock. The portal and a fleet process
   then hold two copies of all fleet globals.
6. **Settings page loads `agents.js`**, the Agents page's script, for its tier controls. Changing the Agents page
   can break Settings.
7. **Comments are mostly a changelog.** Many comments read "12-14: ...", "you (12-15): ...", or explain what went
   wrong one night, instead of why the code is the way it is. Useful as history; that belongs in git.
8. **Dense lines.** About 1,480 lines in the five big files are over 120 characters, often several statements or a
   long lambda per line. There is no formatter, linter or CI.
9. **Cryptic globals**: `T` (state folder), `RN` (Rust clone), `WT` (C++ worktree), `S` (portal state), `night`
   (alias for `overnight`), `h`/`hf` (module aliases).
10. **`--status` says "0 running" while rows run**, because the state file saves only when a row ends.
11. **The portal re-reads the whole state file every 3 seconds.** The `fleet` collector (`fleet_timeline`) runs
    `fleet_state()`, a `json.load` of the 74 MB file, every 3 s, for the map board's batch strip. Phase 5's state
    store fixes this; until then, a slower collector (30 s) would cut the load.
12. **The portal serves its own folder as plain files.** `Handler` is a `SimpleHTTPRequestHandler`, so every file
    in `portal/` (including `server.py`) and folder listings such as `/js/` load without the pass. Nothing secret
    lives there today; keys, settings and state are outside `portal/`. Keep it that way, or serve a fixed file list.

## 4. What breaks if we just start moving files

- **The live fleet.** It runs from `lsc4-fleet/` on `main`. Python reads the files once at start, but the picker
  patch reads `overnight.py` from disk on each claim (3.3 item 2). Refactored code must not be pulled into the live
  folder while it runs; restart onto it in a gap.
- **Open PRs.** Moving a function to another file makes every open PR that edits it conflict. Git follows a whole
  renamed file, not a function cut from one file into another. So either the 6 open PRs land or close first, or
  their authors rebase onto the new layout.
- **The map board** reads the portal's state keys by name (2.3). Renaming a key breaks the board for anyone who has
  it on.
- **Settings files on people's PCs** (`settings.json`, `keys.json`) are not in the repo. Their keys must keep
  working, or `config.load()` must translate old names.

## 5. Keep, remove, decide

| Item | Proposal | Risk |
|---|---|---|
| Overview page (`index.html`, `app.js`, lottie, `Done.json`, `Fail.json`) | **remove** after porting what only it has, if wanted: PR list with held-PR comments, merge alerts, team feed, usage and limits, closest misses, batch timeline | **risky**: PVCPC's open #23 and #29 change it; the map board needs its collectors, so those stay |
| Portal home `/` | **serve the Agents page**; `index.html` redirects to `agents.html` | low |
| Agents page | **keep, make it the main page**; split `agents.js` into data, rendering and controls | low |
| Settings page | keep; stop loading `agents.js`, give tier controls their own small module | low |
| Workers page | **decide**: keep, fold into Agents as a tab, or drop the page and keep `portal/workers.py` for the map board | medium |
| Map board (`report.py`) | keep (PVCPC's, on by default for new installs); move to its own folder | **risky** to remove |
| Inline selftests | move to `tests/`, one runner | low |
| Batch modes (`rolling`, overnight refill, `ramp`) | **decide**: pick one way to size and refill claims | **risky**: each was built for someone's agent |
| Matching loops (harness vs search) | keep both for now; one shared interface | medium |
| Subscription CLIs + `lock-ai-settings.cmd` | keep unless the team says no one uses Codex/OpenCode/Antigravity | **risky** |
| LiteLLM + its 3,815-line lock file | keep while anyone runs Bedrock or a Claude API key | medium |
| Unused presets (DeepSeek, Gemini, Groq, xAI, Mistral) | remove if nobody uses them; "custom" covers any of them | low |
| Docker sandbox | keep (vexel-ac's #25 is open); move to its own folder | **risky** to remove |
| Close-miss helpers | keep; move to its own folder | medium |
| Security layer (pinning, ACLs, tools-OK) | **keep as is**, move intact into its own folder, no rewrites | never cut |
| `docs/superpowers/` notes | remove | none |
| `docs/AGENTS-OVERNIGHT-DESIGN.md` | trim to how it works now, or move to `docs/history/` | none |

## 6. Target layout

The goal is **one folder per job, files under about 400 lines, and no file that every PR has to touch.** Plain
Python packages and plain JS modules: no new dependencies and no build step.

```
lsc4-fleet/
  start.cmd, start.command        unchanged (people double-click these)
  fleet.py                        the one command at the top: --up, --stop, --status, --portal
  scripts/                        the other commands (config.py, harness.py ...), each starts the module of its name
  lsc4fleet/                      one job per file, in six folders: core/ matching/ batches/ fleet/ portal/ map/
                                  (CONTRIBUTING.md has the tables)
  sandbox/                        sandbox_worker.py, sandbox.sh: what runs inside the Docker container
    fleet.py                      command line, workers, the loop (tick)                           split: done
    common.py lifecycle.py claiming.py rolling_claims.py checks.py commits.py pull_requests.py
    pr_text.py releases.py near_share.py holds.py night_routes.py                                  from fleet.py
    config.py                     settings, keys, workers, gh sign-in and clones, setup check   split: done
    pinning.py acls.py tools_hold.py runner.py litellm_proxies.py                                   from config.py
    harness.py                    one row's conversation, its prompt, the command line            split: done
    source_rules.py model_calls.py cli_agents.py compile_compare.py seeds.py row_commit.py          from harness.py
    report.py                     the map board's loop and command line                        split: done
    board_payload.py map_pairing.py map_keylock.py map_commands.py                               from report.py
    search.py helper.py provider.py overnight.py holders.py sandbox.py harness_feedback.py   already one job each
    server.py                     the portal's code, out of the folder it serves: pass, routes, main  split: done
    page_state.py sessions.py batch_views.py standing.py pr_alerts.py usage_limits.py settings_api.py   from server.py
    worker_view.py                /api/workers
  portal/                         the pages only
    *.html *.js *.css             agents.js splits so Settings loads only what it uses (tiers)
  tests/                          every test, one command: python -m unittest discover -s tests
  docs/
  CONTRIBUTING.md                 how to run, test, and which file owns what
```

Rules for the new code:

- One job per module; the module's docstring says what it owns and what it must never do.
- Import order: `common` imports no other part of the fleet; `fleet` imports the rest. Parts import each other's
  modules (never names out of them), so a stub set on a module is the one every caller sees.
- Tests swap a module's names only through `patch.object(<its module>, ...)` or `tests/fleetparts.py`. Later (phase 5):
  pass the state folder and clones in, so fewer globals need swapping at all.
- Comments say *why* (an invariant, a GitHub quirk, a security reason), not when or who. History stays in git.
- Names say what they are: `state_dir`, `rust_clone`, `cpp_worktree`, `overnight` (no `night`, `T`, `RN`, `WT`).
- The PR, release and security behaviour moves byte for byte first; it only changes in a later, separate PR.

## 7. Phases

Each phase is one or a few PRs, small enough to review in one sitting. Phases 2 to 4 change no behaviour.

| Phase | What | Changes behaviour? |
|---|---|---|
| 0 | The team says how the bots should behave (section 9: rolling claims, the OpenAI preset). No freeze: open PRs are ported as they land. | no |
| 1 | **Strip**: remove the Overview page (after porting chosen cards), serve Agents at `/`, remove stale docs and unused presets, Settings stops loading `agents.js` | yes, the portal only |
| 2 | **Tests**: move every inline `selftest` into `tests/`, one command runs all, add a GitHub Actions run on Windows | no |
| 3 | **Move**: split one module per PR into the layout above: `config.py`, then `fleet.py`, `portal/server.py`, `harness.py`, `report.py`. Cut and paste, fix imports, run all tests. | no |
| 4 | **Readability**: rename cryptic globals, replace changelog comments with why-comments, wrap long lines, module docstrings, `CONTRIBUTING.md`, `CODEOWNERS` | no |
| 5 | **Fixes**, each its own PR with a test: one batch-sizing mode; overnight mode not tied to the name `muse`; state store that doesn't rewrite 74 MB per row; no `getsource` into the picker; picker options in `nextbatch.py` instead of text patches (needs the tools owners) | yes |

**Status (12-15, branch `refactor-audit`, not merged):**

- Phase 1 done: Overview and Workers pages removed (their cards moved as decided in section 9), the Groq, xAI and
  Mistral presets removed, stale docs removed, PR links use the configured repo. Moved to phase 3: Settings stops
  loading `agents.js` (the tier controls share its data, busy state and polling loop, so Settings needs its own).
- Phase 2 done: every test in `tests/`, one command runs all (`python -m unittest discover -s tests`), including each
  module's `--selftest` (`tests/test_selftests.py`); `.github/workflows/tests.yml` runs it on Windows for each PR. The
  tests run offline: checked on a clean copy with no gh login and no git name. The inline selftests move into test
  files in phase 3, module by module.
- Phase 4 under way: `CONTRIBUTING.md`; the 55 lines over 160 characters wrapped, and a test keeps every line under
  160 (no mass reformat: it would put every open PR in conflict); the cryptic globals renamed (`T` and `TOOLS` ->
  `STATE_DIR`, `common.STATE` -> `STATE_FILE`, `WT`/`RN` -> `CPP_CLONE`/`RUST_CLONE`, `page_state.S` -> `LATEST`, the
  `night`, `h` and `hf` aliases -> their module names, `ag.night` -> `ag.overnight`); dated comments rewritten as
  why-comments; every module has a docstring. Left: unused imports (mostly std imports copied into the test files),
  `CODEOWNERS` (who reviews what is the team's call).
- Phase 5 started: `report.py` posts only when run bare (`--help` used to post the board).
- Portal scripts are strict TypeScript in `portal-src/` (shared/, agents/, settings/, one part of a page per file),
  built to `portal/js/` (not in git) by `start.cmd`; the portal serves no script older than its source. The Settings
  page no longer loads the Agents page's script: both use `shared/tiers.ts`. Settings now wears the Agents page's
  look; the wallpapers and the old `style.css` are gone. `portal/` holds the two pages, `css/` (`base.css`, the
  look both share, then one file per page and `tiers.css`), `logos/` and the built `js/`.
  Both pages load card by card: each card is in place from the start with its heading and a note that says what
  it reads (or why that failed), and fills when its read answers (`shared/loading.ts`); Settings has no
  full-page loader, and the folder check (seconds the first time) is its own read, `/api/acl`.
- Repo layout (12-15): `lsc4fleet/` in six folders by job (`core/`, `matching/`, `batches/`, `fleet/`, `portal/`,
  `map/`), the two sandbox files in `sandbox/`, this plan in `docs/`. Only imports and paths changed; the launchers
  in the top folder stay. Section 2 is the inventory as it was at the audit.
- Top folder (12-15): only `start.cmd`, `start.command`, `fleet.py`, `README.md` and the two requirements files;
  the other commands (and `lock-ai-settings.cmd`, `xbox-cl.sh`) in `scripts/`, the npm files in `portal-src/`,
  `SETUP-AGENT.md` and `CONTRIBUTING.md` in `docs/`.
- Phase 3 under way, without a freeze (decision 5): `fleet.py`'s self-checks moved to `tests/fleet_checks.py`, then
  `fleet.py` (3,100 lines) split into 13 files of 65 to 360 lines (section 6). Then `config.py`'s self-checks moved
  to `tests/config_checks.py` and `config.py` (2,800 lines) split into 6 files of 74 to 534 lines. Then the
  portal's code moved out of `portal/` (which served it) into `lsc4fleet/server.py` and `worker_view.py`, their checks
  into `tests/`. Then `server.py` split into 8 files of 40 to 316
  lines. `harness.py`'s and `report.py`'s checks moved to `tests/`, then `harness.py` split
  into 7 files of 82 to 405 lines, and `report.py` into 5 of 95 to 304. Phase 3 is done for
  the Python; `agents.js` (the tiers split) is left. The open PRs that change these files get ported onto the new layout when they land.

The live Muse fleet keeps running `main` as it is until its free period ends (12-16, 01:59 local) or a quiet gap,
and is restarted onto new code only after its tests pass.

## 8. Not checked

- Which presets, CLIs and settings teammates actually run: only merged PR titles were read, not anyone's settings.
- Unused functions *inside* the JS files and inside long Python functions.
- Behaviour on macOS (`start.command`): not run here.
- The team's `tools/nextbatch.py` in the Rust repo, which the picker patch depends on.
- (Found 12-15: `test_near` failing now and then was the live fleet. `build`, `share` and `merge_main` kept their git
  index in the system temp folder under the agent's name only, so the tests' agent "muse" and the live Muse wrote one
  file. It broke two of the live fleet's PR builds, retried a minute later. Fixed: the index is in the checkout's state/.)

## 9. Decisions

Decided (12-15):

1. **Overview cards:** none move as they were. The Agents page gets *Closest misses* (current batch, only rows that
   got closer than before) and *Completed batches* (PR link and numbers). Alerts stay for PRs (merged, closed,
   held); the "row given up" and miss alerts went with the Overview.
2. **Workers page:** dropped. Its live "now" view and per-model numbers moved into the Agents page.
6. **Package name:** `lsc4fleet/`.

Still open:

3. **Batch sizing:** `rolling` stays as an opt-in setting (off by default, ignored in overnight mode) until the team
   says whether anyone runs it. The startup `ramp` is not a sizing mode and stays.
4. **Presets:** Groq, xAI and Mistral removed (12-15). The team uses the Claude, Codex, OpenCode and Antigravity CLIs and the DeepSeek, Gemini and Muse
   presets, and OpenRouter as Muse's helper. Open: does anyone use the OpenAI API preset?

Decided later (12-15):

5. **Timing:** no freeze. We do the whole refactor ourselves; the open PRs are ported onto the new layout as they land.
   The team only weighs in on how the bots behave (decisions 3 and 4).
