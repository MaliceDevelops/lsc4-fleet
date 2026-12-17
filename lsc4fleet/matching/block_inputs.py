"""Load read-only inputs for the advisory PPC block diff. Never compile or link."""
import csv
import hashlib
import io
import json
import re
import struct
from dataclasses import dataclass
from pathlib import Path

MANIFEST_SCHEMA = 1
MAX_WORDS = 32768
PPC_KINDS = {2: "ADDR32", 6: "REL24", 16: "REFHI", 17: "REFLO"}


class InputError(ValueError):
    """The diagnostic cannot substantiate the inputs."""


def need(condition, description):
    if not condition:
        raise InputError(description)


def integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str):
        return int(value, 0)
    raise InputError("Expected an integer or a hexadecimal string")


def words(data):
    need(len(data) % 4 == 0, "Unaligned word input")
    return tuple(w for (w,) in struct.iter_unpack(">I", data))


def sx(value, bits):
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


@dataclass(frozen=True)
class Body:
    base: int
    words: tuple
    kind: str
    noncode: frozenset = frozenset()
    pointer_words: frozenset = frozenset()

    def contains(self, pc):
        return self.base <= pc < self.end and pc % 4 == 0

    @property
    def end(self):
        return self.base + 4 * len(self.words)

    def at(self, pc):
        return self.words[(pc - self.base) // 4] if self.contains(pc) else None


def image_function(data, image_base, base):
    """Require a confirmed .pdata extent in the local decrypted mapped image."""
    pe, = struct.unpack_from("<I", data, 0x3C)
    need(data[pe:pe + 4] == b"PE\0\0", "Invalid mapped TU8 PE signature")
    sections, = struct.unpack_from("<H", data, pe + 6)
    optional, = struct.unpack_from("<H", data, pe + 20)
    tables = []
    for i in range(sections):
        name, _, va, size = struct.unpack_from("<8sIII", data, pe + 24 + optional + 40 * i)
        if name.rstrip(b"\0") == b".pdata":
            need(size % 8 == 0 and va + size <= len(data), "Bad TU8 .pdata extent")
            tables.append((va, size))
    need(len(tables) == 1, "TU8 image should have one .pdata table")
    va, size = tables[0]
    lengths = [4 * ((meta >> 8) & 0x3FFFFF)
               for addr, meta in struct.iter_unpack(">II", data[va:va + size]) if addr == base]
    need(len(lengths) == 1 and lengths[0] > 0, "Address not established by a unique nonempty TU8 .pdata entry")
    begin = base - image_base
    need(begin >= 0 and begin + lengths[0] <= len(data), "TU8 function outside mapped image")
    return words(data[begin:begin + lengths[0]])


def coff_function(data, want):
    """Find the requested function and its actual COFF code extent. Return relocations, not a listing."""
    machine, nsec, _, symoff, nsym, opt, _ = struct.unpack_from("<HHIIIHH", data)
    need(machine in (0x1F0, 0x1F2), "Not an Xbox PowerPC COFF object")
    need(symoff + 18 * nsym <= len(data), "COFF symbol table outside object")
    symbols = {}
    i = 0
    while i < nsym:
        off = symoff + 18 * i
        tag, val, sid, typ, _, auxiliary = struct.unpack_from("<8sIhHBB", data, off)
        if tag[:4] == b"\0\0\0\0":
            begin = symoff + 18 * nsym + int.from_bytes(tag[4:], "little")
            tag = data[begin:data.index(b"\0", begin)]
        tag = tag.rstrip(b"\0").decode("ascii")
        symbols[i] = (tag, val, sid, typ)
        i += 1 + auxiliary
    sections = {}
    for i in range(1, nsec + 1):
        tag, _, _, size, ptr, rr, _, nrel, _, _ = struct.unpack_from("<8sIIIIIIHHI", data, 20 + opt + 40 * (i - 1))
        need(ptr + size <= len(data) and rr + 10 * nrel <= len(data), "COFF section outside object")
        sections[i] = (tag.rstrip(b"\0"), data[ptr:ptr + size],
                       [struct.unpack_from("<IIH", data, rr + 10 * j) for j in range(nrel)])
    roots = [(val, sid) for name, val, sid, typ in symbols.values()
             if sid > 0 and typ & 0x20 and name.split("@@", 1)[0].lstrip("?") == want.lstrip("?")]
    need(len(roots) == 1, "Expected one requested COFF text symbol")
    value, sid = roots[0]
    name, data, relocs = sections[sid]
    need(name == b".text", "Requested COFF symbol not in .text")
    extents = []
    for tag, pdata, rel in sections.values():
        if tag == b".pdata":
            for off, idx, typ in rel:
                if typ == 2 and off % 8 == 0 and symbols[idx][2] == sid:
                    start, flags = struct.unpack_from(">II", pdata, off)
                    if symbols[idx][1] + start == value:
                        extents.append(4 * ((flags >> 8) & 0x3FFFFF))
    if not extents:
        # Leaf symbols may be in a standalone COMDAT with no .pdata.
        # Do not guess when this is a multi-function section.
        need(value == 0 and sum(1 for _, _, sec, typ in symbols.values()
                               if sec == sid and typ & 0x20) == 1,
             "No precise COFF function extent")
        extents.append(len(data))
    need(len(extents) == 1 and 0 < extents[0] <= len(data) - value, "Invalid COFF function extent")
    end = value + extents[0]
    return words(data[value:end]), value, sid, symbols, [
        (off - value, index, typ) for off, index, typ in relocs if value <= off < end]


def site_rows(data, base, original):
    """Read the retained independent verifier's supported CSV or JSON sidecar."""
    text = data.decode("utf-8-sig")
    if text.lstrip().startswith("{"):
        doc = json.loads(text)
        if "stats" in doc and doc["stats"].get("object_sha256"):
            # Caller checks this against the actual COFF content.
            object_digest = doc["stats"]["object_sha256"]
        else:
            object_digest = None
        records = ((base + integer(row["offset"]), PPC_KINDS[integer(row["kind"])],
                    row["symbol"], integer(row["address"]), int(row["candidate"], 16),
                    None if row["target"] is None else int(row["target"], 16))
                   for row in doc["relocations"])
    else:
        object_digest = None
        records = ((integer(row["pc"]), row["kind"], row["symbol"],
                    integer(row["address"]), integer(row["relocated_word"]),
                    integer(row["tu8_word"]) if row.get("tu8_word") else None)
                   for row in csv.DictReader(io.StringIO(text)))
    result = {}
    for pc, kind, name, address, word, reference in records:
        need(pc not in result and pc % 4 == 0 and kind in PPC_KINDS.values(),
             "Duplicate, unaligned or unknown retained relocation site")
        need(reference is None or original.at(pc) == reference,
             f"Retained verifier disagrees with the TU8 input at 0x{pc:08X}")
        result[pc] = (kind, name, address, word)
    return result, object_digest


def rebound_coff(data, report, want, base, original):
    """Verify sidecar coverage, then reapply the already-resolved addresses to the actual object bits."""
    src, origin, sid, symbols, relocs = coff_function(data, want)
    sites, digest = site_rows(report, base, original)
    need(not digest or digest == hashlib.sha256(data).hexdigest(), "Retained COFF hash does not match the object")
    result, pointers = list(src), set()
    remaining = set(sites)
    it = iter(relocs)
    for off, index, typ in it:
        pc = base + off
        need(pc in remaining and typ in PPC_KINDS,
             f"Missing, extra or unsupported COFF relocation at 0x{pc:08X}")
        remaining.remove(pc)
        kind, name, address, claim = sites[pc]
        sym, val, section, _ = symbols[index]
        need(kind == PPC_KINDS[typ] and sym.split("@@", 1)[0] == name.split("@@", 1)[0],
             f"Retained relocation does not name the same COFF symbol at 0x{pc:08X}")
        need(0 <= address <= 0xFFFFFFFF, f"Bad absolute address at 0x{pc:08X}")
        w = src[off // 4]
        op = w >> 26
        if typ in (16, 17):
            need(next(it, None) == (off, 0, 18), f"Unsupported HI/LO PAIR at 0x{pc:08X}")
            need((typ == 16) == (op == 15), f"Unexpected instruction for HI/LO at 0x{pc:08X}")
        encoded_name = re.fullmatch(r"\??(?:[Ss]ub_|g_(?:[a-zA-Z0-9]+_)?)([a-fA-F0-9]{8})(?:@.*)?", sym)
        if encoded_name and section == 0:
            symbol_address = address - (sx(w & 0xFFFF, 16) if typ == 17 else 0)
            need(int(encoded_name[1], 16) == symbol_address,
                 f"Retained relocation contradicts the named address at 0x{pc:08X}")
        if typ == 2:
            need(w == 0 and section == sid and address == base + val - origin,
                 f"Unsupported text pointer relocation at 0x{pc:08X}")
            resolved = address
            pointers.add(pc)
        elif typ == 6:
            delta = address - pc
            need(op == 18 and not w & 2 and off + origin + sx(w & 0x3FFFFFC, 26) == val
                 and -(1 << 25) <= delta < (1 << 25) and delta % 4 == 0,
                 f"Unsupported direct branch relocation at 0x{pc:08X}")
            resolved = (w & 0xFC000003) | (delta & 0x3FFFFFC)
        else:
            # Sidecar addresses refer to the effective relocation, including any REFLO addend.
            need(typ != 16 or w & 0xFFFF == 0, f"Unknown HI addend at 0x{pc:08X}")
            resolved = (w & 0xFFFF0000) | (((address + 0x8000) >> 16) & 0xFFFF if typ == 16 else address & 0xFFFF)
        need(resolved == claim, f"Could not reproduce the retained relocated word at 0x{pc:08X}")
        result[off // 4] = resolved
    need(not remaining, "Retained verifier has relocation sites absent from this COFF object")
    return tuple(result), frozenset(pointers)


def read_inputs(manifest):
    """Return original, candidate, optional switch pairs, and full SHA-256 inputs."""
    manifest = Path(manifest)
    hashed = {}
    files = {}

    def read(label, path):
        p = (manifest.parent / path).resolve(strict=True)
        if p not in files:
            data = p.read_bytes()
            files[p] = data, hashlib.sha256(data).hexdigest()
        data, digest = files[p]
        hashed[label] = digest
        return data

    doc = json.loads(read("manifest", manifest.resolve()).decode("utf-8-sig"))
    need(doc.get("schema") == MANIFEST_SCHEMA, "Unsupported block-diff manifest schema")

    def load(spec, role, reference=None):
        data = read(role, spec["path"])
        base = integer(spec["base"])
        need(0 <= base <= 0xFFFFFFFF and base % 4 == 0, "Function base must be an aligned PPC address")
        kind = spec.get("kind", "be32")
        pointers = frozenset()
        if kind == "tu8-image":
            need(role == "original", "Only the original body can use tu8-image")
            body = image_function(data, integer(spec.get("image_base", "0x82000000")), base)
        elif kind == "coff-rebound":
            need(role == "candidate", "Only the candidate body can use coff-rebound")
            evidence = read("candidate-relocations", spec["sites"])
            body, pointers = rebound_coff(data, evidence, spec.get("symbol", f"Sub_{base:08X}"), base, reference)
        elif kind == "be32":
            body = words(data)
        else:
            raise InputError("Supported inputs are tu8-image, coff-rebound and be32")
        need(0 < len(body) <= MAX_WORDS and base + 4 * len(body) <= 1 << 32, "Invalid function extent")
        noncode = set(pointers)
        for low, high in spec.get("noncode", []):
            low, high = integer(low), integer(high)
            need(base <= low < high <= base + 4 * len(body) and not (low | high) & 3,
                 "Non-code ranges must be aligned and within the function")
            noncode.update(range(low, high, 4))
        need(base not in noncode, "Entry point is marked as data")
        return Body(base, body, kind, frozenset(noncode), pointers)

    original = load(doc["original"], "original")
    candidate = load(doc["candidate"], "candidate", original)
    for i, path in enumerate(doc.get("dependencies", [])):
        read(f"dependency-{i}", path)
    pairs = tuple((integer(a), integer(b)) for a, b in doc.get("switch_pairs", []))
    need(len(set(a for a, _ in pairs)) == len(pairs) and len(set(b for _, b in pairs)) == len(pairs),
         "Switch pairs must be one-to-one")
    return original, candidate, pairs, hashed
