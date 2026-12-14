# The Mikus proxy

An agent for whoever has an invite code for Mikus's DeepSeek proxy. The code is the API key. It isn't in this repo: ask
him for your own.

1. On the settings page choose **Mikus proxy (DeepSeek V4.1 Flash)** under **Add an agent**, then **Save settings**.
2. Paste the code and press **Add key**, then **Test**.
3. Press **Dry-run claim** to see its rows, and start the fleet.

It claims, opens PRs and shows on the portal like any other agent. Its claims and PRs say
`<you>/mikus (deepseek-v4-1-flash-1017)`.

The tile fills these in. You can change them on the settings page:

| Setting | Value | Why |
|---|---|---|
| Search loop | several variants | a reply takes 2-5 minutes and a compile a second or less: [the search loop](SEARCH-LOOP.md) |
| Rows at once, per key | 10 | about what the proxy kept up with when several levels were tried; more mostly waits |
| Max tokens per reply | 48000 | most of a reply is reasoning |
| Reasoning effort | `high` | `max` for a near miss, at most every fourth reply; `low` after a reply without a usable file |
| Stream replies | on | its gateway drops a request that stays silent for 5 minutes (error 502) |
| Spending limit | $13 an hour | keeps a shared account from running away |

**The spending limit** is for the whole account, so someone else's use of the same code counts too. The fleet reads the
account's total every 30 seconds. At the limit it starts no new call until the last hour costs less; calls already
running finish. While the proxy doesn't say what was spent, the agent waits as well. 0 turns the limit off.
