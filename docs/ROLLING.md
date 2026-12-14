# Rolling claims

Normally an agent claims a batch, works through it, opens one PR and claims again once half its slots are free. A few hard
functions at the end leave the other slots empty, and misses go back to everyone only when the batch closes.

With `"rolling": true` (**Rolling claims**, under the agent's More options; off unless you turn it on) one batch goes on:

1. The first claim has one row per slot.
2. The first match opens a **draft PR**. Its text lists every row still running: `nextbatch.py` refuses a new claim while you
   hold rows that no open PR of yours names.
3. Once 20 slots are free (a sixth of them in a big fleet, half in a small one), the matches so far are pushed to the
   draft, the misses are released, and as many new rows are claimed as slots are free. Slow rows go on.
4. At 20 matches the next ones open a new draft, which takes over the rows still running. The old PR is marked ready for
   review and gets no more rows.

Finished rows also leave after 10 of them, or 15 minutes, when there is nothing to claim.

- **Your PR limit** (`max_prs`): if a PR out for review would use your last one, the draft grows past 20 instead, since
  `nextbatch.py` claims nothing at the limit. It is split once a PR merges.
- **Closed or merged by hand:** the rows still running move to the next draft, opened by the next match. Until then
  nothing is claimed.
- **Finish** (`state/fleet.stop`) and `stop_at` work as before: nothing new is claimed, and the last PR goes out for review
  when its rows are done.
- `batch` isn't used while it is on.

Ask the repo manager before you turn it on: the hand-out issue gets a claim comment for every 20 rows or so, and a draft
PR of yours is open all the time.

## Matches per PR, without rolling claims

`"pr_rows": 30` (**Matches per PR**) alone keeps the claims as they are: `batch` rows at a time, once the queue is empty and
half the slots are free. Only the PRs change: steps 2 and 4 above, at 30 matches. So finished matches don't wait for the
batch's slowest function, and the slow rows of all batches share one draft instead of holding one each (four of those are
the PR limit). With rolling claims on as well, it only sets step 4's number.
