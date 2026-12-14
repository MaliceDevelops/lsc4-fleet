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
| As many as the provider keeps up with | on | the fleet sets the number of rows itself, from the replies that come back (below) |
| Max tokens per reply | 48000 | most of a reply is reasoning |
| Reasoning effort | `high` | `max` for a near miss, at most every fourth reply; `low` after a reply without a usable file |
| Stream replies | on | its gateway drops a request that stays silent for 5 minutes (error 502) |
| Spending limit | $13 an hour | keeps a shared account from running away |

**Rows at once** has no fixed number here. The fleet starts with 10 calls at a time, and every 5 minutes (up to 15 while
replies are few) it looks at what came back:

- All 10 were in use and nearly every call succeeded: one more, up to 40.
- Output over the last hour no longer grew with the number of calls: back by 3, and no rise for 15 minutes.
- The proxy refused a call (429): a fifth fewer at once, and a minute's rest. It tries no more than was refused for half an
  hour, then one more; if that's refused too, it waits 2 hours.
- A quarter of the calls failed (502): back by 2, never under 10 for that.

It works on a few more rows than calls, since some are compiling. The **Workers** tab shows the calls running, the limit
and why it last changed. The limit is kept for 12 hours, so a restart goes on from it. Any agent with an API key can use
this: tick **As many as the provider keeps up with** on the settings page. Its own number of rows, also the one on the live
map, then does nothing.

**The spending limit** is for the whole account, so someone else's use of the same code counts too. The fleet reads the
account's total every 30 seconds. At the limit it starts no new call until the last hour costs less; calls already
running finish. While the proxy doesn't say what was spent, the agent waits as well. 0 turns the limit off.
