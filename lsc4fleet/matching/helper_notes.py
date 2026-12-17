"""Read-only, evidence-gated snapshot of relevant verified TU8 helper facts."""
import argparse
import csv
from collections import Counter
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

from lsc4fleet.matching import block_inputs

DEFAULT_REGISTRY = Path(__file__).with_name("tu8_helper_registry.json")
TITLE = "gta4-xbox360-tu8"
ABI = "xenon-ppc32be-xdk14"
IMAGE_BASE = 0x82000000
MAX_REGISTRY_BYTES = 32768
MAX_RECORDS = 32
MAX_FACTS = 16
MAX_HINTS = 4
MAX_PACKET = 2600
ADDRESS = re.compile(r"[89][0-9A-F]{7}\Z")
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
REGISTER = re.compile(r"(r(?:[3-9]|10)|f(?:[1-9]|1[0-3])|v(?:[1-9]|1[0-2]))\Z")

# All prose visible to the model is supplied by this code, never by the registry.
TYPE_TEXT = {
    "i32": ("32-bit integer", 4), "u8": ("byte", 1), "f32": ("float", 4),
    "bool8": ("byte flag", 1), "v128": ("16-byte vector", 16),
    "ptr-opaque": ("pointer", 4), "ptr-i8": ("signed-byte pointer", 4),
    "ptr-i32": ("32-bit integer pointer", 4), "ptr-f32": ("float pointer", 4),
    "ptr-v128": ("16-byte vector pointer", 4),
}
ROLE_TEXT = {
    "source": "source", "destination": "destination", "cursor": "cursor result",
    "record": "record", "float-field": "scalar field", "index-array": "index array",
    "word-field": "word", "byte-field": "byte field", "forwarded-pointer": "forwarded pointer",
    "splat-input": "splat input", "splat-input-x": "first splat input",
    "splat-input-y": "second splat input", "splat-input-z": "third splat input",
    "result": "result", "fraction": "fraction", "face": "face index",
    "half-extents": "half extents", "radius": "radius", "segment-start": "segment start",
    "segment-end": "segment end", "segment-delta": "segment delta", "kind-output": "kind output",
    "index-output": "index output", "swept": "swept flag", "depth": "depth",
    "vector-input": "vector input", "flag": "flag", "vector-field": "vector field",
    "fill-value": "fill value", "counter-link": "counter link", "size": "size",
    "count": "count", "write-cursor": "write cursor",
}
METHODS = {"pdata": "native .pdata extent", "indexed-leaf-return": "indexed leaf, native return boundary"}
QUALITIES = {
    "matched-callee-native-call": "accepted callee with native call evidence",
    "matched-callers-native-slots": "native ABI corroborated by exact callers; the callee is not claimed exact",
}
DATA_FAILURES = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, struct.error)


class NoteError(ValueError):
    """Malformed or unverified advisory metadata."""


def only(obj, keys):
    if type(obj) is not dict or set(obj) != set(keys.split()):
        raise NoteError("Unexpected registry fields")


def list_of(value, cap, minimum=0):
    if type(value) is not list or not minimum <= len(value) <= cap:
        raise NoteError("Invalid registry list size")
    return value


def token(pattern, value):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise NoteError("Invalid address, register or digest")
    return value


