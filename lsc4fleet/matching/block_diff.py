"""Opt-in PPC basic-block diagnostic. Does not affect compilation, matching or acceptance."""
import argparse
from collections import defaultdict, deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile

from lsc4fleet.matching.block_inputs import Body, InputError, need, read_inputs, sx

SCHEMA = "fleet-ppc-block-diff-v1"
NOTICE = "Diagnostic only. Block alignment does not count toward a match or PR."
try:
    import capstone
    DECODER = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_BIG_ENDIAN | capstone.CS_MODE_64)
    DECODER_ID = "capstone-" + capstone.__version__
except (ImportError, AttributeError):
    DECODER = None
    DECODER_ID = "ppc-raw"


@dataclass(frozen=True)
class Edge:
    label: str
    source: int
    target: int


@dataclass(frozen=True)
class Block:
    start: int
    pcs: tuple
    terminal: str
    edges: tuple


@dataclass(frozen=True)
class Table:
    dispatch: int
    start: int
    destinations: tuple


@dataclass
class Graph:
    body: Body
    blocks: dict
    incoming: dict
    tables: dict
    data: set
    unknown: set
    warnings: set


def bo(w):
    return (w >> 21) & 31


def reg(w, shift):
    return (w >> shift) & 31


def direct(w, pc):
    """PPC I/B-form direct branches. Do not interpret branch operands from formatted text."""
    op = w >> 26
    if op not in (16, 18):
        return None
    width = 16 if op == 16 else 26
    delta = sx(w & ((1 << width) - 4), width)
    return (delta + (0 if w & 2 else pc)) & 0xFFFFFFFF


def switch_at(body, pc, data):
    """Recognize the guarded XDK absolute table idiom, never a guess from words looking like pointers.

    cmplwi index, last; bgt default; lis tab; addi tab; slwi offset,index,2;
    lwzx dest,tab,offset; mtctr dest; bctr. Unknown switch layouts intentionally
    stop traversal at the indirect jump. In COFF input every entry must also be
    backed by an internal text ADDR32 relocation in the retained object.
    """
    pcs = range(pc - 28, pc + 4, 4)
    if any(not body.contains(at) or at in data for at in pcs):
        return None
    compare, guard, hi, lo, scale, load, ctr, br = (body.at(at) for at in pcs)
    index = reg(compare, 16)
    tab = reg(hi, 21)
    off = reg(scale, 16)
    dest = reg(load, 21)
    if not (compare >> 26 == 10 and not compare & (1 << 21)
            and guard >> 26 == 16 and bo(guard) == 12 and reg(guard, 16) == (((compare >> 23) & 7) << 2 | 1)
            and not guard & 1 and hi >> 26 == 15 and reg(hi, 16) == 0 and lo >> 26 == 14
            and reg(lo, 21) == reg(lo, 16) == tab and tab != 0
            and scale >> 26 == 21 and reg(scale, 21) == index and scale & 0xFFFF == 0x103A
            and load >> 26 == 31 and (load >> 1) & 0x3FF == 23
            and ((reg(load, 16), reg(load, 11)) in ((tab, off), (off, tab))) and tab != off
            and reg(ctr, 21) == dest and ctr & 0xFC1FFFFF == 0x7C0903A6
            and br == 0x4E800420):
        return None
    table = (((hi & 0xFFFF) << 16) + sx(lo & 0xFFFF, 16)) & 0xFFFFFFFF
    length = (compare & 0xFFFF) + 1
    slots = tuple(range(table, table + 4 * length, 4)) if length <= 1024 else ()
    if not slots or table <= pc or not all(body.contains(x) for x in slots):
        return None
    if direct(guard, pc - 24) in slots:
        return None
    if body.kind == "coff-rebound" and not all(x in body.pointer_words for x in slots):
        return None
    targets = tuple(body.at(x) for x in slots)
    if not all(body.contains(x) and x not in data and x not in slots for x in targets):
        return None
    return Table(pc, table, targets)


