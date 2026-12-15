# Repo layout: the package in six folders (design, approved 12-15)

## Why

Someone opening the repo should see what lives where, and two people changing different parts shouldn't touch the
same files. `lsc4fleet/` is 49 modules in one folder; its imports already fall into six groups.

## Goals, non-goals

- Goal: `lsc4fleet/` grouped by job into six folders; the two files that run inside the Docker sandbox in a folder of
  their own; the refactor plan in `docs/`.
- Non-goal: changing what any code does. Only where files live and the lines that import or name them change.
- Non-goal: the tests' layout. They stay one folder; the `*_checks.py` scripts become test files later, module by
  module, as the refactor plan already says.
- Anti-goal: anything that breaks a command people or the fleet run. The launchers in the top folder (`fleet.py`,
  `config.py`, `harness.py`, `holders.py`, `report.py`, `sandbox.py`, `server.py`) stay: the fleet finds its own
  processes by `<folder>/fleet.py`, and start.cmd and the docs call them. `gx.py` (the harness runs it by path),
  `lock-ai-settings.cmd` (served, and named "in this app's folder"), `xbox-cl.sh`, the start scripts, the
  requirements files and the three top docs stay too.

## Layout

```
lsc4fleet/
  core/      config, common, runner, pinning, acls, source_rules           (used everywhere)
  matching/  harness, harness_feedback, compile_compare, model_calls, provider, cli_agents, litellm_proxies,
             sandbox, search, seeds, helper, row_commit                     (one function: prompt -> compile -> score)
  batches/   claiming, rolling_claims, releases, commits, pull_requests, pr_text, near_share, checks, holds,
             tools_hold, holders                                            (claim -> commit -> PR)
  fleet/     fleet, lifecycle, overnight, night_routes                      (the processes, overnight mode)
  portal/    server, settings_api, sessions, batch_views, worker_view, standing, pr_alerts, usage_limits,
             page_state, portal_build                                       (the local page's server)
  map/       board_payload, report, map_commands, map_keylock, map_pairing  (the LSC4 map board)
sandbox/     sandbox_worker.py, sandbox.sh                                  (what runs inside the container)
docs/        + AUDIT_REFACTOR_PLAN.md
```

## Approaches

- Regroup the package into folders (picked): the real fix; a bigger diff, and going live needs a fleet restart
  (the modules import each other inside functions, so a running fleet would find files gone).
- Tidy only the top folder: small, but `lsc4fleet/` stays a flat list of 49 files.

## Done means

Every test passes, both portal pages look the same (screenshots before and after), and the launchers still start
everything. Going live waits for the user's OK, between batches: `fleet.py --stop`, update, `fleet.py --up`.

## Builder's calls

- Each folder gets an `__init__.py` with only a docstring (what the folder holds), so importing one never runs code.
- `config.HERE` and `holders.HERE` (the app's folder, found from the module's own path) go one folder further up.
- The folder check (`acls.guarded`) lists `lsc4fleet/*/*.py` and `sandbox/*`; `test_line_length` reads
  `lsc4fleet/**/*.py`.
