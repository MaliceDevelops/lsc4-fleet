# CLI operation and troubleshooting

Workers use a fresh directory and conversation for every call, unless the agent keeps one chat per function (below).
The model receives the transcript on stdin.
The fleet compiles and scores the answer. Workers share a per-CLI lock and the existing account and quota pauses
(for Claude, one of each per account).
Before each model call it checks the subscription's remaining usage with `cli_agents.quota` and stops at the
`usage_cutoffs` thresholds from the Agents page (5-hour and weekly for Claude, Codex and Antigravity; 5-hour, weekly
and monthly for OpenCode). Antigravity's Claude and GPT budgets are ignored. A usage hold requeues the row and waits
for the window's reset; it is logged as a hold, not a failed model call.
Approving a new binary creates a new path, so cached capability and Codex feature checks for an old copy do not apply.

## Claude usage readings

Fleet takes Claude's 5-hour and weekly usage from four places on this PC, never from Anthropic directly:

- **Claude Code's own `/usage`.** Fleet runs `claude -p /usage` for each account an enabled agent uses: once a minute
  while the portal is open, and before a reply when the last reading is older than that. It takes a second or two and
  uses no tokens. A Claude Code too old for this takes `/usage` for a prompt; Fleet notices and doesn't ask it again.
  The answer is kept in the same file as the next one, and the newer counts.
- **The fleet's own Claude CLI replies.** Each reply's output reports the account's usage (a `rate_limit_event`), and
  Fleet saves the latest in `~/.claude/portal-cli-usage.json`. Fleet trusts this one most: it comes from the account
  the fleet uses, and it is new after every reply.
- The usage Claude Code caches in `~/.claude.json` (`cachedUsageUtilization`). It can be empty: it is on Claude Code
  2.1.352.
