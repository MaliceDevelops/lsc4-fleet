# Top folder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans
> to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** the top folder keeps only start scripts, `fleet.py`, README and the requirements; the other commands go to
`scripts/`, the npm files to `portal-src/`, two docs to `docs/`.

**Architecture:** `git mv`, then every path that names a moved file is fixed by hand (the list below is complete
from a grep of code, tests, start scripts, CI and docs). No behaviour change.

**Tech Stack:** Python 3 unittest, npm/tsc, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-15-top-folder-design.md`

## Global Constraints

- Lines written or changed stay under 120 characters; files keep their line endings.
- Tests run in the sandbox clone (TMP/TEMP in scratch, no gh auth); nothing live is touched; commits are local.

## Review Focus

- A by-path run left on the old place: the portal's By size (holders), Browse (report --pick), the harness's gx
  listing, the Mac compiler wrapper, the lock-ai download, a by-hand harness run on the Agents page. Pin: grep of
  `HERE + '/(config|harness|holders|report|sandbox|server|gx)` finds only `/scripts/`.
- A script that can't import the package from `scripts/`: pin: each one imports its module in its own process.
- The build check walking `portal-src/node_modules/` (slow, and always "stale"): pin: new test in test_portal.
- The line-length test reading TypeScript's own `.d.ts` files in node_modules: pin: the test still passes after
  `npm ci` in portal-src.
- start.cmd / start.command calling `config.py` at the old place: pin: grep finds `scripts\config.py` /
  `scripts/config.py` in both.

---

### Task 1: scripts/

**Files:** move `config.py harness.py holders.py report.py sandbox.py server.py gx.py lock-ai-settings.cmd
xbox-cl.sh` to `scripts/`. Modify: each script's `sys.path.insert` (parent folder); `lifecycle.py:36` PORTAL,
`map_commands.py:136`, `standing.py:70`, `harness.py:106`, `server.py:99`, `runner.py:109`, `sessions.py:250`
(`mine(r, 'scripts/harness.py')`); `acls.py` guarded globs (+ `'scripts/*'`) and FIX text ("in this app's scripts
folder"); `start.cmd`, `start.command`; `.gitattributes`. Tests: `config_checks.py:612,700`, `test_selftests.py`
MODULES, `test_line_length.py` glob.

- [ ] Step 1: tests first: config_checks reads `cfg.HERE + '/scripts/lock-ai-settings.cmd'` and expects
  `cfg.HERE + '/scripts/config.py'` guarded; test_selftests MODULES `scripts/holders.py`, `scripts/sandbox.py`;
  test_line_length adds `scripts/*.py`.
- [ ] Step 2: run config_checks and test_selftests. Expected: config_checks fails at the lock file or guarded line;
  test_selftests fails (no scripts/holders.py).
- [ ] Step 3: move and fix every caller listed above.
- [ ] Step 4: rerun Step 2 plus the Review Focus grep. Expected: pass; grep finds only `/scripts/` paths.
- [ ] Step 5: commit "Commands besides fleet.py move to scripts/".

### Task 2: npm files into portal-src/

**Files:** move `package.json`, `package-lock.json` to `portal-src/`; its build script `tsc -p .`; `portal_build.py`
(NPM_FILES, `build()` cwd = SOURCES, `_files` skips `node_modules`); `acls.py` (drop the two top npm globs:
`portal-src/*` covers them); `test_line_length.py` (skip `node_modules`); `.github/workflows/tests.yml`
(`working-directory: portal-src` for npm); `test_portal.py:111`.

- [ ] Step 1: test `test_the_build_check_skips_node_modules`: with portal/js built, a file under
  `portal-src/node_modules/` newer than it leaves `portal_build.stale()` False.
- [ ] Step 2: run it. Expected: FAIL (stale() True).
- [ ] Step 3: move and fix as listed.
- [ ] Step 4: `npm ci` + `npm run build` in portal-src of the sandbox clone; test_portal, test_line_length. Expected:
  build exit 0, tests OK.
- [ ] Step 5: commit "The pages' npm files move into portal-src/".

### Task 3: docs

**Files:** `git mv SETUP-AGENT.md CONTRIBUTING.md docs/`; fix their relative links (to `../README.md`, `DOCKER.md`
...); README links; every command in README, docs/*.md, module usage strings and launcher docstrings
(`python -I scripts/config.py ...`, npm in portal-src); `lsc4fleet/__init__.py`; refactor plan status line.

- [ ] Step 1: edit.
- [ ] Step 2: check: `grep -rnE "python[^ ]* -I (config|harness|holders|report|sandbox|server|gx)\.py"` over docs,
  code and start scripts finds nothing; every relative markdown link in README and docs/ resolves to a file.
- [ ] Step 3: commit "Docs follow the top folder's move".

### Task 4: prove nothing changed

- [ ] Full suite + server_checks in the sandbox clone (npm in portal-src). Expected: `Ran 172 tests ... OK`,
  `selftest ok`.
- [ ] Each script imports from `scripts/` (report.py import only, never run bare). Expected: no error.
- [ ] Screenshots of both pages from the preview (live venv's Python) vs `headless/regroup/`. Expected: clock,
  spinners, CPU text, corner pixels only.
- [ ] Secrets scan of the new commits. Expected: clean.
