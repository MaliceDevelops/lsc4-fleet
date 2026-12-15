# Repo layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans
> to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `lsc4fleet/`'s 48 modules move into six folders by job, the two sandbox files into `sandbox/`, and the
refactor plan into `docs/`, with no change to what any code does.

**Architecture:** `git mv` keeps history. One script rewrites every `from lsc4fleet import a, b` into one line per
folder (`from lsc4fleet.core import config`), at the same indentation, keeping `as` names and trailing comments.
The handful of lines that name a file by path are fixed by hand.

**Tech Stack:** Python 3 (stdlib unittest), git.

**Spec:** `docs/superpowers/specs/2026-12-15-repo-layout-design.md`

## Global Constraints

- Only where files live and the lines that import or name them change; no behaviour change.
- The top launchers (`fleet.py`, `config.py`, `harness.py`, `holders.py`, `report.py`, `sandbox.py`, `server.py`),
  `gx.py`, `lock-ai-settings.cmd`, `xbox-cl.sh`, start scripts, requirements files and the three top docs stay put.
- Each new folder's `__init__.py` holds only a docstring.
- Lines written or changed stay under 120 characters; files keep CRLF in the working copy.
- Tests run in the sandbox clone with TMP/TEMP in scratch and no gh auth; nothing live is touched; commits are local.

## Folder map (the script's table)

| Folder | Modules |
|---|---|
| `core` | config, common, runner, pinning, acls, source_rules |
| `matching` | harness, harness_feedback, compile_compare, model_calls, provider, cli_agents, litellm_proxies, sandbox, search, seeds, helper, row_commit |
| `batches` | claiming, rolling_claims, releases, commits, pull_requests, pr_text, near_share, checks, holds, tools_hold, holders |
| `fleet` | fleet, lifecycle, overnight, night_routes |
| `portal` | server, settings_api, sessions, batch_views, worker_view, standing, pr_alerts, usage_limits, page_state, portal_build |
| `map` | board_payload, report, map_commands, map_keylock, map_pairing |

## Review Focus

- A lazy import inside a function (run only on some path) left on the old form: fails only when that path runs.
  Pin: after the rewrite, `grep -rn "from lsc4fleet import"` over `*.py` finds nothing.
- An import cycle (harness and model_calls, compile_compare and model_calls) that loads in a new order: every
  launcher and `tests/*_checks.py` imports in its own process. Pin: the full suite (test_selftests runs each).