- `~/.claude/portal-statusline.json`, a copy of what Claude Code sends your
  [status line](https://code.claude.com/docs/en/statusline), if you set that up (below). Its `rate_limits.five_hour`
  and `rate_limits.seven_day` give the percent used and the reset time.

Fleet's own readings (the first two) are kept with a hash of the account they are of, and are ignored once that folder
is signed in to another account.

Of the last two, Fleet uses the newer. For each window, the fleet's own reading wins unless Claude Code's is for the
same window (the same reset time) and shows more use, which means it was read later on the same account. So an idle
session's old figures, or a session signed in to another account, can't hide the fleet's reading. Once the fleet's
reading of a window has reset, Claude Code's is all there is.

With a Claude Code too old for `/usage`, only Claude Code's readings exist before the fleet's first Claude reply and
while the fleet is idle. If the Agents page's Subscription usage card then says **No usage windows reported** for
Claude, the first reply goes ahead unchecked and the cutoffs apply from the reading it brings back. To have a
reading before that, and to see your own
Claude use as it happens, make your status line command save its input before it does anything else. A PowerShell
status line script on Windows:

```powershell
$raw = [Console]::In.ReadToEnd()
if ($raw -match '"rate_limits"') {
    $f = "$HOME\.claude\portal-statusline.json"
    [IO.File]::WriteAllText("$f.$PID.tmp", $raw)
    Move-Item -Force -LiteralPath "$f.$PID.tmp" -Destination $f
}
```

A shell status line script on macOS or Linux:

```sh
input=$(cat)
case $input in *'"rate_limits"'*)
  printf '%s' "$input" > ~/.claude/portal-statusline.json.$$ &&
    mv -f ~/.claude/portal-statusline.json.$$ ~/.claude/portal-statusline.json ;;
esac
```

The rest of the script then uses `$raw` or `$input` instead of reading its input again. Without a status line yet, set
one in `~/.claude/settings.json` as `"statusLine": {"type": "command", "command": "<your script>"}`. Each session writes
its own temporary file and moves it into place, so Fleet never reads a half-written one. When it works, the card shows
the percent left for Claude, with **Claude CLI** or **status line** as the source.

- Claude Code runs the status line only in an interactive session, not in the fleet's `claude -p` calls. Each open
  session overwrites the file with its own last figures, including an idle session whose figures are hours old.
- Every reading covers the whole account, so your own Claude use counts toward the same cutoffs as the fleet's.
- The cutoffs are checked before each reply, and one reply can use several percent of the 5-hour window (more than 10%
  for Opus at `xhigh` on a Pro plan). The fleet can stop a little past its cutoff.

## Holds that end early

A hold made from a usage reading (a cutoff, or nothing left) normally lasts until that window's reset. Fleet also reads
the usage again every five minutes during such a hold, and goes back to work when the usage is there again: a provider
can reset a limit early, a plan can change, or you can sign in to another account. A pause after the CLI itself refused
a call stays until its reset, and a sign-in error until you press **Test**.

The Subscription usage card says how old each reading is. While Antigravity or OpenCode is answering a call, the card
shows the last reading instead of waiting for the call to end.

## Extra Claude accounts

Claude Code keeps one sign-in per config folder, set by `CLAUDE_CONFIG_DIR`. If you start a second account with a command
of your own, enter that command in the agent's **Claude account** box (`"claude_alias": "claude-work"`). Agents with
different accounts can run at the same time. Leave the box empty for the usual `claude` sign-in.

Fleet never runs your command. When you save, it finds the config folder the command names, and it then runs its own
approved `claude` with that folder. It looks, in this order, for:

1. A script of that name on `PATH` (`.cmd`, `.bat`, `.ps1`, `.sh` or no suffix) that sets `CLAUDE_CONFIG_DIR`.
2. An `alias claude-work='CLAUDE_CONFIG_DIR=~/.claude-work claude'` line in `.bashrc`, `.bash_aliases`, `.bash_profile`,
   `.profile`, `.zshrc` or `.zprofile`.
3. A folder `~/.claude-work`, named after the command.

A shell function or a PowerShell profile isn't read: enter the config folder itself instead, such as `~/.claude-work`.

- Sign in to the account once with your command before you press **Test**.
- If you change the folder in your command, save the settings again and restart the fleet.
- Each account has its own pause, usage reading and row on the Subscription usage card. The cutoffs apply to every
  Claude account alike.
- An extra account's readings are in its own folder: `portal-cli-usage.json`, `portal-statusline.json` and `.claude.json`.
- `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` are not passed to an extra account, because
  they would sign it in as someone else.

## One chat per function (Claude, beta)

By default each reply is a new `claude -p` that gets the whole conversation as one block of text. The block is different
every time, so Claude Code writes it to the prompt cache on every reply and never reads it back.

With **Run settings → One chat per function** (`"cli_session": true`), the first request of a function opens a Claude
Code session and each later one sends only the newest message. Claude sees the same messages; the earlier ones are read
from the cache at a tenth of the input price. A new session opens when the conversation is started over, when old
replies are folded away (search loop), and after a failed call.

- It needs a Claude Code with `--resume`, `--session-id` and `--system-prompt-file`. Older ones work as before.
- Claude Code saves the session under `~/.claude/projects/` (or the extra account's folder), in a folder with `lsc4-row-`
  in its name. Fleet deletes it when the function ends. What a killed fleet leaves is deleted by a later run once it is two days old.
- A change of reasoning effort in the middle of a session makes Claude process the earlier messages again at full
  price for that reply. The search loop does this on close functions when the agent has an effort set.
- `calls.jsonl` has each Claude reply's `input_new`, `cache_write`, `cache_write_1h` and `cache_read` tokens, with the
  setting on or off, and `session` (`new` or `resumed`) when it is on.

## Antigravity

Save an enabled Antigravity agent, then open **Settings → Antigravity** above the agent cards. Review any
pending program approvals first. The connection check uses the approved CLI and never sends a model prompt.

1. If you already signed in from the terminal, select **Check connection**. Otherwise, select
   **Sign in with Google** and complete sign-in in the browser on the fleet PC.
2. If the browser cannot open there, select **Cancel**, then **Use a sign-in code**. Open the Google link and
   paste the one-time authorization code into the local Settings page. The portal passes it to the waiting
   CLI over stdin. The code is never written to settings or job logs. Antigravity manages the credentials.
3. **Connected** means both the local login and the fleet's isolated ACP session passed. Successful sign-in
   or an explicit check clears a sign-in pause. Opening Settings leaves pauses alone. Quota pauses remain in effect.
4. **CLI signed in** means the isolated session could not be verified. Use the agent's **Test** button to check
   model generation with the configured transport. That test sends a prompt and can use subscription quota.

Sign-in expires after five minutes. Cancel it to free the CLI sooner. If the CLI is busy, check again after
the current call finishes. Antigravity agents running under the same OS user share the CLI account.

When `~/.gemini/antigravity-unified-session` exists, the fleet creates a temporary profile under
the user's `.gemini` directory for each isolated check, quota read or model call. It links just
that session file into the profile (a hard link on Windows, a symbolic link on macOS and Linux). The CLI can
use its existing session without the fleet reading token contents or importing personal settings, MCP servers
or conversation history. The link is removed when the call exits.

Choose reasoning effort in Settings. Leave it at Default to let the provider decide. When effort is configured,
the search loop can adjust it for individual attempts. An older CLI without the effort option needs Default.
Antigravity model IDs can include an effort suffix such as `gemini-4-neon-high`; the fleet sends the base model
with the selected reasoning effort so a different effort does not conflict with the suffix. `max` is sent as
`xhigh` for Antigravity.

Set `LSC4_AGY_TRANSPORT` before launching the fleet. Restart running workers for changes to take effect.

| Value | Behavior |
| --- | --- |
| `auto` (default) | Try an isolated ACP session when supported. Use headless mode for schema requests, missing capabilities, or an unavailable session before sending a prompt. |
| `acp` | Require ACP. Stop if the isolated profile needs authentication, the requested options are unavailable, or a schema is required. |
| `headless` | Use the CLI's noninteractive stdin mode directly. |

Each ACP call starts a new process, selects the model and thinking level, then sends one prompt. Workers never
open a login dialog. If the isolated profile cannot reuse the CLI sign-in, automatic mode can use headless
generation. The transport never resends a submitted prompt after an error. Normal row retry rules still apply.

Tool or permission requests end the ACP call. The fleet also checks the work directory for new files.
Headless mode applies permission rules and rejects reported tool activity. Event detection can happen after an
action and does not guarantee that web search was prevented. Keep sensitive data out of prompts.

## Limits and logs

`LSC4_CLI_MAX_BYTES` defaults to 4194304 (4 MiB). It limits stdout and stderr combined per model process,
including event metadata. The same limit applies separately to the Codex reply file. The default generation
timeout is 30 minutes. An earlier caller deadline also applies while waiting for the lock. Stopping a fleet
ends its process tree. The existing `fleet.stop` file still means to finish current batches first.

Look in `state/<worker>/harness/calls.jsonl` for `transport`, `cli_version`, `queue_secs`,
`first_output_secs`, `secs` (generation including setup), and `tok` (input and output tokens).
The first output is the first observed assistant text or the final result for a buffered CLI. ACP may omit
token counts. A false `usage_reported` means counts were unavailable. `acp_unavailable` records why an ACP
setup attempt switched to headless mode.

## Calling from Python

`model_calls.ask(worker, messages, usage, schema=schema, cancel=event)` accepts a JSON schema dictionary
and a threading event for CLI workers. Both are optional. The result remains a string. Codex, Claude and
headless Antigravity enforce schemas through their native flags. The fleet checks JSON syntax before returning.
Unsupported providers raise an error. Existing source generation requests keep their text format.

Run the offline transport tests with `python -m unittest discover -s tests -p "test_cli*.py"`.
