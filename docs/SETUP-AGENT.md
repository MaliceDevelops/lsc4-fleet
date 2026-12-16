# For the AI agent setting this up

You are setting up this fleet for one member of the LSC4 group, on their own Windows PC, with them present. Do the work
yourself: run the commands, read what comes back, and fix what fails. Ask them only for what only they can do: the
**Them** column below. Read this whole file before you run anything.

When you're done, their agents are matching rows, and they know how to see it, stop it and start it again.

## What this is

- `fleet.py` runs one process per agent they set up. Each one claims a batch of C++ rows with the Rust repo's
  `tools/nextbatch.py --cpp` and asks its model for C++ that the Xbox 360 compiler turns into the game's exact bytes
  (`harness.py`). It then opens one PR per batch, with one commit per matched row, and releases the misses.
- `scripts/server.py` (code in `lsc4fleet/portal/server.py`, pages in `portal/`) serves the portal
  (http://127.0.0.1:8787), its Agents page (the home page: every row of the current batch, live) and its settings page
  (`/settings.html`).
- `config.py` reads every path and agent from `settings.json`, and the keys from `keys.json`. Both files, and the
  fleet's own clones and logs in `state/`, are theirs and gitignored.

## Rules you never break

1. **Everything is theirs.** Their GitHub account, API keys, XDK and image. Never use anyone else's. Never copy a key,
   settings file or image from another person, even if they offer.
2. **You never see a key.**
   - They paste keys into the settings page, never into chat.
   - Never print, `cat`, open, commit or paste `keys.json` or a key's value. To check a key exists, read its `set` flag
     from `/api/settings` (below).
   - If a key reaches your context anyway, say so, tell them to rotate it, and never repeat it.
   - Never weaken `config.scrub`: it blanks keys and key-shaped text in everything the fleet posts or logs.
3. **Nothing of theirs goes into git.** Don't commit or upload `settings.json`, `keys.json`, `state/`, game files,
   `image.bin`, XDK files or decompiler output, here or anywhere.
4. **The project's rules apply** (the Rust repo's `JOIN.md` and `CLAUDE.md`):
   - Never push to main, merge a PR, force-push or rebase.
   - Never touch other people's branches or claims.
   - Every commit and PR ends with `Agent: <github>/<agent> (<model>)`, with no Co-Authored-By or "Generated with"
     line. The fleet writes these itself.
5. **Ask first** before you install anything, and before you start the fleet: starting it claims rows and opens PRs
   in their name.

## Who does what

| You | Them |
|---|---|
| Check the tools, and install what's missing once they say OK | Sign in to GitHub in their browser (`gh auth login`) |
| Find their XDK and image, and check them | Tell you where those are, or build them if they have none (Step 2) |
| Make `.venv`, start the portal, clone the repos, run the checks | Paste each API key into the settings page |
| Create the agents, test them, dry-run their claims | Say OK before you start the fleet |
| Start the fleet and check it's working | |

## How you drive it

From a terminal in the app's folder. On Windows, `python` below means `.venv\Scripts\python.exe` (from Git Bash:
`.venv/Scripts/python.exe`).

| Do | Command |
|---|---|
| Setup checklist | `python -I scripts/config.py` (one line per item: `ok` or `NO`, with the fix) |
| Clone the repos | `python -I scripts/config.py --setup` |
| Start every enabled agent | `python -I fleet.py --up` |
| Look | `python -I fleet.py --status` |
| Stop all, or one | `python -I fleet.py --stop`, or `--stop <agent>` |
| Restart one after changing it | `python -I fleet.py --restart <agent>` |

The settings page's buttons are also calls to the portal. Every `/api/*` call carries this start's pass in the header
`X-Portal-Token` (the portal makes a new one each start, in `%LOCALAPPDATA%\lsc4-fleet\portal-<port>.token`, which only
this Windows user can read; never print it or put it in a file), and a POST also `X-Portal: 1`; it refuses anything
else. Read the results from `GET /api/settings`. In PowerShell:

```powershell
$P = 'http://127.0.0.1:8787'
$H = @{ 'X-Portal' = '1'; 'X-Portal-Token' = (Get-Content "$env:LOCALAPPDATA\lsc4-fleet\portal-8787.token") }   # read again after a portal restart
function Send-Portal($path, $body) {
  Invoke-RestMethod -Method Post -Uri "$P$path" -Headers $H -ContentType 'application/json' `
    -Body ($body | ConvertTo-Json -Depth 8 -Compress) }
