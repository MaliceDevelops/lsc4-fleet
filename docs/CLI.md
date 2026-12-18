# CLI operation and troubleshooting

Workers use a fresh directory and conversation for every call, unless the agent keeps one chat per function (below).
The model receives the transcript on stdin.
The fleet compiles and scores the answer. Workers share a per-CLI lock and the existing account and quota pauses.
Before each model call it checks the subscription's remaining usage with `cli_agents.quota` and stops at the
`usage_cutoffs` thresholds from the Agents page (5-hour and weekly for Claude, Codex and Antigravity; 5-hour, weekly
and monthly for OpenCode). Antigravity's Claude and GPT budgets are ignored. A usage hold requeues the row and waits
for the window's reset; it is logged as a hold, not a failed model call.
Approving a new binary creates a new path, so cached capability and Codex feature checks for an old copy do not apply.

## One chat per function (Claude, beta)

By default each reply is a new `claude -p` that gets the whole conversation as one block of text. The block is different
every time, so Claude Code writes it to the prompt cache on every reply and never reads it back.

With **Run settings → One chat per function** (`"cli_session": true`), the first request of a function opens a Claude
Code session and each later one sends only the newest message. Claude sees the same messages; the earlier ones are read
from the cache at a tenth of the input price. A new session opens when the conversation is started over, when old
replies are folded away (search loop), and after a failed call.

- It needs a Claude Code with `--resume`, `--session-id` and `--system-prompt-file`. Older ones work as before.
- Claude Code saves the session under `~/.claude/projects/` in a folder with `lsc4-row-` in its name. Fleet deletes it
  when the function ends. What a killed fleet leaves is deleted by a later run once it is two days old.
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
