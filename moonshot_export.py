"""Run from the fleet root with Python 3.9+. Offline, standard library only."""
import collections
import csv
import json
import math
import pathlib
import re
import secrets
import zipfile

root = pathlib.Path.cwd()
state = root / "state"
numbers = set("""round eq tot best runs replies rust_chars seed_probes seed_resets start_aligned
cached repeated sibling_probes pass_no input_tokens listing_count builds compiles start closest
code secs exact compact_trial compact flat_trial flat_stopped seed_trial seed_eligible reset
had_warning had_hint had_pivot""".split())
choices = {
    "what": set("""start compile repeat empty format banned done error stack_start stack_result
stack_busy stack_far stack_skip cpu_preflight_result sibling_probe ask reply failed hold line stall deep_effort""".split()),
    "effort": set("minimal low medium high max xhigh".split()),
    "harness_profile": set("standard standard-rust frontier frontier-rust extended extended-rust combined-beta".split()),
    "flags": {"/O1", "/O2"},
    "status": {"EXACT", "no", "far"},
}
def numeric(v):
    return type(v) in (int, float, bool) and abs(v) < 10**15 and math.isfinite(v)

def rows(path):
    with path.open("rb") as stream:
        limit = path.stat().st_size
        while stream.tell() < limit:
            line = stream.readline()
            if not line.endswith(b"\n"):
                yield None
                break
            try:
                r = json.loads(line)
            except (ValueError, UnicodeError, RecursionError):
                r = None
            if (isinstance(r, dict) and numeric(r.get("t")) and
                    re.fullmatch("[0-9a-fA-F]{8}", str(r.get("addr"))) and
                    str(r.get("what")) in choices["what"]):
                yield r
            else:
                yield None

def clean(r, origin, sizes):
    out = {k: v for k, v in r.items() if k in numbers and numeric(v)}
    for k, allowed in choices.items():
        if isinstance(r.get(k), str) and r[k] in allowed:
            out[k] = r[k]
    for k in ("tok", "pass_replies"):
        v = r.get(k)
        if isinstance(v, list) and len(v) <= 32 and all(numeric(i) for i in v):
            out[k] = v
    if re.fullmatch("[0-9a-f]{12}", str(r.get("listing_id"))):
        out["listing_id"] = str(r["listing_id"])
    addr = str(r["addr"]).upper()
    out.update(addr=addr, elapsed=round(r["t"] - origin, 2))
    if addr in sizes:
        out["size"] = sizes[addr]
    return out

def main():
    files = sorted(p for p in state.glob("*/harness/*.jsonl")
                   if p.name in ("events.jsonl", "calls.jsonl") and p.is_file()
                   and p.resolve().is_relative_to(state.resolve()))
    if not files:
        raise SystemExit("No logs found. Run from the fleet root.")
    sizes = {}
    targets = state / "cpp" / "targets.csv"
    if targets.is_file():
        with targets.open(encoding="utf-8-sig", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                if (row.get("size") or "").isdigit():
                    sizes[row["address"].upper()] = int(row["size"])
    for path in state.glob("fleet-state-*.json"):
        try:
            snapshot = json.loads(path.read_bytes())
            for batches in snapshot.values():
                if not isinstance(batches, list):
                    continue
                for batch in batches:
                    if not isinstance(batch, dict):
                        continue
                    for row in batch.get("rows", []):
                        if (isinstance(row, list) and len(row) >= 3
                                and re.fullmatch("[0-9A-Fa-f]{8}", str(row[1]))
                                and re.fullmatch("[0-9]{1,8}", str(row[2]))):
                            sizes[str(row[1]).upper()] = int(row[2])
        except (ValueError, OSError, AttributeError, TypeError):
            continue
    origin = min((r["t"] for p in files for r in rows(p) if r), default=None)
    if origin is None:
        raise SystemExit("No valid events.")
    workers = {}
    summary = {}
    output = root / ("moonshot-" + secrets.token_hex(5) + ".zip")
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED) as archive:
        for p in files:
            worker = p.parent.parent.name
            if worker not in workers:
                workers[worker] = "w%02d" % (len(workers)+1)
                print(worker, "->", workers[worker], "(local mapping only)")
            name = workers[worker] + "/" + p.name
            counts = collections.Counter()
            with archive.open(name, "w", force_zip64=True) as f:
                for r in rows(p):
                    if r is None:
                        counts["skipped"] += 1
                        continue
                    data = clean(r, origin, sizes)
                    counts["rows"] += 1
                    counts["sized"] += int("size" in data)
                    f.write((json.dumps(data, separators=(",", ":"), allow_nan=False)+"\n").encode())
            summary[name] = dict(counts)
        archive.writestr("manifest.json", json.dumps(summary, indent=2))
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() or set(archive.namelist()) != set(summary) | {"manifest.json"}:
            raise RuntimeError("Archive verification failed")
        for name, counts in summary.items():
            with archive.open(name) as f:
                if sum(1 for line in f if json.loads(line)) != counts.get("rows", 0):
                    raise RuntimeError("Row count mismatch")
    print(output.name, summary)

if __name__ == "__main__":
    main()