function Wait-PortalJob($name) {   # jobs: check, setup, test:<agent>, dryrun:<agent>
  do { Start-Sleep 2; $j = (Invoke-RestMethod "$P/api/settings" -Headers $H).jobs.$name } while ($j.running); $j.log }
```

From Git Bash, use `curl -s -X POST -H 'X-Portal: 1' -H "X-Portal-Token: $(cat "$LOCALAPPDATA/lsc4-fleet/portal-8787.token")" -H 'Content-Type: application/json' -d '<json>' <url>` instead.

What `GET /api/settings` returns:
- `settings`: paths and agents. Each agent's `keys` is a list of `{name, set}`, never the values.
- `presets` gives each provider's defaults. For a new Claude, Codex or AGY CLI agent, omit `size_bands` to
  accept its model's [suggested sizes](ROLLING.md#suggested-sizes-for-new-cli-agents). The first matching
  substring in `size_defaults` wins. Use an explicit array for custom sizes, including `@()` for routed work only.
  Editing the model of a saved agent keeps its selection unless you also supply `size_bands`.
- `me`: their GitHub login.
- `jobs`: each job's `running` flag and `log` lines.
- `running`: the agents whose fleet is up.

The page shows changes you make within 10 seconds. Ask them not to edit the page while you change settings.

## Step 1: tools

Check each one. Install only what's missing, and only once they say OK.

| Need | Check | Get it |
|---|---|---|
| Windows 10 or 11 | | |
| Python 3.12+ | `py -3 --version` | `winget install Python.Python.3.13` |
| Git | `git --version` | `winget install Git.Git` |
| Node.js (builds the portal's pages) | `node --version` | `winget install OpenJS.NodeJS.LTS` |
| GitHub CLI, signed in | `gh auth status` | `winget install GitHub.cli`, then **them**: `gh auth login` in a browser |
| Access to both repos | `gh repo view LSC4Team/large-steal-car-4-cpp` and `gh repo view LSC4Team/large-steal-car-4` | **Them**: ask in the group's channel for an invite |
| AWS CLI, signed in (Bedrock only) | `aws sts get-caller-identity` | `winget install Amazon.AWSCLI`, then **them**: `aws login` |
| `claude` CLI (Claude subscription only) | `claude --version` | Claude Code, signed in |
| `codex` CLI (ChatGPT subscription only) | `codex --version` | Codex, then `codex login` |
| `agy` CLI (Google AI subscription only) | `agy --version` | the Antigravity CLI, then have them choose Sign in with Google in Settings → Antigravity or run `agy login` |

## Step 2: their compiler and image

You can't download these. Both come from things they own, and neither may be shared.

- **XDK compiler** (cl 14.00.6251): look for a folder holding `bin\win32\cl.exe` under an `xdk6274` or `XDK` folder,
  and ask them. If they have none, follow the C++ repo's
  [SETUP.md](https://github.com/LSC4Team/large-steal-car-4-cpp/blob/main/SETUP.md):
  `7z x XDKSetupXenon6274.3.exe -oxdk6274 "XDK\bin\win32" "XDK\include"`. Never run the installer. The path you save
  is the `XDK` folder.
- **image.bin**: if `$env:GTA4_IMAGE` is set, that's it. Otherwise ask them. If they have none, follow the Rust
  repo's `JOIN.md`, "Build the TU8 image": it needs their own disc's `default.xex` and the TU8 package.

## Step 3: start the portal and fill in the paths

0. If the app's folder isn't under their own profile (`C:\Users\<them>\...`), tell them other accounts on the PC may be
   able to change it, and offer to move it there first (with their OK). The settings page shows this as an advisory.
   It also lists their XDK, game image and the programs the fleet starts from
   PATH (git, gh, claude, codex, opencode) when other accounts can change those, each folder above them that other
   accounts may rename. **Review program changes** lists any of git, gh, powershell, taskkill, the fleet's copies of
   claude, codex and opencode,
   or the copy of the XDK compiler and headers, that changed since they OK'd it (until then the fleet won't run that
   one), and each of those whose installed files aren't what they OK'd, or that's installed but not OK'd yet. Their OK
   takes only what the page listed, as it showed it (one that changed again since is shown again first), so after they
   update or install Git, Claude Code, Codex, OpenCode or the XDK, tell them to use **Approve program changes** on the
   settings page. Claude Code, Codex and OpenCode must be signed by their publishers. If verification fails, tell
   them to reinstall the program from its publisher. If the page says Codex or OpenCode won't run until an
   admin does a step, tell them about `lock-ai-settings.cmd` in `scripts/`: they read it, then right-click it > Run as
   administrator; never run it yourself, it's theirs to decide. If it says files in Codex's or OpenCode's
   settings folder aren't OK'd, ask whether they or their administrator wrote them. If they did, they can use
   **Approve CLI settings** on the settings page. Never change permissions yourself: that's theirs to decide.
1. Run `start.cmd` in the app's folder. It makes `.venv`, installs `requirements.txt` (uv among it, which LiteLLM's
   install uses), starts the portal with no window,
   and opens http://127.0.0.1:8787/settings.html in their browser.
2. Save the paths:
   `Send-Portal /api/settings @{ xdk = 'C:\...\XDK'; image = 'C:\...\image.bin' } | Out-Null`
3. Clone: `Send-Portal /api/job @{ kind = 'setup' } | Out-Null; Wait-PortalJob setup`. It should end with
   `repos ready` after about a minute. It clones the C++ repo into `state\cpp` and the parts of the Rust repo
   nextbatch needs into `state\rust`. It also gives both clones their `gh` sign-in and their GitHub noreply address
   for commits.
4. Check: `Send-Portal /api/job @{ kind = 'check' } | Out-Null; Wait-PortalJob check`. Repeat until every line says
   `ok`, fixing the first `NO` first:

| Line says NO | Fix |
|---|---|
| Python packages | run `start.cmd` again |
| GitHub sign-in (gh) | **them**: `gh auth login` |
| Fleet clones | run Clone again. If it says "not found", they have no access yet (Step 1) |
| XDK compiler | the folder must hold `bin\win32\cl.exe`, version 14.00.6251 |
| Game image | the path must be their built `image.bin`, which starts with `MZ` |
| Test compile | the compiler or the image doesn't match the repo: usually the wrong XDK or the wrong image. Read the line |
| Agents | no agent yet: Step 4 |
| Key for \<worker\> | that agent has no key yet: Step 4 |
| uv (installs LiteLLM) | run `start.cmd` again |
| claude CLI, codex CLI | install it (Step 1) |

## Step 4: agents

Ask what they have. Each API key runs as its own worker, so two keys work twice the rows.

| They have | Preset | Key comes from |
|---|---|---|
| A Meta Muse key | `muse` | dev.meta.ai |
| A DeepSeek key | `deepseek` | platform.deepseek.com. Set `max_tokens` to 8192 |
| An OpenAI API key | `openai` | platform.openai.com. Set `api_model` |
| A Gemini key | `gemini` | aistudio.google.com. Set `api_model` |
| An OpenRouter key | `openrouter` | openrouter.ai/keys. Set `api_model` |
| Any other OpenAI-compatible key | `custom` | that provider's site. Set `base_url` and `api_model` |
| An OpenRouter key with no credit | `openrouter` | openrouter.ai/keys. Only `:free` models work: set `api_model` to the biggest (e.g. `nvidia/nemotron-3-ultra-550b-a55b:free`). It gets 50 requests a day (1000 once the account has bought $10 of credit, ever; `GET https://openrouter.ai/api/v1/key` shows `free_model_daily_requests`), so make it a helper: `helps` = their main agent's name (below) |
| OpenCode Console credit or a Go plan | `opencode` | opencode.ai/console. Set `api_model` to a paid model id. Its free models (`*-free`, `big-pickle`) don't work with a key |
| An invite code for Mikus's proxy | `mikus` | from him. Copy `$pre.defaults` into the agent too; read docs/MIKUS-PROXY.md first |
| Any other OpenAI-compatible API | `custom` | set `base_url` and `api_model` |
| A Claude API key | `anthropic` | platform.claude.com, API keys |
| AWS credits | `bedrock` | no key: **them**, `aws login` |
| A Claude subscription | `claude-cli` | no key: the signed-in `claude`. Uses their plan's limits |
| A ChatGPT subscription | `codex-cli` | no key: the signed-in `codex`. Uses their plan's limits |
| A Google AI subscription | `agy-cli` | no key: the signed-in `agy`. Uses their plan's limits |
| The OpenCode app, and wants its free models | `opencode-free` | no key: the app's own CLI (on PATH as `opencode`, or the one the desktop app installs). Uses OpenCode's daily free limit. **Tell them first:** OpenCode serves free models only to its own agent, which can run commands and edit files on this PC. The fleet runs it in an empty folder and tells it to use no tools, but it is not sandboxed. Only add it if they say yes |