def graph(body):
    """Walk only the entry and validated local edges, not arbitrary unclassified gaps."""
    paths, kinds, starts = {}, {}, {body.base}
    data = set(body.noncode)
    warnings = set()
    tables, work = {}, deque([body.base])
    while work:
        pc = work.popleft()
        if pc in paths:
            continue
        if pc in data:
            warnings.add((pc, "Control flow points into known table/data; not decoded"))
            continue
        w = body.at(pc)
        if w is None:
            continue
        op = w >> 26
        target = direct(w, pc)
        ahead = pc + 4
        end_kind = "linear"
        edges = []
        if target is not None:
            lk = bool(w & 1)
            conditional = op == 16 and bo(w) & 0x14 != 0x14
            elabel = "direct-call" if lk else "taken" if conditional else "jump"
            end_kind = ("call" if lk else "branch" if conditional else "jump")
            edges.append(Edge(elabel, pc, target))
            if lk or conditional:
                edges.append(Edge("fallthrough", pc, ahead))
        elif op == 19 and (w >> 1) & 0x3FF in (16, 528):
            xo = (w >> 1) & 0x3FF
            conditional = bo(w) & 0x14 != 0x14
            if w & 1:
                end_kind = "indirect-call"
                edges.append(Edge("fallthrough", pc, ahead))
            elif xo == 16:
                end_kind = "return"
                if conditional:
                    edges.append(Edge("fallthrough", pc, ahead))
            else:
                table = switch_at(body, pc, data)
                if table:
                    table_words = set(range(table.start, table.start + 4 * len(table.destinations), 4))
                    need(not table_words.intersection(paths), "A confirmed table overlapped reachable instructions")
                    tables[pc] = table
                    data.update(table_words)
                    end_kind = "switch"
                    edges.extend(Edge(f"case:{i}", pc, target) for i, target in enumerate(table.destinations))
                else:
                    end_kind = "unresolved-indirect"
                    warnings.add((pc, "Indirect destination not proved; no inferred switch labels"))
                    if conditional:
                        edges.append(Edge("fallthrough", pc, ahead))
        elif w == 0:
            warnings.add((pc, "Zero word: padding or data, not decoded"))
            continue
        elif op == 19 and (w >> 1) & 0x3FF in (18, 50):
            end_kind = "system-return"
        else:
            if ahead < body.end:
                edges.append(Edge("next", pc, ahead))
        paths[pc], kinds[pc] = tuple(edges), end_kind
        for edge in edges:
            if body.contains(edge.target):
                work.append(edge.target)
                if end_kind != "linear":
                    starts.add(edge.target)
    blocks, incoming = {}, defaultdict(list)
    for start in sorted(starts):
        if start not in paths:
            continue
        pcs = [start]
        pc = start
        while kinds[pc] == "linear" and pc + 4 in paths and pc + 4 not in starts:
            pc += 4
            pcs.append(pc)
        block = Block(start, tuple(pcs), kinds[pc], paths[pc])
        blocks[start] = block
    for block in blocks.values():
        for edge in block.edges:
            if edge.target in blocks:
                incoming[edge.target].append((block.start, edge))
    unknown = set(range(body.base, body.end, 4)) - set(paths) - data
    return Graph(body, blocks, incoming, tables, data, unknown, warnings)


