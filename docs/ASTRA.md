# Astra and Codex worker reports

New to this monitor? Start with the [Astra Fleet beginner guide](astra/README.md).

The **Agents** page includes a read-only panel for external workers that explicitly report milestones.
These reports are not Fleet-managed jobs. Start, pause and finish controls never operate on them.
No background job, API key, remote reporter, process discovery, Codex chat or transcript is needed.

## Use it on this PC

From the Fleet checkout with the normal portal assets already built:

```powershell
.\.venv\Scripts\python.exe -I -B scripts/astra_portal.py --open
```

This starts or reopens the standalone monitor on **127.0.0.1:8788** using Fleet's normal per-port
authentication. Reuse the command if another browser does not have the pass. Use `--port 8790`
if the default port is in use by another program. The standalone listener serves the monitor,
its static assets and authenticated local reports; it has no settings, job or write routes.
It does not run the portal's collectors. Ctrl+C stops a foreground listener.
To rebuild changed TypeScript with Fleet's existing dependencies, run `npm --prefix portal-src run build`.

To see status without a browser:

```powershell
.\.venv\Scripts\python.exe -I -B scripts/astra.py --watch
```

Omit `--watch` for a one-off status check or use `--json` for structured output. The watch and
standalone page refresh every five seconds. A successful poll means **the page is connected**,
not that the workers are running. A report at least five minutes old is marked **Stale** and
does not count as active. Only new reports change worker status. Timestamps are local to the viewer.

## Report a milestone

Each worker uses one stable short ID and appends only to its own file in `state/astra/`.
This is an example of the command shape, not a result to publish:

```powershell
.\.venv\Scripts\python.exe -I -B scripts/astra.py <worker> --status running --target <8-hex-address> --equal <words-matched> --mine <words-emitted> --words <target-words> --variant <label> --activity "Checking branch layout"
```

- Status: `running`, `parked`, `blocked`, `done` or `idle`. Omit target and counts for a non-matching task.
- Keep labels short and descriptive. No source, paths, commands, credentials or chat content.
- Only after the official matcher **and** independent relocation verification pass, include
  `--exact --relocs --audit <audit-log-basename>` alongside all three equal positive counts.
  A full score alone is **Audit pending**. The monitor displays the worker's attestation;
  it does not open audit logs, recompile the target, or authorize staging or publication.
  With an actual completed audit time, include `--verified-at <UTC Unix seconds>`. Otherwise the
  dashboard says **Logged**, not Verified at a guessed time. The timestamp is local in the UI.
  The CLI keeps a write-once record of the first exact in the ignored `state/astra-exact/` folder.
  Current worker updates and duplicate reports do not give an older result a newer age.
- The target history counts a verified address once across workers, even if a worker switches targets.
  A worker's current card can show a newer non-exact candidate while an older verified result remains
  in history. `verifiedBytes` is four times the verified word count, not a fuzzy similarity score.

For non-CLI reporters, write one newline-terminated UTF-8 JSON object per event to
`state/astra/<worker>.jsonl`: `worker`, `status`, `at` (Unix seconds); optional `activity`,
`target` (aligned 8-digit hexadecimal address starting with 8, no 0x), `variant`, `equal`, `mine`,
`words`, `exact` and `relocs` (booleans), `audit` (basename only) and optional `verifiedAt` (actual audit time, UTC Unix seconds). Worker IDs start with a
letter or digit and use ASCII letters, digits, underscores or hyphens, up to 48 characters.
Unknown fields do not reach the UI. Partial, malformed or oversize lines and linked files are skipped.

## Project snapshots, local staging and pull requests

Only append confirmed milestones to the separate **local** `state/astra-project.jsonl` file. This
file is ignored by Git, like the worker files. Each record has `kind`, `at` (Unix seconds of the
observation), `count` (functions) and `bytes` (integer, divisible by four). Additional fields:

- `project`: `head` and `index` (full lowercase C++ main and Rust function-index commit hashes),
  `total` and `totalBytes`. Use Fleet's `standing.by_size` on the indexed functions and exact
  main address set using the same exclusions as Fleet. Optional `bands` comes from
  `lsc4fleet.portal.astra_sizes.bands(index_csv, exact_addresses, sdk_addresses)`: the ten original
  Fleet bands followed by an unknown-size band only if needed. Counts and bytes must reconcile with
  the supplied snapshot. The chart's **Left** excludes SDK/linker rows but does not mean claimable.
  Optional `raw` is the unfiltered count.
  Optional `userCount`, `userBytes` and `unsized` are the user's confirmed main matches,
  known bytes and number of matches without indexed sizes. Include all three or omit them.
- `queue`: `goal` (typically 20). Count distinct, strictly audited, **eligible** staged addresses
  only. Exclude held work, prior pushes, candidates and addresses already on main. Append a new
  queue snapshot when work is published; the monitor never infers publication from a worker.
- `pr`: positive `number` and confirmed `state`: `draft`, `opened`, `merged` or `closed`.
  The link is derived from the fixed LSC4Team C++ repository and number, never from a supplied URL.

