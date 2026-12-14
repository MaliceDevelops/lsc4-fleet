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
| After a miss by 1-6 instructions | nothing | up to 40 compiles that add compiler barriers between statements, without the model |

Everything else is shared: the packet, the rules, saved sources, scores, events, results and commits. `match.py` alone
decides what is EXACT.

A variant is a text edit of the reply's own file. One that doesn't apply, or that brings in something the rules ban, is
reported back and not compiled.

## Settings

`loop` and `runs` (**Tries per function**) and `early_stop` are under the agent's More options; `local_tries` is set by hand in its entry.

| Setting | Default | |
|---|---|---|
| `loop` | empty | `search` switches it on |
| `runs` | by size | the compile budget per row, and as many replies. A row still ends early after a fifteenth of it (at least 6) in replies in a row without a new listing |
| `early_stop` | empty | **Stop early after**: a row below 80% stops after this many compiles in a row without a better score, and any row after 5 hours. A closer row keeps its whole budget: its next gain is often the match |
| `local_tries` | 40 | the barrier compiles after a near miss; 0 turns them off |

The PR states the budget that was used, counts every compile as a run, and names the rows a barrier settled.