@lru_cache(maxsize=8192)
def instruction(w):
    """Use an optional decoder for familiar display; undecoded words stay opaque."""
    if DECODER:
        try:
            text = next(iter(DECODER.disasm(struct.pack(">I", w), 0, 1)), None)
            if text:
                return text.mnemonic, text.mnemonic + (" " + text.op_str if text.op_str else "")
        except (ValueError, capstone.CsError):
            pass
    op = w >> 26
    basics = {10: "cmplwi", 11: "cmpwi", 14: "addi", 15: "addis", 16: "bc", 18: "b",
              21: "rlwinm", 24: "ori", 26: "xori", 28: "andi.", 32: "lwz", 34: "lbz",
              36: "stw", 37: "stwu", 38: "stb", 40: "lhz", 48: "lfs", 50: "lfd",
              52: "stfs", 54: "stfd"}
    # Do not claim two opaque/extended words are the same opcode.
    if op == 59 and (w >> 1) & 31 == 25:
        return "fmuls", f"fmuls f{reg(w, 21)}, f{reg(w, 16)}, f{reg(w, 6)}"
    if op == 31 and (w >> 1) & 0x3FF == 444 and reg(w, 21) == reg(w, 11):
        return "mr", f"mr r{reg(w, 16)}, r{reg(w, 21)}"
    if op in (32, 34, 36, 37, 38, 40, 48, 50, 52, 54):
        r = "f" if op in (48, 50, 52, 54) else "r"
        d = sx(w & 0xFFFF, 16)
        k = f"-0x{-d:x}" if d < 0 else f"0x{d:x}"
        return basics[op], f"{basics[op]} {r}{reg(w, 21)}, {k}(r{reg(w, 16)})"
    name = basics.get(op, f"word:{w:08X}")
    if op == 18 and w & 1:
        name = "bl"
    return name, name if op in basics else f"undecoded 0x{w:08X}"


def opcode(w):
    """Known architectural opcode, independent of alias mnemonics and register operands."""
    op = w >> 26
    if op in (19, 31):
        return op, (w >> 1) & 0x3FF, w & 1
    if op in (58, 62):
        return op, w & 3
    if op == 59:
        return op, (w >> 1) & 31, w & 1
    if op == 63:
        xo = (w >> 1) & 31
        return op, xo if xo in (18, 20, 21, 22, 23, 25, 26, 28, 29, 30, 31) else (w >> 1) & 0x3FF, w & 1
    if op in (10, 11, 14, 15, 16, 18, 20, 21, 23, 24, 25, 26, 27, 28, 29) or 32 <= op <= 55:
        return op, w & 3 if op in (16, 18) else None
    name, _ = instruction(w)
    return None if name.startswith("word:") else (op, name)


def normalized(body, pc):
    """Ignore only the encoded displacement of a direct branch; keep external destinations."""
    w = body.at(pc)
    target = direct(w, pc)
    if target is None:
        return w, None
    mask = 0xFC000003 if w >> 26 == 18 else 0xFFFF0003
    return w & mask, None if body.contains(target) else target


def describe(body, pc, *, kind="code"):
    w = body.at(pc)
    if w is None:
        return {"pc": pc, "offset": pc - body.base, "word": None, "kind": "outside"}
    target = direct(w, pc) if kind == "code" else None
    if kind != "code":
        asm = kind
    elif target is not None:
        asm = instruction(w)[0] + f" 0x{target:08X}"
    else:
        asm = instruction(w)[1]
    return {"pc": pc, "offset": pc - body.base, "word": f"{w:08X}", "kind": kind, "asm": asm}


def signatures(g):
    norm, ops = {}, {}
    for at, block in g.blocks.items():
        keys = tuple(normalized(g.body, pc) for pc in block.pcs)
        norm[at] = (block.terminal, keys)
        ops[at] = (block.terminal, tuple(instruction(g.body.at(pc))[0] for pc in block.pcs))
    return norm, ops


def groups(values):
    out = defaultdict(list)
    for key, value in values.items():
        out[value].append(key)
    return out


