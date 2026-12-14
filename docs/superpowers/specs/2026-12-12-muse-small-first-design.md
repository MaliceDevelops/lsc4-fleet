# Muse: small functions first, short tries, clearer feedback

2026-12-12. Approved approach: A (below).

## Why

Muse's match rate fell from 96% to 10-13% a batch because the picker reached the big functions, not because Muse got
worse. Muse matches 88% of functions up to 128 bytes, 55% at 256-384 and 10% over 1,000. The picker still has 4,408
functions of 128 bytes or less and 8,183 of 256 or less, but it serves them only after 399 big HUD and menus functions
(zone 1). The user wants the most matches per night, short tries, and feedback that doesn't mislead Muse.

## Goals

- Muse's next claims are the smallest free functions, none over 256 bytes.
- After each compile Muse sees which instructions are really extra, missing or different, not a shifted listing.
- No compile runs wasted on retries that almost never match; a few more runs only for rows still improving.

## Non-goals

- Bigger budgets for big functions (they stay unclaimed for Codex missions or later).
- Ergo (off until `aws login`) and OpenRouter (unchanged).
- Changing the repos' own tools: `match.py`, `nextbatch.py` on main, and the EXACT verdict stay as they are.

## Anti-goals

- Claiming rows the repo's picker would not hand out (zone 3 stays last; other people's batch tables and claims stay
  excluded, as the picker already does).
- Quietly going back to big rows: if the picker patch stops applying, the portal says so.

## Approaches

- **A: smallest first across zone 1 and zone 2, capped at 256 bytes (picked).** Muse is back near 90% from its next
  batch. Departs from the picker's "own systems first" order; the rows it takes are ones the picker already hands
  to anyone. The repo manager's hand-out #5180 says the same cap: over 256 bytes, port straight to Rust.
- B: keep the repo's order and release big rows fast. About two batches at 10-15% before the small rows.
- C: a size cap in the repo's order. Nearly the same as A once the 23 small HUD rows are done, less clearly.

## Design

1. **Picking (fleet.py, the fleet's own copy of nextbatch).** Zone 1 and zone 2 rows are sorted together by size
   (zone 3 still after them), and every row it hands out is 256 bytes or less: retries of others' releases, the
   hand-out table's rows and zone rows alike. Sizes come from `functions.csv`, which the picker already reads. If the
   picker's source no longer has the text the patch replaces, the fleet claims in the repo's order and its portal
   line says the cap is off.
2. **Feedback (harness.py).** `match.py` prints every word when a compile is not exact. The harness re-aligns that
   listing by instruction (branch targets normalized) and tells Muse, at most 40 lines: instructions only in its
   code (extra), only in the game's (missing), and pairs that differ, each with its offset. The positional summary
   line stays first, so the official score is still visible. Muse is also told how many instructions line up after
   alignment.
3. **Best source.** The harness keeps the source with the most aligned instructions (positional score as the
   tie-break), so one extra instruction near the top no longer ranks a version below a worse one. Seeds, near-misses
   and release comments still quote `match.py`'s score.
4. **/O1 retry.** The automatic second compile at /O1 runs only for 0x82A00000 and up. Matches so far: 48 of 253 there
   came at /O1, 4 of 1,705 below. Muse can still ask for /O1 itself.
5. **Extra runs while climbing.** Budgets stay 10/12/15 compiles a conversation, two conversations. When a
   conversation reaches its cap and its best score rose in its last 3 compiles, it keeps going one compile at a time
   while each compile raises the best score, at most 5 more. 186 of 643 past misses were still rising at the end.

## Rollout

The fleet's self-tests cover the patched order and cap against the current picker source, the aligned feedback on a
listing with one inserted instruction, and the extra-runs rule. Then Muse restarts: its running batch 17 rows go back
in its queue and start again from their best source, under the new feedback; its next claim uses the new order.

## Left to the builder

Exact wording of the feedback lines; how branch targets are normalized; where the 256-byte cap lives (one constant).
