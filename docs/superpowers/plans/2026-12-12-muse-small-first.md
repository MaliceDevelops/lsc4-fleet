# Muse small-first Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Muse claims the smallest free functions (none over 256 bytes), sees aligned compare feedback, skips useless
/O1 retries, and gets up to 5 more compiles only while a row is still climbing.

**Architecture:** `fleet.py` already writes its own copy of the repo's picker (`state/rust/tools/.nextbatch-fleet.py`);
a pure function now produces that copy's source with two more text patches. `harness.py` re-aligns the listing
`match.py` prints and ranks attempts by it; its round loop gets an address gate on the /O1 retry and an extension rule.

**Tech Stack:** Python 3 (fleet `.venv`), `difflib`; tests are the files' own `selftest()` functions.

**Spec:** `docs/superpowers/specs/2026-12-12-muse-small-first-design.md`

## Global Constraints

- Size cap: 256 bytes, one constant `MAX_BYTES = 256` in `fleet.py`.
- Zones 1 and 2 sorted together by size; zone 3 after them.
- /O1 auto-retry only for addresses `>= 0x82A00000`.
- Extra compiles: at most 5 a conversation; only when the best rose over the conversation's last 3 compiles, then
  only while each compile raises the best.
- Feedback: at most 40 difference lines; the positional `N/M equal ...` summary line stays first.
- Seeds, release comments and PR bodies keep quoting `match.py`'s positional score.
- Never touch `state/cpp/tools/match.py` or `state/rust/tools/nextbatch.py`; never push the fleet repo.
- Commits end with `Agent: MaliceDevelops/maple (claude-opus-5-5)`; no Co-Authored-By.
- Run Python as `.venv/Scripts/python.exe -I` from `lsc4-fleet/`.

## Review Focus