def pair_blocks(left, right, switch_pairs):
    """Make one-to-one correspondences with evidence, never resolve ties by offset alone."""
    pairs, reverse, reasons = {}, {}, {}
    orig_norm, orig_ops = signatures(left)
    cand_norm, cand_ops = signatures(right)
    blocked_left, blocked_right = set(), set()
    weak_candidates, weak_originals = defaultdict(set), defaultdict(set)

    def save(a, b, reason):
        if not (a in left.blocks and b in right.blocks):
            return
        if a not in pairs and b not in reverse and a not in blocked_left and b not in blocked_right:
            pairs[a], reverse[b], reasons[a] = b, a, reason

    def unique(proposals, reason, block_conflicts=False):
        if not proposals:
            return
        to_left, to_right = defaultdict(set), defaultdict(set)
        for a, b in proposals:
            if a in left.blocks and b in right.blocks:
                to_left[a].add(b)
                to_right[b].add(a)
                weak_candidates[a].add(b)
                weak_originals[b].add(a)
        if block_conflicts:
            blocked_left.update(a for a, bs in to_left.items() if len(bs) > 1)
            blocked_right.update(b for b, aa in to_right.items() if len(aa) > 1)
        for a, bs in to_left.items():
            if len(bs) == 1:
                b, = bs
                if len(to_right[b]) == 1:
                    save(a, b, reason)

    save(left.body.base, right.body.base, "function entry")
    if not switch_pairs and len(left.tables) == len(right.tables) == 1:
        a, b = next(iter(left.tables)), next(iter(right.tables))
        if (a - left.body.base == b - right.body.base
                and len(left.tables[a].destinations) == len(right.tables[b].destinations)):
            switch_pairs = ((a, b),)
    for x, y in switch_pairs:
        need(x in left.tables and y in right.tables, "Requested switch pair lacks two validated dispatch tables")
        a, b = left.tables[x], right.tables[y]
        need(len(a.destinations) == len(b.destinations), "Switch pair has different proved case counts")
        aa, bb = (next((blk.start for blk in g.blocks.values() if tab.dispatch in blk.pcs), None)
                  for g, tab in ((left, a), (right, b)))
        save(aa, bb, "validated switch dispatch")
        unique(list(zip(a.destinations, b.destinations)), "validated switch case index", block_conflicts=True)

    def unique_evidence(lk, rk, label):
        x, y = groups(lk), groups(rk)
        for k, aa in x.items():
            bb = y.get(k, ())
            if len(aa) == len(bb) == 1:
                save(aa[0], bb[0], label)

    def calls(g):
        return {pc: b.edges[0].target for pc, b in g.blocks.items()
                if b.terminal == "call" and b.edges[0].label == "direct-call"
                and not g.body.contains(b.edges[0].target)}

    unique_evidence(calls(left), calls(right), "unique resolved direct call")
    unique_evidence({p: k for p, k in orig_norm.items() if len(k[1]) >= 3},
                    {p: k for p, k in cand_norm.items() if len(k[1]) >= 3}, "unique normalized words and terminator")
    # Propagate only through equivalent named edges and shape-compatible blocks.
    # Two different already-paired neighbours can disambiguate short/repeated blocks.
    while True:
        before = len(pairs)
        votes = defaultdict(set)
        for a, b in pairs.items():
            pa, pb = left.blocks[a], right.blocks[b]
            if pa.terminal != pb.terminal:
                continue
            right_edges = {e.label: e.target for e in pb.edges}
            for e in pa.edges:
                c, d = e.target, right_edges.get(e.label)
                if c in left.blocks and d in right.blocks and c not in pairs and d not in reverse:
                    votes[c, d].add((a, b, "predecessor"))
            for ca, ea in left.incoming[a]:
                for cb, eb in right.incoming[b]:
                    if ea.label == eb.label and ca not in pairs and cb not in reverse:
                        votes[ca, cb].add((a, b, "successor"))
        support = []
        for (a, b), anchors in votes.items():
            term_a, ops_a = orig_ops[a]
            term_b, ops_b = cand_ops[b]
            if term_a != term_b:
                continue
            independent = len({(x, y) for x, y, _ in anchors})
            exactly_same_opcode_shape = ops_a == ops_b and len(ops_a) >= 3
            similar = (independent >= 2 and SequenceMatcher(None, ops_a, ops_b, autojunk=False).ratio() >= 0.72)
            if exactly_same_opcode_shape or similar or orig_norm[a] == cand_norm[b]:
                support.append((a, b))
        unique(support, "compatible control-flow neighbours")
        if len(pairs) == before:
            break

    for graph_ops, other_ops, mapping, opposite, weak in (
        (orig_ops, cand_ops, pairs, reverse, weak_candidates),
        (cand_ops, orig_ops, reverse, pairs, weak_originals),
    ):
        others = groups({p: k for p, k in other_ops.items() if p not in opposite})
        for p, k in graph_ops.items():
            if p not in mapping:
                weak[p].update(others.get(k, ()))
                weak[p].difference_update(opposite)
    return pairs, reverse, reasons, weak_candidates, weak_originals