**Edit existing agents.** Read the current settings first. Use `agent_updates` on the authenticated portal to
change one or more named agents in a single save. Leave out fields you want to keep. This example assumes
`opus` and `fable` are both configured as `claude-cli` on the same login. Replace the example names and sizes
with the user's choices.

```powershell
$v = Invoke-RestMethod "$P/api/settings" -Headers $H
$v.bands.PSObject.Properties.Name
$v.presets.'claude-cli'.models
$v.settings.agents | Select-Object name,connect,api_model,size_bands,routes
$updated = Send-Portal /api/settings @{
  agent_updates = @{
    opus = @{
      api_model = 'claude-opus-5-5'
      size_bands = @('1-32','33-64','65-128','129-192','193-256')
      routes = @{
        '65-128' = @{ miss = 'fable' }
        '193-256' = @{ first = 'fable' }
      }
    }
    fable = @{ api_model = 'claude-fable-5-2' }
  }
}
$updated.settings.agents | Select-Object name,api_model,size_bands,routes
```

- Use `api_model` for the provider ID. `model` changes the displayed name. You can edit the other card fields
  too, including `enabled`, `jobs`, `batch`, `rolling`, `pr_rows`, `effort` and `helps`. Keep names and keys separate.
  The same request can include top-level fields such as `max_prs`, `files` and `held_popups` alongside `agent_updates`.
