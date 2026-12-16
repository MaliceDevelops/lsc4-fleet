# Fleet Agents — overnight matching with Muse and Claude Code

> **Historical design.** Overnight and its global tiers have been retired. The current
> [per-agent work routing controls](ROLLING.md#work-routing) apply to Standard and Rolling claims.


**Design for `Malice-Experiment` · 14 December 2026 · First local rollout on `malice-overnight`**

### Picking tiers and stopping a run

Use **Matching tiers** on [Agents](http://127.0.0.1:8787/agents.html) or [Settings](http://127.0.0.1:8787/settings.html). Changes save immediately for the next claim. The four switches control eligibility for all models and start enabled. The highest trigger wins, so disabling T4 also excludes short functions with a jump table or vector code. The picker skips disabled rows before filling the claim and rechecks the controls immediately before posting. Existing claims finish on their remaining budgets. With all four off, new claims wait until a tier is enabled. A completed run needs **Resume fleet**.

| Control | What happens |
|---|---|
| Freeze view | The screen stops refreshing. The fleet keeps running. |
| Pause fleet | New work pauses. A call already sent can finish and save its best candidate. |
| Finish batch & stop | Stop new claims, finish held rows within their budgets, publish verified work, return misses with notes, then exit. Resume Muse first if it is paused. Tool holds and PR limits may delay publication. |
| Pause Claude | Muse remains available for every enabled tier. A row already attempted by Muse does not get an unlimited repeat. |

When a shared Claude window fills, both Claude models wait. If only Opus is restricted, Sonnet remains eligible. Muse can handle new rows and unfinished Claude-first work while it has budget. A completed Muse miss pending an unavailable Claude handoff is returned with its best result.

### Running this checkout

Open **Agents** in the [local portal](http://127.0.0.1:8787/agents.html). Start with the existing fleet launcher if a new browser needs to authenticate. **Freeze view** stops UI refresh only. **Pause fleet** checkpoints in-flight work at reply boundaries. **Drain & stop** finishes current batches and exits. A paused, stopped or exhausted run can be started again from the Agents tab. Use Settings for trust holds. Keep the computer awake and signed in. The fleet runs its `muse` agent this way only with **Overnight mode** on in that agent's settings (More options); with it off, Muse runs the fleet's own loop and never calls Claude.

The installed version uses the existing Muse configuration, a single shared Claude Code worker, the experimental Search loop and the existing fleet publisher. The portal reads the scheduler heartbeat and per-turn SQLite ledger. It shows the most recent 12 hours separately from batch totals. A model's saved candidate may be older than its latest attempt. The CLI supplies live five-hour and weekly percentages when available. The subscription consent is bound to the signed-in account. Until it is given, and again after the account changes, Sonnet and Opus show **Confirm subscription-only use** on the Agents page. Verify that paid usage credits (extra usage) are disabled on that account, then press it and OK: it records the signed-in account and plan, and Sonnet and Opus clear on the next refresh. If the page can't be used, pause Claude and run the following in the trusted checkout only after the account owner confirms.

```powershell
.venv/Scripts/python.exe -c "import overnight; overnight.confirm_account()"
```

**Current boundaries.** This revision uses the existing launcher and persisted batch files to recover on the next start. It does not install a Windows service, keep-awake mode or an automatic reboot task. A hold for changed upstream tools still requires local approval. The experiment ledger records turns and candidate builds, excluding separate seed probes. Scheduled compiler-only barrier searches are disabled. The shared Claude worker accepts one preferred structural problem and a short queue of Muse handoffs. If the queue is full, remaining Muse misses are released. The planned preflight wizard, manual per-row routing, guaranteed end-to-end recovery of every ambiguous remote write and full provider comparison remain future work. Sections below describe the target behavior.

Start the fleet once. Muse keeps working through eligible rows while Sonnet takes structural problems and Opus takes the hardest cases when available. One scheduler owns claims, the compiler and publishing. When Claude runs out, the scheduler saves its work and keeps Muse busy. The portal should answer three questions at a glance — **what is working, what is waiting, and what happens next?**

## 1. Decisions for this installation

| Decision | Behavior |
|---|---|
| Agents | Keep the existing Muse connection. Use the locally signed-in Claude Code CLI on Pro or Max for Sonnet. Automatically enable Opus on hard cases when the subscription permits it. No additional paid provider or coordinator model. |
| Claude allowance | Use the full included allowance. Reserve 0% of the five-hour and weekly windows. Honor every applicable model-specific restriction too. Stop on exhaustion. Never switch to API billing, purchase credits or enable overage. |
| Lifetime | Run without a browser until paused or the eligible pool is exhausted. No arbitrary morning cutoff or batch count. A temporary quota or GitHub wait is not exhaustion. |
| Publishing | Preserve automatic claims, per-match commits, PRs, release comments, separate issue notes, attribution and existing limits. No automatic merge, rebase, force push or push to main. |
| Scope | Redesign the Agents area and replace worker orchestration. Preserve the portal's PR history, timeline, settings approvals, compiler isolation, picker intent and benchmark history. |
| Safety | Each claimed row has one owner and at most one active solver. Two solvers can share knowledge without creating another claim. Only the project's verifier can declare EXACT. |

**One prerequisite for subscription-only operation.** Before enabling the Claude lane, confirm that Claude usage credits are disabled on the account. With credits enabled Claude can keep accepting requests at paid rates after a limit. Turning off auto-reload alone can leave purchased credits available. Show this check in setup, record the confirmation per account and invalidate it on account change or evidence of paid usage. If it cannot be established, run Muse only. The desktop app cannot guarantee a spending ceiling if the account setting is later changed elsewhere. [Anthropic's usage credits guide](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans)

## 2. The new Agents screen

Replace the current agent card collection with one compact operational view. Keep a one-line summary on Portal, linking to **Agents**. Give the existing Workers URL a compatible route into the new row table. Keep credentials, provider setup and tool approvals under Settings. Do not render unused provider cards.

### Desktop wireframe

Illustrative data. All times here are local to the operator.

```text
 LSC4    Overview    AGENTS    Pull requests    Settings             Live · 2s ago
 ────────────────────────────────────────────────────────────────────────────────
 Running overnight      18 EXACT   6 active    9 queued    1 PR     [Pause] [Drain ▾]
 Batch 84 · #105        Next action   Pick 4 rows after this batch settles

 CLAUDE CODE · ONE ACCOUNT                  5 hour   ██████████ 100%   resets 03:20
 Included use only · read 38s ago           Weekly   ██████░░░░  61%   resets Fri 11:00
 Both models waiting until 03:20. Muse continues.                   [Usage details]

 SOLVER       STATE           SLOTS    CURRENT WORK                NEXT
 Muse         Running          6/8     3 fresh · 3 refinements     9 queued
 Sonnet       Limit reached    0/1*    Saved 8295CCF0 · 42/43      Retry at 03:20
 Opus         Waiting          0/1*    Hard cases only             Shares Claude slot
 * Sonnet and Opus share one slot.                                 [Routing policy]

 Work queue      [All] [Active] [Waiting 2] [EXACT] [Released]    [Search address]
 ADDRESS    TIER    SOLVER     BEST       CHANGE    BUILDS   WHY / NEXT
 82370708   T4      Muse       29/32      +1          5      VMX · try new layout
 8295CCF0   T3      Sonnet     42/43       —          8      Waiting for shared reset
 822F3288   T4      Opus       —           —          0      Switch · parked, unclaimed
 ────────────────────────────────────────────────────────────────────────────────
 Latest event   02:14  Claude paused · 2 handoffs saved · 0 claims lost    [History]
```

### Interaction contract

- **Start overnight** opens a short preflight with eligible rows by tier, Muse health, Claude account and overage status, Opus availability, open PR count, tool trust, compiler health and disk space. Show exactly what will post to GitHub. Once started, no recurring confirmation for authorized operations.
- **Pause** blocks new claims, model calls and publishing. Finish the current model call or compile, save its result and reconcile already-issued GitHub writes. Show any held addresses and how long they have been held. **Resume** checks ownership before continuing.
- **Drain and stop** stops claims, finishes or cleanly returns held work and settles publication. **Stop now** cancels local work and journals unresolved actions for recovery. Separate **Freeze display** affects only rendering. Closing a tab never sends a stop.
- **Solver controls** allow pausing Muse, pausing Claude as a group or disabling Opus alone. Show model availability, shared occupancy, next eligible time and a plain-language reason. Disabling Opus preserves Sonnet.
- **Row drawer** shows the tier triggers, ownership and batch, model history, game versus candidate disassembly, first meaningful mismatch, best source, rejected explanations, exact verifier result and GitHub links. Pin, defer or request escalation through the same ownership and usage checks.
- **Morning summary** shows unique verified rows, published rows, releases, unclaimed deferrals, remaining claims, Claude downtime, gains after handoff and the last failure needing action. Avoid a toast for every compile.
- Use a neutral, high-contrast workspace, tabular numerals, monospace addresses and labeled status icons. Preserve horizontal space for diffs. On narrow screens stack usage and solver states above a short queue and open details full-screen. Every control works with a keyboard, focus returns on drawer close, updates preserve scroll and selection, and animation respects reduced motion. Never rely on bar color alone.

## 3. Workflow

```mermaid
flowchart TD
    A[Start or recover] --> B[Reconcile claims, PRs, holds and saved work]
    B --> C{Held row ready to resume?}
    C -- Yes --> G[Restore row and best experiment]
    C -- No --> D[Preview picker and validate candidates]
    D --> E{Dispatchable work?}
    E -- Yes --> F[Choose tier and solver, recheck ownership, claim once]
    E -- Waiting or held --> W[Persist next wake time]
    E -- Approval required --> X[Hold for diagnosis]
    W --> B
    E -- Exhausted --> Z[Settle outstanding writes and finish run]
    F --> G
    G --> H[Compile saved candidates and inspect the first difference]
    H --> I{EXACT?}
    I -- Yes --> V[Reverify saved source and targets]
    V -- Pass --> P[Commit, publish and post issue note]
    V -- Fail --> X
    I -- No --> J{Useful next experiment?}
    J -- Yes --> K{Solver}
    K -- Muse --> M[Muse search]
    K -- Claude --> Q{Account and model eligible?}
    Q -- Yes --> S[One Sonnet or Opus turn]
    Q -- No --> T[Checkpoint and reroute, defer or return claim]
    S -- Candidate --> L[Validate, compile and record each variant]
    S -- Limit during turn --> T
    M --> L
    L --> I
    J -- No --> R[Save best, release with reason and post issue note]
    P --> B
    R --> B
    T --> B
```

The diagram follows one row. In production, independent workers dispatch concurrently, the compiler has a separate bounded pool and GitHub writes are serialized. A waiting row must never occupy a worker thread, compiler slot or global claim lock.

### Worked overnight example

| Local time | Event | What the scheduler does |
|---|---|---|
| 22:00 | Start overnight | Reconcile prior work. Claim the first validated batch. Give Muse several independent rows and Sonnet one structural mismatch. |
| 22:11 | Sonnet fixes the frame but two operands still differ | Save the improved source. Muse tests isolated operand changes. Opus takes the next difficult switch reconstruction using the newly free Claude slot. |
| 02:14 | Claude reaches the session limit in the middle of a turn | Save the last verified candidate, release the Claude slot and block both models. Continue Muse work. Return a stranded claim if it cannot be usefully worked within the hold limit. |
| 02:27 | GitHub accepts a batch claim and the process crashes before saving the response | On restart, find the existing claim by owner and address set, store its comment ID and resume the same batch. No second claim. |
| 03:20 | Session resets | Check the weekly gate first. If open, allow one queued Claude task after jitter. Otherwise keep Muse working until the remaining block expires. |
| 06:45 | You open Agents | Read the run summary and inspect any blocked rows. Work continues without a morning prompt. |

### Keep the picker, split preview from claim

1. Refresh the approved upstream picker, function index, C++ main matches, current guide, hand-outs, live issue claims and open PRs. Retain existing priority rules, ownership restrictions and byte ceiling. Validate every path, including manual priorities, hand-out tables, retries and adopted claims.
2. Adapt the upstream selection logic to produce a **read-only proposal** before its claim side effect. Pass the same validated address list to the final check and claim. Prefer a versioned upstream interface. Until available, require an exact supported picker revision and contract tests. If patching fails, hold new claims. Never silently fall back to uncapped selection.
3. Reject missing or inconsistent function boundaries, zero or unaligned sizes, disallowed systems including network, out-of-scope sizes, claimed or matched rows and addresses in open PRs. Route unknowns to **Needs indexing**. Never synthesize a 64-byte function. Distinguish missing metadata from a verified empty pool.
4. Classify eligible work before claiming. Preserve the priority bands, then favor untried rows, high-quality new evidence and waiting time. An old retry needs a changed seed, guide rule, compiler finding or solver strategy. A previous release remains subject to the project's reclaim rules.
5. Keep one new claim at a time. Once a batch has a PR, the queue is empty, finished rows are accounted for and at least half the Muse slots are free, ask the upstream picker for up to one free slot per new function. Allow at most two unfinished batches. The picker verifies live PR coverage, claims and limits before posting. A refusal leaves running rows alone. Recheck conflicts under the existing lock and dispatch only addresses confirmed after the post.
6. Let the authorized batch owner retain the claim through handoffs. Store the actual solver and winning model separately. Use repository-approved identities and trailer formatting. If an identity cannot legally publish a helper's solution under project rules, hold publication for correction.

## 4. Who solves what

The coordinator is deterministic Python. Spend replies on C++ hypotheses. Use the project's [tier classifier](https://github.com/SuperSloppers/large-steal-car-4-cpp/blob/adc24dce16a3e46176f2637bfaf10ec1da5b6913/tools/dump_disasm.py#L68-L121) and [tier guide](https://github.com/SuperSloppers/large-steal-car-4-cpp/blob/adc24dce16a3e46176f2637bfaf10ec1da5b6913/MODEL-TIERS.md#L7-L34). Apply the highest trigger, then adjust the solver using the actual remaining difference.

| Tier | Trigger | First approach | If still stuck |
|---|---|---|---|
| T1 | ≤64 B, straight line, ≤1 call, no locals | Muse, direct solution | Check signature and sibling examples. Escalate only with a concrete mismatch. |
| T2 | 65–100 B or one branch or two calls | Muse with controlled variants | Sonnet for persistent type, layout or branch problems. |
| T3 | 101–200 B, locals, conversions, multiple branches or ≥3 calls | Sonnet for structurally wrong code. Muse for a good seed or when Claude is busy. | One different hypothesis from the other solver. Opus only if the failure proves unusually difficult. |
| T4 | >200 B within scope, VMX128, indirect dispatch, exception code, unknown layout or unresolved compiler idiom | Opus if available for genuine structural problems. Otherwise Sonnet. | Muse can still close a narrow scheduling difference. Defer deep work if no suitable model is available. |

A 128-byte vector function can deserve Opus. A 240-byte function with a single swapped operand can go directly to Muse. Size limits admission to the pool. The compiler evidence determines the next experiment.

### How the workers differ

**Muse — volume and controlled experiments.** Keep the configured concurrency ceiling and existing API pacing, including adaptive mode when enabled. For each row, compile approved saved seeds first. If a seed is close, send only the best source, a distinct alternative, minimal context, the aligned difference and prior attempts. Ask for one complete candidate and up to three independent edits when Search permits. For poor seeds, request one fresh reconstruction from the listing. Use sibling examples and actual image literals when available.

**Sonnet — diagnosis and repair.** Give it the first structural mismatch, register lifetimes, stack-frame discrepancy, call signatures, the nearest matched siblings and a compact experiment table. Ask for one explanation and changes that discriminate between competing explanations. If a new candidate gets close, send the remaining mechanical search back to Muse. Avoid asking Sonnet to reread an entire transcript or review every easy EXACT.

**Opus — hardest remaining problems.** Trigger automatically for difficult structures, a genuinely new compiler idiom or two failed independent structural hypotheses. Ask for a reconstruction of the whole function and a control edit that could disprove it. Compile the proposal immediately. Give any promising mechanical follow-up to Muse. Opus gets no separate claim and no permission to run shell commands.

### Starting budgets, subject to measurement

| Worker | Per handoff | Stop or move earlier |
|---|---|---|
| Muse | T1/T2 up to 10 replies / 32 builds. T3/T4 up to 16 replies / 48 builds. | Six consecutive replies produce no fresh listing, three yield no candidate, or 40 minutes have elapsed before another request. |
| Sonnet | Up to 3 replies / 8 builds | The cause is identified, no new evidence emerges in two turns, or Claude becomes unavailable. |
| Opus | Up to 2 replies / 6 builds | A usable reconstruction is found, or the second idea fails. |
| Local compiler | Up to 6 targeted edits per row | Stop after three identical listings. Skip barriers unless the diff points to scheduling and project rules permit them. |

First limit reached wins. Apply any stricter hand-out cap. Count both optimization settings, worker variants and seed probes toward a project-wide compiler cap when required. At most one visit per solver plus one bounded Muse cleanup within its remaining allowance. A handoff or restart cannot reset a row's budget. Start with a 20-minute active-time ceiling per ordinary ≤256 B row. Record a distinct reason when time expires. These are pilot values, independent of subscription percentages.

**Experiment record.** Save the source hash, compiler and flags, guide revision, listing fingerprint, aligned and positional scores, wrong targets, edit rationale and result. Cache identical builds for the same toolchain, image and dependency set. Compare candidates using the same ranking in both worker and handoff paths. An aligned score helps choose a seed. Only a clean individual `match.py` verdict authorizes publishing.

**Why these choices.** In the 14 December local comparison of the saved Muse backlog, 37/136 indexed small misses were harder than size predicted. Third and fourth appearances together consumed 5,175 replies for eight wins. A local test of 1,557 barrier variants improved six of 48 candidates and produced no EXACTs. These results motivate selective escalation. They do not establish that a particular model or the full Search loop wins.

## 5. Claude usage controller

### One account, two models, multiple limits

Use **one shared Claude slot** for the first release. Sonnet and Opus draw from the same subscription. A limit on the account blocks both. Only an explicitly model-scoped restriction permits switching to the other model. A missing Opus entitlement disables Opus without disabling Sonnet. Never infer two independent weekly pools from two model names.

[Claude's limits](https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work) include use in other Claude surfaces. A fixed messages-per-hour conversion will drift. Display provider-reported percentages and reset instants, plus source and age. An unknown reading must stay unknown. Store UTC and render local date, time and countdown, including the day for weekly resets.

### Obtaining trustworthy signals

1. Reuse the signed-in, unmodified local Claude Code binary. Verify the active login via [`claude auth status`](https://code.claude.com/docs/en/cli-reference) in the same execution context as the solver. Accept the user's subscription login only. Keep the subscription inside the CLI, sanitize credentials from child overrides and never read, copy, proxy or log OAuth tokens. Follow [Anthropic's authentication guidance](https://code.claude.com/docs/en/legal-and-compliance).
2. Keep the CLI isolated in an empty working directory with safe mode, tools disabled, no persistent session and an explicit model. Preserve the branch's existing security checks. Parse structured result and failure metadata before reducing errors to text. Verify the actual returned model where exposed. Do not use a paid API fallback or assume `--fallback-model` handles quota. [Claude Code model fallback](https://code.claude.com/docs/en/model-config)
3. Refactor the existing portal usage reader into a shared, read-only adapter. Prefer a newer [Claude Code status-line reading](https://code.claude.com/docs/en/statusline) when present. It may include `rate_limits.five_hour` and `rate_limits.seven_day`, each with `used_percentage` and `resets_at`. The fields can be absent independently. Do not assume a headless safe-mode call invokes an interactive status line. Treat undocumented cache fields as optional hints. Never depend on a browser polling the portal.
4. Make verified limit responses, retry metadata and typed model-access failures authoritative. Unit-test sanitized output samples from the installed CLI. Handle an error result even on exit code zero. Do not assume every version emits every field. Keep unknown error classifications visible and redact account details.
5. Check before **each reply**, including retries. A five-minute-old reading of available capacity is stale. A known exhausted window remains blocking until reset or newer authoritative evidence clears it. Never clear a block merely because a field disappears. Tokens, dollar estimates and rounded progress bars cannot predict the next request's allowance.

### Admission and recovery

```text
dispatch(row, model, time):
    acquire the account's single durable lease, or leave row queued
    refresh login, known limits, account identity and current pause state
    if login changed or paid overflow is unconfirmed: hold Claude
    if model entitlement is denied: return row to routing with that model excluded
    blocks = active account blocks + blocks scoped to this model
    if any timed block remains: wait until the latest relevant reset + jitter
    if an unknown-reset block is not due for a trial: wait for the recovery timer
    if a recovery trial is due or usage is missing, stale or just reset:
        allow one real task as a trial
    otherwise: allow one normal turn
    persist checkpoint, then invoke Claude Code outside the database transaction
    record result, usage observations, new blocks and row state atomically
    always release the lease after the child exits or is safely reaped
```

Every early exit releases the lease. Trials require confirmed subscription-only operation, no unexpired block and no other request in flight. A trial uses the best queued task, never a synthetic “are you there?” prompt. A successful reply counts as useful work and permits the next serialized turn. If percentages remain unavailable, show **Usage unknown · last call accepted**. The account's included-use cutoff is the backstop.

| Signal | Response | Resume |
|---|---|---|
| Five-hour usage exhausted | Pause both Claude models. Muse continues. | Reported session reset + 15–45 seconds of jitter, then one trial. |
| Weekly exhausted | Pause both. Do not wake every five hours. | Weekly reset, or later if another restriction remains. |
| Both blocked | Keep both reset times. | Use the later relevant reset. Recheck before dispatch. |
| Explicit Opus-only restriction | Save Opus progress. Use Sonnet if eligible. | Recheck Opus at its own reset or after an entitlement change. |
| Limit reached, scope unknown | Treat as account-wide. Parse a trustworthy reset if provided. | Without reset, recheck local signals first. At most one real trial after 15, 30, 60, then 120 minutes between failures. Honor any longer server wait. |
| Temporary overload, ordinary 429 or transport failure | Respect retry-after and exponential backoff with jitter. Keep it separate from weekly usage. | Resume cautiously after cooldown. Repeated unknown failures pause Claude and surface the reason. |
| Signed out, expired login, paid billing detected or incompatible CLI | Stop Claude dispatch. Show one actionable alert. | Revalidate after the operator fixes it. Muse remains available. |

**Example.** At 02:14 Sonnet hits the five-hour limit. The next reset is 03:20 and weekly usage is 61%. Muse continues. At 03:20 plus jitter the scheduler sends one useful request. If the weekly window is also full until Friday 11:00, neither model wakes at 03:20. All blocks survive restarts. A weekly wait never holds a claim for days.

## 6. Overnight reliability and publishing

### Persistent state

Use Python's built-in SQLite on local disk with WAL, foreign keys and short transactions. One coordinator owns mutations. Workers return structured events. Keep source and large compiler logs in the existing per-row artifact directory, referenced by content hash. Publish compatibility snapshots atomically for existing portal readers during migration.

| Record | Required information |
|---|---|
| Run | Desired state, actual state, policy revision, heartbeat, eligible count, next wake, blocking reason |
| Batch and row | Owner, issue, remote comment ID, address, tier and evidence, state, best source, remaining budgets, lease and generation |
| Attempt | Solver, actual model, hypothesis, inputs, source hash, comparison, distinct listing, duration, usage and error class |
| Claude usage | Opaque account key, scope, window, percentage or unknown, reset, observed time, source, blocked-until, trial state |
| Publication outbox | Deterministic operation key, dependency, payload hash, remote ID, attempt time, result and reconciliation status |

**Recovery rules**

- Use one process lock for the installation and a fencing generation for each lease. Heartbeat every 15 seconds. On restart verify process liveness, stop or reconcile orphaned children, then recover abandoned work. A late result from an expired lease cannot replace newer state.
- Recover from the last compiled candidate. Save the budget debit before dispatch. A lost reply remains an unknown attempt. Never silently retry an expensive call while the old CLI process may still be running.
- Keep provider timeouts, compiler timeouts and GitHub retries separate. Retry temporary Git fetch failures with capped exponential backoff and jitter. On stale repository state, stop new claims and publication. Existing authorized local work may continue against pinned tools while trust remains valid.
- A changed upstream tool, unsafe source, unapproved compiler flags, invalid index or lost repository identity activates the existing approval hold. Never auto-approve. Detect low disk, repeated compiler failures and stalled workers. Avoid a restart loop and retain the last useful failure.
- The local supervisor owns the run. Closing the portal has no effect. Use the existing launcher with an optional Windows restart-on-failure task under the same user. Resume only a previously running session. Preserve intentional pauses across login and reboot. While running on AC, offer an explicit keep-awake option and release it on stop. No work can progress while Windows is asleep.
- When capacity is temporarily unavailable, persist a wake time. When two successful, fresh scans 60 seconds apart find no eligible rows and no pending writes or held work, end the run as **Complete**. An upstream failure, PR cap or timed quota wait cannot be counted as an empty scan. If all remaining rows need operator intervention, show **Blocked** with reasons.

### Claim lifetime and clean publication

1. On a quota interruption, checkpoint and offer the row to another solver only when it has a useful experiment. If the reset is soon, keep the row for at most ten minutes or the project's shorter allowable hold. Otherwise return it with an accurate reason and separate note. A provider interruption is distinct from a failed code attempt. Keep an unclaimed follow-up reference and recheck reclaim eligibility later.
2. Recompile every saved winner individually with the approved verifier in the publication checkout. Verify target names and relocation-sensitive literals, allowed source patterns, flags and required table entries. A mismatch blocks that row. Never place near misses in tracked match files.
3. Keep existing batch publication and late-result support. A half-idle batch can publish verified rows only when remaining work has an explicit disposition. Keep a late result associated with its original batch and recheck PR state before appending. If its PR has merged, reconcile main and project rules before any follow-up.
4. Enforce the existing account-wide PR cap, draft counting and stricter installed per-agent limits under a common publication lock. Recheck just before PR creation. At capacity, slow intake, keep verified work and wait for capacity. Do not release a winner because publication failed.
5. Record each claim, release, push, PR and separate issue note as a durable intent before the network call. Reconcile by issue, claim owner, address set, branch, commit and operation ID after timeouts. Preserve the required first line of claim and release comments. A crash after GitHub accepts a write must not duplicate it on restart. Ambiguous writes require reconciliation before retry.
6. For genuine misses, save the best source and compiler differences, then post the required `gave up:` explanation and a separate note. For wins, include actual solver contributions, per-row checks, budgets and project-required metadata in the PR. Keep the approved Agent trailer last. A batch is settled only when each claimed address has a verified disposition and its notes are confirmed.

## 7. Implementation map

Target the existing Python and local HTML/JS stack. Keep the portal usable during rollout and avoid a separate frontend build system.

| Existing touchpoint | Proposed implementation |
|---|---|
| [fleet.py](../fleet.py) — picker, rescue, tick, finalize | Keep CLI entry points. Extract `picker_adapter.py`, `scheduler.py`, `store.py` and `publisher.py`. Replace the opportunistic helper lock with durable handoff queues. |
| [harness.py](../lsc4fleet/matching/harness.py), [search.py](../lsc4fleet/matching/search.py), [harness_feedback.py](../lsc4fleet/matching/harness_feedback.py) | Expose a bounded single-turn operation, shared experiment record, source validator and deterministic scoring. Keep Classic available for comparison and rollback. |
| [provider.py](../lsc4fleet/matching/provider.py), [config.py](../lsc4fleet/core/config.py) | Preserve Muse pacing. Add `claude_usage.py` for account-wide admission and `claude_cli.py` for typed result parsing. Default to Sonnet, detect Opus availability, use the installed CLI's supported model selectors and record resolution. |
| [lsc4fleet/portal/server.py](../lsc4fleet/portal/server.py), [lsc4fleet/portal/worker_view.py](../lsc4fleet/portal/worker_view.py) | Move quota decisions out of the display code. Serve one versioned projection for both views. Never return credentials, raw CLI configuration or unrestricted paths. |
| portal/index.html, portal/app.js, portal/workers.html, portal/workers.js (all removed 12-15: the Agents page took their place), [portal/css/agents.css](../portal/css/agents.css) | Replace `agentCard` with the run summary. Reuse the worker table for Agents, add a shared usage strip, handoff history, drawer and morning summary. Keep the old Workers link working. |

**Local interface.** Read `GET /api/agents/snapshot?after=<revision>` every two seconds while visible, slow down in the background and request a fresh snapshot after disconnect. Load row detail on demand. Render stale data with its age. Write only through explicit local POST controls carrying command ID and expected revision. Reject duplicate or stale commands safely. Preserve loopback binding, local approval restrictions, origin and CSRF checks. Escape all model output and issue text. The UI can request a handoff but cannot bypass a quota, ownership or tool hold.

### Example defaults for the new policy

Proposed schema only. Do not feed this directly into the current loader.

```yaml
mode: until_paused_or_exhausted
publish: automatic
picker:
  max_bytes: 256
  known_boundaries_required: true
  excluded_systems: [network]
  max_waves: 2
muse:
  concurrency: existing_adaptive_limit
  loop: search
claude:
  transport: signed_in_local_cli
  shared_concurrency: 1
  primary: sonnet
  opus: automatic_hard_cases
  reserve_five_hour_pct: 0
  reserve_weekly_pct: 0
  allow_paid_overflow: false
  stale_after_seconds: 300
handoff:
  max_quota_hold_minutes: 10
  repeated_reply_limit: 2
```

The policy cannot override the project's tighter limits. The paid-overflow field declares the local admission policy only. It cannot disable the account's billing feature.

## 8. Rollout and acceptance

| Phase | Deliverable | Exit test |
|---|---|---|
| 1. Observe | Add the store, read-only Agents view, classifier, picker preview and quota simulator. | Replay saved batches without GitHub writes, model calls or changed live decisions. Explain every exclusion and tier. |
| 2. Control | Introduce the scheduler and Muse-only path behind a flag. Shadow the old queue first. | No double claims. Recovery tests pass across fetch, compile and PR failures. The old controller and the new one cannot own the same batch. |
| 3. Add Claude | Enable Sonnet, then conditional Opus, for one supervised batch after subscription preflight. | Verify a real model selection and handoff. Simulate both window limits, missing data and resets without deliberately burning the allowance. |
| 4. Run overnight | Enable automatic publication, recovery and bounded retries for a full night. | Morning summary reconciles every address. No duplicate posts, orphaned work, API billing fallback or attempts during known blocks. |

**Failure drills before unattended use**

- Five-hour limit mid-reply, weekly limit mid-batch, both blocked, one model unavailable, interactive Claude usage in a different window, expired login, stale status and a reset spanning a daylight-saving change.
- Missing index entry, network address supplied as a priority, changed upstream picker text, stale ownership, full PR capacity, upstream tools awaiting approval and an invalid branch target despite a high score.
- Kill the coordinator after a claim posts, after a compile, after a push, between PR creation and its issue note, and while a Claude child is still running. Reconcile each action exactly once.
- Close the browser, restart the machine, suspend and resume, pause during a handoff, drain with zero winners, disconnect GitHub and restore it. Confirm the queue remains bounded and the UI explains each wait.

**Prove the improvement.** Compare the current loop and the rewrite on the same frozen addresses, seeds, verifier and time budgets. Separate fresh work from retries and report per tier. Measure unique verified EXACTs per wall-clock hour, per 1,000 Muse replies and per 100 Claude turns, plus handoff conversions, duplicate listings, time blocked and verified-to-published delay. Track Claude window consumption as an account observation, since personal activity shares it. Use isolated replay queues with no claims. Look for more wins per night without increasing incidents or wasting Claude turns.

**Rollback.** Drain the new coordinator, reconcile remote writes, export a compatible snapshot and switch the launcher back to the old controller. Never run both against live claims. If quota handling is in doubt, keep the old controller on Muse only until verified.