def excerpt(g, pc):
    return describe(g.body, pc, kind="table/data" if pc in g.data else "unclassified" if pc in g.unknown else "code")


def block_meta(g, block):
    table_labels = [
        {"dispatch": table.dispatch, "index": i}
        for table in g.tables.values()
        for i, target in enumerate(table.destinations) if target == block.start
    ]
    return {
        "start": block.start, "end": block.pcs[-1] + 4, "offset": block.start - g.body.base,
        "words": len(block.pcs), "terminator": block.terminal, "case_labels": table_labels,
        "incoming": [{"block": src, "pc": e.source, "kind": e.label} for src, e in g.incoming[block.start]],
        "outgoing": [{"kind": e.label, "pc": e.source, "target": e.target}
                     for e in block.edges],
    }


def edits(a, b, aa, bb):
    ka, kb = [normalized(a.body, p) for p in aa], [normalized(b.body, p) for p in bb]
    changes = []
    # For strict subsequences, require the left- and right-greedy alignments
    # to agree. An identical repeated op can hide WHERE an insertion occurred.
    if len(ka) != len(kb):
        small, big = (ka, kb) if len(ka) < len(kb) else (kb, ka)

        def indices(s, t):
            rem = iter(range(len(t)))
            return [next((i for i in rem if t[i] == e), -1) for e in s]

        left = indices(small, big)
        if -1 not in left:
            right = [len(big) - 1 - k for k in reversed(indices(small[::-1], big[::-1]))]
            if left != right:
                return [{"kind": "ambiguous insertion/deletion location", "original_words": len(ka),
                         "candidate_words": len(kb), "net_extra_candidate_words": len(kb) - len(ka)}]
    sm = SequenceMatcher(None, ka, kb, autojunk=False)
    for tag, ai, aj, bi, bj in sm.get_opcodes():
        if tag == "equal":
            continue
        changes.append({
            "kind": {"insert": "extra candidate words", "delete": "original words without counterpart",
                     "replace": "changed normalized words"}[tag],
            "original_words": aj - ai, "candidate_words": bj - bi,
            "original": [excerpt(a, p) for p in aa[ai:min(aj, ai + 6)]],
            "candidate": [excerpt(b, p) for p in bb[bi:min(bj, bi + 6)]],
        })
    return changes