- `size_bands` replaces the selection. `@()` stops new claims while keeping the agent available for routed work.
  Removing a size also clears its route. Each supplied route replaces just that size's assignments.
  Set one to `$null` to clear it, or use `routes = @{}` to clear all of that agent's routes.
- The order is `first`, the owner, then `miss`. Each step after the first runs only on a miss. Choose distinct,
  enabled agents that aren't helpers. Routing applies to new claims. Restart after changing models or run settings.
- Check the returned settings. An unknown agent or invalid route rejects the whole request.
  Use `/api/key` for keys. Never send `agents` and `agent_updates` together.

**Create the agent.** Send the whole agent list back; an agent left out is removed. Keys stay with their agent by name.

```powershell
$v = Invoke-RestMethod "$P/api/settings" -Headers $H; $pre = $v.presets.deepseek   # not $p: PowerShell names ignore case, $p is $P
$new = @{ name = 'deepseek'; preset = 'deepseek'; connect = $pre.connect; base_url = $pre.base_url; api_model = $pre.api_model
          litellm_model = $pre.litellm_model; litellm_params = $pre.litellm_params; jobs = 3; batch = 60; max_tokens = 8192; enabled = $true }
Send-Portal /api/settings @{ agents = @($v.settings.agents) + @($new) } | Out-Null
```

- `name`: 1 to 16 lowercase letters and digits. It appears in their claims, branches and PRs as `<login>/<name>`.
- `jobs`: rows each key works on at once, 2 to 4.
- `batch`: rows per claim, which is one PR. 60 for an API key, 20 for a subscription.
- `model`: optional. It's the name in their Agent line, and defaults to `api_model`.
- `helps`: optional, another agent's name. This agent then claims nothing: each row that agent misses gets one more
  conversation on this one's model, from the best source so far, one row at a time. A match goes in the other agent's
  PR with this agent's own Agent line on its commit. When its calls fail (a daily limit ran out) it rests an hour and
  misses go out as usual. Use it for a big model with a small allowance, so it isn't spent on rows the main one can do.
- `close`: optional, with `helps`: it takes only misses at most this many instructions short (5 is a good start), or at least
  `close_pct` % matched (empty: 95; 0: off), a few per
  conversation, and keeps part of the subscription's quota. The other settings: docs/HELPERS.md.

**Add the key.** Either way, you never see it:
- **Them:** on that agent's card in the settings page, paste the key into "Paste an API key" and press **Add key**.
- If the key is already in a Windows user variable they set themselves:
  `Send-Portal /api/key @{ agent = 'deepseek'; value = 'env:DEEPSEEK_API_KEY' } | Out-Null`. This stores only the
  variable's name.

**Confirm the key is saved**, without reading it:
`(Invoke-RestMethod "$P/api/settings" -Headers $H).settings.agents | Where-Object name -eq deepseek | ForEach-Object keys` should
show `set: True`.

**Test it:** `Send-Portal /api/job @{ kind = 'test'; agent = 'deepseek' } | Out-Null; Wait-PortalJob 'test:deepseek'`.
It should say `answered in ... 'ok'`. The first Claude API or Bedrock test also downloads LiteLLM, which takes a few
minutes.