- A listing where one side is longer (`match.py` pads the shorter side with empty text): extra and missing lines, no crash.
- A compile error (no listing): feedback and rank behave as today (cl's messages; rank 0).
- An EXACT compile (`match.py` prints no listing): rank must beat every non-exact attempt.
- The picker's source changed so an anchor is missing: claim still runs in the repo's order and logs an error line.
- A released row missing from `functions.csv` (no size): kept, not dropped.

---

### Task 1: Picker hands out small rows first

**Files:**
- Modify: `fleet.py` (`claim_rows`, new `picker_source`, new `MAX_BYTES`, `selftest`)

**Interfaces:**
- Produces: `MAX_BYTES = 256`; `picker_source(src: str) -> tuple[str, bool]`: the patched picker source and whether
  the small-first patch applied (the existing slow-check patch stays inside it, applied when its anchor is there).
- In the patched source: `cpp_more` sorts by `(zone == 3, size, address)` and drops rows over `MAX_BYTES`;
  `cpp_pick` drops rows whose `functions.csv` size (read once through `local_csv(INDEX)`, cached in a module global)
  is over `MAX_BYTES`; rows absent from `functions.csv` are kept.

- [ ] **Step 1: Write the failing test** (in `fleet.selftest`, before `print('selftest ok')`)

```python
src, capped = picker_source(open(RN + '/tools/nextbatch.py', encoding='utf-8').read())
assert capped and 'MAX_BYTES = %d' % MAX_BYTES in src
ns = {'__name__': 'nextbatch_fleet', '__file__': RN + '/tools/nextbatch.py'}
exec(compile(src, 'nextbatch_fleet', 'exec'), ns)
F = lambda a, size, system: dict(address=a, size=str(size), system=system, status='not started')
index = [F('82000100', 300, 'x'), F('82000104', 8, 'y'), F('82000108', 40, 'x'), F('8200010C', 4, 'z')]
ns['local_csv'] = lambda path: index
systems = {'me': {'x'}, 'ann': {'z'}}
assert ns['cpp_more']('me', systems, index, set()) == ['82000104', '82000108', '8200010C']
assert ns['cpp_pick'](['82000100', '82000104', '82FFFFF0'], {}, set(), [], 5) == ['82000104', '82FFFFF0']
assert picker_source('nothing to patch') == ('nothing to patch', False)
```

- [ ] **Step 2: Run it to make sure it fails**

Run: `.venv/Scripts/python.exe -I fleet.py --selftest`
Expected: FAIL with `NameError: name 'picker_source' is not defined`

- [ ] **Step 3: Implement `picker_source` and use it in `claim_rows`**

Move the existing `slow` replacement into `picker_source`. Patch by exact-text replacement of
`rows.append((z, int(f['size'] or 0), a))` (cpp_more) and of `cpp_pick`'s `return [a for a in dict.fromkeys(todo) ...]`
line; insert `MAX_BYTES = 256` after the `INDEX = ...` line. `capped` is True only when all three anchors were found.
`claim_rows` always runs the patched copy (`tools/.nextbatch-fleet.py`); when `capped` is False it logs
`'%s claim error: the picker source changed, so this claim uses the repo order with no %d-byte cap' % (ag.name, MAX_BYTES)`
(`--status` lists lines with ` error: `).

- [ ] **Step 4: Run it to make sure it passes**

Run: `.venv/Scripts/python.exe -I fleet.py --selftest`
Expected: `selftest ok`

- [ ] **Step 5: Commit**

```bash
git add fleet.py
git commit -m "Claims: smallest first across your systems and unassigned ones, none over 256 bytes" -m "Agent: MaliceDevelops/maple (claude-opus-5-5)"
```

### Task 2: Aligned feedback and ranking

**Files:**
- Modify: `harness.py` (`RULES` feedback paragraph, `feedback`, new `aligned`, new `rank`, `seed`, `one_round`, `selftest`)

**Interfaces:**
- Produces: `aligned(out: str) -> tuple[int, int, list[str]]`: (instructions that line up, the longer side's count,
  difference lines) from `match.py`'s listing rows `'%s %08x  %-36s | %s'` (prefix `'  '` or `'**'`); `(0, 0, [])`
  when there is no listing. Branch mnemonics (`b*` except `blr*`/`bctr*`) drop their target operand before
  comparing. `difflib.SequenceMatcher(None, mine, theirs, autojunk=False)`; lines are
  `+0x%X: extra in yours: `x``, `+0x%X: missing from yours (the game has): `y``, `+0x%X: yours `x` | the game's `y``.
- Produces: `rank(out: str) -> float`: 2.0 when EXACT; 0.0 when it did not compile; else aligned ratio
  plus 0.001 x positional ratio (tie-break). `seed` and `one_round` keep `best[0] = rank(out)`.
- `feedback(out)` = positional summary line, then `'Lined up: %d of %d instructions match. Differences:'`, then up to 40
  lines and `'(%d more not shown)'`. Compile errors unchanged.

- [ ] **Step 1: Write the failing test** (in `harness.selftest`)

```python
L = lambda rows: '\n'.join('%s %08x  %-36s | %s' % (('  ' if a == b else '**'), 0x82000000 + 4 * k, a, b)
                           for k, (a, b) in enumerate(rows))
ins = L([('li r3, 0', 'li r3, 0'), ('mr r4, r3', 'lwz r4, 8(r3)'), ('lwz r4, 8(r3)', 'stw r4, 0(r5)'),
         ('stw r4, 0(r5)', 'blr'), ('blr', '')]) + '\nx: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT'
eq, tot, lines = aligned(ins)
assert (eq, tot, lines) == (4, 5, ['+0x4: extra in yours: `mr r4, r3`'])
assert aligned(L([('bne 0x10', 'bne 0x82000010')]) + '\nx: 0/1 equal')[0] == 1   # branch targets don't count
assert rank(ins) > rank(L([('li r3, 0', 'li r3, 0'), ('li r4, 1', 'lwz r4, 8(r3)')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 50% -> NOT EXACT')
assert rank('x: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT') == 2.0 and rank('error C2065') == 0.0
f = feedback(ins)
assert f.splitlines()[:3] == ['x: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT',
                              'Lined up: 4 of 5 instructions match. Differences:', '+0x4: extra in yours: `mr r4, r3`']
assert feedback('error C2065: x').startswith('It did not compile:')
```

- [ ] **Step 2: Run it to make sure it fails**

Run: `.venv/Scripts/python.exe -I harness.py --selftest`
Expected: FAIL with `NameError: name 'aligned' is not defined`

- [ ] **Step 3: Implement `aligned`, `rank`, the new `feedback`; use `rank` in `seed` and `one_round`; reword RULES**

RULES' "After each compile..." bullet says the feedback lines up its instructions with the game's and lists extra,
missing and differing ones with offsets.

- [ ] **Step 4: Run it to make sure it passes**

Run: `.venv/Scripts/python.exe -I harness.py --selftest`
Expected: `selftest ok`

- [ ] **Step 5: Commit**

```bash
git add harness.py
git commit -m "Harness: feedback lines up instructions, and the best attempt is the one that lines up best" -m "Agent: MaliceDevelops/maple (claude-opus-5-5)"
```

### Task 3: /O1 only where it matches; extra compiles while climbing

**Files:**
- Modify: `harness.py` (`one_round`, `work_row`, new `O1_FROM`, `EXTRA`, `more`, `selftest`)

**Interfaces:**
- Consumes: `rank` (Task 2) through `best[0]`.
- Produces: `O1_FROM = 0x82A00000`; `EXTRA = 5`; `more(hist: list[float], extra: int) -> bool`: True when
  `extra < EXTRA` and (for `extra == 0`) `len(hist) >= 4 and hist[-1] > hist[-4]`, (for `extra > 0`)
  `hist[-1] > hist[-2]`. `hist` is `best[0]` after each round that compiled.
- `one_round` gains `addr`-based gating: the /O1 second compile runs only when `int(addr, 16) >= O1_FROM`.
- `work_row`: a conversation that has used its rounds (`args.rounds`) or its compile cap continues while
  `more(hist, extra)`, `extra` counting compiles past the cap; exact and two-empty-replies still stop it.

- [ ] **Step 1: Write the failing test**

```python
assert more([0.5, 0.6, 0.7, 0.8], 0) and not more([0.8, 0.8, 0.8, 0.8], 0) and not more([0.9], 0)
assert more([0.5, 0.6, 0.7, 0.8, 0.85], 1) and not more([0.5, 0.6, 0.7, 0.8, 0.8], 1)
assert not more([0.1 * k for k in range(12)], EXTRA)
assert O1_FROM == 0x82A00000
```

- [ ] **Step 2: Run it to make sure it fails**

Run: `.venv/Scripts/python.exe -I harness.py --selftest`
Expected: FAIL with `NameError: name 'more' is not defined`

- [ ] **Step 3: Implement the gate in `one_round` and the extension loop in `work_row`**

- [ ] **Step 4: Run both self-tests**

Run: `.venv/Scripts/python.exe -I harness.py --selftest; .venv/Scripts/python.exe -I fleet.py --selftest`
Expected: `selftest ok` twice

- [ ] **Step 5: Commit**

```bash
git add harness.py
git commit -m "Harness: /O1 retry only from 0x82A00000; up to 5 more compiles while a row still climbs" -m "Agent: MaliceDevelops/maple (claude-opus-5-5)"
```

### Task 4: Roll out to Muse

- [ ] **Step 1: One real row through the new harness, outside the fleet**

Run `harness.compile_check` on a near-miss from `state/nearmiss/` and print `feedback(out)`: the lines must name
offsets with extra/missing/differing instructions and the first line must be `match.py`'s summary.

- [ ] **Step 2: Restart Muse**

Run: `.venv/Scripts/python.exe -I fleet.py --restart muse`, then `--status`.
Expected: `muse fleet: running`; batch 17's running rows back in its queue.

- [ ] **Step 3: Watch the first rows**

Within ~15 minutes `state/muse*/harness/events.jsonl` shows `compile` events with `flags` `/O2` only for rows below
0x82A00000 and no new tracebacks in `state/fleet-muse.log`. At Muse's next claim, its sizes are all <= 256 bytes.

- [ ] **Step 4: Leave it committed locally; no push.**
