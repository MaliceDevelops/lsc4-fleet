# Astra Fleet: start here

Astra Fleet is a **local, read-only dashboard for workers that explicitly send reports**. It shows what each worker last reported, what has passed verification, and how that differs from what is already on GitHub. Opening this monitor does not start a matching worker, claim a function, or open a PR.

## Open, reopen, and stop the monitor

Already using Fleet? Open **Agents** from the normal Fleet startup links and look for the Astra section. For just the monitor on Windows, run these from the Fleet checkout after the normal Python setup and portal asset build:

~~~powershell
.\.venv\Scripts\python.exe -I -B scripts/astra_portal.py --open
~~~

The standalone monitor binds only to **127.0.0.1:8788**. Use that same command to reopen the authenticated page. The printed address alone is not the authenticated browser link. Keep the generated browser pass private. If the port belongs to another program, choose a free port with **--port**. Do not expose the port to another device. Stop a foreground listener with **Ctrl+C** in its own terminal; stopping the standalone monitor does not stop your workers or the upstream watcher.

If the page says the scripts are missing or out of date, rebuild the portal assets in this checkout:

~~~powershell
npm --prefix portal-src ci
npm --prefix portal-src run build
~~~

For terminal-only monitoring, run **.\.venv\Scripts\python.exe -I -B scripts/astra.py --watch**. Omit **--watch** for a one-time view. You can also use the equivalent **python** command if you already have Fleet's Python environment active.

## Read the dashboard

| What you see | What it means |
| --- | --- |
| **Checked** and **Snapshot** | Checked is the last successful upstream check. Snapshot is when the displayed revisions were read and reconciled. An unchanged check can move Checked without moving Snapshot. A failed check keeps the last good snapshot. No snapshot means unavailable, not zero. |
| **Size chart** | The existing Fleet size ranges show indexed code and exact upstream matches. **Left** excludes SDK and linker rows. It does not say what you may claim: another worker can hold an unmatched function. |
| **Worker cards** | Each worker uses one stable ID. Opening another tab or polling the page does not create a new worker. Cards and the roster describe the latest accepted report, not a live process list. |
| **Worker legend** | Running is reported progress; Parked is a saved pause; Waiting is blocked; Done means the assignment ended; Idle means no current assignment. None of those alone means the function is exact. **Stale** means there has been no fresh report for at least five minutes. |
| **Phase and Notes** | Reading, Writing, Compiling, Comparing, Verifying, Exact, and Paused show the last reported step. Open **Notes** to see the scope, evidence, checklist, and next test. An authored note does not make a worker active, fill in a missing phase, or verify the code. |
| **Exact hit time** | **Verified** uses a supplied completed-audit time. **Logged** uses the report time when there is no audit timestamp. Absolute times are shown locally; relative ages are based on those times. Reposting the same match does not make it new. |
| **Local queue and PRs** | The local queue is eligible, strictly verified work ready to publish, not everything that compiled. PR badges come from separately recorded states. A draft or open PR is not merged. The upstream totals count matches on main, not the queue or all local hits. Do not add the overlapping figures. |

The monitor refreshes its view but does not manufacture heartbeats, query GitHub itself, or infer that a worker stopped. A clipped history is a recent window, not an all-time total. See [the field and reporting reference](../ASTRA.md) for exact status values, input limits, and safe reporter examples.

### Refresh upstream progress

Run the separate read-only updater from the Fleet checkout using your existing **gh** sign-in. A single check runs without **--watch**; stop a foreground watcher with **Ctrl+C**.

~~~powershell
.\.venv\Scripts\python.exe -I -B scripts/astra_upstream.py --watch --interval 90
~~~

The updater reads the C++ and Rust main revisions and rebuilds the snapshot only when a revision changed. It does not claim work, push, stage, merge, or control matching jobs. Use one watcher per checkout. The page does not need the watcher just to show local reports.

## Optional: share handoff notes

Use [shared handoffs](SHARED_HANDOFFS.md) to exchange short, sanitized checkpoints through the private Fleet repository. Each person uses their own GitHub login and opts in separately. Reading a handoff does not change a match or schedule any work. Give a new agent the [first-start prompt and rules](AGENTS.md).

## Match a large function without guessing

1. Start with the [structure worksheet](STRUCTURE-WORKSHEET.md). Pin the exact TU8 original, boundary, compiler settings, and best prior candidate before changing source.
2. Write down **Map**, **Input**, and **Rebuild** first: known branches and calls, real fields and argument slots, then readable typed C++ that compiles. Keep a separate checkpoint.
3. **Compare** one meaningful change at a time. [Block diff](../BLOCK_DIFF.md) is an opt-in preview for retained original words and a rebound candidate. From Fleet, run **python -I -B scripts/harness.py --block-diff path/to/manifest.json**; add **--at** for one original block, or **--format json** for a local report. Its optional cache stores diagnostic reports by full input hashes, never compiler output. A shifted call can keep every setup instruction intact and still encode different branch bytes. An unpaired block is not proof that code is missing.
4. Use [verified helper facts](../VERIFIED_HELPERS.md) for known argument registers, stack slots, record layouts, and boundaries. Fleet automatically includes bounded facts relevant to reachable native calls on the verified TU8 image. Direct agents can use **python -I -B scripts/helper_notes.py --cpp path/to/cpp-worktree --target ADDRESS** with **GTA4_IMAGE** set or **--image** supplied. Facts come from checked native evidence plus accepted sources; stale, conflicting, or unrelated entries are withheld. They are not code snippets or proof the caller matches.
5. **Verify** before counting a match. The stock matcher must report whole-function EXACT. Independently check the true original extent and every word at its native position after resolving all call and data relocations. Report the stock positional word count and independently rebound word count separately. Opcode order, a matched block, equal length, or a high score does not pass the gate. Keep claims and PR eligibility separate.

These tools are scoped to the Xbox 360 GTA IV TU8 matching setup and verified local inputs, not every GTA IV build. Use the project's established XDK compiler and the retained COFF verifier/listing. Do not run old **dumpbin.exe** or **link.exe** for this workflow. Do not check in game images, XDK artifacts, object files, dumps, cached reports, credentials, local state, or notes copied from private chats.

## Copyable prompts

Each prompt is self-contained. Replace its placeholders before reuse.

| Job | Prompt |
| --- | --- |
| Build or update a monitor | [Local dashboard](prompts/01-dashboard.md) |
| Present coverage and exact-hit history | [Sizes and hit times](prompts/02-sizes-and-times.md) |
| Make ongoing work understandable | [Phases and structure notes](prompts/03-phases-and-notes.md) |
| Keep the main-branch snapshot current | [Verified refresh](prompts/04-verified-refresh.md) |
| Advance one large decompilation | [Large-function workflow](prompts/05-large-function.md) |
| Compare saved outputs | [Block diff](prompts/06-block-diff.md) |
| Capture reusable facts | [Verified helper facts](prompts/07-helper-facts.md) |