| Test says | Fix |
|---|---|
| 401 or 403 | the key is wrong or has no credit: **them**, a new key |
| 400 mentioning tokens | lower `max_tokens` |
| 400 or 404 mentioning the model | fix `api_model` (and `litellm_model`) |
| a Bedrock credentials error | **them**: `aws login` |
| `is not enabled or has no key yet` | save the agent with `enabled = $true`, add its key |

**Dry-run its claim:** `Send-Portal /api/job @{ kind = 'dryrun'; agent = 'deepseek' } | Out-Null; Wait-PortalJob 'dryrun:deepseek'`.
It takes about a minute and posts nothing. It shows the rows the agent would get, or why it can't have any:

| nextbatch says | What to do |
|---|---|
| `you can't open ... yet` | they need an invite to the C++ repo |
| `REFUSED: ... open pull request(s) sent back` | fix those PRs first, as the repo manager's comment says |
| `REFUSED: ... released rows with no word of what was tried` | an old release comment of theirs lacks a `gave up:` line: edit it as JOIN.md section 12 says |
| `REFUSED: ... has 3 open C++ pull requests` | fine: the fleet waits for one to merge by itself |
| `REFUSED: agent ... still holds ... claimed row(s)` | that agent name has an unfinished claim: finish or release it, or pick another name |
| `nothing free ... right now` | try later, or ask in the channel for a hand-out |

## Step 5: start it (once they say OK)

1. `python -I fleet.py --up`. Each enabled agent starts as its own process, with no window, and keeps running after
   your session ends.
2. Wait about a minute, then `python -I fleet.py --status`. Each agent should say `running`, and every proxy `up`.
3. Read `state\fleet-<agent>.log`:
   - The first claim takes a few minutes, then shows `claimed N rows`.
   - Then one line per row: `EXACT`, or `miss` with its score.
   - The first PR comes when the batch is nearly done. It waits for a full check of main, about 10 minutes.
4. Show them http://127.0.0.1:8787. Each agent has a card, and the batch timeline fills in green and red.

From then on it runs by itself:
- Each batch's matches go up as one PR. Its misses are released with a `gave up:` line, and the next batch is claimed.
- It never holds more than 3 open C++ PRs, counting the ones they opened by hand.
- It pauses a key whose calls keep failing.

They still read their PRs' review comments and answer them; the fleet doesn't.

## Tell them, before you finish

| Want | Do |
|---|---|
| See it | http://127.0.0.1:8787 |
| Change an agent | the settings page: change it, **Save settings**, then that agent's **Restart** |
| Stop | **Stop fleet** on the settings page, or `python -I fleet.py --stop` |
| Finish the batches in hand and claim no more | create an empty file `state\fleet.stop`; **Start fleet** takes it away |
| The same buttons on the live map | a new install has it on; an older one ticks **Show my board on the LSC4 map** on the settings page, then sign in with GitHub on the map: **Your fleet** shows this board, to them only, with Start, Stop, Finish batches, Test alerts, Restart per agent and the safe settings (on/off, jobs, batch, model; never keys) |
| After a reboot | double-click `start.cmd`, then **Start fleet** |

## When something goes wrong

- **Where to look:**
  - `state\fleet-<agent>.log`: what each agent did.
  - `state\<worker>\proxy.log`: a LiteLLM proxy's log.
  - `state\<worker>\harness\events.jsonl`: every compile of every row.
  - `state\portal.log`: the portal's log.
- **"its model calls keep failing; paused" on a card:** the key ran out, was revoked, or the provider is down. For
  Bedrock, **them**: `aws login`.
- **git says "Repository not found":** run Clone (Step 3) again. It restores the clones' `gh` sign-in.
- **The page doesn't open:** something else holds port 8787. Save another `portal_port` with
  `Send-Portal /api/settings @{ portal_port = 8790 }`, then run `start.cmd` again.
- **"... changed since you OK'd it", "... isn't among the programs you OK'd" or "the record of the programs you OK'd
  can't be read":** if they updated or installed that
  program, they press OK at the top of the settings page; if they didn't, someone else changed it: tell them, and don't
  OK it for them.
- **A row "holds something shaped like a key; left out":** the key guard stopped it. That's working as intended.
- **A PR sent back by the repo manager:** read the comment with them and fix it in that PR's branch; don't open a new PR.

## Updating to a newer version of this repo

1. `python -I fleet.py --stop`
2. Stop the portal:
   `Get-NetTCPConnection -LocalPort 8787 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess }`
3. `git pull`
4. `start.cmd`, then `python -I fleet.py --up`. The batches in hand carry on from where they stopped.
