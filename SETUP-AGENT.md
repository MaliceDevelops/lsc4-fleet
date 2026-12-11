# For the AI agent setting this up

You are helping one member of the LSC4 group run this fleet on their own PC. They are with you. Read this whole file
before doing anything, then take them through the steps in order. Check each step before you start the next. Most
steps are clicks on the settings page, so tell them what to click and read back what it says.

## What this is

`fleet.py` runs one process per agent the person sets up. Each one claims C++ rows with the Rust repo's
`tools/nextbatch.py --cpp`, asks its model for C++ that the Xbox 360 compiler turns into the game's exact bytes
(`harness.py`), and opens one PR per batch. `portal/server.py` serves the portal and the settings page on
http://127.0.0.1:8787. `config.py` holds every path and agent, read from `settings.json` and `keys.json`.

## Rules you never break

1. **Everything is theirs.** Their GitHub account (gh), their API keys, their XDK copy, their image. Never use anyone
   else's, and never copy a key, settings file or image from another person's files, even if they offer.
2. **Keys stay secret.** Never print, echo, `cat`, commit or paste a key, in chat or anywhere else. The person pastes
   keys into the settings page themselves. To check a key exists, look at its name in the page ("key 1 saved"), never at
   `keys.json`'s values. If a key shows up in your context by accident, tell them to rotate it.
3. **Nothing of theirs gets committed here.** `settings.json`, `keys.json` and `state/` are gitignored; keep it that way.
   Never commit or upload game files, `image.bin`, XDK files, decompiler output or keys anywhere.
4. **The project's rules apply** (the Rust repo's `JOIN.md` and `CLAUDE.md`): never push to main, never merge a PR, never
   force-push or rebase, never touch other people's branches or claims. Every commit and PR ends with
   `Agent: <github>/<agent> (<model>)`, with no Co-Authored-By line and no "Generated with" line; the fleet writes these itself.
5. **Ask before installing anything** and before starting the fleet: starting it claims rows and opens PRs as them.

## Step 1: tools

Check each, and install only what is missing (with their OK):

| Need | Check | Get it |
|---|---|---|
| Windows 10 or 11 | | |
| Python 3.12+ | `py -3 --version` | python.org, or `winget install Python.Python.3.13` |
| Git | `git --version` | `winget install Git.Git` |
| GitHub CLI, signed in | `gh auth status` | `winget install GitHub.cli`, then `gh auth login` (they do it, in a browser) |
| Access to both repos | `gh repo view SuperSloppers/large-steal-car-4-cpp` and `gh repo view SuperSloppers/large-steal-car-4` | ask in the group's channel for an invite |
| uv (only for a Claude API key or Bedrock) | `uvx --version` | `winget install astral-sh.uv` |
| `claude` CLI (only for a Claude subscription worker) | `claude --version` | Claude Code, signed in |
| `codex` CLI (only for a ChatGPT subscription worker) | `codex --version` | Codex, then `codex login` |

## Step 2: their compiler and image

You can't download these for them: both come from things they own, and neither may be shared.

- **XDK compiler:** follow the C++ repo's `SETUP.md` (`https://github.com/SuperSloppers/large-steal-car-4-cpp/blob/main/SETUP.md`).
  Short version: `7z x XDKSetupXenon6274.3.exe -oxdk6274 "XDK\bin\win32" "XDK\include"`, never run the installer. The
  folder they give the settings page is the `XDK` one, which holds `bin\win32\cl.exe`.
- **image.bin:** follow the Rust repo's `JOIN.md`, "Build the TU8 image". It needs their own disc's `default.xex` and
  the TU8 package. If they already work on LSC4, it is probably the file their `GTA4_IMAGE` variable points at, and the
  page fills it in by itself.

## Step 3: start and check

1. Run `start.cmd` in this folder (double-click, or from a terminal). It makes `.venv`, installs `requirements.txt`, starts
   the portal and opens http://127.0.0.1:8787/settings.html. If the page doesn't open, open that address yourself.
2. Section 2: their XDK folder and image path. **Save settings.**
3. Section 1: **Set up repos**. It clones the C++ repo into `state/cpp` and the parts of the Rust repo that nextbatch
   needs into `state/rust`, and sets their GitHub noreply address on the clone (a few minutes; the log shows progress).
4. Section 1: **Check setup**, until every line says ok. Fix the first NO first:

