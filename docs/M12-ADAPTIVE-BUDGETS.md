# M12: adaptive within-row compile budgets (opt-in)

**Status: implemented, tested offline, unmeasured.** Off unless an agent sets `adaptive_budget` (or `LSC4_ADAPTIVE_BUDGET=1`).
No live setting, claim or worker was changed. Whether it raises verified matches per hour is not known: every number
below comes from scripted fixtures, not from fleet outcomes.

## Why

MOONSHOT cohort 02 (Ember-associated workers, 2 KiB and up): 16 distinct EXACT, ten of them in visits that reported more than
30 builds. Carried work can inflate those counts. Nine winning replies used several builds, and compiler flags and variants
share that count. The cohort gives no controlled evidence that more builds on an improving row beats the same spend on
fresh starts. This change makes that testable; it does not claim it.

## Audit of the existing limits (search.py, before this change)

| Limit | Where | Effect |
|---|---|---|
| base budget | `budget()`: the agent's `runs`, else 2 × `harness.cap(size)` (30 compiles above 200 bytes) | what a row always gets |
| `limit - used` | `_work_row` | carried builds shrink what a restarted visit gets, floored at `per` (4, or 2 from 0x82A00000) |
| `STRETCH, RISING = 10, 6` | top of search.py, loop test | up to 10 compiles past the budget while the best **rank rose within the last 6 compiles**, however small the rise and however many of those compiles were known listings. Same for every size |
| `most_replies` | `max(passes × rounds, runs)` | reply ceiling |
| `stale = max(6, limit // 15)` | loop | replies in a row without a fresh listing end the row |
| `REPEATS = 4`, `stall` | loop | restart the conversation, not the budget |
| `early_stop` / `GIVEUP` / `LONGEST` | `hopeless()` | optional stop for a row not yet 80% lined up; 5 hours |
| side builds | seeds' recompiles (`probes`), `cpu_preflight` (≤60 before, ≤60 after), sibling probe | not charged to `limit`; carried CPU probes are not in `used` either |
| `used` clamp | `min(args.used, limit)` | after many restarts `used` stops at the base budget |

Two findings that shaped the design: the stretch counts any rank rise (one word of 500), and `used` is clamped, so the
plan reads `args.used` unclamped to see what earlier visits spent.

## What it does

`lsc4fleet/matching/adaptive_budget.py` (policy, pure, no listings parsed except through `coverage_feedback.analyze`, read-only) and
four narrow hooks in `search.py` (`plan_for`, `plan.note` per compile, `plan.left` replacing the two stretch lines, a result key).
With the policy off or the row under 2,048 bytes, the original two lines run unchanged.

For a row of 2,048 bytes or more whose agent opted in, **the stretch is replaced** by grants past the base budget:

- the base budget is never reduced (`runs < limit` returns what it always did);
- when the base is used up, a grant of 8 compiles (12 after two gains) is made only if all hold:
  - a **material gain** since the last decision and inside the last 12 compiles: best rank up by 0.005 (0.5 points) from the rank at the last
    gain, so single words add up, or **anchor progress**: more of the target's calls and exits covered by a fresh listing
    (unknown targets give no signal);
  - **fresh listings**: at least 3 of the last 12 compiles (and 40%) are new listings, and the row does not end on 3 known listings or
    failed builds in a row;
  - every hard ceiling below.
- each grant has to be earned by progress made after the previous one.

### Hard ceilings (all must hold for a grant; each has a test)

| Ceiling | Value |
|---|---|
| extras per row, restarts included | `min(agent's number, 40, ceil(0.5 × base))` |
| total builds the row has cost | `< base + cap`, counting **carried builds (unclamped), this visit's compiles with every variant, composition and primitive, seed recompiles and CPU probes so far**; side work uses the extras first |
| replies | the row's reply ceiling; and `cap + 6` replies past the base budget; a grant never exceeds replies left × sources per reply |
| time | 5 hours (`LONGEST`), and 3,600 s from the first grant |
| user caps | `early_stop`/`GIVEUP`/`LONGEST` are tested first and win; the agent's `adaptive_budget` number caps extras |

Not covered: the end-of-row CPU rewordings (existing cap of 60, run after the loop) and `harness.deep_search`; they run as before.
The restart floor cannot exceed remaining headroom. Time and reply limits are checked before every request.

### Settings

- `adaptive_budget` in an agent's entry in `settings.json`: `true` (cap 40) or a number of extra compiles (capped at 40). Default off. Not a
  Moonshot default (`moonshot_agents` does not enable it, because it spends compiles).