def paired_report(a, b, aa, bb, reason, pairs, reverse):
    al, bl = a.blocks[aa], b.blocks[bb]
    left, right = al.pcs, bl.pcs

    def first(test):
        for i in range(max(len(left), len(right))):
            p = left[i] if i < len(left) else None
            q = right[i] if i < len(right) else None
            if p is None or q is None or test(p, q):
                return {"original": None if p is None else excerpt(a, p),
                        "candidate": None if q is None else excerpt(b, q)}
        return None

    def known_opcode_diff(p, q):
        x, y = opcode(a.body.at(p)), opcode(b.body.at(q))
        return x is not None and y is not None and x != y

    opcode_unresolved = sum(a.body.at(p) != b.body.at(q)
                            and (opcode(a.body.at(p)) is None or opcode(b.body.at(q)) is None)
                            for p, q in zip(left, right))
    first_op = first(known_opcode_diff)
    first_normal = first(lambda p, q: normalized(a.body, p) != normalized(b.body, q))
    first_word = first(lambda p, q: a.body.at(p) != b.body.at(q))
    edge_changes = []
    edges_b = {e.label: e.target for e in bl.edges}
    for e in al.edges:
        other = edges_b.get(e.label)
        if other is None:
            continue
        if e.target in pairs:
            wrong = pairs[e.target] != other and (other in reverse or not b.body.contains(other))
        else:
            wrong = not a.body.contains(e.target) and not b.body.contains(other) and e.target != other
        if wrong:
            edge_changes.append({"kind": e.label, "original_target": e.target,
                                 "candidate_target": other, "paired_target": pairs.get(e.target)})
    return {"original": block_meta(a, al), "candidate": block_meta(b, bl), "pair_evidence": reason,
            "first_opcode_difference": first_op, "unclassified_opcode_pairs": opcode_unresolved,
            "first_normalized_difference": first_normal,
            "first_word_difference": first_word, "edge_changes_with_anchors": edge_changes,
            "net_extra_candidate_words": len(right) - len(left),
            "word_agreement_in_paired_positions": sum(a.body.at(p) == b.body.at(q) for p, q in zip(left, right)),
            "edits": edits(a, b, left, right) if first_normal else []}


def contiguous(pcs):
    out = []
    for pc in sorted(pcs):
        if out and pc == out[-1][1]:
            out[-1][1] += 4
        else:
            out.append([pc, pc + 4])
    return out


def report_body(g):
    return {"base": g.body.base, "words": len(g.body.words), "kind": g.body.kind,
            "identified_blocks": len(g.blocks), "data_ranges": contiguous(g.data),
            "unclassified_ranges": contiguous(g.unknown),
            "warnings": [{"pc": pc, "note": note} for pc, note in sorted(g.warnings)],
            "switches": [{"dispatch": t.dispatch, "table": t.start, "entries": len(t.destinations)}
                         for _, t in sorted(g.tables.items())]}


def compare(original, candidate, switch_pairs=()):
    a, b = graph(original), graph(candidate)
    pairs, reverse, reasons, weak_c, weak_o = pair_blocks(a, b, switch_pairs)
    block_pairs = [paired_report(a, b, x, y, reasons[x], pairs, reverse) for x, y in sorted(pairs.items())]

    def unpaired(g, done, choices):
        return [dict(block_meta(g, g.blocks[p]), status="ambiguous" if choices[p] else "no verified pairing",
                     possible_blocks=sorted(choices[p])) for p in sorted(g.blocks) if p not in done]

    for i in range(max(len(original.words), len(candidate.words))):
        apc, bpc = original.base + 4 * i, candidate.base + 4 * i
        if original.at(apc) != candidate.at(bpc):
            first_pos = {"offset": 4 * i, "original": excerpt(a, apc), "candidate": excerpt(b, bpc)}
            break
    else:
        first_pos = None
    return {
        "schema": SCHEMA, "notice": NOTICE, "decoder": DECODER_ID,
        "original": report_body(a), "candidate": report_body(b),
        "position_first_word_difference": first_pos,
        "whole_body_positional_words_equal": sum(x == y for x, y in zip(original.words, candidate.words)),
        "whole_body_net_extra_candidate_words": len(candidate.words) - len(original.words),
        "block_pairs": block_pairs, "unpaired_original": unpaired(a, pairs, weak_c),
        "unpaired_candidate": unpaired(b, reverse, weak_o),
    }


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def cached_compare(original, candidate, switches, hashes, cache_dir=None):
    """A fixed 16-slot diagnostic cache; never a source/object compile cache."""
    from lsc4fleet.matching import block_inputs
    algorithm = [hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                 hashlib.sha256(Path(block_inputs.__file__).read_bytes()).hexdigest()]
    fingerprint = hashlib.sha256(canonical([SCHEMA, DECODER_ID, algorithm, hashes])).hexdigest()
    path = Path(cache_dir) / ("block-diff-v1-" + fingerprint[0] + ".json") if cache_dir is not None else None
    if path is not None:
        try:
            if path.stat().st_size <= 8 * 1024 * 1024:
                saved = json.loads(path.read_bytes())
                payload = saved.get("report")
                if (saved["key"] == fingerprint and payload.get("schema") == SCHEMA
                        and saved["digest"] == hashlib.sha256(canonical(payload)).hexdigest()):
                    return payload, "hit"
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
    report = compare(original, candidate, switches)
    report["input_sha256"] = hashes
    report["diagnostic_key"] = fingerprint
    status = "off"
    if path is not None:
        status = "miss"
        content = canonical({"key": fingerprint, "report": report,
                             "digest": hashlib.sha256(canonical(report)).hexdigest()})
        if len(content) <= 8 * 1024 * 1024:
            temp = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".block-diff-", delete=False) as dest:
                    temp = Path(dest.name)
                    dest.write(content)
                os.replace(temp, path)
                temp = None
            except OSError:
                status = "unavailable"
            finally:
                if temp is not None:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass
    return report, status


