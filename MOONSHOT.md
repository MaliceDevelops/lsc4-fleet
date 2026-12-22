# Moonshot handoff

Moonshot is the experimental branch of [MaliceDevelops/lsc4-fleet](https://github.com/MaliceDevelops/lsc4-fleet/tree/moonshot). Start with the [results and next experiments](MOONSHOT.html). This guide explains how to continue from another model or machine.

## What success means

Increase **distinct functions verified EXACT per elapsed fleet hour** at comparable spend. The aspiration is 10–100× throughput. The immediate problem is getting DeepSeek Flash to match cold functions of 2 KiB or more while preserving yield on small functions. The model doing development can change independently of the model being evaluated.

The worker gets a checked PowerPC target and asks a model for C++ source. The Xbox 360 XDK compiler builds candidates. Stock `tools/match.py` in the C++ repo decides EXACT. A listing means a build produced comparable instructions. Search rank guides exploration and differs from the fraction of aligned instructions. Preserve the verifier, source restrictions, pins, function extent checks and compile accounting. Partial assemblies never qualify for submission.

## Where to resume

On December 19–20, 2026, Cappu finished batch 13 with **zero new EXACTs in 150 visits to 80 large targets**. The two existing wins were small and predated the trial. Of 80 targets, 73 produced a scored listing. A further 70 visits revisited addresses. The fleet stopped after settling its batch. Check current status before assuming that historical state still applies.

1. **Diagnose M04 first.** Inspect `82542F80` (3,228 bytes), which filled six regions and failed on R7. Compare `823139F8`, which failed at the skeleton. Trace the actual rejection through `regional_assembly.run` and the saved conversation. Distinguish a parser rejection, compiler error, budget stop and damage to prior regions. Reproduce one failure offline before changing the protocol. Measure completed whole-file builds and retained anchors.
2. **Define the inverse route.** A teammate proposed this for large functions. Its intended algorithm is still open. One hypothesis is to derive a control-flow graph, data dependencies and typed declarations from the checked listing, then ask Flash to express that plan in C++. Clarify how this would differ from M04's existing region map and skeleton. Compare with M13 on the same cold rows before investing in a full implementation.
3. **Test effort against yield.** Compare M05 edits and full files on the same seeded sources. Count input as well as output tokens, invalid candidates, distinct listings per minute and wins. Replay M06 on the overnight visits before any live scheduling change. Check how many revisits improved a best or produced a late win. Historical replay delayed one of eight wins.

For context, an earlier Ember-associated export had 16 wins among 390 attempted large targets. Eleven wins started within five rank points of EXACT. Two frontier examples also inherited strong sources. At `822D7188` the winning change moved array clears to a shared point. At `82312750` it reordered stores. Report inherited and cold rows separately. Model attribution in contributor settings is approximate.

## Code and controls

Paths below are relative to `lsc4fleet/matching/` unless otherwise specified. All M01–M13 PRs landed. The HTML links to each review.

| Area | Entry points |
| --- | --- |
| Row setup and eligibility | `../core/config.py` workers, `harness.py` row scope, `moonshot.py` trial |
| Generation and scoring | `search.py` work_row and _work_row, Talk, Search.add, `compile_compare.py` score, rank and feedback |
| M01–03 | `harness.py` parse_reply, `coverage_feedback.py`, `model_calls.py`, root `moonshot_export.py` |
| M04, M05, M13 | `regional_assembly.py`, `edit_protocol.py`, `one_shot_initial.py` |
| M06–09 | `../fleet/shadow_schedule.py` (offline), `beta_sibling_seed.py`, `seeds.py`, `experiment_memory.py`, `beta_variants.py` |
| M10–12 | `structural_challengers.py`, root `scripts/benchmark_alignment.py`, `adaptive_budget.py`, root `scripts/replay_adaptive_budget.py` |

Cappu used `deepseek-v4-1-flash-1017`, Search, combined-beta, five slots and a 24,000-token limit. Local `settings.json` has `update_channel` set to `moonshot`. Enrollment in `moonshot_agents` activates branch defaults only on the actual `moonshot` branch. Feature worktrees need explicit switches or mocked branch scope for tests. Check environment overrides. M01, M02, M08, M09 and M13 use branch defaults subject to eligibility. M03 records telemetry, M07 uses combined-beta, M11 is a benchmark.

Additional enrollment in `moonshot_trials` assigns Search rows ≥2,048 bytes by `(int(addr, 16) // 4) % 5`. Group 0 uses Moonshot defaults. Groups 1–4 respectively request M04, M05, M10 or M12 (eight extra builds maximum under this trial). M04 takes precedence over M13 on eligible cold starts. M05 needs a compiling baseline and skips M13 rows. Check actual activation in results. Assignment is stable across visits and each group sees different functions.

## Reproduce a run

Use the fleet root on Windows. `state/cpp` and `state/rust` have independent Git histories. Raw data, settings and keys stay local. On a fresh checkout, request a sanitized export if the run files are absent.

- The 2026-12-19 baseline is `state/moonshot/trial-start.json` at `7f9d0e5`. Seek to its byte offsets in `state/cappu/harness/{calls,events}.jsonl` in binary mode. End at 07:42:42 Eastern on December 20. Cappu restarted around 21:17:42 on `6968cbd`, which restored full context after two failed M13 build rounds. Preserve both revisions when interpreting the run.
- Pair requests by attempt ID and count terminal outcomes. For events, track start through done per address and flag interruptions. Sum per-turn builds. Carried runs can appear in later totals. A compile event can represent a failed build. Require positive `tot` and exclude partial regions for a scored whole file. Deduplicate EXACT by address.
- `state/fleet-state-cappu.json` → `cappu` → batch with `num == 13` → `results` contains the latest result per address. Filter on presence of `trial_group`, including zero. Use this for feature counters absent from events. A later visit can replace an earlier result. Inspect `state/cappu/harness/<ADDR>.json` for saved exchanges and `state/experiment_memory/<ADDR>.json` for any cached compiler diagnostics.
- For a new trial, record fresh offsets, UTC or zoned start/end, commit, settings, pins and target list. Keep the prior snapshot intact. Run `moonshot_export.py` from the root for a shareable summary. Some feature-specific diagnostics require local results.

## Change and validate

Work from current `origin/moonshot`. Keep independent ideas in separate feature worktrees and PRs targeting `moonshot`. Coordinate shared edits to `search.py`. When delegating, use the user's current provider preferences and give each implementer one scope, test, budget and rollback. Use offline fixtures first. Review the diff, resolve conflicts, rerun integration tests and check CI before merging. The owner decides when to run paid live trials or restart a worker.

```powershell
git status -sb
.venv/Scripts/python.exe -I fleet.py --status
.venv/Scripts/python.exe -m unittest tests.test_moonshot_defaults tests.test_search tests.test_regional_assembly tests.test_one_shot_initial tests.test_edit_protocol
.venv/Scripts/python.exe -m unittest discover -s tests
```

For a paired benchmark, freeze the same target set, model revision, effort, seeds, guide, compiler, headers and pins. Isolate caches, randomize order, hold concurrency and spend caps fixed, and include failures and retries in wall time. Repeat on held-out families. Test small rows for regressions. Keep a separate combined run to measure interactions.

Update `script#moonshot-data` in the HTML. Keep stable IDs. Append to `benchmarks` only when the paired evidence is available. Each entry takes `label`, `evidence`, `targets` (eight-digit hex strings), `control` and `ideas` keyed by M ID. Each arm takes positive `seconds` and an `exact` address array. Optional `combined` also takes `enabled` with at least two distinct IDs. The page ranks absolute throughput changes and calculates the combined total from that run. A zero control rate leaves relative gain undefined.