- `LSC4_ADAPTIVE_BUDGET=1` enables it for every row; `=0` turns it off over a setting (a kill switch).
- The settings page keeps a hand-set value when it saves.
- The result has `adaptive_budget` (`cap`, `granted`, `extra`, `refused`, `grants`) and the `done` event has `adaptive_extra`
  (the sanitized export keeps it).

## Tests (all offline)

- `python -I tests/test_adaptive_budget.py` (27): disabled parity (no setting, false, 0, <2 KiB, env 0, a Moonshot row), rising, flat/creeping,
  repeated listings, tiny budgets, restarts with carried builds, variants inside a grant, late wins and a displaced win, reply ceiling,
  early stop first, plus unit tests of every ceiling, anchors, window and the settings parser.
- `python -I tests/test_replay_adaptive_budget.py` (19): the replay script.
- Parity against the original code: the unchanged `search.py` from `d0dc779` and the new one gave byte-identical prompts, events and results
  (clock aside) on 11 scripted rows with the policy off (rising, crawl, flat, repeats, restart, tiny, variants, small row, early stop).
  That one-off comparison is not in the suite; the suite compares off against off.
- Full suite: `python -m unittest discover -s tests`, 714 tests, OK.

## Offline replay at equal spend

```text
python -I scripts/replay_adaptive_budget.py --fixture            # the scripted corpus
python -I scripts/replay_adaptive_budget.py --events state/*/harness/events.jsonl --sizes sizes.json [--json]
```

Each recorded visit is the baseline (what the stretch did). The replay asks the policy before every recorded reply and counts what
the events can show:

- **displaced wins**: a recorded win after the reply where the policy would have stopped;
- **freed builds**: the baseline's spend after that point; **late wins retained**: wins past the base budget the policy still allows;
- the policy's **wanted** extensions are paid from the freed builds, richest rows first, so the policy never spends more than
  the baseline; the unpaid rest is reported.

Scripted corpus (28 visits, 25 eligible; built to exercise each path, **not a sample and not evidence**):

| | baseline | policy, equal spend |
|---|---:|---:|
| builds | 887 | 841 (−46) |
| verified wins | 8 | 6 known, extension wins unknown |
| late wins (past the base) | 5 | 3 retained |
| displaced wins | | 2 (a crawl won 3 builds past the base, and a repeating row won at build 36) |
| builds per win | 110.9 | 140.2 if the extensions win nothing |

Freed 58 builds; wanted 12, funded 12. Break-even: the 12 funded builds must win once per 6.0 builds to replace the 2 displaced
wins, against 110.9 builds per win overall in this corpus. On real data this is the number to look at.

### Unknown (never estimated)

What any funded extension would have done (no source was compiled for it); wins in a reply the policy would have shortened (flagged
`at_risk`); anchor progress (not in the events, so replay can only grant less than live); why a visit ended (a visit that ran its budget out
is assumed to have been stopped by it); the recorded `runs`, `early_stop` and reply ceiling (assumed: base 30, no reply ceiling,
`--replies` to set one); seed and CPU probe builds (counted as 0); time of extensions; wins from the freed builds on other rows;
sanitized exports drop `fresh`, so it is derived from `listing_id` as a lower bound; open visits have no end. Sizes come from the event
or `--sizes`; rows with neither are left alone and counted.

## Limitations

- The constants (`MATERIAL = 0.005`, window 12, grant 8/12, 3 fresh of 40%, cap 40 or half the base) are untuned guesses. No real run
  has measured them. A 2 KiB row is 512 words: one word is 0.2 points, so material means about three words.
- The stretch it replaces gave 10 compiles to any row whose rank rose within 6 compiles, however small. Creeping or repeating rows now
  get nothing, which can displace a win (the replay counts them). Rows that rise materially get up to 15 with the default base, 40 with a
  large `runs`, instead of 10.
- With the policy on, a reply that starts within one reply's worth of the base budget's end is limited to what is left of it (the stretch let it overrun into the extras it counted as rising). The next grant, if earned, follows.
- Live spend is not equal-spend: within a row nothing funds the extras. Equal spend exists only in the replay's accounting. Reallocating
  spend across rows is M06's.
- Anchor progress uses `coverage_feedback.analyze` on fresh listings only, with its limits (switch tables, unknown words).
- No M06 cross-visit scheduling, no prompt edits.

## Rollback

Remove `adaptive_budget` from the agent (or set it `false`), or set `LSC4_ADAPTIVE_BUDGET=0`; the next row follows the old stretch exactly.
To remove the code: revert the PR. The hooks are the import, `plan_for`/`note`/`left` in `search.py`, `describe_budget`, the result key,
one line in `config.workers`, one in `settings_api.py` and one name in `moonshot_export.py`. Results carrying `adaptive_budget` are ordinary
JSON that older code ignores.
