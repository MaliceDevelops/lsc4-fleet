# The search loop

`harness.py` has two ways to work on a row. Its own loop asks for one file per reply. `search.py` gets several compiles
out of each reply. Switch an agent to it under **More options → Search loop** on the settings page, or with
`"loop": "search"` in its `settings.json` entry, then restart the fleet. Rows already running start again from their best
saved source.

Use it when the model's replies take much longer than a compile does: a slow or reasoning model, with
[the Docker sandbox's open containers](DOCKER.md).

## What it does differently

| | `harness.py`'s own loop | Search loop |
|---|---|---|
| Sources per reply | 1 | 1 file and up to 3 variants of it (1 from 0x82A00000 on, where each is also built `/O1`) |
| Compile budget | 10, 12 or 15 in each of 2 conversations, by size | the same in total: 20, 24 or 30 per row |
| Past the budget | up to 5 rounds while the score rises | up to 10 compiles while the best rose in the last 6 |
| What the model is sent | the whole conversation | the last 3-6 exchanges; older ones become a list of every experiment, the best source and a different near miss |
| When it is stuck | a second conversation | starts over after 4 known listings in a row or a third of the budget without progress, by turns from scratch and from the best source |
| It ends early | never | after 6 replies in a row without a new listing |
| The guide | all of it, once | the same, and its lines closest to what still differs |
| A close row that stopped gaining | nothing | once, the fix lines from issue #428 most like it (below) |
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

## Settings

`loop` and `runs` (**Tries per function**) and `early_stop` are under the agent's More options; `local_tries` and
`tricks` are set by hand in its entry.

| Setting | Default | |
|---|---|---|
| `loop` | empty | `search` switches it on |
| `runs` | by size | the compile budget per row, and as many replies. A row still ends early after a fifteenth of it (at least 6) in replies in a row without a new listing |
| `early_stop` | empty | **Stop early after**: a row below 80% stops after this many compiles in a row without a better score, or after 100 compiles in all (this many, if more), and any row after 5 hours. A closer row keeps its whole budget: its next gain is often the match |
| `local_tries` | 0 | the barrier compiles after a near miss; 0 turns them off |
| `tricks` | 1 | 0: no fix lines from issue #428 for close rows that stopped gaining |

The PR states the budget that was used, counts every compile as a run, and names the rows a barrier settled.

Why 100 in all: in batches 15-38 (2,409 rows at 200 compiles), a row still below 80% lined up after 100 compiles matched 8
times in the end, while such rows took 15% of all compiles. Scores rise a word at a time, so the streak alone seldom ended
them. Why barriers are off: in those batches they ran 6,823 compiles on 203 rows and settled none. Swapping the two sides of
a sum or product instead is no help either: cl orders those operands itself (each of 31 such swaps of saved near misses
compiled to the listing it came from, and none of 456 settled a row).

## Fix lines for a close row that stopped gaining

Issue #428 of the C++ repo holds, for each hard function a merged PR matched, the change that turned its closest miss
into EXACT: 1,194 of them on 2026-12-16, after renames and comment-only changes are left out. `HOW-TO-MATCH.md` keeps
the shapes that recur. The rest, about 300,000 characters, would crowd every prompt, so `tricks.py` gives them only
where they can help: a row at 80% or more that has gone 20 compiles without a better score is sent, once, the 12-16
fix lines most like it (about 4,000 characters). Like it means a callee or global it names that few fix lines name, a
function near it in the image, a construct its source has that a fix took out, or an instruction that still differs
here that a hand-written fix line names, with at most three of one kind.

The library is `state/tricks.json`, read again from the issue with `gh` when it is missing or 6 hours old; until the
first read a row goes on without it. Each row that got some is a line of `state/tricks-given.jsonl`, to count later
whether they helped.

Why: in 4 hours of 6 Muse keys on 2026-12-16, 22% of all replies went to such rows (304 of them), and 19 of those
rows matched in the end.
