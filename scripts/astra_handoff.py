"""Opt-in private Fleet handoff notes; no worker, claim, PR or exact controls."""
import argparse
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import struct
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lsc4fleet.matching import block_inputs, handoff_notes as n, handoff_remote as remote

IMAGE_BYTES = 19922944


def target(value):
    try:
        return n.address(re.sub(r"^0x", "", value, flags=re.I).upper())
    except n.HandoffError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def options(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(required=True, dest="action")
    cmd = sub.add_parser("enable", help="one explicit opt-in for this account, private repo, build, and scope")
    group = cmd.add_mutually_exclusive_group(required=True)
    group.add_argument("--all-tu8", action="store_true", help="allow selected, individually staged TU8 notes")
    group.add_argument("--address", action="append", type=target, help="limit consent to these functions (repeatable)")
    cmd.add_argument("--opt-in", action="store_true", help="confirm ongoing publication of notes you explicitly stage")
    sub.add_parser("disable", help="stop future network activity from this checkout; keep local queue")
    sub.add_parser("status", help="show local consent, queue and last successful check without network")
    cmd = sub.add_parser("stage", help="queue one authored structured note; never sends network requests")
    cmd.add_argument("--address", required=True, type=target)
    cmd.add_argument("--image", type=Path, default=os.environ.get("GTA4_IMAGE"), help="own local mapped TU8 image")
    cmd.add_argument("--status", required=True, choices=sorted(n.STATUS))
    cmd.add_argument("--phase", required=True, choices=sorted(n.STEPS))
    cmd.add_argument("--evidence", required=True, choices=sorted(n.EVIDENCE))
    cmd.add_argument("--summary", required=True)
    cmd.add_argument("--next", required=True)
    cmd.add_argument("--checkpoint", help="short label only; never a path")
    cmd.add_argument("--score-kind", choices=sorted(n.SCORE_KINDS))
    cmd.add_argument("--equal", type=int)
    cmd.add_argument("--words", type=int)
    for name in ("sync", "watch"):
        cmd = sub.add_parser(name, help="explicitly run the opted-in sync in this foreground terminal")
        cmd.add_argument("--address", action="append", type=target, default=[],
                         help="receive context for these targets (up to eight); the approved outbox is handled independently")
        if name == "watch":
            cmd.add_argument("--interval", type=int, default=90, help="seconds between checks, 30 to 600")
    cmd = sub.add_parser("context", help="read bounded, untrusted advisory data for an address")
    cmd.add_argument("--address", required=True, type=target)
    cmd.add_argument("--refresh", action="store_true", help="fetch under saved consent, without publishing pending notes")
    return ap.parse_args(argv)


def verify_image(path, address):
    n.need(path is not None, "Set GTA4_IMAGE or supply your own local mapped TU8 image")
    n.need(not str(path).startswith(("\\\\", "//")), "Supply the image from this machine, not a network path")
    p = Path(path).expanduser().resolve(strict=True)
    n.need(not str(p).startswith(("\\\\", "//")) and p.is_file() and p.stat().st_size == IMAGE_BYTES,
           "Wrong image; this feature supports only the confirmed local TU8 build")
    with p.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as image:
        n.need(hashlib.sha256(image).hexdigest() == n.IMAGE_SHA256, "Wrong image fingerprint; nothing was staged")
        try:
            block_inputs.image_function(image, n.IMAGE_BASE, int(address, 16))
        except (ValueError, struct.error) as e:
            raise n.HandoffError("Only addresses with a confirmed native TU8 function extent are supported") from e


def stage(store, args):
    consent = store.consent()
    n.need(n.in_scope(consent, args.address), "That function is outside the approved sharing scope")
    note = dict(build=n.BUILD, image=n.IMAGE_SHA256, address=args.address, status=args.status, phase=args.phase,
                evidence=args.evidence, summary=args.summary, next=args.next)
    if args.checkpoint is not None:
        note["checkpoint"] = args.checkpoint
    score = (args.score_kind, args.equal, args.words)
    if any(s is not None for s in score):
        n.need(all(s is not None for s in score), "A partial score needs --score-kind, --equal, and --words together")
        note["score"] = dict(zip(("kind", "equal", "words"), score))
    n.payload(note)
    verify_image(args.image, args.address)
    k, status = store.stage(note)
    return {"status": status, "localId": k, "networkUsed": False}


def display(obj):
    print(json.dumps(obj, indent=2), flush=True)


def main(argv=None):
    args = options(argv)
    store = n.Store(ROOT / "state" / "astra-handoff")
    try:
        if args.action == "status":
            display(store.status())
            return 0
        if args.action == "disable":
            store.disable()
            display({"enabled": False, "queue": "kept locally", "networkUsed": False})
            return 0
        if args.action == "stage":
            display(stage(store, args))
            return 0
        if args.action == "context" and not args.refresh:
            consent = store.consent()
            n.need(n.in_scope(consent, args.address), "That function is outside the approved sharing scope")
            display(store.for_address(args.address))
            return 0
        if args.action == "enable":
            n.need(args.opt_in, "Enable requires your explicit --opt-in; no network operation was started")
            scope = "all-tu8" if args.all_tu8 else "selected"
            addresses = sorted(set(args.address or ()))
            n.need(len(addresses) <= n.MAX_SCOPE, "Select up to eight addresses or use --all-tu8")
            coordinator = remote.Notes(remote.GitHub(), store, lambda: remote.checkout(ROOT))
            coordinator.enable(scope, addresses)
            display({"enabled": True, "scope": scope, "addresses": addresses, "watchStarted": False,
                     "notesPublished": False})
            return 0
        # Default/off exits before constructing the GitHub transport.
        consent = store.consent()
        wanted = [args.address] if args.action == "context" else list(dict.fromkeys(args.address))
        n.need(len(wanted) <= n.MAX_SCOPE and all(n.in_scope(consent, a) for a in wanted),
               "Use up to eight targets within the approved scope")
        if args.action == "watch":
            n.need(30 <= args.interval <= 600, "Watch interval must be between 30 and 600 seconds")
        coordinator = remote.Notes(remote.GitHub(), store, lambda: remote.checkout(ROOT))
        if args.action == "context":
            coordinator.run(wanted, upload=False)
            display(store.for_address(args.address))
            return 0
        if args.action == "sync":
            display(coordinator.run(wanted))
            return 0
        delay = args.interval
        prior = None
        print("Shared-notes watcher in this terminal. Ctrl+C stops it; disable revokes local consent.", flush=True)
        while True:
            try:
                result = coordinator.run(wanted)
                outcome = ("checked", result["head"], result["posted"], result["pending"], result["rejected"])
                if outcome != prior:
                    display(result)
                prior, delay = outcome, args.interval
            except n.Busy:
                if prior != "busy":
                    print("This checkout is already checking notes; watcher will retry locally.", flush=True)
                prior, delay = "busy", 5
            except (remote.ApiError, remote.Race) as e:
                if isinstance(e, remote.ApiError) and e.status not in (None, 429, 500, 502, 503, 504):
                    raise
                if prior != "retry":
                    print("Sync not confirmed. The queue is retained; the watcher will check again.", flush=True)
                    prior = "retry"
                delay = min(delay * 2, 900)
            time.sleep(delay)
    except n.Disabled as e:
        print(str(e), file=sys.stderr, flush=True)
        return 0
    except (n.HandoffError, OSError, ValueError, KeyError, TypeError, struct.error) as error:
        # Do not print errors derived from arbitrary files, paths or network data.
        print(str(error) if isinstance(error, n.HandoffError) else "Handoff operation refused; no unchecked data was used.",
              file=sys.stderr, flush=True)
        return 2
    except KeyboardInterrupt:
        print("Shared-notes watcher stopped. Pending work remains local.", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