def focused(report, addresses):
    if not addresses:
        return report
    p = {"block_pairs": [], "unpaired_original": [], "unpaired_candidate": []}
    found = set()
    for group in ("block_pairs", "unpaired_original"):
        for block in report[group]:
            o = block["original"] if group == "block_pairs" else block
            covered = {at for at in addresses if o["start"] <= at < o["end"]}
            if covered:
                found.update(covered)
                p[group].append(block)
    return dict(report, **p, original_focus_addresses=addresses, unclassified_focus=sorted(set(addresses) - found))


def text_report(report, cache, limit=14):
    def hexpc(n):
        return f"0x{n:08X}"

    def side(desc):
        if desc is None:
            return "(none)"
        word = "no word" if desc["word"] is None else "0x" + desc["word"]
        return f"{hexpc(desc['pc'])} (+0x{desc['offset']:X}) {word} {desc.get('asm', desc['kind'])}"

    def difference(label, d):
        if not d:
            return label + ": none in this block."
        return f"{label}: original {side(d['original'])}; candidate {side(d['candidate'])}"

    original, candidate = report["original"], report["candidate"]
    count = report["whole_body_positional_words_equal"]
    lines = [report["notice"],
             f"Original {hexpc(original['base'])}: {original['words']} words; candidate: {candidate['words']} words.",
             f"Same-position words with supplied/rebound bytes: {count}/{original['words']} (not the matcher score).",
             difference("First same-position word difference", report["position_first_word_difference"]),
             f"Diagnostic cache: {cache}."]
    focus = "original_focus_addresses" in report
    for role, g in [("Original", original), ("Candidate", candidate)]:
        lines.append(f"{role}: {g['identified_blocks']} reachable blocks, {len(g['switches'])} validated switch tables, "
                     f"{sum((b-a)//4 for a,b in g['data_ranges'])} table/data words excluded, "
                     f"{sum((b-a)//4 for a,b in g['unclassified_ranges'])} unclassified words not decoded.")
        for table in g["switches"]:
            lines.append(f"  Switch at {hexpc(table['dispatch'])}, {table['entries']} entries at {hexpc(table['table'])}.")
        for warn in g["warnings"][:3]:
            lines.append(f"  {hexpc(warn['pc'])}: {warn['note']}.")
    pairs = report["block_pairs"]
    uo, uc = report["unpaired_original"], report["unpaired_candidate"]
    ambiguity = sum(o["status"] == "ambiguous" for o in uo + uc)
    prefix = "Focused results" if focus else "Block pairing"
    lines.append(f"{prefix}: {len(pairs)} paired, {ambiguity} ambiguous, "
                 f"{len(uo)+len(uc)-ambiguity} without pairing (not proof of missing code).")
    display = pairs if focus else sorted(pairs, key=lambda p: not bool(p["first_word_difference"]))
    for p in display[:limit]:
        o, c = p["original"], p["candidate"]
        lines.append(f"\nOriginal {hexpc(o['start'])} ({o['words']} words) / candidate "
                     f"{hexpc(c['start'])} ({c['words']} words): {p['pair_evidence']}.")
        if o["case_labels"]:
            lines.append("  Original case indexes: " + ", ".join(str(x["index"]) for x in o["case_labels"]) + ".")
        if focus and o["incoming"]:
            edges = o["incoming"]
            summary = ", ".join(f"{hexpc(e['pc'])} {e['kind']}" for e in edges[:8])
            lines.append("  Original incoming: " + summary + (f" (+{len(edges)-8} more)." if len(edges) > 8 else "."))
        lines.append("  " + difference("First known opcode difference", p["first_opcode_difference"]))
        if p["unclassified_opcode_pairs"]:
            lines.append(f"  {p['unclassified_opcode_pairs']} changed word pairs have undecoded opcodes; "
                         "word differences below remain valid.")
        lines.append("  " + difference("First normalized-word difference", p["first_normalized_difference"]))
        lines.append("  " + difference("First actual word difference within the paired block", p["first_word_difference"]))
        if p["net_extra_candidate_words"]:
            lines.append(f"  Candidate length change: {p['net_extra_candidate_words']:+d} words.")
        for e in p["edits"][:4]:
            lines.append(f"  {e['kind']}: original {e['original_words']} / candidate {e['candidate_words']}.")
        for e in p["edge_changes_with_anchors"][:4]:
            lines.append(f"  {e['kind']} reaches {hexpc(e['candidate_target'])} instead of paired "
                         f"{hexpc(e['paired_target'] or e['original_target'])}.")
    for role, group in [("Original", uo), ("Candidate", uc)]:
        for p in group[:limit]:
            possibles = ", ".join(hexpc(x) for x in p["possible_blocks"][:5])
            lines.append(f"{role} {hexpc(p['start'])} ({p['words']} words): {p['status']}"
                         + (f" ({possibles})" if possibles else "") + ".")
            if focus and p["incoming"]:
                edges = p["incoming"]
                summary = ", ".join(f"{hexpc(e['pc'])} {e['kind']}" for e in edges[:8])
                lines.append("  Incoming: " + summary + (f" (+{len(edges)-8} more)." if len(edges) > 8 else "."))
    for p in report.get("unclassified_focus", ()):
        lines.append(f"Original {hexpc(p)}: no reachable code block proved.")
    if not focus and (len(display) > limit or len(uo) > limit or len(uc) > limit):
        lines.append("Text preview limited. Use --at ADDRESS to focus or --format json for all blocks.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="local JSON manifest for the original and candidate words")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--at", action="append", default=[], metavar="ADDRESS",
                        help="show the original block at an address or +function offset; repeatable")
    parser.add_argument("--cache-dir", type=Path, help="opt-in 16-slot cache of completed diagnostic reports")
    parser.add_argument("--limit", type=int, default=14, help="text preview block limit")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    try:
        original, candidate, switches, hashes = read_inputs(args.manifest)
        focus = [original.base + int(v[1:], 0) if v.startswith("+") else int(v, 0) for v in args.at]
        if any(pc < original.base or pc >= original.end or pc & 3 for pc in focus):
            raise InputError("--at must be an aligned address within the original function")
        result, status = cached_compare(original, candidate, switches, hashes, args.cache_dir)
        result = focused(result, focus)
    except (InputError, OSError, ValueError, KeyError, TypeError, AttributeError, struct.error) as e:
        print(f"Block diff unavailable: {e}", file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(dict(result, diagnostic_cache=status), indent=2))
    else:
        print(text_report(result, status, args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