def number(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise NoteError("Invalid number in helper registry")
    return value


def member(key, keys):
    if not isinstance(key, str) or key not in keys:
        raise NoteError("Unrecognized registry token")
    return key


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise NoteError("Duplicate JSON object fields")
        result[key] = value
    return result


def parse_record(raw):
    only(raw, "address extent quality sources calls facts")
    address = token(ADDRESS, raw["address"])
    if int(address, 16) % 4:
        raise NoteError("Unaligned target")
    extent = raw["extent"]
    only(extent, "bytes method body_sha256")
    if number(extent["bytes"], 4, 32768) % 4:
        raise NoteError("Unaligned extent")
    member(extent["method"], METHODS)
    token(HEX64, extent["body_sha256"])
    quality = member(raw["quality"], QUALITIES)
    sources = set()
    for item in list_of(raw["sources"], 4, 1):
        only(item, "address revision source_sha256 row_sha256")
        a = token(ADDRESS, item["address"])
        if a in sources:
            raise NoteError("Duplicate witness source")
        sources.add(a)
        token(HEX40, item["revision"])
        token(HEX64, item["source_sha256"])
        token(HEX64, item["row_sha256"])
    calls, callers = set(), set()
    for item in list_of(raw["calls"], 8, 1):
        source, pc = list_of(item, 2, 2)
        a, p = token(ADDRESS, source), token(ADDRESS, pc)
        if a == address or int(a, 16) % 4 or int(p, 16) % 4 or p in calls:
            raise NoteError("Invalid or repeated call witness")
        calls.add(p)
        callers.add(a)
    if ((quality == "matched-callee-native-call" and sources != {address}) or
            (quality == "matched-callers-native-slots" and
             (address in sources or len(sources) < 2 or not sources <= callers))):
        raise NoteError("Evidence does not support the claimed quality")
    places, fields = set(), {}
    for fact in list_of(raw["facts"], MAX_FACTS, 1):
        kind = fact["kind"]
        if kind in ("argument", "result"):
            only(fact, "kind location type role")
            place = token(REGISTER, fact["location"])
        elif kind in ("incoming-home", "field"):
            only(fact, "kind offset type role")
            place = number(fact["offset"], 0, 0x20000)
        elif kind == "array":
            only(fact, "kind offset type count stride role")
            place = number(fact["offset"], 0, 0x20000)
            count = number(fact["count"], 1, 4096)
            stride = number(fact["stride"], 1, 64)
        else:
            raise NoteError("Unsupported helper fact")
        member(fact["type"], TYPE_TEXT)
        member(fact["role"], ROLE_TEXT)
        width = TYPE_TEXT[fact["type"]][1]
        if (kind, place) in places:
            raise NoteError("Conflicting facts at one location")
        places.add((kind, place))
        if kind in ("incoming-home", "field", "array"):
            if place % width:
                raise NoteError("Fact has an inconsistent alignment")
            if kind == "array":
                if stride < width or stride % width:
                    raise NoteError("Unsupported array stride")
                width += (count - 1) * stride
            group = fields.setdefault("home" if kind == "incoming-home" else "record", [])
            if any(place < high and place + width > low for low, high in group):
                raise NoteError("Overlapping layout facts")
            group.append((place, place + width))
        elif ((place.startswith("f") and fact["type"] != "f32") or
              (place.startswith("v") and fact["type"] != "v128") or
              (place.startswith("r") and fact["type"] in ("f32", "v128"))):
            raise NoteError("Fact has an inconsistent register class")
    return raw


def load_registry(path):
    # Read at most a registry-sized chunk; this is not a source or comments loader.
    with Path(path).open("rb") as f:
        raw = f.read(MAX_REGISTRY_BYTES + 1)
    if len(raw) > MAX_REGISTRY_BYTES:
        raise NoteError("Oversized registry")
    doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
    only(doc, "schema title abi image_sha256 index_revision records")
    if (type(doc["schema"]) is not int or doc["schema"] != 1 or doc["title"] != TITLE or doc["abi"] != ABI):
        raise NoteError("Registry title, schema or ABI mismatch")
    token(HEX64, doc["image_sha256"])
    token(HEX40, doc["index_revision"])
    accepted, rejected = {}, {}
    raw_records = list_of(doc["records"], MAX_RECORDS)
    addresses = Counter(r.get("address") for r in raw_records if isinstance(r, dict)
                        and isinstance(r.get("address"), str) and ADDRESS.fullmatch(r["address"]))
    for r in raw_records:
        a = r.get("address") if isinstance(r, dict) else None
        if not isinstance(a, str) or not ADDRESS.fullmatch(a):
            continue
        if addresses[a] > 1:
            rejected[a] = "conflicting registry records"
            continue
        try:
            accepted[a] = parse_record(r)
        except DATA_FAILURES:
            rejected[a] = "invalid or conflicting facts"
    return doc, accepted, rejected


def pbody(image, va, code=None):
    if code is None:
        code = block_inputs.image_function(image, IMAGE_BASE, va)
    return block_inputs.Body(va, code, "tu8-image")


def native_body(image, a, entry):
    """Recheck every retained boundary. Leaf notes require a closed native CFG and final return."""
    extent = entry["extent"]
    n = extent["bytes"]
    if extent["method"] == "pdata":
        code = block_inputs.image_function(image, IMAGE_BASE, a)
        data = image[a - IMAGE_BASE:a - IMAGE_BASE + 4 * len(code)]
    else:
        start = a - IMAGE_BASE
        if start < 0 or start + n > len(image):
            raise NoteError("Indexed leaf outside title")
        data = image[start:start + n]
        if data[-4:] != b"\x4E\x80\x00\x20":
            raise NoteError("Leaf lacks the proven final return")
        code = block_inputs.words(data)
        from lsc4fleet.matching.block_diff import graph
        g = graph(pbody(image, a, code))
        if g.unknown or g.warnings or g.data:
            raise NoteError("Leaf has an open or unclassified instruction region")
        if any(not g.body.contains(e.target) for b in g.blocks.values() for e in b.edges):
            raise NoteError("Leaf has control-flow outside the indexed extent")
    if len(data) != n or hashlib.sha256(data).hexdigest() != extent["body_sha256"]:
        raise NoteError("Function bytes or boundary no longer match the verified title")
    return code


def direct_calls(g, within=None):
    found = {}
    for block in g.blocks.values():
        for e in block.edges:
            if e.label == "direct-call" and (within is None or e.target in within):
                found.setdefault(e.target, set()).add(e.source)
    return {a: sorted(pcs) for a, pcs in found.items()}


def native_anchors(image, entry, graphs):
    from lsc4fleet.matching.block_diff import graph
    target = int(entry["address"], 16)
    for parent, p in entry["calls"]:
        a, site = int(parent, 16), int(p, 16)
        if a not in graphs:
            graphs[a] = graph(pbody(image, a))
        if site not in direct_calls(graphs[a], {target}).get(target, ()):
            raise NoteError("Native witness no longer contains the verified direct call")


def git(wt, *args):
    return subprocess.run(["git", "-C", str(wt), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def verified_source(wt, row_hashes, source, revs):
    address, revision = source["address"], source["revision"]
    if row_hashes.get(address) != source["row_sha256"]:
        return False
    if revision not in revs:
        revs[revision] = all(git(wt, "merge-base", "--is-ancestor", revision, ref).returncode == 0
                             for ref in ("HEAD", "refs/remotes/origin/main"))
    if not revs[revision]:
        return False
    rel = f"src/{address}.cpp"
    f = wt / rel
    if not f.is_file() or f.is_symlink() or not f.resolve().is_relative_to(wt):
        return False
    content = f.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(content).hexdigest() != source["source_sha256"]:
        return False
    original = git(wt, "cat-file", "blob", revision + ":" + rel)
    return original.returncode == 0 and hashlib.sha256(original.stdout).hexdigest() == source["source_sha256"]


def hashes_of_rows(wt, addresses):
    index = wt / "matches.csv"
    if not index.is_file() or index.is_symlink() or not index.resolve().is_relative_to(wt):
        raise NoteError("Matched source table not available in checkout")
    rows, duplicate = {}, set()
    with index.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if row and row[0].upper() in addresses:
                address = row[0].upper()
                if address in rows:
                    duplicate.add(address)
                rows[address] = hashlib.sha256("\x1f".join(row).encode("utf-8")).hexdigest()
    return {a: h for a, h in rows.items() if a not in duplicate}


def select(image, wt, target, registry=DEFAULT_REGISTRY, *, target_size=None):
    """Return only typed verified facts selected by raw-image control flow."""
    if type(target) is not int or not 0 <= target <= 0xFFFFFFFF or target % 4:
        raise NoteError("Invalid target")
    ahex = f"{target:08X}"
    result = dict(target=ahex, title=TITLE, abi=ABI, notes=[], skipped={}, status="no relevant notes")
    info, records, rejected = load_registry(registry)
    if not records and not rejected:
        return result
    from lsc4fleet.matching.block_diff import graph
    try:
        root_graph = graph(pbody(image, target))
    except (NoteError, *DATA_FAILURES):
        # A registry leaf may be looked up for its own facts, not used to guess
        # bounds for arbitrary unregistered targets.
        rec = records.get(ahex)
        if not rec or rec["extent"]["method"] != "indexed-leaf-return":
            result["status"] = "no proved target boundary"
            if ahex in rejected:
                result["skipped"][ahex] = rejected[ahex]
            return result
        root_graph = graph(pbody(image, target, native_body(image, target, rec)))
    if target_size is not None and root_graph.body.end - target != target_size:
        result["status"] = "target boundary disagrees with matching row"
        return result
    available = set(records) | set(rejected)
    sites = direct_calls(root_graph, {int(a, 16) for a in available})
    related = [(f"{a:08X}", pcs) for a, pcs in sorted(sites.items(), key=lambda item: min(item[1]))]
    if ahex in available:
        related.insert(0, (ahex, []))
    if not related:
        return result
    if hashlib.sha256(image).hexdigest() != info["image_sha256"]:
        result["status"] = "title image fingerprint does not match"
        return result
    wt = Path(wt).resolve(strict=True)
    houses = {s["address"] for a, _ in related if a in records for s in records[a]["sources"]}
    rows = hashes_of_rows(wt, houses) if houses else {}
    revs, graphs, checked = {}, {target: root_graph}, {}
    for address, pcs in related:
        if address in rejected:
            result["skipped"][address] = rejected[address]
            continue
        entry = records[address]
        try:
            native_body(image, int(address, 16), entry)
            native_anchors(image, entry, graphs)
        except DATA_FAILURES:
            result["skipped"][address] = "native boundary or call evidence did not validate"
            continue
        good = True
        for s in entry["sources"]:
            key = (s["address"], s["revision"], s["source_sha256"], s["row_sha256"])
            if key not in checked:
                try:
                    checked[key] = verified_source(wt, rows, s, revs)
                except (subprocess.SubprocessError, *DATA_FAILURES):
                    checked[key] = False
            good = good and checked[key]
        if not good:
            result["skipped"][address] = "source revision, hash or match row is stale"
            continue
        result["notes"].append(dict(entry, relevant_call_sites=[f"{p:08X}" for p in pcs[:3]]))
        if len(result["notes"]) >= MAX_HINTS:
            break
    result["status"] = "selected" if result["notes"] else "no verified notes"
    return result


def read_selected(image_file, wt, target, registry=DEFAULT_REGISTRY, *, target_size=None):
    with mmap.mmap(image_file.fileno(), 0, access=mmap.ACCESS_READ) as image:
        return select(image, wt, target, registry, target_size=target_size)


def render(report):
    messages = []
    heading = ("Verified TU8 helper facts (advisory; relevant native evidence only, "
               "not source or permission to count this function as matched):")
    for entry in report["notes"]:
        sites = entry["relevant_call_sites"]
        where = "; native call at " + ", ".join("0x" + pc for pc in sites) if sites else "; target boundary"
        extent = entry["extent"]
        line = (f"- 0x{entry['address']}: {extent['bytes']} bytes ({METHODS[extent['method']]})"
                f"{where}. {QUALITIES[entry['quality']]}.\n")
        fragments = []
        for fact in entry["facts"]:
            kind = fact["kind"]
            typ, _ = TYPE_TEXT[fact["type"]]
            role = ROLE_TEXT[fact["role"]]
            if kind == "result":
                fragments.append(f"result in {fact['location']}: {typ}")
            elif kind == "argument":
                fragments.append(f"{fact['location']}: {role} ({typ})")
            elif kind == "incoming-home":
                fragments.append(f"entry SP+0x{fact['offset']:X}: {role} ({typ})")
            elif kind == "array":
                fragments.append(f"record+0x{fact['offset']:X}: {role}, {fact['count']} x {typ}, "
                                 f"stride {fact['stride']}")
            elif kind == "field":
                fragments.append(f"record+0x{fact['offset']:X}: {role} ({typ})")
        text = line + "  " + "; ".join(fragments) + "."
        if len(heading) + sum(len(x) + 1 for x in messages) + len(text) + 1 > MAX_PACKET:
            break
        messages.append(text)
    return "\n".join([heading, *messages]) + "\n" if messages else ""


def packet(wt, target, image_file, size=None):
    """Optional Fleet context text; failure or missing pin never blocks existing work."""
    if image_file is None:
        return ""
    try:
        return render(read_selected(image_file, wt, target, DEFAULT_REGISTRY, target_size=size))
    except (subprocess.SubprocessError, *DATA_FAILURES):
        return ""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpp", required=True, type=Path, help="local accepted C++ worktree")
    parser.add_argument("--image", type=Path, default=os.environ.get("GTA4_IMAGE"), help="local mapped TU8 image")
    parser.add_argument("--target", required=True, help="original Xbox 360 virtual address, in hex")
    parser.add_argument("--format", choices=("prompt", "json"), default="prompt")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY, help="structured local evidence file")
    args = parser.parse_args(argv)
    if args.image is None:
        parser.error("Provide --image or set GTA4_IMAGE")
    try:
        address = int(args.target, 16)
        with args.image.open("rb") as image:
            report = read_selected(image, args.cpp, address, args.registry)
    except (subprocess.SubprocessError, *DATA_FAILURES) as error:
        print(f"Verified helper notes unavailable: {error}", file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        text = render(report)
        print(text.rstrip() if text else report["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