Newest timestamp wins for each snapshot and PR. The monitor itself makes **no GitHub requests**.
For an automatic upstream snapshot, run the separate read-only updater from this checkout:

```powershell
.\.venv\Scripts\python.exe -I -B scripts/astra_upstream.py --watch --interval 90
```

It uses the existing `gh` sign-in. It reads the C++ and Rust main refs, then waits 90 seconds after
each check. Only a changed revision triggers CSV reads, pinned to the checked commits. C++ matches
and SDK rows are checked against the original Fleet size bands using the pinned Rust index; no
checkout, branch, claim, PR, online collector, or matching job is changed. One updater can run per
checkout. Omit `--watch` for one check when the watcher is stopped. Ctrl+C stops a foreground watcher;
the updater is not installed as a service and does not start with Windows.

The project snapshot time reflects when those exact revisions were read and reconciled. A
successful unchanged check updates only the check time. A failed check keeps the previous snapshot
and last successful check, and schedules retries with increasing delay. If the optional local clone
and GitHub login are supplied via `--local-cpp` and `--author`, the author stats use that exact commit
only when present locally; otherwise any previous figures are labeled with their older revision.
Remaining is the indexed total minus main matches from the same snapshot. It includes indexed
SDK/linker entries and is not the number of claimable functions. The local eligible queue is separate.
A missing snapshot is unavailable, not zero. Worker exacts, staging counts, and upstream totals
overlap: never add them. The local feed is separate from the shared worker view and map payload.

The reader bounds work to 64 directory entries and the last 128 KiB / 512 complete lines per file,
4 KiB per line. It reads at most 512 retained exact records and shows up to 32 recent exacts,
64 distinct milestones, 256 targets and 32 PRs. A clipped
history is a recent window, not a durable all-time total; the monitor never deletes the source rows.

## Check the monitor

```powershell
.\.venv\Scripts\python.exe -I -B tests/test_astra.py
node --test tests/astra-view.mjs
```

The Python tests use temporary feeds and authenticated, ephemeral loopback servers.
The JS tests exercise the shared renderer after the TypeScript build.

## Structure notes

Refresh the monitor once to load the shared **What’s happening** drawer. Open **Notes** on a
worker card to jump to its function. The largest documented checkpoint is kept within reach,
including when no worker is assigned to it. Live work and stale reports follow the worker feed;
authored notes cannot claim a worker is active or make a target exact. Times distinguish the
written note from the worker report. The final check comes only from an independently audited
worker result.

This is an illustrative note, not a live result. Authorized local contributors can append a short note in UTF-8 to the ignored
`state/astra-structure.jsonl` file, or use the validated CLI:

```powershell
$note = @{
    v = 1
    at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    target = '82001000'
    status = 'handoff'
    label = 'Example function'
    steps = @{map='checked'; input='checked'; rebuild='working'; compare='working'; verify='unchecked'}
    next = 'Check one shared input before rebuilding the next block.'
    evidence = 'Mapped the dispatch table and direct call destinations.'
    score = @{equal=75; words=100; kind='rebound'}
}
.\.venv\Scripts\python.exe -I -B scripts/astra.py --structure-note ($note | ConvertTo-Json -Compress -Depth 4)
```

Use an aligned, eight-digit uppercase address beginning with 8; `status` is `active`,
`parked` or `handoff`. The five step keys are required; each is `checked`, `working` or
`unchecked`. Leave `verify` unchecked or working in an authored note. The optional partial
`score` has nonnegative integer `equal < words` and `kind` of `positional` or `rebound`.
Use short plain-language descriptions: `label` at most 56 characters; `next` and optional
`evidence` at most 160 each. No markup, paths, commands, keys, source, binary dumps or
transcripts. The reader uses the newest valid note for each address and exposes at most 32
targets from the same bounded history window as other local feeds. Notes and worker cards do
not change staging, the exact ledger, claims, upstream results or PRs.


### Worker states and phases

The **Worker legend** above the fixed roster explains Running, Parked, Waiting, Done, and Idle.
**Stale** is a second badge on a report at least five minutes old. It means there has not been a
fresh report, not that the worker stopped. A worker marked Done may still be short of a match.

Workers may add a phase when they actually change steps or reach a milestone:

```powershell
.\.venv\Scripts\python.exe -I -B scripts/astra.py <worker> --status running --target <address> --phase comparing --activity "Compared contact branches"
```

The optional JSONL field `phase` accepts only these tokens:

- `reading`: reading the original code and layout.
- `writing`: writing C++.
- `compiling`: compiling the candidate.
- `comparing`: comparing blocks.
- `verifying`: checking bytes and linker addresses.
- `exact`: exact confirmed. Only valid on the same full-score event that passes the existing
  `--exact --relocs --audit` gate; phase never changes acceptance or exact counts.
- `paused`: the current task phase is paused. Set `--status parked` only for a real saved checkpoint.

The phase describes the last reported step, not what a process is assumed to be doing now.
Older reports with no phase and reports with an invalid phase keep their normal status and
show **Activity not reported** in the phase row. Free-text activity is still shown separately;
it is never used to infer a phase. Do not emit artificial activity or timestamps.