- A path built from `config.HERE` or `__file__` that now points one folder short. Pin: config_checks asserts
  `HERE + '/lsc4fleet/core/config.py'` is guarded (only true when HERE is the app's folder); holders/sandbox selftests.
- The Docker mounts of `sandbox_worker.py` and `sandbox.sh` named at their old place: a sandbox run would mount a
  missing file. Pin: grep `config.HERE + '/sandbox_worker.py'` finds nothing; both files exist under `sandbox/`.
- `sandbox.py` (launcher) and `sandbox/` (folder, no `__init__.py`) side by side: Python must still pick the file for
  `import sandbox`. Pin: `python -c "import sandbox; print(sandbox.__file__)"` from the top prints
  `lsc4fleet/matching/sandbox.py` (the launcher swaps itself for it).

---

### Task 1: Move the files and rewrite what names them

**Files:**
- Move: `lsc4fleet/*.py` (48) into `lsc4fleet/{core,matching,batches,fleet,portal,map}/`; `sandbox_worker.py`,
  `sandbox.sh` into `sandbox/`; `AUDIT_REFACTOR_PLAN.md` into `docs/`
- Create: `lsc4fleet/<folder>/__init__.py` (six, docstring only)
- Modify: every `*.py` with `from lsc4fleet import`; `lsc4fleet/core/config.py` (HERE), `lsc4fleet/batches/holders.py`
  (HERE), `lsc4fleet/core/acls.py` (guarded globs), `lsc4fleet/matching/sandbox.py` (two mount paths), `.gitattributes`
- Test: `tests/config_checks.py:697`, `tests/test_line_length.py:13`, `tests/test_overnight.py` (5 patch strings),
  `tests/test_portal.py:98`

**Interfaces:**
- Produces: modules at `lsc4fleet.<folder>.<name>`; `config.HERE` and `holders.HERE` still the app's folder.

- [ ] **Step 1: Point the tests at the new places**
  - config_checks:697: `cfg.HERE + '/lsc4fleet/core/config.py' in acls.guarded()`
  - test_line_length:13: `glob.glob(HERE + '/lsc4fleet/**/*.py', recursive=True) + glob.glob(HERE + '/sandbox/*.py')`
    plus the existing top and TypeScript globs
  - test_overnight: `patch('lsc4fleet.matching.model_calls.ask', ...)` (5 places)
  - test_portal:98: add `'/../lsc4fleet/portal/server.py'` to the paths that must answer 404

- [ ] **Step 2: Run them to see them fail**
  Run (sandbox clone): `python -I tests/config_checks.py`; `python -m unittest tests.test_overnight`
  Expected: config_checks AssertionError at the guarded line; test_overnight errors "No module named
  'lsc4fleet.matching'".

- [ ] **Step 3: Move and rewrite**
  - `git mv` per the folder map; write the six `__init__.py` docstrings (what the folder holds, from the spec).
  - Rewrite script (scratchpad, run once): for each line matching `^(\s*)from lsc4fleet import (names)(\s*#.*)?$`,
    split names on commas, look up each bare name's folder, emit one `from lsc4fleet.<folder> import ...` line per
    folder in folder-map order, names in their original order, comment on the first line only. Fail loudly on a name
    missing from the map or a line ending in `(` or `\`.
  - `HERE`: one more `os.path.dirname` in config.py and holders.py; config's comment says `lsc4fleet/core/`.
  - acls guarded globs: add `'lsc4fleet/*/*.py'` and `'sandbox/*'` (keep `'lsc4fleet/*.py'` for `__init__.py`).
  - sandbox.py mounts: `config.HERE + '/sandbox/sandbox_worker.py'`, `config.HERE + '/sandbox/sandbox.sh'`.
  - `.gitattributes`: `sandbox/sandbox.sh text eol=lf`.

- [ ] **Step 4: Run the checks from Step 2 and the pins**
  Run: the Step 2 commands; `grep -rn "from lsc4fleet import" --include=*.py .`;
  `python -c "import sandbox; print(sandbox.__file__)"`
  Expected: both pass; grep prints nothing; the path ends `lsc4fleet/matching/sandbox.py`.

- [ ] **Step 5: Commit** — `git add -A lsc4fleet sandbox docs tests *.py .gitattributes` (no `__pycache__`);
  message "The package in six folders; sandbox files in sandbox/".

### Task 2: Say where things are now

**Files:**
- Modify: launcher docstrings (`config.py`, `fleet.py`, `harness.py`, `holders.py`, `report.py`, `sandbox.py`,
  `server.py`), `lsc4fleet/__init__.py`, `CONTRIBUTING.md` (module table becomes one table per folder; the
  `overnight.py` path on line 29), `SETUP-AGENT.md:14`, `docs/AGENTS-OVERNIGHT-DESIGN.md:272` links,
  `portal-src/agents/workers-now.ts:1` comment, `docs/AUDIT_REFACTOR_PLAN.md` (layout lines 234-235, sandbox rows,
  status line), `tests/test_selftests.py` docstring (`docs/AUDIT_REFACTOR_PLAN.md`)

- [ ] **Step 1: Edit the text above**; every `lsc4fleet/<name>.py` mention gets its folder.
- [ ] **Step 2: Check nothing still names an old path**
  Run: `grep -rnE "lsc4fleet/[a-z_]+\.py" --include=*.md --include=*.py --include=*.ts . | grep -vE
  "lsc4fleet/(core|matching|batches|fleet|portal|map)/|superpowers/"`
  Expected: only `lsc4fleet/__init__.py` mentions, or nothing.
- [ ] **Step 3: Commit** — "Docs and docstrings name the new folders".

### Task 3: Prove nothing changed

- [ ] **Step 1:** mirror the worktree into the sandbox clone; `npm ci` + `npm run build`. Expected: tsc 0 errors.
- [ ] **Step 2:** full suite + `tests/server_checks.py`. Expected: `Ran 171 tests ... OK`, `selftest ok`.
- [ ] **Step 3:** each launcher imports: `python -c "import fleet, config, harness, holders, report, sandbox, server"`
  in the clone (import only: report.py must never run bare). Expected: no error.
- [ ] **Step 4:** preview portal on :8797 from the worktree, screenshots of both pages, `pngdiff.py` against
  `headless/after/`. Expected: only clocks, spinners, CPU text and anti-aliasing differ.
- [ ] **Step 5:** secrets scan of the diff (keys, tokens, email, `Users/Malic`). Expected: clean.