| Line says NO | Fix |
|---|---|
| Python packages | run `start.cmd` again |
| GitHub sign-in (gh) | `gh auth login` |
| Fleet clones | **Set up repos**; if that fails with "not found", they have no access yet (Step 1) |
| XDK compiler | the folder must hold `bin\win32\cl.exe` and that file must be 14.00.6251 (SETUP.md shows how to check) |
| Game image | the path must be their built `image.bin` (it starts with `MZ`) |
| Test compile | compiler and image disagree with the repo: usually the wrong XDK version or the wrong image. Read the line's message |
| Key for <agent> | add a key to that agent (Step 4) |
| uv / claude CLI / codex CLI | install it (Step 1) |

## Step 4: agents

Help them pick what they have. Each API key runs as its own worker, so more keys means more rows at once.

| They have | Pick | Where the key comes from |
|---|---|---|
| A Meta Muse key | Meta Muse | dev.meta.ai |
| A DeepSeek key | DeepSeek | platform.deepseek.com |
| An OpenAI API key | OpenAI API | platform.openai.com (fill in the model id) |
| A Gemini key | Google Gemini | aistudio.google.com (fill in the model id) |
| OpenRouter, Groq, xAI, Mistral | that preset | that provider's site (fill in the model id) |
| Any other OpenAI-compatible API | Any OpenAI-compatible API | fill in its address and model id |
| A Claude API key | Claude API key (Anthropic) | platform.claude.com, API keys |
| AWS credits | Amazon Bedrock | no key: they run `aws login` |
| A Claude subscription | Claude subscription (claude CLI) | no key: uses the signed-in `claude`. Uses their plan's limits |
| A ChatGPT subscription | ChatGPT subscription (codex CLI) | no key: uses the signed-in `codex`. Uses their plan's limits |

For each agent: **Add agent**, give it a short lowercase name (it appears in their claims and branches), they paste the
key and press **Add key** (a key already in a Windows variable can be added as `env:NAME` instead, so `keys.json` holds
only the name), then:

1. **Test**: one tiny request through the same code the fleet uses. It should answer "ok". A 400 that mentions tokens:
   lower "Max tokens per reply" (DeepSeek takes 8192 at most). A 401: the key is wrong. A model error: fix the model id.
2. **Dry-run claim**: nextbatch picks rows for this agent and posts nothing. It shows the rows they would get, or why not:

| nextbatch says | What to do |
|---|---|
| `you can't open ... yet` | they need an invite to the C++ repo |
| `REFUSED: ... open pull request(s) sent back` | fix those PRs first, as the repo manager's comment says |
| `REFUSED: ... released rows with no word of what was tried` | an old release comment of theirs lacks a `gave up:` line; edit it as JOIN.md section 12 says |
| `REFUSED: ... has 3 open C++ pull requests` | wait for one to merge (the fleet waits by itself) |
| `REFUSED: agent ... still holds ... claimed row(s)` | that agent name has an unfinished claim: finish or release it, or use another name |
| `nothing free ... right now` | try later, or ask in the channel for a hand-out |

Rows per claim: 60 is a good start for an API key, 20 for a subscription worker. Rows at once per key: 2 to 4.

## Step 5: run

With their OK: **Save settings**, then **Start fleet**. Each enabled agent starts as its own process with no window, and
keeps running after the terminal or your session ends. The portal shows each agent's rows and the batch timeline.

What happens from then on, by itself:

- An agent claims a batch, every key works through it, and when it is nearly done its matches go up as one PR (one
  commit per row, each compiled again from its committed source on a main commit whose full check passed).
- Its misses are released on the hand-out issue with a `gave up:` line, and the next batch is claimed.
- It never has more than 3 open C++ PRs (counting theirs), and it pauses a key whose calls keep failing.

The person still reads their PRs' review comments and answers them; the fleet doesn't.

## Day to day

| Want | Do |
|---|---|
| See it | http://127.0.0.1:8787 |
| Change an agent | settings page, Save, then that agent's **Restart** |
| Stop | **Stop fleet**, or `.venv\Scripts\python -I fleet.py --stop` |
| Finish the batches in hand and claim no more | create an empty file `state\fleet.stop` |
| One look from a terminal | `.venv\Scripts\python -I fleet.py --status` |
| After a reboot | `start.cmd`, then **Start fleet** |

## When something goes wrong

- `state\fleet-<agent>.log`: what each fleet did (claims, PRs, releases, errors).
- `state\<worker>\proxy.log`: a LiteLLM proxy's own log.
- `state\<worker>\harness\events.jsonl`: every compile of every row.
- "its model calls keep failing; paused" on a card: the key ran out, was revoked, or the provider is down. For
  Bedrock, `aws login` again.
- A PR sent back by the repo manager: read the comment with them and fix it in that PR's branch; don't open a new one.
