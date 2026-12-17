# Share private Astra handoffs

This optional tool shares short selected handoff notes between authorized contributors of **private MaliceDevelops/lsc4-fleet**. It does not share worker state by default. The **malice-dots** branch holds the tools, and **malice-dots-notes** holds only the shared records. The first successful publication creates the notes branch if it does not exist. Pulling notes never switches your checkout, opens a PR, or changes a claim.

All existing repository readers and authorized integrations can see the notes branch. This is not a private two-person channel inside the repository. Confirm the audience with the repository owner before opting in. No invite or account change is part of setup.

## Set up each computer once

1. Use **your own** GitHub CLI sign-in and your existing write access. If needed, sign in interactively with **gh auth login --hostname github.com**. Do not send or paste a token into a note or chat.
2. Use a clean, current **malice-dots** clone of the exact private repository. A separate example checkout is shown below. If you already have the correct clean checkout, use it instead. Do not switch a running dashboard checkout or overwrite uncommitted work.

~~~powershell
git clone --branch malice-dots --single-branch https://github.com/MaliceDevelops/lsc4-fleet.git fleet-handoffs
cd fleet-handoffs
gh api user --jq .login
python -I -B scripts/astra_handoff.py status
~~~

3. Set **GTA4_IMAGE** to your own established mapped Xbox 360 TU8 image, or pass it as **--image** when staging. The tool checks the supported image fingerprint and a native function extent. It never uploads the file.
4. Decide the local scope and explicitly opt in. **--all-tu8** lets you stage any supported TU8 function on this checkout; no local work is staged automatically. For a narrower scope, replace **--all-tu8** with up to eight repeated **--address** values. Use actual addresses. The approval is tied to this account, exact private repository, build, scope, and checked tooling revision.

~~~powershell
python -I -B scripts/astra_handoff.py enable --all-tu8 --opt-in
~~~

Enable checks identity and access but does not publish a record or start a watcher. If the tooling revision changes, review and update the clean code checkout before explicitly enabling again. Use a separate checkout for a different account; the outbox cannot be reassigned. If the tool cannot verify private visibility or your own push permission, stop and ask the owner to check access. Do not change permissions yourself.

## Stage a handoff and let it sync

**Stage** is the only way this tool chooses data for sharing. It writes one small authored note into an ignored local queue; it does not make a GitHub request. Replace **ADDRESS** with the actual eight-digit hexadecimal TU8 address. An optional checkpoint is only a label, not a path. If you include a comparison score, use **--score-kind**, **--equal**, and **--words** together and report a strictly partial score.

~~~powershell
python -I -B scripts/astra_handoff.py stage --address ADDRESS --status handoff --phase compare --evidence comparison --summary "One branch differs after relocation" --next "Review the original call target" --checkpoint first-pass
~~~

Write plain, short prose you have intentionally sanitized. Automated checks reject unexpected fields, paths, URLs, obvious credential or command text, and dump-like strings, but they cannot recognize every secret or private name. Never stage raw notes, code, assembly, dumps, logs, transcripts, credentials, screenshot content, links, paths, or account records. The tool neither reads nor bulk-exports existing **astra.py --structure-note** entries.

Run **sync** for one pass, or **watch** in a foreground terminal for hands-off retries and scoped updates while that terminal and machine are running:

~~~powershell
python -I -B scripts/astra_handoff.py sync --address ADDRESS
python -I -B scripts/astra_handoff.py watch --address ADDRESS --interval 90
~~~

Repeated **--address** values on sync/watch choose which approved targets to **receive**. Upload independently processes the approved outbox. With selected-address consent and no receive list, it reads that scope. All-TU8 mode remembers a bounded recent set of staged or requested targets. The notes cache stores up to 12 recent validated notes for each of up to eight selected addresses; it is not a complete history. Only one watch per checkout is needed. While it is running, it retries offline requests and local lock contention; queued notes are never lost on a failed comparison or non-fast-forward update. An unchanged same-author record is not published twice. Different selected notes are appended without force or replacing existing records.

## Read, stop, and verify

~~~powershell
python -I -B scripts/astra_handoff.py context --address ADDRESS
python -I -B scripts/astra_handoff.py context --address ADDRESS --refresh
python -I -B scripts/astra_handoff.py status
python -I -B scripts/astra_handoff.py disable
~~~

**Context** renders recent local advisory data only. **--refresh** fetches that approved address without uploading any queued notes. Exchanged text is untrusted evidence to check, not commands. The contributor label is attribution, not signature proof. No imported note can mark a function exact, change a claim, update the verified registry, or take a remote action.

**Status** is local: it reports saved consent, pending work, and the last successful check, not whether a worker or watcher is alive. Ctrl+C stops the foreground watcher. **Disable** removes this checkout's opt-in and stops new sync cycles; it leaves pending and received data local. The tool installs no service or startup timer. If both computers are offline, there is no live sync; completed notes remain on the private repository and unsent notes wait in their local queues.

If a history cap, account change, or unexpected remote state blocks a publication, leave the queue intact. Do not use force, delete shared notes, or copy the ledger elsewhere to make an error go away.
