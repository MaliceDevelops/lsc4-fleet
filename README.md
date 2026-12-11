# LSC4 fleet

Your AI agents byte-match GTA IV functions for the C++ repo (`SuperSloppers/large-steal-car-4-cpp`) while you do
something else. Each agent claims a batch of rows with the Rust repo's `tools/nextbatch.py --cpp`, works through it, and
opens one PR per batch with one commit per matched row. Misses are released with the `gave up:` line JOIN.md asks for.
A local page shows each agent, a timeline of every batch, and your PRs.

It works with any model that has an API key (Muse, DeepSeek, OpenAI, Gemini, OpenRouter, Groq, xAI, Mistral, or anything
OpenAI-compatible), with Claude API keys and Amazon Bedrock through LiteLLM, and with your Claude or ChatGPT
subscription through the `claude` or `codex` CLI.

## What you need

- Windows 10 or 11, Python 3.12 or newer, Git, and the GitHub CLI signed in (`gh auth login`) with access to both repos.
- **Your own** XDK compiler (cl 14.00.6251): the C++ repo's `SETUP.md`.
- **Your own** TU8 `image.bin`, built from your own disc: the Rust repo's `JOIN.md`, "Build the TU8 image".
- **Your own** API keys or subscriptions. Nobody else's: every claim and PR is made as you.
- uv, only for Claude API keys or Bedrock (`winget install astral-sh.uv`).

## Start

1. Double-click `start.cmd`. It sets up Python's packages and opens the settings page, http://127.0.0.1:8787/settings.html.
2. Fill in your XDK folder and image, press **Set up repos**, then **Check setup** until every line says ok.
3. Add an agent, paste its key, press **Test**, then **Dry-run claim** to see what it would get.
4. Press **Start fleet**. The portal (http://127.0.0.1:8787) shows it working.

Easier still: open this folder in Claude Code or Codex and say "set this up for me". It reads
[SETUP-AGENT.md](SETUP-AGENT.md) and walks you through it.

## Safe by design

- Keys live in `keys.json` on your PC. The page never shows them again, and they go only to their own provider.
- `settings.json`, `keys.json` and `state/` are in `.gitignore`. Nothing of yours goes into this repo.
- The portal only answers this PC (127.0.0.1), and only its own pages can change settings.
- Commits use your GitHub noreply address. The fleet never pushes to main, never merges, never force-pushes, and keeps
  to 3 open C++ PRs per person.
