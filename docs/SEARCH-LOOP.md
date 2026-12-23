# The search loop

`harness.py` has two ways to work on a row. Its own loop asks for one file per reply. `search.py` gets several compiles
out of each reply. Select **Run settings → Search mode → Multiple variants per reply** in Settings, or set
`"loop": "search"` in its `settings.json` entry, then restart the fleet. Rows already running start again from their best
saved source.

Use it when the model's replies take much longer than a compile does: a slow or reasoning model, with
[the Docker sandbox's open containers](DOCKER.md).

### Rewording close misses

A rewording says the same thing in C++ another way, so the compiler picks other registers or another order. Fleet tries
them as local compiles, with no model call, when a source is close (same length, 80% lined up, or at most 8
instructions off): up to 60 before the first model request and up to 60 on the best source after the last one. A source
already compiled isn't built again, so a second pass on the same source goes on where the first stopped. Both
loops do it.

It is on by default and needs the configured Docker compiler sandbox; without one, nothing runs. To turn it off, use
**Run settings → Reword close misses** (`"cpu_preflight": false` in `settings.json`), save and restart Fleet.

The rewordings are those of the C++ repository's `tools/reword.py` (once `trick_pass.py`), which matched 37 near misses
there (its #1577, #1582 and #1710). In turn, each at every place it fits:
- a call's arguments named before the call;
- a field reached through a pointer to it;
- a float constant written out instead of read from a global;
- one product of a sum computed first;
- one integer or pointer argument passed as a one-field class;
- a cached value read again at one use;
- a callee's matched source put in the file;
- one integer declaration's signedness;
- a call, an expression or a few statements moved into an inline helper;
- the first pointer parameter written as `this`;
- an `if` written another way;
- a local bound to a const reference to a cast temporary (`const float& x = (float)(e);`);
- `volatile` on one global, field, local or read through a cast pointer;
- `__restrict` on one pointer local;
- one to six unused `int` locals at the top of the row's function;
- a callee or global declared the way matched files declare it (read from `src/` with `git grep`);
- a callee's integer parameter or return type;
- a local copied through a temporary.

Then two edits of different kinds together, the kinds that need a syntax tree left out. Those read the source with tree-sitter
(`lsc4fleet/matching/rewordings/`); without it, the others still run. A global, field or callee that no function in the
file uses is left alone, and so is a local that a const reference can't hold (one that is changed or has its address
taken). Fleet uses its normal source checks, the C++ repository's refusals, the pinned compiler and the stock
EXACT verdict. It does not run the C++ repository's `reword.py` on the host, change the matching rules, shrink the
prompt or reduce the normal search budget. If nothing matches exactly, the normal search continues from the better
source, if there is one.

### Deep search on misses

When the model is done with a function and it still isn't EXACT, Fleet runs the C++ repository's `tools/stack.py` on the best
source. It tries thousands of small rewordings and edits learned from past fixes, keeps what came closer and edits that
again. There it closed 18 of 680 near misses that many earlier tries had left open. It makes no model call. Both loops do
it, with or without Docker.

| Setting | Where | Choices |
|---|---|---|
| **Deep search on misses** (`stack_search`) | each agent's Run settings | `off`; `quick`, 1,000 compiles; `standard`, 3,000 (default); `thorough`, two passes of 3,000 in different orders |
| **Register search on misses** (`register_search`) | each agent's Run settings | off (default) or on |
| **CPU for deep search** (`stack_cpu`) | You and your files | `auto`, a quarter of your cores and at most 8 (default); `25`, `50` or `75` percent |

Of 38 matches `stack.py` found, 26 came within 1,000 compiles and 37 within 3,000. On 6 cores of one PC, 1,000 compiles
took about 10 seconds, or 35 in Docker.

- On a PC the CPU share is only a worker count (`-j`) that `stack.py` honours, not a limit the OS enforces. In Docker
  the container gets a real `--cpus` limit.
- One search runs at a time on a PC, at low priority. A function that comes while another is searched goes without, so
  the workers keep going. A pass stops after ten minutes.
- It runs from the batch's approved `tools/`, where `match.py` runs: on this PC, or in the Docker sandbox with no network
  and read-only mounts. A batch whose `stack.py` is too old for it (before C++ #1875) goes without.
- Only an EXACT source is used, and only after Fleet's own source checks and a normal compile agree. The PR names it and
  asks for a read, because such a source can be odd code. A source that only came closer is not kept; the near miss's
  `tried:` lines say what the search reached.
- The same source isn't searched twice, unless `stack.py`, `reword.py` or the rewordings changed.
- A register search (`stack.py --registers`) follows a miss only where `match.py` says swapped saved registers (r14 to r31) are
  what is left, about 1 in 13 open near misses. It watches how the compiler ranks its registers and closed 6 such functions
  in the C++ repository, each within 2,100 compiles. Fleet gives it 4,000 compiles, 4 minutes and at least 2 cores, after
  the deep search or without it (`stack_search` off). It uses a Windows debugger on `cl.exe`, so it needs Windows and compiles
  on this PC: with the Docker sandbox on, the switch is greyed out.

### What closed each match

Every match also leaves a record of what had to change, `fixes/<address>.json` in the C++ repository, in the same commit. Fleet runs
that repository's `tools/learn.py` on the match and the last draft before it. It shrinks the fix to the changes that matter and says
which of them `reword.py` or `stack.py` would have found. New rewordings come from the ones they would not.

- To turn it off: **Settings → You and your files → Record what closed each match** (`"record_fixes": false` in
  `settings.json`). It is on by default and applies to the next match, with no restart.
- It makes no model call. It takes one core at low priority, a minute or two for most functions and at most about eight, in the
  row's own slot. A quarter of your cores at most make records at once.
- It runs where `match.py` runs, from the batch's approved `tools/`. A C++ clone without `learn.py` (before C++ #1968) goes without.
- A record holds the changed words only, and never goes out when it names a place on this PC or looks like a key.
- When `learn.py` fails, the match still goes out, with a record that says `not read`.

## Harness profiles

**Settings → Agents → Harness profile** controls the information sent to a model in either loop. Save and restart the fleet
to apply a change. Each agent and helper can have its own profile. The profile leaves the compile budget and EXACT
check unchanged.

- **Standard** (`standard`) is the default for every model. It includes up to two matched examples and up to 40
  aligned differences.
- **Extended context (alpha)** (`frontier`) includes up to six matched examples within 20,000 characters. It
  prioritizes direct callees and functions that share calls or instruction sequences. It shows up to 96 aligned
  differences, including the tail of long listings, and up to six windows of instructions around mismatches. It uses
  more input tokens, especially when a CLI receives the conversation again on every turn. It has not been intensively
  tested: please share feedback in the #contributors Discord channel.
- **Standard (rust retrieval)** (`standard-rust`) and **Extended context + rust retrieval (alpha)** (`frontier-rust`)
  each add one Rust function as a guide to behavior. Both preserve the example and feedback limits of their base
  profile.
  The model still uses the game listing to determine C++ types, layout and calling conventions. The harness reads
  the index, exclusions and cited source at the same locally fetched Rust `origin/main` commit. It accepts functions
  marked `checked` or `ported` whose documentation identifies this address, skipping known stand-ins and wrong ports.
  The excerpt is limited to 6,000 characters and 200 lines. Git may download missing files on first use. If no
  eligible body is found or retrieval takes longer than five seconds, the row continues with its base profile.

- **Combined matching (beta)** (`combined-beta`) adds experimental evidence, feedback and optional seed selection
  to the Extended context profile. Select Multiple variants per reply to also try combined edits and narrow local
  alternatives. It is opt-in per agent; see [the beta guide](COMBINED-MATCHING-BETA.md).
Both loops use the batch size for a function without a `.pdata` entry. The size is an estimate. If the listing
is incomplete or inconsistent with the batch, the harness reports the error before making a model request.

All profiles can use one example slot for a matched function anywhere in the pinned index sharing at least
32 consecutive instructions. The search keeps registers and local branches but ignores some immediate fields
and external branch destinations. The prompt shows the offsets and up to eight changed operands to check.
The similarity is a hint only. The compiler and EXACT check are unchanged.

All profiles check prior agents' results, saved local sources and the team's `near-misses/<ADDRESS>.cpp` on the
locally fetched `origin/main`. They recompile candidates with the normal source and compiler checks. A verified EXACT
can finish the row before a model request. Otherwise the first prompt includes the best usable source, its symbol,
flags and comparison plus up to 20 distinct prior observations when available. A worker's `.cpp.json` stores its
symbol, flags and recent experiments alongside the saved source. A changed file invalidates that metadata.
**Share near misses** is on by default for every model. The agent includes qualifying misses in its pull request
at an 80% match threshold. You can change the threshold or turn sharing off under **Run settings**. Agents can
still read shared misses when sharing is off.

On a close seed or after two replies without improvement, Extended context can add up to 16 related changes from the C++ team's
issue #428, within about 4,000 characters. The current source must match at least 80% by position or alignment.
Treat those reports as suggestions. The fleet uses the installed GitHub CLI to refresh a shared six-hour cache in the
background for the default C++ repository. A cold cache or an unavailable issue can leave the current request without
these examples. The work continues.

In settings JSON, set `harness_profile` to `standard`, `standard-rust`, `frontier`, `frontier-rust` or `combined-beta`. The older value
`auto` is still accepted and means `standard`. Settings and `--harness-profile` don't ask for the confirmation the
settings page does before an alpha profile.
For one script run, use `--harness-profile standard-rust` or `--harness-profile frontier-rust` to try retrieval.
Seeding defaults on and `--no-seed` disables it for that run.
The completion event records `harness_profile`, `related_fixes` and compile counts alongside the verdict.
`rust_chars` counts the entire Rust prompt section, including its heading. Zero means no Rust was included.
Compare exact rates and token use on similar-sized functions with the same starting scores and compile budgets.

## What it does differently

| | `harness.py`'s own loop | Search loop |
|---|---|---|
| Sources per reply | 1 | 1 file and up to 3 variants of it (1 from 0x82A00000 on, where each is also built `/O1`) |
| Compile budget | 10, 12 or 15 in each of 2 conversations, by size | the same in total: 20, 24 or 30 per row |
| Past the budget | up to 5 rounds while the score rises | up to 10 compiles while the best rose in the last 6 |
| What the model is sent | the whole conversation | the last 3-6 exchanges; older ones become a list of every experiment, the best source and a different near miss |
| When it is stuck | a second conversation | starts over after 4 known listings in a row or a third of the budget without progress, by turns from scratch and from the best source (Combined beta: the stall steps below) |
| It ends early | never | after 6 replies in a row without a new listing |
| The guide | all of it, once | the same, and its lines closest to what still differs |
| After a miss by 1-6 instructions | nothing | with `local_tries`, up to that many compiles that add compiler barriers between statements, without the model (off by default) |

Everything else is shared: the packet, the rules, saved sources, scores, events, results and commits. `match.py` alone
decides what is EXACT. Both loops also:

- skip a row whose code is the inside of another function, without a model call: its first words read a register only the
  function around it sets (r14-r31), or pop a stack frame they never pushed. A row the function index has no size for gets
  64 bytes of words, and most such rows were these (70 of 99 in batches 1-38, none matched). The release says why; such a
  body is matched as its whole function, with the symbol `Sub_<function>+0x<offset>`;
- take a decorated name as the symbol, for a function cl makes itself: a vcall thunk `??_9C`, a scalar deleting destructor
  `??_GC`;
- show a VMX128 word, which `match.py` prints as `.long`, as its instruction (`lvx128 v0, r0, r11`), read by the batch's
  pinned `vmx128dis.py`, and name an instruction that is in both listings in another place as moved.

A variant is a text edit of the reply's own file. One that doesn't apply, or that brings in something the rules ban, is
reported back and not compiled.

### When a row stalls (Combined matching beta)

With the **Combined matching (beta)** profile, a row whose best score hasn't risen for 8 compiles and 2 replies (both,
since one reply can hold four compiles) takes the next of three steps, and a better score starts again from the first:

1. Fleet rewords the best source itself (when **Reword close misses** is on): up to 30 builds of the C++ repo's
   rewordings, which cost compiles but no reply. Then the model gets the sections of the C++ repo's `REGALLOC-STUDY.md`
   for the kind of difference left: register choice alone, instruction order, both, or other instructions. Each group of
   sections is sent once per row, at most 6,000 characters, and appended to the conversation, so its cached start holds.
2. The model is told which kinds of change its `try:` lines show it has tried (order, `volatile`, types, temporaries,
   control flow, ...) and which it hasn't, and asked for one it hasn't.
3. A new conversation from the best source, with the list of experiments and of their kinds. On a row of 150
   instructions or more whose difference is more than register choice, the agent's effort goes to `max` for the rest of
   the row, as the study's effort policy advises. The rows below that, and agents already at `max` or without an effort,
   keep theirs.

Then step 1 again, with the study's next sections, until the budget, **Stop early after** or the 5 hours end the row.
In this profile the effort is otherwise the agent's own: there is no `max` every fourth reply on a close row (each
switch made Claude re-read the whole conversation at full price), and still `low` after a reply without a file.
The study is read from the C++ repo's newest main, as `HOW-TO-MATCH.md` is, and its changes wait for the same OK on the
settings page. Events: `stall` (with `step` and `kind`) and `deep_effort`; a row's result counts `stall_steps`,
`study_notes` and `deep_effort`.

## Settings

`loop` and `runs` (**Tries per function**) and `early_stop` are under the agent's More options; `local_tries` is set by hand in its entry.

| Setting | Default | |
|---|---|---|
| `loop` | empty | `search` switches it on |
| `runs` | by size | the compile budget per row, and as many replies. A row still ends early after a fifteenth of it (at least 6) in replies in a row without a new listing |
| `early_stop` | empty | **Stop early after**: a row below 80% stops after this many compiles in a row without a better score, or after 100 compiles in all (this many, if more), and any row after 5 hours. A closer row keeps its whole budget: its next gain is often the match |
| `local_tries` | 0 | the barrier compiles after a near miss; 0 turns them off |

The PR states the budget that was used, counts every compile as a run, and names the rows a barrier settled.

Why 100 in all: in batches 15-38 (2,409 rows at 200 compiles), a row still below 80% lined up after 100 compiles matched 8
times in the end, while such rows took 15% of all compiles. Scores rise a word at a time, so the streak alone seldom ended
them. Why barriers are off: in those batches they ran 6,823 compiles on 203 rows and settled none. Swapping the two sides of
a sum or product instead is no help either: cl orders those operands itself (each of 31 such swaps of saved near misses
compiled to the listing it came from, and none of 456 settled a row).
