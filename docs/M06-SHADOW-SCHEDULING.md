# M06: rotating stalled rows, in shadow mode

**Status: shadow only.** `lsc4fleet/fleet/shadow_schedule.py` replays what the fleet already recorded and says
what a deferral policy would have done. Nothing calls it: `fleet.worker`, `routing.visit`, claims, settings and
workers are unchanged, and the module imports none of them. It reads `events.jsonl` (and optionally a
`fleet-state-*.json`) and writes nothing.

Why: in the small-row sample, 1,580 scored finishes covered 165 addresses, four of five wins came after the first
visit, and one arrived on visit 14. A rule that rotates stalled rows must show what it would have displaced and
which late wins it would have cost before it is allowed to run.

## Run it

From the fleet's folder (Python 3.9+, standard library only):

```text
python -m lsc4fleet.fleet.shadow_schedule [--state state] [--stop EPOCH] [--evidence FILE] [--json]
```

`--evidence` is JSON with any of `agent_of`, `helpers`, `routes`, `releases` (`addr: [[released, claimed again|null]]`),
`pending` (`addr: [[from, to|null]]`), `guides` and `tools` (`[[from, digest]]`) and `stop`. Without it, routes and
agent names come from the first `state/fleet-state-*.json`.

## Where a repeat comes from

Each visit (a `start` event closed by `done` or `error`) is traced before anything is decided:

| cause | evidence |
|---|---|
| `first` | no earlier visit in the log (a rotated log makes a later visit look first) |
| `restart` | the visit before it was cut off: another `start` came with no `done` (a restart, a CLI pause, a stop) |
| `retry` | the visit before it ended in `error` (the fleet retries a row up to three times) |
| `helper` | the worker or agent only helps (`helps` in settings); `rescue` and the helper loop |
| `route` | both agents are in the row's route plan (`first`, owner, `miss`) and they differ |
| `claim` | the issue changed, or the row was released and claimed again (claiming.py starts it afresh) |
| `revisit` | nothing above: the repeats the policy is about |

Only a `revisit` can be deferred. A cut-off visit never counts as stall evidence.

## Policy under test

- A row is **stalled** after 2 finished visits with no new best score (more than 1e-6) and no structural signature it
  had not shown before. Events carry no signature today; a `signature` string on a `done` event is used when present.
- A stalled row's next revisit is **deferred**, unless:
  - **reopen**: the seed (the visit started from other source than the last visit left), the guide, the tools or the
    strategy (agent, loop, harness profile) changed. The count starts again with that visit as the first of the two.
    An unknown value never reopens.
  - **explore**: every 10th stalled revisit of the row runs anyway. This reserves at most a tenth of all visits, no
    row starves, and the count is the row's own, so a restart cannot change it.
  - a new claim, a restart, a retry, a helper or a route step always runs. A helper's miss is not a second stall.
- **Claims**: a row with an unconfirmed claim (`pending`) is never deferred. A released row is left out until it is
  claimed again. Deferring never releases or claims anything.
- **Stop**: no visit starts after it, exploration included. Rows deferred at that moment are listed as
  `handed_back_at_stop`.
- The scheduler learns only from visits it would have run. A win on a visit it would have deferred is a **delayed
  win**, reported with the visits and seconds it waits at least, and how many more candidate visits until the row's
  next exploration.

## What the report says, and what it cannot

Displaced attempts (runs, seconds, how many would have raised the best), delayed wins by kind (`first_visit`,
`kept_late`, `rescued_explore`, `rescued_reopen`, `displaced`), exploration share, the causes of every repeat and
`unexplained_revisits`.

It does **not** say whether the time freed would have produced more matches. Net unique EXACT per fleet hour is
reported as unmeasured. Confirm it in a prospective trial, with deferral live behind an opt-in, before any rollout.

Limitations: seconds are per visit, not wall-clock fleet hours (rows run in parallel); `first` means first in the
log; deferral of a rotated row is a lower bound on delay because only recorded visits exist; the structural
signature is blind until events carry one.

## Rollback

Delete `lsc4fleet/fleet/shadow_schedule.py`, `tests/test_shadow_schedule.py` and this page. No state, setting or
runtime path refers to them.
