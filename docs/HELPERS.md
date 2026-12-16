# Close-miss helpers

A second agent that claims nothing of its own. It takes over the functions your main agent used all its tries on and got
within a few instructions, and tries to finish them while your claim still holds. Made for a strong model on a
subscription (ChatGPT, Google AI), whose limits are too small for whole batches.

Nothing here runs unless an agent is set up for it.

## Set it up

1. On the settings page add an agent, for example **ChatGPT subscription** or **Google AI subscription**.
2. Set **Its job** to *Helps &lt;your main agent&gt;*. The card then shows only a helper's settings.
3. Press **Test** on its card, then restart your main agent: the helper runs inside its fleet.

Codex and the Antigravity CLI each run only once an admin has run `lock-ai-settings.cmd` on the PC (once) and you've OK'd
the program on the settings page. The page says so when that's missing.

| Setting | In `settings.json` | Empty |
|---|---|---|
| Close misses only: at most | `close` | every miss gets one more conversation, one at a time (the older kind of helper) |
| ... or at least matched (%) | `close_pct` | 95 (0: only `close` counts) |
| Functions per conversation | `group` | 5 |
| Replies per conversation | `turns` | 10 |
| Quota to keep, 5 hours (%) | `keep` | 20 |
| Quota to keep, week (%) | `keep_week` | 10 |
| Quota to keep, month (%) | `keep_month` | 10 (OpenCode) |

## What it does

- A miss goes in line if it's at most `close` instructions short or at least `close_pct` % matched (so a big function close
  to done, such as 566/584, gets a helper too), had all its tries (an early stop doesn't count) and has a source to go on
  from. The fewest instructions short go first. Up to 40 wait at once.
- A conversation starts with a full group, or 15 minutes after the first miss came. Each reply holds every open function,
  and each file sent is compiled and reported back. It ends after `turns` replies, or four in a row with nothing closer.
- A match goes in the main agent's PR, with the helper's own Agent line on its commit. The PR says how many it got.
- With two helpers, what one misses the other tries.
- Before each conversation it reads what's left of the subscription (this costs nothing). At `keep`, `keep_week` or
  (for OpenCode) `keep_month` it rests until that limit resets. Claude, Codex, Antigravity and OpenCode can say.

## When something goes wrong

A function in line uses none of the main agent's slots, and its claims go on. If the helper rests
for more than an hour, its calls or its quota check keep failing, or a function has waited 2 hours, the function goes back as
the miss it was. One case can hold the main agent up, for 15 minutes at most: a batch without a single match whose last
functions are with the helper (a new claim needs a PR that names them).

A better source the helper found without matching is kept, and the function's next try on this PC starts from it.
After a restart the line is still there, and only a conversation that was running starts again.

Tests: `python -I tests/test_helper.py`.
