# LSC4 fleet

Your AI agents byte-match GTA IV functions for the C++ repo (`LSC4Team/large-steal-car-4-cpp`) while you do
something else.

- Each agent claims a batch of rows with the Rust repo's `tools/nextbatch.py --cpp` and works through it.
- Each batch becomes one PR, with one commit per matched row.
- With **Rolling claims** on (a switch on the agent's card), free slots get new functions while slow ones keep running: see
  [docs/ROLLING.md](docs/ROLLING.md).
- **Work routing** on Agents lets each agent claim any combination of the ten size ranges in the progress table.
  New Claude, Codex and Antigravity CLI agents start with suggested ranges for their model.
  Use **Model defaults** to restore the suggestion or pick any sizes. Smaller functions come first within the selection.
  For each range you can send the first try to another agent and send misses to a fallback. The original agent
  owns the claim and PR. See [routing examples](docs/ROLLING.md#work-routing).
- **Settings → Agents → Harness profile** is **Standard** for every model unless you choose another. All profiles
  recompile previous near misses. **Extended context (alpha)** adds more matched examples, instruction context and
  related fixes. It uses more input tokens and has not been intensively tested; please share feedback in the
  #contributors Discord channel. **Standard (rust retrieval)** and **Extended context + rust retrieval (alpha)** also
  include the function's Rust implementation when available.
  [Choosing a profile](docs/SEARCH-LOOP.md#harness-profiles) covers the tradeoffs.
- With the portal running, open [Settings](http://127.0.0.1:8787/settings.html?demo) or
  [Agents](http://127.0.0.1:8787/agents.html?demo) with sample data. Saved demo edits follow you between
  pages in the same tab. **Reset demo** restores the sample fleet.
- Misses are released with the `gave up:` line JOIN.md asks for.
- **Claims don't stay behind when you stop.** After 48 hours with no work on an agent's claims (no claim, row, commit,
  push, PR or release; an open but idle app doesn't count), its unfinished rows are released the next time you open the
  app, with or without **Start fleet**, also for an agent you have since disabled or removed. Matches and rows in a PR
  stay (a disabled or removed agent's matches that have no PR wait until it runs again). If GitHub can't be reached,
  those rows stay claimed and nothing runs on them until the release gets through. `nextbatch.py` doesn't hand a
  released row back to you. The log says which rows went: `state/fleet-<agent>.log`, or `state/idle.log` for agents
  that weren't running.
- A page on your PC shows each agent, a timeline of every batch, and your PRs.

It works with:
- any model that has an API key: Muse, DeepSeek, OpenAI, Gemini, OpenRouter, OpenCode, or
  anything OpenAI-compatible;
- Claude API keys and Amazon Bedrock, through LiteLLM;
- your Claude, ChatGPT or Google AI subscription, through the `claude`, `codex` or `agy` (Antigravity) CLI;
- a strong model on a subscription as a helper that only finishes your main agent's close misses
  ([docs/HELPERS.md](docs/HELPERS.md));
- a big model with a small daily allowance (OpenRouter's free models, say) as a helper: it claims nothing and gives
  each row your main agent misses one more try;
- OpenCode's free models, through the OpenCode app (no key). OpenCode only serves them to its own agent. The fleet runs
  it in an empty folder with none of your OpenCode settings, plugins or MCP servers (its home, data, cache and temp
  folders are throwaway ones too, and it loads no plugin at all), and every tool denied but reading that empty folder.

## CLI accounts and limits

Each fleet installation sends one model request at a time per CLI, shared by all its agents, helpers and Settings tests.
Parallel functions can still compile while a request runs. This limit covers only processes sharing this fleet's state folder.
Other tools and fleet installations may use the same account independently.

Save an enabled Antigravity agent and open **Settings → Antigravity**. If you already signed in from the terminal,
select **Check connection**. Otherwise, select **Sign in with Google** or **Use a sign-in code** for remote login.

The fleet checks CLI versions and supported options when you approve a replacement and on first use in a worker
process. [CLI operation and troubleshooting](docs/CLI.md) covers Antigravity transport selection, reasoning effort,
output limits, cancellation and call timing.

A recognized account or quota refusal pauses that CLI across restarts. For a known reset or Retry-After interval,
the fleet waits until one minute after it, or after the earliest when the refusal names several. Otherwise resolve the sign-in or limit in the CLI, then press **Test** in
Settings. A successful test clears the pause. A test cannot skip a known waiting period.

The **Agents** page's **Subscription usage** card shows what is left on Claude CLI, Codex CLI, Antigravity CLI
(Gemini Models only; its Claude and GPT budgets are ignored) and OpenCode Go: the 5-hour session (when the plan has
one) and weekly limits, plus OpenCode's monthly limit. Before each model call the fleet checks the relevant quota and
stops that CLI without counting a failed call when usage is exhausted or at a cutoff saved beside its meters. Cutoffs
are remaining percentages from 0 to 99 (`usage_cutoffs` in `settings.json`): for example 10 stops while 10% or less is
left, and 0 stops only when the window is exhausted. Stopped work waits until the window resets. Claude's meters
come from the fleet's own Claude CLI replies and, if you set one up, Claude Code's status line: see
[Claude usage readings](docs/CLI.md#claude-usage-readings).

For sustained unattended runs, use a provider-approved API key or cloud integration. Check the terms for your plan.
These safeguards cannot guarantee account access. See [OpenAI authentication guidance](https://learn.chatgpt.com/docs/auth),
[Claude Code usage rules](https://code.claude.com/docs/en/legal-and-compliance) and
[Antigravity's FAQ](https://antigravity.google/docs/faq/).

## The easy way: let your agent do it

Open this folder in Claude Code or Codex and say **"set this up for me"**. It reads
[SETUP-AGENT.md](docs/SETUP-AGENT.md), checks and installs what's missing (with your OK), and does the setup. It starts
the fleet once you say OK. Your part:
- sign in to GitHub in your browser;
- tell it where your XDK and game image are;
- paste your API keys into the settings page.

## By hand

0. Keep this folder under your own profile, for example `C:\Users\<you>\lsc4-fleet`. On another drive's root, or in
   `C:\ProgramData`, other accounts on this PC can usually change it, and with it what the fleet runs and your keys.
   The settings page says so if they can (this folder, `state/`, `settings.json`, `keys.json`, the clones' tools,
   Python itself and the `uv` installed beside it, LiteLLM, your XDK's compiler and headers, the game image, and each
   program it starts from PATH: `git`, `gh`, `claude`, `codex`, `opencode`, with every PATH folder Windows searches
   before it), listing each path and the accounts that may change it in an advisory. You can hide the advisory, and
   it reappears when the list changes. Each folder above those counts too
   (whoever may rename one can put a folder of their own in its place), and so does an owner that isn't you, SYSTEM,
   Administrators or TrustedInstaller.
   `git`, `gh`, `powershell` and `taskkill` run by the full path found the first time (never from the working folder).
   `claude`, `codex` and `opencode` run from a copy the fleet makes of each in `state\run`: only the program (and
   codex's own `codex-*.exe` helpers), so a DLL someone puts beside the original isn't loaded. The XDK's compiler
   (`cl.exe`, `c1xx.dll`, `c2.dll` and the DLLs they load) and its `include\xbox` headers are copied there too, and every
   compile runs that copy. All of it is checked against its hash before every run and every compile, each copy whole
   (a file added to one counts): one that changed stops with a message, and the settings page lists it until you OK
   it under **Review program changes**. On Windows, Start, Check setup, Set up, Test and Dry-run wait for program
   approval. The page also lists each of these programs, and the XDK, whose installed files aren't what you OK'd (with
   their new sha256), and each that's installed but not OK'd yet. The OK takes only what the page listed, as it showed
   it: one that changed again since is refused and shown again, and a program that wasn't there at your OK isn't looked
   for until an OK lists it. So an update of Git, Claude Code or the XDK is used only after you OK it. `claude`,
   `codex` and `opencode` must also be signed by their publishers (Anthropic, PBC; OpenAI OpCo, LLC; Anomaly
   Innovations, Inc), as Windows checks a signature: the page shows the signer, and one that isn't signed so is listed
   but never taken by the OK, and a copy that isn't is never run. Before each compile, a file of the compiler's copy is
   read again only if its NTFS change number moved since it was hashed (a first write to it, or to its times, moves
   that number, and only an admin can reset it), and only while no other account may write that copy: a second write
   through a handle still open doesn't move it. Otherwise, or with no such number, every file is read. `powershell` runs with modules from Windows' own folders only: by default it also looks in your Documents'
   `WindowsPowerShell\Modules`, a folder any account may make on a drive other than C:. Codex obeys what's in
   `%ProgramData%\OpenAI\Codex` (`requirements.toml`: another model provider, a gateway, even a program it runs before
   each request), and OpenCode what's in `%ProgramData%\opencode` (`opencode.json`: MCP servers it starts, its agents'
   prompts), over all their other settings. Those folders aren't there on most PCs and any account may make them, so
   the fleet runs each only once an admin has made its folder, owned by Administrators and read-only for everyone
   else. Only if you use Codex or OpenCode: an admin right-clicks `lock-ai-settings.cmd` in `scripts\` > Run as
   administrator, once (read it first: each line says what it does; the settings page links its text, and never asks you
   to paste a command). It renames any old `OpenAI` or `opencode` folder in `%ProgramData%` aside
   (`<name>.old-<number>`: look in it, then delete it; nothing is deleted), makes a new empty one, makes Administrators
   its owner, then gives Administrators and SYSTEM full control and Users read only. Machine-wide Codex or OpenCode
   settings and MCP servers that were there stop applying until moved back. Undo: delete the new folder and rename the
   `.old-<number>` one back. The settings page shows that box only while an enabled agent uses Codex or OpenCode. If a file is there anyway (one put there before the folder became an admin's,
   say), that program waits for approval under **Review machine-wide CLI settings**. The prompt shows each file's
   sha256 and reappears when a file changes. Approve the files only if you or your administrator wrote them.
   The fleet runs with a PATH of only those programs' folders
   and Windows' own (`start.cmd` sets it before it runs anything by name), so a program of the same name in a folder
   earlier on your PATH isn't run; your own PATH is only where the OK looks for them. If `state\pins.json`, where all
   this is recorded, can't be read, the fleet runs none of them until you OK again.
1. Double-click `start.cmd` (or `start.bat`: the same). It installs what Python needs (wheels only, from PyPI, each
   checked against `requirements.txt`'s hashes, with no pip config file or `PIP_` variable read), builds the portal's
   pages with Node.js when they changed (`npm ci` installs only what `portal-src/package-lock.json` pins), starts the
   portal and stays open as the fleet program's window: the LSC4 FLEET banner, links to this PC's pages (settings is
   http://127.0.0.1:8787/settings.html) with this start's pass after `#`, then a live feed of what the program does.
   No browser opens by itself: press a page's number, or Ctrl+click its link. A number opens the page in the browser
   **Open pages in** on the Settings page names (Firefox, Chrome, Edge, Brave, Opera, Vivaldi, Chromium or Safari,
   those installed on your PC), else in your default one; Ctrl+click always uses the default browser.
   The portal makes a new pass each start
   and answers only calls that carry it, so other programs and other users of this PC can't drive it. If something else
   holds the port and can't prove it's this app's page, start.cmd stops and shows no links.
   **To stop the program** (every agent, then the pages): Ctrl+C in that window, close it, press **KILL FLEET PROGRAM**
   on the Settings page, or double-click `stop.bat`. Only start.cmd starts it again.
   With **Show my board on the LSC4 map** on, pair this PC once: sign in on the map's Fleet tab, press **Pair a PC**,
   and type the code it shows on this page. After that the window's map link opens the map's Fleet tab, and every step
   below works the same from the map. The local page stays as the fallback.
2. Under **You and your files**, fill in your XDK folder and game image, then press **Save settings**.
3. Under **Setup check**, press **Set up repos**, then **Check setup** until every line has a green tick.
4. Under **Agents**, pick your provider in **Add an agent**, then press **Save settings**. Paste a key and press
   **Add key**.
5. Press **Test**, then **Dry-run claim** to see which rows it would get.
6. Press **Start fleet**. The portal, http://127.0.0.1:8787, shows it working; its **Workers** tab shows every row of the
   current batches live, and how each provider is answering.

## Updating

**Settings → Update** shows this copy's version, the newest on its channel and the changes in between (it asks
GitHub when the page opens). **Stable (releases)** follows the latest GitHub release by default. **Beta** follows `main`.
**Moonshot** follows the experimental `moonshot` branch of the same repository. In a Git clone, check out the
corresponding branch before using a branch channel. The updater keeps your selection and only fast-forwards that
branch. A ZIP installation downloads the selected branch by commit ID. Stable uses the release ZIP or checks out
the release tag in a clone when it is a fast-forward.

To keep experiments enabled for selected agents, set `"moonshot_agents": ["cappu"]` in local `settings.json`
and restart the fleet. Each new row checks that this checkout is on the `moonshot` branch. Detached HEAD,
ZIP installs and other branches receive no automatic switches. The list defaults to empty. Explicit
`LSC4_RECOVER_METADATA`, `LSC4_COVERAGE_FEEDBACK`, `LSC4_FOCUSED_VARIANTS` and `LSC4_ONE_SHOT_INITIAL` values
override the defaults individually (`0` off, `1` on). Focused edits require combined-beta Search; one-shot cold-row
prompts require Search.
M12's adaptive compile budget for 2 KiB+ rows is never a Moonshot default: set `"adaptive_budget": true` (or a
number of extra compiles) on an agent, or `LSC4_ADAPTIVE_BUDGET=1`. `LSC4_ADAPTIVE_BUDGET=0` turns it off again.
See `docs/M12-ADAPTIVE-BUDGETS.md`.

**Update now** stops the workers, updates this folder from `github.com/MaliceDevelops/lsc4-fleet`,
runs pip only when `requirements.txt` changed,
and starts the app again, with the workers if they were running. `settings.json`,
`keys.json`, `state/`, `.venv/` and files of yours that the repo doesn't have are never touched. Nothing updates by
itself.
With **Show my board on the LSC4 map** on, the map's Fleet tab shows this PC's version and the newest on its channel
(checked at most every 10 minutes), and **Update your PC** there runs the same Update now.

## Optional

- **On Linux:** double-click `start.sh` (choose Run if your file manager asks; it opens in a terminal) or run
  `./start.sh`, and `stop.sh` to stop: the same window and steps as on Windows. Compiles run the XDK's `cl.exe` under
  `wine` from your PATH (or set `LSC4_WINE`), as on a Mac below.
- **On a Mac:** double-click `start.command` instead of `start.cmd` (it opens in Terminal and does the same steps;
  `stop.command` stops it). The
  XDK's `cl.exe` is a Windows program, so every compile runs it under Wine: `scripts/xbox-cl.sh` uses CrossOver's Wine
  if it's in `/Applications`, in a bottle of its own (`lsc4-xdk`, made at the first compile), else a `wine` on your
  PATH, else set `LSC4_WINE`. The settings page's Browse button is Windows-only: type the paths. A full check of main
  takes about an hour there, against about 10 minutes on Windows.
- [Compile inside Docker](docs/DOCKER.md): neither the compiler nor a model's code runs on your PC, and containers kept
  open compile in about 0.4 s.
- [Close-miss helpers](docs/HELPERS.md): a second agent that finishes what your main one nearly matched.
- [The search loop](docs/SEARCH-LOOP.md): several variants per reply, for models that take much longer than a compile.

## What you need

- Windows 10 or 11, Python 3.12 or newer, Git, and the GitHub CLI signed in (`gh auth login`) with access to both repos.
- Node.js (the LTS, from nodejs.org): `start.cmd` builds the portal's pages with it.
- **Your own** XDK compiler (cl 14.00.6251): the C++ repo's `SETUP.md`.
- **Your own** TU8 `image.bin`, built from your own disc: the Rust repo's `JOIN.md`, "Build the TU8 image".
- **Your own** API keys or subscriptions, never anyone else's: every claim and PR is made as you.
- Nothing more for Claude API keys or Bedrock: `start.cmd` installs uv into this folder's `.venv`, pinned by its hash
  in `requirements.txt` (Astral doesn't sign `uv.exe`, so a uv on your PATH isn't used). Start fleet uses it once to
  install the one pinned LiteLLM release from `litellm-requirements.txt`: wheels only, from PyPI, every file checked by
  its hash, with no `uv.toml` (yours, a parent folder's or `C:\ProgramData`'s) or `UV_` variable read.

## Safe by design

- **Your keys stay on your PC.**
  - They live in `keys.json`, go only to their own provider, and the page never shows them again.
  - Everything the fleet posts to GitHub, and everything it logs, has your keys and anything shaped like a key
    blanked out first.
- **Nothing of yours goes into this repo.** `settings.json`, `keys.json` and `state/` are in `.gitignore`.
- **Only your PC can reach the page.** The portal only answers this PC (127.0.0.1), and only its own pages can change
  settings. It makes a new pass each start, kept where only your Windows user can read it (`%LOCALAPPDATA%\lsc4-fleet`),
  and answers `/api/...` only with it: other programs and other users of this PC can't drive it.
- **The map gets only what it needs.** The PC pairs with a one-time code and gets its own token for the map; your `gh`
  token never leaves the PC, and a code from another GitHub account than this PC's is refused. Once a PC of yours is
  paired, another one pairing as you gets nothing until you OK it on this page, which shows that PC's lock to compare
  with its own page; while 3 wait, a 4th is refused rather than one dropped. A key typed on the map is locked to
  this PC's lock: a browser trusts it only once you type all 20 of its characters there, from this page, and the map
  takes the PC's board only with the lock it paired with. A path, a new address, a repo that isn't the project's own,
  a new portal port, a LiteLLM route (its LiteLLM model, or its model id once it goes through LiteLLM), a command-line
  agent, a new key, a new model for an agent that has keys, or removing a key, sent from the map, waits for
  **OK, use it** on this page, which shows the agent and model; the OK is for what the page showed, and refused if the
  map changed it since. The PC runs at most 30 of the map's commands in 10 minutes.
- **The team's tools wait for your OK.** The fleet runs both repos' `tools/` on your PC and tells the AI what
  `HOW-TO-MATCH.md` says. It records them the first time you set up or start; when either changes on main, it claims
  and compiles nothing (and Dry-run and Check setup's test compile refuse) until you press **OK, run the new tools** on
  this page, which lists the new commits. The map can't OK it. A `matches.csv` row whose compiler flags aren't
  `/O1`, `/O2` or `/O2 /GR` waits for the same OK, even the first time: `match.py` puts a row's flags on `cl`'s command
  line, where they could write files anywhere. The page shows every such row whole, as the file has it. A row that
  names a file or reads one (`@`, `/F...`, `/I`, `/FI` and the like), a file whose header isn't exactly
  `address,symbol,flags`, or a row with extra fields can't be OK'd at all: the team has to fix it. A repo source the
  AI's code includes may include only what the AI's own code may, and neither may use `#pragma`, `__pragma`, `_Pragma`
  or `##`, even split across lines. Neither may spell anything as the compiler reads it but these checks wouldn't:
  a `\u` or `\U` escape (`#\u0069nclude` is `#include` to it), a trigraph (`??=`) or `%:`. Every line with a `#` (as
  the compiler reads it: lines joined, comments gone) must start with `#` and one of `define`, `undef`, `if`, `ifdef`,
  `ifndef`, `elif`, `else`, `endif`, `include`, `pragma` or `error`, right after it: no `# include`, `/**/#include`,
  `#import`, `#using` or `#line`. None of the repo's 11,933 files uses any of these. Each must be plain UTF-8: one with a NUL byte, or that starts like UTF-16, isn't
  compiled or committed (the compiler would read it as UTF-16, where none of these checks look). None may be a link or
  lead out of the clone, nor include a network path (`\\host\...`), so no file from outside the repo
  reaches the compiler's errors. `match.py --all` (the full check of main) and Check setup's test compile compile each
  row's file in place, beside every other file in `src/`, and an XDK header may include one of those (`d3dx9.h` asks
  for `"ObjBase.h"`, which the XDK doesn't ship, so the compiler reads `src/ObjBase.h`; `safecrt.h` does the same with
  `.inl` files): so every file in `src/`, and in any folder in it, gets the same checks first, or neither runs. There
  one `##` line is allowed, by its hash: main's `#define VF(n) virtual void vf##n();` in `823491E8.cpp`, and only in
  a row's own file. A team edit to that line holds the full check until this list is updated. Each compile runs in a fresh folder that's deleted afterwards and holds only that file
  and the repo files it includes, as checked: `INCLUDE` is the XDK's headers only (as the C++ repo's SETUP.md has it), so
  a header the XDK asks for but doesn't ship (`xbcrash.h` wants `<xboxdbg.h>`) can't be read from `src/`. What the AI
  is told of a compile has every path on this PC and anything shaped like a key blanked. A compile that runs past
  2 minutes is stopped with everything it started, even when `taskkill` can't run (`match.py --all` gets 2 minutes a row, one row per CPU, an hour at least). A try counts as EXACT only when
  `match.py` itself says so (its exit code, and its own last line for that address): a file that doesn't compile can
  make `cl` print any text, a fake verdict too. `nextbatch.py` and `match.py` run from this app's folder, not a clone's.
- **CLI isolation.** Claude runs with `--safe-mode` and an empty tool list. Codex runs in an empty folder with
  `exec --ephemeral --ignore-user-config`, a read-only sandbox, project instructions disabled and tools restricted.
  Codex manages sign-in in its own `CODEX_HOME`. The fleet no longer copies, links or writes its credentials.
  The fleet checks that the Codex code-mode host is off before submitting a prompt.
  OpenCode runs with throwaway home, config, data, cache and temp folders: OpenCode 1.x with no plugins (`--pure`), and
  OpenCode 2.x on a private server (`--standalone`) with ordered deny-all permissions. The Antigravity CLI
  (`agy`) runs with a temporary profile linked to the CLI's saved session file. The fleet denies file, command,
  web page and MCP actions (its web search has no such
  switch: it sees only the prompt). `agy` is held to the same copy, signer (Google LLC) and admin settings-folder checks as
  `codex`, and only a PC with an agent that uses it is asked about it. A
  committed source keeps only its first comment line, and a PR's "what changed" lines can't open links or mentions. A model name is passed as `--model=NAME`, never as a switch, and
  what a model or the map chose shows up in PRs and claims without @mentions, #numbers or links. Nothing the fleet
  posts carries a path on this PC (they name your Windows user), even one glued to a word. A path in a committed
  source's first comment (the README row) is blanked; a source whose code names a place on this PC (your home or user
  name, this app, the XDK, the image) isn't committed, as blanking a string would change the code.
- **The LiteLLM proxy gets a new random admin key each time it starts** (it was the fixed `sk-local` before), and runs
  one pinned LiteLLM release from its own folder, installed only from files whose hashes match
  `litellm-requirements.txt`. A model or address that names `os.environ/` or `oidc/` (which LiteLLM reads as one of this
  PC's secrets, and then quotes in its errors) is refused by the map and never started.
- **It follows the project's rules.**
  - Commits use your GitHub noreply address, never your email.
  - The fleet never pushes to main, merges, or force-pushes.
  - It keeps to 3 open C++ PRs per person; one draft doesn't count, a second does.

## Changing the fleet

Read [CONTRIBUTING.md](docs/CONTRIBUTING.md): how to run the tests, and how several people work on this repo at once.
