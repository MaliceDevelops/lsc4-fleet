# LSC4 fleet

Your AI agents byte-match GTA IV functions for the C++ repo (`SuperSloppers/large-steal-car-4-cpp`) while you do
something else.

- Each agent claims a batch of rows with the Rust repo's `tools/nextbatch.py --cpp` and works through it.
- Each batch becomes one PR, with one commit per matched row.
- Misses are released with the `gave up:` line JOIN.md asks for.
- A page on your PC shows each agent, a timeline of every batch, and your PRs.

It works with:
- any model that has an API key: Muse, DeepSeek, OpenAI, Gemini, OpenRouter, Groq, xAI, Mistral, OpenCode, or
  anything OpenAI-compatible;
- Claude API keys and Amazon Bedrock, through LiteLLM;
- your Claude or ChatGPT subscription, through the `claude` or `codex` CLI;
- a big model with a small daily allowance (OpenRouter's free models, say) as a helper: it claims nothing and gives
  each row your main agent misses one more try;
- OpenCode's free models, through the OpenCode app (no key). OpenCode only serves them to its own agent, which can
  run commands and edit files on your PC. The fleet runs it in an empty folder and tells it to use no tools, but
  it isn't sandboxed.

## The easy way: let your agent do it

Open this folder in Claude Code or Codex and say **"set this up for me"**. It reads [SETUP-AGENT.md](SETUP-AGENT.md),
checks and installs what's missing (with your OK), and does the setup. It starts the fleet once you say OK. Your part:
- sign in to GitHub in your browser;
- tell it where your XDK and game image are;
- paste your API keys into the settings page.

## By hand

1. Double-click `start.cmd`. It installs what Python needs and opens the settings page:
   http://127.0.0.1:8787/settings.html.
   With **Show my board on the LSC4 map** on, pair this PC once: sign in on the map's Fleet tab, press **Pair a PC**,
   and type the code it shows on this page. After that start.cmd opens the map's Fleet tab, and every step below works
   the same from the map. The local page stays as the fallback.
2. Under **You and your files**, fill in your XDK folder and game image, then press **Save settings**.
3. Under **Setup check**, press **Set up repos**, then **Check setup** until every line has a green tick.
4. Under **Agents**, pick your provider in **Add an agent**, then press **Save settings**. Paste a key and press
   **Add key**.
5. Press **Test**, then **Dry-run claim** to see which rows it would get.
6. Press **Start fleet**. The portal, http://127.0.0.1:8787, shows it working.

## What you need

- Windows 10 or 11, Python 3.12 or newer, Git, and the GitHub CLI signed in (`gh auth login`) with access to both repos.
- **Your own** XDK compiler (cl 14.00.6251): the C++ repo's `SETUP.md`.
- **Your own** TU8 `image.bin`, built from your own disc: the Rust repo's `JOIN.md`, "Build the TU8 image".
- **Your own** API keys or subscriptions, never anyone else's: every claim and PR is made as you.
- uv, only for Claude API keys or Bedrock (`winget install astral-sh.uv`).

## Safe by design

- **Your keys stay on your PC.**
  - They live in `keys.json`, go only to their own provider, and the page never shows them again.
  - Everything the fleet posts to GitHub, and everything it logs, has your keys and anything shaped like a key
    blanked out first.
- **Nothing of yours goes into this repo.** `settings.json`, `keys.json` and `state/` are in `.gitignore`.
- **Only your PC can reach the page.** The portal only answers this PC (127.0.0.1), and only its own pages can change
  settings.
- **The map gets only what it needs.** The PC pairs with a one-time code and gets its own token for the map; your `gh`
  token never leaves the PC. A key typed on the map is locked to this PC's lock (its fingerprint shows on this page and
  on the map, and the map's page refuses a changed one). A path, a new address, a repo that isn't the project's own,
  or a command-line agent sent from the map waits for **OK, use it** on this page.
- **The LiteLLM proxy gets a new random admin key each time it starts** (it was the fixed `sk-local` before).
- **It follows the project's rules.**
  - Commits use your GitHub noreply address, never your email.
  - The fleet never pushes to main, merges, or force-pushes.
  - It keeps to 3 open C++ PRs per person.
