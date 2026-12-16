# Rolling claims

Normally an agent claims a batch, works through it, opens one PR and claims again once half its slots are free. A few hard
functions at the end leave the other slots empty, and misses go back to everyone only when the batch closes.

With `"rolling": true` (**Rolling claims**, on the agent's card; off unless you turn it on) one batch goes on:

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
- **Finish** (`state/fleet.stop`) and `stop_at` work as before: nothing new is claimed, and the last PR goes out for
  review when its rows are done. If every model CLI for an agent is paused (for example after a usage limit),
  draining hands its untouched queued rows back immediately so the fleet can stop instead of waiting for the pause.
- `batch` isn't used while it is on.

Ask the repo manager before you turn it on: the hand-out issue gets a claim comment for every 20 rows or so, and a draft
PR of yours is open all the time.

## Watching the fleet

Agents shows Standard and Rolling batches together. Standard agents claim batches. Rolling agents refill free
slots while earlier functions are still running. Select an outcome on a batch card to filter Functions to that
agent and batch. Rolling cards show estimated free slots, the refill threshold, the draft PR and how many
matches have been pushed toward the PR target. A refill also needs an empty queue and a PR or a match to publish.

**Pause workers** stops new assignments and claims across both modes. Active functions can finish. The pause
survives restarts until you resume or choose **Finish all & stop**.

## Work routing

Open **Work routing** on Agents and select the agent that will own the claim and PR. Choose any of the ten
ranges shown in **Matched so far**, then choose the order for each selected range and save. You can also edit
these rules on the agent's Settings card. The rules work with both Standard and Rolling.

| Try first | After a miss | Who tries a function owned by Opus |
| --- | --- | --- |
| Opus | None | Opus |
| Opus | Fable | Opus, then Fable |
| Fable | None | Fable, then Opus |
| DeepSeek | Fable | DeepSeek, then Opus, then Fable |

The first exact match ends the sequence. Each destination uses its own model and job limit. Its own routes
are ignored for this function, so reciprocal routes cannot loop. An explicit route replaces the old helper
step for that function. An unavailable destination is skipped. A successful match stays in the owner's PR.

- Use **None** above the size ranges to stop new claims for this agent. It can still receive routed work.
  Only enabled agents that can own claims appear as destinations. Helper-only agents keep their separate role.
- A gray range marked **all functions matched** has no unfinished code. A range with work held by other
  people stays selectable even when none of it is open right now.
- Older byte limits stay exact until you edit routing. Saving an edit expands partial ranges to whole ones.
- Changes apply on the next claim or rolling refill. Already claimed work keeps its route. Restart the fleet
  after adding an agent or changing its connection so running processes can use the new backend.
- Open [Agents with sample data](http://127.0.0.1:8787/agents.html?demo) and choose **Edit model and settings**
  to jump to that agent in [Settings](http://127.0.0.1:8787/settings.html?demo). Both pages use the same sample
  fleet in this tab. Save, then switch pages to see the changes. **Reset demo** clears them.
  The demo uses no live workers, keys or claims.

### Near-miss priority

**Near-miss priority** in an agent's Settings run settings is a three-way choice for each new claim: **Near misses
first** (the default) puts rows that already have a shared near miss in the C++ repo's `near-misses/` folder before
other rows when they fit the agent's selected sizes; **No preference** leaves them in the normal order; and
**Functions without a near miss first** puts rows with no shared near miss ahead of those with one.

### Suggested sizes for new CLI agents

| Function size | Claude CLI | Codex CLI | Antigravity CLI model ID |
| --- | --- | --- | --- |
| Up to 512 B | Haiku | Luna, Terra | Lite, Low, Flash |
| 513 B to 1 KB | Sonnet | Sol | Other IDs |
| 1 to 2 KB | Opus | Astra 6 and 6.2 | Pro, Neon |
| Over 2 KB | Fable | Astra 6.3 and newer | High, including Neon High |

Choose a model available on your login, or enter a **Custom model ID**. Unrecognized IDs and the CLI default
start at 513 B to 1 KB. Other providers keep the five ranges through 256 B. These are starting choices for
new agents. A saved agent keeps its current selection even if you change the model.

**Model defaults** on either page previews the suggested selection. Adjust any of the ten boxes and save.
Routes on selected sizes stay in place. Removing a size also removes its route when you save.

### Two models on one Claude subscription

In Settings, add **Claude CLI** and choose Opus. Open **Add another model on this login**, select Fable and
save. The two agents share the CLI sign-in and subscription limits. Each has its own sizes, job limit and routes.
Choose **None** on Fable if it should only receive routed work.

The demo adds 513 B to 1 KB to Opus's usual selection and sends misses at that size to Fable. At 1 to 2 KB,
Fable tries first. It also claims its own functions over 2 KB.

## Matches per PR, without rolling claims

`"pr_rows": 30` (**Matches per PR**) alone keeps the claims as they are: `batch` rows at a time, once the queue is empty and
half the slots are free. Only the PRs change: steps 2 and 4 above, at 30 matches. So finished matches don't wait for the
batch's slowest function, and the slow rows of all batches share one draft instead of holding one each (four of those are
the PR limit). With rolling claims on as well, it only sets step 4's number.
