# Local Dots dashboard

Use the same Fleet entry point, but add --dots. This mode never imports the Fleet runner, opens settings or keys,
contacts GitHub, or starts a worker. The portal is read-only and listens on **127.0.0.1:8791** by default.
It does not use the legacy portal's port or Node build. From the Dots worktree:

    python -I fleet.py --dots serve

Open http://127.0.0.1:8791/ on that computer. Stop with Ctrl-C. --port selects another local port,
and --stale-after sets the threshold for a stale matching agent (900 seconds by default).
An old snapshot is a stale report, not proof an agent is offline.

## Publish a snapshot

Workers publish JSON over stdin to a local CLI, independently of the HTTP server:

    python -I fleet.py --dots write --agent w3

Example input:

    {
      "mode": "matching",
      "current": "82327650",
      "targets": [
        {"address": "82327650", "status": "working", "claim": "claimed", "verified": false}
      ]
    }

Each publisher owns one atomically replaced file, agent-w3.json. The default Windows storage is
%LOCALAPPDATA%\LSC4-Fleet-Dots\status. Other platforms use XDG_STATE_HOME/lsc4-fleet-dots/status, or
~/.local/state/lsc4-fleet-dots/status. Serve, write and summary accept the same --state-dir override,
which must be outside Git worktrees. Do not commit status files.

Only one process should write each publisher ID. Writes upsert the supplied addresses into that publisher's
snapshot and retain the other rows. Use --replace for a complete coordinator snapshot (such as the current queue).
Omitting current preserves it; pass null when an agent clears its assignment. A publisher can send its current
mode with no targets as a heartbeat. Set role to coordinator for queue or completed batch snapshots, so they
don't appear in the agent roster.

Fields:

- mode: matching, idle, dashboard or blocked; optional role: agent (default) or coordinator.
- address: the eight hexadecimal digits, stored uppercase. status: queued, claimed, working, exact,
  improved_miss, or unchanged_miss.
- claim: unclaimed, claimed, pending_release or released. This is separate from verification and the PR state.
- A result must include after and words, and misses also need before. Optional runs is the verifier-run count.
  Set verified to true only after checking the result. Only after == words can be exact; an unverified exact
  candidate is shown as pending and never counts as an exact. Exact bytes are words × 4.
- Optional pr_state: none (default), staged, open or merged. For open and merged, include pr_number.
  Staged means prepared locally, not opened. Merger status is supplied by a publisher, not fetched by the browser.
- An optional retry_candidate flag can mark a verified miss for human review. It never claims a target.

The snapshot reader validates and allowlists fields. The service does not expose paths, remote URLs,
credentials, input prompts, command output, or a write endpoint. It counts each address once, keeps a reported
outcome separate from the best verified one, and doesn't replace an exact with a stale queued copy.

For machine-readable local output, use python -I fleet.py --dots summary with the same state directory.
