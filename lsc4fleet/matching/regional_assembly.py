"""Opt-in multi-reply regional assembly path for cold 2 KiB+ Search rows (M04).

Extracts a conservative PPC block and region map from proven branches, calls,
natural loops (including nested loops), and validated inline jump tables; asks
the model for a shared declaration table and control-flow skeleton with explicit
unresolved region markers; fills one complete loop, switch-arm group, or
straight-line region per reply; assembles and compiles the whole file through
stock match.py; tracks anchor preservation and damage to completed regions; and
falls back cleanly to ordinary Search on ambiguous control flow or failure.

Unresolved regions stay explicit and are strictly ineligible for submission or
EXACT. Stock match.py EXACT, pinned tools, source rules, and row compile/reply
caps are preserved unchanged.
"""
from collections import defaultdict, deque
from dataclasses import dataclass
import os
import re
import time

from lsc4fleet.core import source_rules
from lsc4fleet.matching import (
    beta_switch,
    compile_compare,
    coverage_feedback,
    harness,
    harness_feedback,
    model_calls,
)


ENV_FLAG = 'LSC4_REGIONAL_ASSEMBLY'
MIN_SIZE = 2048               # 2 KiB = 512 instruction words
MAX_REGIONS = 8
MIN_REGION_WORDS = 32
TARGET_REGION_WORDS = 128
MAX_ARMS_PER_GROUP = 4
MAX_SKELETON_RETRIES = 1
MAX_REGION_RETRIES = 1
MAX_SNIPPET_WORDS = 120
THIN_SHARE = 0.25             # a region whose build adds fewer instructions than this share of its words gets one retry
MAX_ERROR_LINES = 6
NOP_WORD = 0x60000000

DECL_MARKER = '/* M04_SHARED_DECLARATIONS */'
UNRESOLVED_FMT = '/* M04_UNRESOLVED_REGION: %s */'
UNRESOLVED_MARKER_RE = re.compile(r'/\*\s*M04_UNRESOLVED_REGION:\s*(R\d+)\s*\*/')
ANY_UNRESOLVED_RE = re.compile(r'M04_UNRESOLVED_REGION')
REGION_FENCE = re.compile(r'```(?:region|cpp|c\+\+|c)[ \t]*\n(.*?)```', re.S)
DECL_FENCE = re.compile(r'```declarations[ \t]*\n(.*?)```', re.S)
LOCALS_FENCE = re.compile(r'```locals[ \t]*\n(.*?)```', re.S)
TRY_LINE = re.compile(r'^\W*try:\s*(.+)', re.M | re.I)
LABEL_DEF = re.compile(r'^\s*(L_[0-9A-F]{8})\s*:', re.M)
INCLUDE_OR_COMMENT = re.compile(r'^\s*(?://.*|/\*.*?\*/|#\s*include\b.*)?$')


def enabled(info=None, args=None):
    """Strictly opt-in gate; never auto-enabled unless explicitly requested."""
    env = os.environ.get(ENV_FLAG)
    if env is not None:
        return env == '1'
    if getattr(args, 'regional_assembly', False):
        return True
    return bool(info and info.get('regional_assembly') is True)


def contains_unresolved(src):
    """True if src still carries any explicit M04 unresolved-region marker."""
    return bool(src and ANY_UNRESOLVED_RE.search(src))


def is_submission_eligible(src, unresolved=()):
    """An assembled file is eligible only when zero regions remain unresolved."""
    return bool(src) and not unresolved and not contains_unresolved(src)


@dataclass(frozen=True)
class SwitchInfo:
    dispatch_idx: int
    cmp_idx: int
    index_reg: int
    count: int
    default_idx: int | None
    table_start: int
    table_end: int
    slot_targets: tuple[int, ...]
    arm_targets: tuple[int, ...]


@dataclass(frozen=True)
class BasicBlock:
    bid: int
    start_idx: int
    end_idx: int
    succs: tuple[int, ...]
    preds: tuple[int, ...]
    calls: tuple[tuple[int, str], ...]
    indirect_calls: tuple[int, ...]
    exits: tuple[tuple[int, str], ...]
    switch: SwitchInfo | None


@dataclass(frozen=True)
class LoopInfo:
    header_bid: int
    blocks: frozenset[int]
    back_edges: tuple[tuple[int, int], ...]
    exits: tuple[tuple[int, int], ...]
    depth: int
    parent_header: int | None


@dataclass(frozen=True)
class Region:
    rid: str
    kind: str
    block_ids: tuple[int, ...]
    start_idx: int
    end_idx: int
    word_count: int
    entry_labels: tuple[tuple[int, str], ...]
    exit_labels: tuple[tuple[int, str, str], ...]
    calls: tuple[tuple[int, str], ...]
    indirect_calls: tuple[int, ...]
    exits: tuple[tuple[int, str], ...]
    switches: tuple[int, ...]
    nested_loops: tuple[LoopInfo, ...]
    switch_arms: tuple[tuple[int, str, tuple[tuple[tuple[int, ...], int, str], ...]], ...]
    live_in_regs: tuple[str, ...]
    live_out_regs: tuple[str, ...]


@dataclass(frozen=True)
class BlockMap:
    start: int
    word_count: int
    words: tuple[int, ...]
    lines: tuple[str, ...]
    blocks: tuple[BasicBlock, ...]
    loops: tuple[LoopInfo, ...]
    switches: tuple[SwitchInfo, ...]
    table_indices: frozenset[int]
    regions: tuple[Region, ...]
    ambiguous: str = ''

    @property
    def ok(self):
        return not self.ambiguous and len(self.regions) >= 2


@dataclass(frozen=True)
class RegionSnapshot:
    rid: str
    covered_calls: frozenset[tuple[int, str]]
    total_calls: int
    covered_exits: frozenset[int]
    total_exits: int
    covered_switches: frozenset[int]
    total_switches: int

    @property
    def covered_anchors(self):
        return len(self.covered_calls) + len(self.covered_exits) + len(self.covered_switches)

    @property
    def total_anchors(self):
        return self.total_calls + self.total_exits + self.total_switches


@dataclass(frozen=True)
class DamageReport:
    rid: str
    lost_calls: tuple[tuple[int, str], ...]
    lost_exits: tuple[int, ...]
    lost_switches: tuple[int, ...]
    before: int
    after: int


def _signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def _packet_listing(packet_text):
    """Return (start, words, lines) from the checked row packet, or None."""
    parsed = beta_switch.packet_words(packet_text)
    if not parsed:
        return None
    start, words = parsed
    head = packet_text.split('\n', 2)
    raw_lines = head[2].split('\n', len(words))[:len(words)]
    return start, words, tuple(line.rstrip('\r') for line in raw_lines)


def _validate_switches(start, words):
    """Validate every bctr/bcctr jump table strictly; reject any ambiguous jump."""
    n = len(words)
    edges = beta_switch._local_edges(start, words)
    switches = {}
    table_indices = set()
    dispatch_ranges = []
    for i, w in enumerate(words):
        if (w >> 26) != 19 or ((w >> 1) & 1023) != 528 or (w & 1) != 0:
            continue
        if w != beta_switch.BCTR:
            return None, None, 'conditional indirect jump (bcctr) at +0x%X' % (4 * i)
        d = beta_switch._dispatch(words, i, edges) if i >= 7 else None
        if d is None:
            return None, None, 'unvalidated indirect jump (bctr) at +0x%X' % (4 * i)
        first = d.end + 1
        stop = first + d.count
        if d.table != start + 4 * first or d.count > beta_switch.MAX_SLOTS or stop > n:
            return None, None, 'out-of-line or truncated jump table at +0x%X' % (4 * i)
        if any(k in table_indices or k in edges for k in range(first, stop)):
            return None, None, 'overlapping or entered jump table at +0x%X' % (4 * i)
        slots = []
        for k in range(first, stop):
            target = words[k]
            off = target - start
            if off % 4 != 0 or not (0 <= off < 4 * n):
                return None, None, 'invalid jump-table target at +0x%X' % (4 * k)
            slots.append(off // 4)
        table_indices.update(range(first, stop))
        dispatch_ranges.append((d.cmp, d.end))
        seen = []
        for t in slots:
            if t not in seen:
                seen.append(t)
        switches[i] = SwitchInfo(
            dispatch_idx=i,
            cmp_idx=d.cmp,
            index_reg=d.index,
            count=d.count,
            default_idx=d.above,
            table_start=first,
            table_end=stop,
            slot_targets=tuple(slots),
            arm_targets=tuple(seen),
        )
    for sw in switches.values():
        for k in range(sw.cmp_idx, sw.dispatch_idx + 1):
            if k in table_indices:
                return None, None, 'switch dispatch overlaps table at +0x%X' % (4 * k)
        if sw.default_idx is not None and sw.default_idx in table_indices:
            return None, None, 'switch default enters table at +0x%X' % (4 * sw.dispatch_idx)
        for t in sw.arm_targets:
            if t in table_indices:
                return None, None, 'switch arm enters table at +0x%X' % (4 * sw.dispatch_idx)
            for cmp_i, end_i in dispatch_ranges:
                if cmp_i < t <= end_i:
                    return None, None, 'switch arm enters mid-dispatch at +0x%X' % (4 * t)
    return switches, frozenset(table_indices), ''


def _decode_insn_flow(i, w, start, n, table_indices, switches):
    """Decode proven control flow of word i: (term, succs, call, icall, exit_desc, err)."""
    op = w >> 26
    end = start + 4 * n
    if op == 0:
        return True, (), None, False, None, 'non-instruction word at +0x%X' % (4 * i)
    if op == 18:
        lk, aa = w & 1, (w >> 1) & 1
        disp = _signed(w & 0x03fffffc, 26)
        target = ((0 if aa else start + 4 * i) + disp) & 0xffffffff
        if lk:
            if start <= target < end:
                return True, (), None, False, None, 'internal linked branch at +0x%X' % (4 * i)
            if i + 1 >= n or i + 1 in table_indices:
                return True, (), None, False, None, 'unterminated call at +0x%X' % (4 * i)
            return False, (i + 1,), '%08X' % target, False, None, ''
        if start <= target < end:
            off = target - start
            t_idx = off // 4
            if off % 4 != 0 or t_idx in table_indices:
                return True, (), None, False, None, 'branch into table or unaligned target at +0x%X' % (4 * i)
            return True, (t_idx,), None, False, None, ''
        return True, (), None, False, 'b 0x%08X' % target, ''
    if op == 16:
        lk, aa, bo = w & 1, (w >> 1) & 1, (w >> 21) & 31
        if lk:
            return True, (), None, False, None, 'linked conditional branch at +0x%X' % (4 * i)
        disp = _signed(w & 0xfffc, 16)
        target = ((0 if aa else start + 4 * i) + disp) & 0xffffffff
        uncond = (bo & 0x14) == 0x14
        if start <= target < end:
            off = target - start
            t_idx = off // 4
            if off % 4 != 0 or t_idx in table_indices:
                return True, (), None, False, None, 'conditional branch into table at +0x%X' % (4 * i)
            if uncond:
                return True, (t_idx,), None, False, None, ''
            if i + 1 >= n or i + 1 in table_indices:
                return True, (), None, False, None, 'unterminated fallthrough at +0x%X' % (4 * i)
            return True, (i + 1, t_idx), None, False, None, ''
        exit_desc = 'bc 0x%08X' % target
        if uncond:
            return True, (), None, False, exit_desc, ''
        if i + 1 >= n or i + 1 in table_indices:
            return True, (), None, False, None, 'unterminated fallthrough at +0x%X' % (4 * i)
        return True, (i + 1,), None, False, exit_desc, ''
    if op == 19:
        xo, lk, bo = (w >> 1) & 1023, w & 1, (w >> 21) & 31
        if xo == 16:
            if lk:
                if i + 1 >= n or i + 1 in table_indices:
                    return True, (), None, False, None, 'unterminated indirect call at +0x%X' % (4 * i)
                return False, (i + 1,), None, True, None, ''
            if (bo & 0x14) == 0x14:
                return True, (), None, False, 'blr', ''
            if i + 1 >= n or i + 1 in table_indices:
                return True, (), None, False, None, 'unterminated conditional return at +0x%X' % (4 * i)
            return True, (i + 1,), None, False, 'bclr', ''
        if xo == 528:
            if lk:
                if i + 1 >= n or i + 1 in table_indices:
                    return True, (), None, False, None, 'unterminated indirect call at +0x%X' % (4 * i)
                return False, (i + 1,), None, True, None, ''
            sw = switches.get(i)
            if not sw:
                return True, (), None, False, None, 'unvalidated indirect jump at +0x%X' % (4 * i)
            return True, sw.arm_targets, None, False, None, ''
    if i + 1 >= n or i + 1 in table_indices:
        return True, (), None, False, None, 'unterminated fallthrough at +0x%X' % (4 * i)
    return False, (i + 1,), None, False, None, ''


def _tarjan_sccs(num_blocks, succs):
    """Return strongly connected components of the reachable block graph."""
    index = 0
    indices, low, on_stack, stack, sccs = {}, {}, set(), [], []
    for root in range(num_blocks):
        if root in indices:
            continue
        call_stack = [(root, 0)]
        indices[root] = low[root] = index
        index += 1
        stack.append(root)
        on_stack.add(root)
        while call_stack:
            v, pos = call_stack[-1]
            if pos < len(succs[v]):
                call_stack[-1] = (v, pos + 1)
                w = succs[v][pos]
                if w not in indices:
                    indices[w] = low[w] = index
                    index += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    low[v] = min(low[v], indices[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    low[parent] = min(low[parent], low[v])
                if low[v] == indices[v]:
                    comp = []
                    while True:
                        node = stack.pop()
                        on_stack.remove(node)
                        comp.append(node)
                        if node == v:
                            break
                    sccs.append(frozenset(comp))
    return sccs


def _dominators(num_blocks, preds):
    """Compute exact dominator sets from entry block 0."""
    all_nodes = frozenset(range(num_blocks))
    dom = [frozenset((0,)) if b == 0 else all_nodes for b in range(num_blocks)]
    changed = True
    while changed:
        changed = False
        for b in range(1, num_blocks):
            if not preds[b]:
                continue
            new_dom = frozenset.intersection(*(dom[p] for p in preds[b])) | frozenset((b,))
            if new_dom != dom[b]:
                dom[b] = new_dom
                changed = True
    return dom


def _natural_loops(blocks, dom):
    """Identify natural loops and nesting depths; requires reducible CFG."""
    header_edges = defaultdict(list)
    for b in blocks:
        for s in b.succs:
            if s in dom[b.bid]:
                header_edges[s].append((b.bid, s))
    raw_loops = {}
    for header, edges in header_edges.items():
        body = {header}
        work = deque()
        for tail, _ in edges:
            if tail not in body:
                body.add(tail)
                work.append(tail)
        while work:
            cur = work.popleft()
            for p in blocks[cur].preds:
                if p not in body:
                    body.add(p)
                    work.append(p)
        raw_loops[header] = (frozenset(body), tuple(sorted(edges)))
    loops = []
    for header, (body, edges) in sorted(raw_loops.items()):
        supers = [h for h, (other, _) in raw_loops.items() if h != header and body < other]
        parent = min(supers, key=lambda h: len(raw_loops[h][0])) if supers else None
        exits = tuple(sorted((u, v) for u in body for v in blocks[u].succs if v not in body))
        loops.append(LoopInfo(
            header_bid=header,
            blocks=body,
            back_edges=edges,
            exits=exits,
            depth=len(supers),
            parent_header=parent,
        ))
    return tuple(loops)


_SKIP_REGS = frozenset({'r0', 'r1', 'r2', 'r13'})
_VOLATILE_GPRS = frozenset('r%d' % i for i in range(3, 13))


def _word_def_use(w):
    """Conservative (defs, uses) GPR summary from one raw PPC instruction word."""
    op = w >> 26
    rD = (w >> 21) & 31
    rA = (w >> 16) & 31
    rB = (w >> 11) & 31
    defs, uses = set(), set()
    if op == 18 and (w & 1):  # bl/bla
        return _VOLATILE_GPRS, frozenset({'r3', 'r4', 'r5', 'r6'})
    if op == 19:
        xo = (w >> 1) & 1023
        if xo in (16, 528) and (w & 1):  # bctrl / blrl
            return _VOLATILE_GPRS, frozenset({'r3', 'r4', 'r5', 'r6'})
        return frozenset(), frozenset()
    if op in (32, 33, 34, 35, 40, 41, 42, 43, 58):  # integer loads
        defs.add('r%d' % rD)
        if rA:
            uses.add('r%d' % rA)
        if op in (33, 35, 41, 43) or (op == 58 and (w & 3) == 1):
            defs.add('r%d' % rA)
    elif op in (36, 37, 38, 39, 44, 45, 62):  # integer stores
        uses.add('r%d' % rD)
        if rA:
            uses.add('r%d' % rA)
        if op in (37, 39, 45) or (op == 62 and (w & 3) == 1):
            defs.add('r%d' % rA)
    elif op in (48, 49, 50, 51, 52, 53, 54, 55):  # FP load/store
        if rA:
            uses.add('r%d' % rA)
    elif op in (7, 8, 12, 13, 14, 15):  # mulli, subfic, addic, addi, addis
        defs.add('r%d' % rD)
        if rA or op not in (14, 15):
            uses.add('r%d' % rA)
    elif op in (10, 11):  # cmpli, cmpi
        uses.add('r%d' % rA)
    elif op in (20, 21, 23, 24, 25, 26, 27, 28, 29, 30):  # rotate / logical imm
        defs.add('r%d' % rA)
        uses.add('r%d' % rD)
        if op == 20:  # rlwimi also reads destination
            uses.add('r%d' % rA)
    elif op == 31:
        xo = (w >> 1) & 1023
        if xo in (0, 32):  # cmp, cmpl
            uses.update(('r%d' % rA, 'r%d' % rB))
        elif xo in (23, 55, 87, 119, 279, 311, 343, 375, 21, 53):  # indexed loads
            defs.add('r%d' % rD)
            if rA:
                uses.add('r%d' % rA)
            uses.add('r%d' % rB)
        elif xo in (151, 183, 215, 247, 407, 439, 149, 181):  # indexed stores
            uses.update(('r%d' % rD, 'r%d' % rB))
            if rA:
                uses.add('r%d' % rA)
        elif xo in (24, 26, 28, 60, 124, 284, 316, 412, 444, 476, 536, 792, 824, 922, 954, 986):
            # shift / logical / extend write rA, read rS (rD field) and optionally rB
            defs.add('r%d' % rA)
            uses.add('r%d' % rD)
            if xo not in (26, 824, 922, 954, 986):
                uses.add('r%d' % rB)
        elif xo == 467:  # mtspr (mtctr, mtlr)
            uses.add('r%d' % rD)
        elif xo == 339:  # mfspr
            defs.add('r%d' % rD)
        else:  # add, subf, mul, div, etc.
            defs.add('r%d' % rD)
            uses.update(('r%d' % rA, 'r%d' % rB))
    return frozenset(defs - _SKIP_REGS), frozenset(uses - _SKIP_REGS)


def _block_liveness(blocks, words):
    """Return (live_in, live_out) sets per block id."""
    b_use, b_def = [], []
    for b in blocks:
        used, defined = set(), set()
        for idx in range(b.start_idx, b.end_idx):
            d, u = _word_def_use(words[idx])
            used.update(u - defined)
            defined.update(d)
        b_use.append(frozenset(used))
        b_def.append(frozenset(defined))
    live_in = [set(u) for u in b_use]
    live_out = [set() for _ in blocks]
    changed = True
    while changed:
        changed = False
        for b in reversed(blocks):
            out = set()
            for s in b.succs:
                out.update(live_in[s])
            inn = set(b_use[b.bid]) | (out - b_def[b.bid])
            if out != live_out[b.bid] or inn != live_in[b.bid]:
                live_out[b.bid] = out
                live_in[b.bid] = inn
                changed = True
    return [frozenset(x) for x in live_in], [frozenset(x) for x in live_out]


def _reg_sort_key(name):
    return (name[0], int(name[1:]))


def _group_switch_arms(blocks, sw, idx_to_bid, dom, claimed):
    """Partition switch arm blocks (excluding default and join blocks) into arm groups."""
    default_bid = idx_to_bid.get(sw.default_idx) if sw.default_idx is not None else None
    arm_ordinals = defaultdict(list)
    for ordinal, t_idx in enumerate(sw.slot_targets):
        arm_ordinals[idx_to_bid[t_idx]].append(ordinal)
    arms = []
    for t_idx in sw.arm_targets:
        t_bid = idx_to_bid[t_idx]
        if t_bid in claimed or t_bid == default_bid:
            continue
        arm_bids = sorted(b.bid for b in blocks if b.bid not in claimed and t_bid in dom[b.bid])
        if not arm_bids:
            continue
        arms.append((tuple(arm_ordinals[t_bid]), t_bid, tuple(arm_bids)))
    if not arms:
        return []
    groups = []
    cur_arms, cur_bids, cur_words = [], [], 0
    for ordinals, t_bid, arm_bids in arms:
        arm_words = sum(blocks[b].end_idx - blocks[b].start_idx for b in arm_bids)
        if cur_arms and (len(cur_arms) >= MAX_ARMS_PER_GROUP or cur_words + arm_words > TARGET_REGION_WORDS):
            groups.append((tuple(cur_arms), tuple(sorted(set(cur_bids)))))
            cur_arms, cur_bids, cur_words = [], [], 0
        cur_arms.append((ordinals, t_bid))
        cur_bids.extend(arm_bids)
        cur_words += arm_words
    if cur_arms:
        groups.append((tuple(cur_arms), tuple(sorted(set(cur_bids)))))
    return groups


def _merge_excess_regions(specs, blocks):
    """Merge smallest adjacent compatible regions until <= MAX_REGIONS."""
    specs = list(specs)
    while len(specs) > MAX_REGIONS:
        best_i, best_cost = None, None
        for i in range(len(specs) - 1):
            a_kind, a_bids, a_sw = specs[i]
            b_kind, b_bids, b_sw = specs[i + 1]
            same_straight = a_kind == b_kind == 'straight-line'
            same_switch = a_kind == b_kind == 'switch-arms' and a_sw and b_sw and a_sw[0][0] == b_sw[0][0]
            if not (same_straight or same_switch):
                continue
            cost = sum(blocks[b].end_idx - blocks[b].start_idx for b in a_bids + b_bids)
            if best_cost is None or cost < best_cost:
                best_cost, best_i = cost, i
        if best_i is None:
            break
        a_kind, a_bids, a_sw = specs[best_i]
        b_kind, b_bids, b_sw = specs[best_i + 1]
        merged_bids = tuple(sorted(set(a_bids) | set(b_bids)))
        if a_kind == 'switch-arms':
            disp, def_lbl, arms_a = a_sw[0]
            _, _, arms_b = b_sw[0]
            merged_sw = ((disp, def_lbl, arms_a + arms_b),)
        else:
            merged_sw = ()
        specs[best_i:best_i + 2] = [(a_kind, merged_bids, merged_sw)]
    return specs


def _build_regions(start, blocks, loops, switches, idx_to_bid, dom, live_in, live_out):
    """Decompose reachable basic blocks into ordered loop / switch-arms / straight-line regions."""
    claimed = set()
    specs = []  # (kind, block_ids, switch_arm_meta)

    # 1. Top-level natural loops (keeping nested loops intact inside their outer loop).
    for lp in loops:
        if lp.parent_header is not None:
            continue
        bids = tuple(sorted(lp.blocks))
        if any(b in claimed for b in bids):
            continue
        claimed.update(bids)
        specs.append(('loop', bids, ()))

    # 2. Switch arm groups for switches outside top-level loops.
    for sw in switches:
        disp_bid = next((b.bid for b in blocks if b.switch is sw), None)
        if disp_bid is None or disp_bid in claimed:
            continue
        default_lbl = (
            'L_%08X' % (start + 4 * sw.default_idx) if sw.default_idx is not None else 'LR (return)'
        )
        for group_arms, group_bids in _group_switch_arms(blocks, sw, idx_to_bid, dom, claimed):
            claimed.update(group_bids)
            arm_meta = tuple(
                (ords, 4 * blocks[t_bid].start_idx, 'L_%08X' % (start + 4 * blocks[t_bid].start_idx))
                for ords, t_bid in group_arms
            )
            specs.append(('switch-arms', group_bids, ((4 * sw.dispatch_idx, default_lbl, arm_meta),)))

    # 3. Remaining unclaimed blocks grouped into ordered straight-line/acyclic regions.
    unclaimed = [b.bid for b in blocks if b.bid not in claimed]
    if unclaimed:
        cur, cur_words = [], 0
        for bid in unclaimed:
            w_cnt = blocks[bid].end_idx - blocks[bid].start_idx
            gap_break = bool(cur and any(k in claimed for k in range(cur[-1] + 1, bid)))
            size_break = bool(cur and cur_words >= MIN_REGION_WORDS and cur_words + w_cnt > TARGET_REGION_WORDS)
            if gap_break or size_break:
                specs.append(('straight-line', tuple(cur), ()))
                cur, cur_words = [], 0
            cur.append(bid)
            cur_words += w_cnt
        if cur:
            specs.append(('straight-line', tuple(cur), ()))

    specs.sort(key=lambda item: blocks[item[1][0]].start_idx)
    specs = _merge_excess_regions(specs, blocks)

    bid_to_rid = {}
    for idx, (_, bids, _) in enumerate(specs, 1):
        rid = 'R%d' % idx
        for b in bids:
            bid_to_rid[b] = rid

    regions = []
    for idx, (kind, bids, sw_meta) in enumerate(specs, 1):
        rid = 'R%d' % idx
        bset = set(bids)
        entry_labels = []
        exit_labels = []
        calls, icalls, exits, sw_offs = [], [], [], []
        in_regs, out_regs = set(), set()
        for b in bids:
            blk = blocks[b]
            if b == 0 or any(p not in bset for p in blk.preds):
                if b != 0:
                    entry_labels.append((4 * blk.start_idx, 'L_%08X' % (start + 4 * blk.start_idx)))
                in_regs.update(live_in[b])
            for s in blk.succs:
                if s not in bset:
                    target_addr = start + 4 * blocks[s].start_idx
                    exit_labels.append((4 * (blk.end_idx - 1), 'L_%08X' % target_addr, bid_to_rid[s]))
                    out_regs.update(live_out[b] & live_in[s])
            calls.extend(blk.calls)
            icalls.extend(blk.indirect_calls)
            exits.extend(blk.exits)
            if blk.switch:
                sw_offs.append(4 * blk.switch.dispatch_idx)
        nested = tuple(lp for lp in loops if lp.blocks <= bset)
        regions.append(Region(
            rid=rid,
            kind=kind,
            block_ids=bids,
            start_idx=blocks[bids[0]].start_idx,
            end_idx=blocks[bids[-1]].end_idx,
            word_count=sum(blocks[b].end_idx - blocks[b].start_idx for b in bids),
            entry_labels=tuple(sorted(set(entry_labels))),
            exit_labels=tuple(sorted(set(exit_labels))),
            calls=tuple(calls),
            indirect_calls=tuple(icalls),
            exits=tuple(exits),
            switches=tuple(sw_offs),
            nested_loops=nested,
            switch_arms=sw_meta,
            live_in_regs=tuple(sorted(in_regs, key=_reg_sort_key)),
            live_out_regs=tuple(sorted(out_regs, key=_reg_sort_key)),
        ))
    return tuple(regions)


def extract_map(packet_text):
    """Extract a conservative PPC block & region map from a validated packet."""
    listing = _packet_listing(packet_text)
    if not listing:
        return BlockMap(0, 0, (), (), (), (), (), frozenset(), (), ambiguous='invalid packet listing')
    start, words, lines = listing
    n = len(words)
    switches_by_idx, table_indices, err = _validate_switches(start, words)
    if err:
        return BlockMap(start, n, words, lines, (), (), (), frozenset(), (), ambiguous=err)
    if 0 in table_indices:
        return BlockMap(start, n, words, lines, (), (), (), table_indices, (), ambiguous='entry inside table')

    # Reachability BFS from entry 0, validating every reachable instruction conservatively.
    decoded = {}
    reachable = set()
    leaders = {0}
    work = deque([0])
    while work:
        i = work.popleft()
        if i in reachable:
            continue
        reachable.add(i)
        term, succs, call, icall, exit_desc, ferr = _decode_insn_flow(
            i, words[i], start, n, table_indices, switches_by_idx)
        if ferr:
            return BlockMap(start, n, words, lines, (), (), (), table_indices, (), ambiguous=ferr)
        decoded[i] = (term, succs, call, icall, exit_desc)
        if term:
            for t in succs:
                leaders.add(t)
        for t in succs:
            if t not in reachable:
                work.append(t)

    # Reject unreachable non-nop code (could indicate an unrecovered indirect jump target).
    for i in range(n):
        if i not in reachable and i not in table_indices and words[i] != NOP_WORD:
            return BlockMap(
                start, n, words, lines, (), (), (), table_indices, (),
                ambiguous='unreachable non-nop code at +0x%X' % (4 * i),
            )

    # Partition reachable instructions into basic blocks.
    sorted_leaders = sorted(leaders & reachable)
    spans = []
    for li in sorted_leaders:
        j = li
        while j in reachable:
            term = decoded[j][0]
            j += 1
            if term or j in leaders or j not in reachable:
                break
        spans.append((li, j))

    idx_to_bid = {s: bid for bid, (s, _) in enumerate(spans)}
    raw_succs = []
    raw_preds = defaultdict(list)
    for bid, (s_idx, e_idx) in enumerate(spans):
        last = e_idx - 1
        succ_bids = []
        for t in decoded[last][1]:
            tb = idx_to_bid.get(t)
            if tb is None:
                return BlockMap(
                    start, n, words, lines, (), (), (), table_indices, (),
                    ambiguous='branch lands mid-block at +0x%X' % (4 * t),
                )
            if tb not in succ_bids:
                succ_bids.append(tb)
                raw_preds[tb].append(bid)
        raw_succs.append(tuple(succ_bids))

    blocks = []
    for bid, (s_idx, e_idx) in enumerate(spans):
        calls, icalls, exits = [], [], []
        for idx in range(s_idx, e_idx):
            _, _, call, icall, exit_desc = decoded[idx]
            if call:
                calls.append((4 * idx, call))
            if icall:
                icalls.append(4 * idx)
            if exit_desc:
                exits.append((4 * idx, exit_desc))
        sw = switches_by_idx.get(e_idx - 1)
        blocks.append(BasicBlock(
            bid=bid,
            start_idx=s_idx,
            end_idx=e_idx,
            succs=raw_succs[bid],
            preds=tuple(sorted(set(raw_preds[bid]))),
            calls=tuple(calls),
            indirect_calls=tuple(icalls),
            exits=tuple(exits),
            switch=sw,
        ))
    blocks = tuple(blocks)

    # Check reducibility: every nontrivial SCC must have exactly one entry node.
    for scc in _tarjan_sccs(len(blocks), raw_succs):
        has_cycle = len(scc) > 1 or any(b in blocks[b].succs for b in scc)
        if not has_cycle:
            continue
        entries = {b for b in scc if b == 0 or any(p not in scc for p in blocks[b].preds)}
        if len(entries) != 1:
            return BlockMap(
                start, n, words, lines, blocks, (), tuple(switches_by_idx.values()), table_indices, (),
                ambiguous='irreducible multi-entry loop',
            )

    dom = _dominators(len(blocks), [b.preds for b in blocks])
    loops = _natural_loops(blocks, dom)
    live_in, live_out = _block_liveness(blocks, words)
    switches = tuple(sorted(switches_by_idx.values(), key=lambda s: s.dispatch_idx))
    regions = _build_regions(start, blocks, loops, switches, idx_to_bid, dom, live_in, live_out)
    if len(regions) < 2:
        return BlockMap(
            start, n, words, lines, blocks, loops, switches, table_indices, regions,
            ambiguous='not decomposable into multiple regions',
        )
    return BlockMap(start, n, words, lines, blocks, loops, switches, table_indices, regions, ambiguous='')


def evaluate_regions(block_map, out, completed_ids=(), prev_snapshots=None):
    """Measure per-region anchor coverage from a stock match.py listing and detect damage."""
    cov = coverage_feedback.analyze(out)
    if not cov.get('known_target'):
        return {}, []
    missing_calls = set(cov.get('missing_calls') or ())
    missing_exits = {off for off, _ in (cov.get('missing_exits') or ())}
    missing_switches = set(cov.get('missing_switches') or ())
    snapshots = {}
    for reg in block_map.regions:
        cov_calls = frozenset(c for c in reg.calls if c not in missing_calls)
        cov_exits = frozenset(off for off, _ in reg.exits if off not in missing_exits)
        cov_sw = frozenset(off for off in reg.switches if off not in missing_switches)
        snapshots[reg.rid] = RegionSnapshot(
            rid=reg.rid,
            covered_calls=cov_calls,
            total_calls=len(reg.calls),
            covered_exits=cov_exits,
            total_exits=len(reg.exits),
            covered_switches=cov_sw,
            total_switches=len(reg.switches),
        )
    damage = []
    if prev_snapshots:
        for rid in completed_ids:
            prev = prev_snapshots.get(rid)
            cur = snapshots.get(rid)
            if not prev or not cur:
                continue
            lost_calls = tuple(sorted(prev.covered_calls - cur.covered_calls))
            lost_exits = tuple(sorted(prev.covered_exits - cur.covered_exits))
            lost_switches = tuple(sorted(prev.covered_switches - cur.covered_switches))
            if lost_calls or lost_exits or lost_switches:
                damage.append(DamageReport(
                    rid=rid,
                    lost_calls=lost_calls,
                    lost_exits=lost_exits,
                    lost_switches=lost_switches,
                    before=prev.covered_anchors,
                    after=cur.covered_anchors,
                ))
    return snapshots, damage


def net_loss(before, after):
    """Whether a build covers no more anchors in all than the one before it did.

    Calls in an unlinked build carry no target, so when a region adds code the aligner may pair an old call with
    another row. An anchor that moved that way is not damage; only a build that gained nothing for it is undone."""
    return sum(x.covered_anchors for x in after.values()) <= sum(x.covered_anchors for x in before.values())


def _region_brief(reg, block_map):
    """One-paragraph factual description of one planned region."""
    parts = [
        '%s [%s, +0x%X..+0x%X, %d words]' % (
            reg.rid, reg.kind, 4 * reg.start_idx, 4 * (reg.end_idx - 1), reg.word_count
        )
    ]
    if reg.entry_labels:
        parts.append('entry labels: ' + ', '.join('%s (+0x%X)' % (lbl, off) for off, lbl in reg.entry_labels))
    if reg.exit_labels:
        parts.append('exits to: ' + ', '.join('%s (%s)' % (lbl, tgt) for _, lbl, tgt in reg.exit_labels))
    if reg.calls:
        shown = ', '.join('+0x%X Sub_%s' % (off, addr) for off, addr in reg.calls[:6])
        if len(reg.calls) > 6:
            shown += ' (+%d more)' % (len(reg.calls) - 6)
        parts.append('calls: ' + shown)
    if reg.exits:
        parts.append('function exits: ' + ', '.join('+0x%X %s' % (off, desc) for off, desc in reg.exits[:4]))
    if reg.nested_loops:
        desc = []
        for lp in reg.nested_loops:
            h_off = 4 * block_map.blocks[lp.header_bid].start_idx
            backs = ', '.join('+0x%X' % (4 * (block_map.blocks[u].end_idx - 1)) for u, _ in lp.back_edges)
            desc.append('depth %d header +0x%X (back-edge %s)' % (lp.depth, h_off, backs))
        parts.append('loops: ' + '; '.join(desc))
    if reg.switch_arms:
        for disp_off, def_lbl, arms in reg.switch_arms:
            arm_str = ', '.join(
                'cases %s->%s' % ('/'.join(str(o) for o in ords), lbl)
                for ords, _, lbl in arms
            )
            parts.append('switch +0x%X (default %s): %s' % (disp_off, def_lbl, arm_str))
    if reg.live_in_regs or reg.live_out_regs:
        parts.append('approx cross-region GPRs: in [%s], out [%s]' % (
            ', '.join(reg.live_in_regs[:8]) or 'none',
            ', '.join(reg.live_out_regs[:8]) or 'none',
        ))
    return '- ' + '; '.join(parts)


def skeleton_prompt(block_map, addr, left):
    """Prompt asking Flash for a shared declaration table and control-flow skeleton."""
    markers = ', '.join(UNRESOLVED_FMT % reg.rid for reg in block_map.regions)
    lines = [
        '\n\nRegional assembly mode (M04): build this large function in %d sections instead of one draft.'
        % len(block_map.regions),
        'Step 1 (skeleton): send one ```cpp block, `symbol:` and `flags:` containing:',
        '1. The shared declaration table (structs, extern globals, `Sub_XXXXXXXX` prototypes, shared locals) '
        'with `%s` right before the function definition so later regions can append declarations if needed.'
        % DECL_MARKER,
        '2. The function with its signature and the locals several regions share. Regions are filled in address order, '
        'so list their markers in that order; each region writes its own labels, branches and exits later.',
        '3. Every planned region placed as its exact explicit unresolved marker once: %s.' % markers,
        'Give every padding array a plain positive size (`char pad_20[0x10];`), never a subtraction: a zero or negative '
        'size does not compile.',
        'Do NOT fill the detailed region bodies yet; unresolved regions stay explicit and ineligible for submission '
        'until every region is filled in subsequent replies.',
        'Planned conservative region map (proven branches, calls, loops and validated jump tables only):',
    ]
    lines.extend(_region_brief(reg, block_map) for reg in block_map.regions)
    lines.append('%d compiles left for this row.' % left)
    return '\n'.join(lines)


def _region_words_snippet(reg, block_map):
    """Bounded instruction listing for only this region's blocks."""
    out = []
    for bid in reg.block_ids:
        blk = block_map.blocks[bid]
        out.append('  ; block B%d (+0x%X..+0x%X)' % (bid, 4 * blk.start_idx, 4 * (blk.end_idx - 1)))
        for idx in range(blk.start_idx, blk.end_idx):
            out.append('  ' + block_map.lines[idx])
            if len(out) >= MAX_SNIPPET_WORDS:
                out.append('  ; ... (truncated; see full packet above)')
                return '\n'.join(out)
    return '\n'.join(out)


def _shared_decl_summary(skeleton, sym, max_lines=160):
    """Every shared declaration plus the signature and shared locals, as the next region compiles against them."""
    span = _function_span(skeleton, sym)
    if span:
        first = UNRESOLVED_MARKER_RE.search(skeleton, span[1])
        src = skeleton[:first.start() if first else span[1] + 1]
    else:
        src = skeleton.split(DECL_MARKER, 1)[0]
    lines = [l for l in src.replace(DECL_MARKER, '').splitlines() if l.strip()]
    if not lines:
        return ''
    if len(lines) > max_lines:   # the newest declarations and the signature are last
        lines = ['// ... (%d earlier lines)' % (len(lines) - max_lines)] + lines[-max_lines:]
    return 'Current shared declarations, signature and locals:\n```cpp\n%s\n```' % '\n'.join(lines)


def region_prompt(block_map, reg, idx, completed_ids, unresolved_ids, left, feedback_note='', decl_summary=''):
    """Focused prompt asking Flash to fill one complete region."""
    lines = [
        'Regional assembly step %d/%d: fill ONLY region %s (%s).' % (
            idx, len(block_map.regions), reg.rid, reg.kind
        ),
        _region_brief(reg, block_map),
        'Completed regions so far: %s. Still unresolved: %s.' % (
            ', '.join(completed_ids) or 'none',
            ', '.join(unresolved_ids) or 'none',
        ),
    ]
    if decl_summary:
        lines.append(decl_summary)
    lines.extend([
        'Target words for %s:' % reg.rid,
        _region_words_snippet(reg, block_map),
        'Reply format:',
        '- Put ONLY the C++ code replacing `%s` inside one ```region (or ```cpp) block.' % (UNRESOLVED_FMT % reg.rid),
        '- If %s needs new shared extern/struct/prototype declarations, put them in an optional ```declarations block. '
        'To add a field to a struct already declared, send the whole struct again with every field it has. A global or '
        'function already declared keeps its type: cast where you use it.' % reg.rid,
        '- A local that another region also uses goes in an optional ```locals block, declared without a value. Put '
        "this region's own locals inside `{ }`.",
        '- Write every instruction group of this region as real code. An empty or comment-only body is refused.',
        '- Preserve cross-region variables, labels, exits, and all previously completed regions. '
        'Do not emit any `M04_UNRESOLVED_REGION` marker.',
        '%d compiles left for this row.' % left,
    ])
    if feedback_note:
        lines.insert(0, feedback_note)
    return '\n'.join(lines)


def validate_skeleton(src, block_map):
    """Return (status, error_msg): 'ok', 'full_file', or 'invalid'."""
    expected = [reg.rid for reg in block_map.regions]
    found = UNRESOLVED_MARKER_RE.findall(src)
    if not found and not contains_unresolved(src):
        return 'full_file', ''
    missing = [rid for rid in expected if found.count(rid) == 0]
    dups = [rid for rid in expected if found.count(rid) > 1]
    extra = sorted(set(found) - set(expected))
    if missing or dups or extra:
        parts = []
        if missing:
            parts.append('missing markers: ' + ', '.join(missing))
        if dups:
            parts.append('duplicate markers: ' + ', '.join(dups))
        if extra:
            parts.append('unknown markers: ' + ', '.join(extra))
        return 'invalid', 'Skeleton region markers invalid (%s).' % '; '.join(parts)
    # Check for stray partial/malformed unresolved marker tokens outside the exact expected markers.
    stripped = UNRESOLVED_MARKER_RE.sub('', src)
    if contains_unresolved(stripped):
        return 'invalid', 'Skeleton contains malformed M04_UNRESOLVED_REGION marker.'
    return 'ok', ''


def parse_region_reply(reply):
    """Extract (body, extra_declarations, why, error) from one region reply; parse_locals reads its ```locals block."""
    decl_blocks = DECL_FENCE.findall(reply)
    extra_decl = '\n'.join(b.strip() for b in decl_blocks if b.strip())
    without_decl = LOCALS_FENCE.sub('', DECL_FENCE.sub('', reply))
    blocks = REGION_FENCE.findall(without_decl)
    if not blocks:
        return '', extra_decl, '', 'I need one ```region or ```cpp block with the C++ code for this region.'
    body = blocks[-1].strip('\r\n')
    if not body.strip():
        return '', extra_decl, '', 'The region code block was empty.'
    if contains_unresolved(body) or contains_unresolved(extra_decl):
        return '', extra_decl, '', 'Region replacement must not contain M04_UNRESOLVED_REGION markers.'
    if is_hollow(body):
        return '', extra_decl, '', ('The region body holds no code (only comments, braces or labels). Write the C++ for '
                                    'every instruction of this region.')
    m = TRY_LINE.search(without_decl)
    why = m.group(1).strip()[:120] if m else ''
    return body, extra_decl, why, ''


def parse_locals(reply):
    """The cross-region local declarations in a reply's ```locals blocks; '' when a marker is hidden in one."""
    text = '\n'.join(b.strip() for b in LOCALS_FENCE.findall(reply) if b.strip())
    return '' if contains_unresolved(text) else text


def _insert_declarations(src, decls):
    """Append shared declarations without disturbing leading comments or #include lines."""
    chunks = [d.strip() for d in decls if d and d.strip()]
    if not chunks:
        return src
    blob = '\n'.join(chunks)
    if DECL_MARKER in src:
        return src.replace(DECL_MARKER, blob + '\n' + DECL_MARKER, 1)
    lines = src.splitlines(keepends=True)
    pos = 0
    while pos < len(lines) and INCLUDE_OR_COMMENT.match(lines[pos].strip()):
        pos += 1
    return ''.join(lines[:pos]) + blob + '\n' + ''.join(lines[pos:])


_NOT_CODE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)
_SCALAR_RETURN = re.compile(
    r'(?:\b(?:int|unsigned|signed|char|short|long|float|double|bool|__int64|size_t|BOOL|DWORD|UINT)\b|\*\s*$)')
_GOTO = re.compile(r'\bgoto\s+([A-Za-z_]\w*)\s*;')
_LABEL = re.compile(r'(?:^|[;{}])\s*([A-Za-z_]\w*)\s*:(?!:)', re.M)
_ERROR_AT = re.compile(r'\((\d+)\)\s*:\s*(?:fatal )?error\b')


def _mask(src):
    """src with comments and literals blanked out, every offset and newline kept."""
    return _NOT_CODE.sub(lambda m: re.sub(r'[^\n]', ' ', m.group()), src)


def is_hollow(body):
    """True when a region body holds no code: only comments, braces, labels or (void)x statements."""
    code = re.sub(r'\(\s*void\s*\)\s*\w+\s*;', ' ', _mask(body))
    code = re.sub(r'\b(?!default\b)[A-Za-z_]\w*\s*:(?!:)', ' ', code)
    return not re.search(r'\w', code)


def _function_span(src, sym):
    """(start of the definition, its '{', its '}') for the function sym names, or None."""
    code = _mask(src)
    m = re.search(r'[^;{}]*\b%s\s*\([^;{}]*\)\s*(?:const\s*)?\{' % re.escape(sym or ''), code) if sym else None
    if not m:
        return None
    depth, start = 0, m.end() - 1
    for i in range(start, len(code)):
        depth += (code[i] == '{') - (code[i] == '}')
        if depth == 0:
            head = m.start() + len(m.group()) - len(m.group().lstrip())
            return head, start, i
    return None


def scaffold_partial(src, sym):
    """A compilable stand-in for a file with unresolved regions; used only for partial builds, never kept or submitted.

    Legal skeletons fail in cl for what the missing regions will supply: a label with nothing after it (C2143), a
    goto into a region not there yet (C2094) and a non-void function whose return is in the last region (C4716)."""
    if not contains_unresolved(src):
        return src
    src = UNRESOLVED_MARKER_RE.sub(lambda m: m.group() + ' ;', src)
    span = _function_span(src, sym)
    if not span:
        return src
    head, opening, end = span
    body = _mask(src)[opening + 1:end]
    labels = set(_LABEL.findall(body))
    tail = ['%s: ;' % name for name in dict.fromkeys(_GOTO.findall(body)) if name not in labels]
    returns = _mask(src)[head:opening].split(sym.split('::')[-1], 1)[0].splitlines()
    if _SCALAR_RETURN.search(returns[-1].strip() if returns else ''):
        tail.append('return 0;')
    return src[:end] + ''.join('\n    ' + x for x in tail) + '\n' + src[end:] if tail else src


def salvage_skeleton(src, sym, block_map):
    """The model's own declarations and signature around a plain body with each region marker once, or ''."""
    span = _function_span(src, sym)
    if not span:
        return ''
    head, opening, end = span
    before, after = src[:head], src[end + 1:]
    if contains_unresolved(before + after):
        return ''
    if DECL_MARKER not in before:
        before = before.rstrip('\n') + '\n\n' + DECL_MARKER + '\n'
    markers = '\n'.join('    ' + UNRESOLVED_FMT % reg.rid for reg in block_map.regions)
    return before + src[head:opening] + '{\n' + markers + '\n}' + after


def _statements(text):
    """Top-level declarations as (start, end) spans of text, each through its ';' or preprocessor line."""
    code, spans, depth, start = _mask(text), [], 0, None
    i = 0
    while i < len(code):
        c = code[i]
        if start is None:
            if c.isspace():
                i += 1
                continue
            if c == '#':
                end = code.find('\n', i)
                end = len(code) if end < 0 else end
                spans.append((i, end))
                i = end
                continue
            start = i
        depth += (c == '{') - (c == '}')
        if c == ';' and depth == 0:
            spans.append((start, i + 1))
            start = None
        i += 1
    if start is not None and code[start:].strip():
        spans.append((start, len(code.rstrip())))
    return spans


def _declared(text):
    """(kind, name) one declaration introduces; ('raw', its words) for anything not recognised."""
    code = ' '.join(_mask(text).split())
    if m := re.match(r'(?:struct|class|union)\s+(\w+)[^;{(=]*\{', code):
        return 'struct', m[1]
    if code.startswith('extern') and '{' in code or code.startswith(('typedef', '#', 'template', 'enum', 'namespace')):
        return 'raw', ' '.join(text.split())
    if re.match(r'(?:struct|class|union)\s+\w+\s*;', code):
        return 'raw', code
    if m := re.match(r'[^({=]*?\b(\w+)\s*\(', code):
        return 'name', m[1]
    if m := re.match(r'[^({=]*?\b(\w+)\s*(?:\[[^\]]*\]\s*)*;', code):
        return 'name', m[1]
    return 'raw', ' '.join(text.split())


def _fields(text):
    names = re.findall(r'\b(\w+)\s*(?:\[[^\]]*\]\s*)*[;,]', _mask(text).partition('{')[2])
    return {x for x in names if not re.match(r'_*pad', x, re.I)}


def merge_declarations(skeleton, blob, sym=''):
    """(skeleton with blob's declarations merged in, notes for the model).

    A struct that keeps every named field replaces the earlier definition, so a region can extend it. A global or a
    function already declared keeps its first declaration: completed regions compile against that one."""
    notes = []
    for a, b in _statements(blob):
        text = blob[a:b].strip()
        span = _function_span(skeleton, sym)
        limit = span[0] if span else len(skeleton)
        kind, name = _declared(text)
        old = next(((x, y) for x, y in _statements(skeleton[:limit]) if _declared(skeleton[x:y]) == (kind, name)), None)
        if not old:
            skeleton = _insert_declarations(skeleton, [text])
            continue
        before = skeleton[old[0]:old[1]]
        if ' '.join(_mask(before).split()) == ' '.join(_mask(text).split()) or kind == 'raw':
            continue
        if kind == 'struct' and not (lost := _fields(before) - _fields(text)):
            skeleton = skeleton[:old[0]] + text + skeleton[old[1]:]
        elif kind == 'struct':
            notes.append('struct %s kept its earlier definition: yours drops %s' % (name, ', '.join(sorted(lost)[:4])))
        else:
            notes.append('%s keeps its earlier declaration `%s`; cast at the use' % (name, ' '.join(before.split())[:120]))
    return skeleton, notes


def add_locals(skeleton, text, sym):
    """Declare cross-region locals at the top of the function, leaving out names it declares already."""
    span = _function_span(skeleton, sym)
    if not span:
        return skeleton
    head, opening, end = span
    code = _mask(skeleton)[head:end]   # a parameter counts as declared too
    new = [text[a:b].strip() for a, b in _statements(text)]
    new = [x for x in new if (d := _declared(x))[0] != 'name'
           or not re.search(r'[\w*&>\]]\s*[ *&]%s\s*(?:=|;|,|\[|\))' % re.escape(d[1]), code)]
    if not new:
        return skeleton
    return skeleton[:opening + 1] + ''.join('\n    ' + x for x in new) + skeleton[opening + 1:]


def carry_over(failed, sent, used):
    """sent, after the declarations of a failed attempt that this reply uses without declaring them again.

    The model does not resend what it thinks it already declared; what it does resend is its correction, and wins."""
    mine = {_declared(sent[a:b]) for a, b in _statements(sent)}
    words = set(re.findall(r'\w+', _mask(sent + '\n' + used)))
    keep = [failed[a:b].strip() for a, b in _statements(failed)
            if (d := _declared(failed[a:b])) not in mine and d[0] != 'raw' and d[1] in words]
    return '\n'.join([*keep, sent]).strip()


def _error_lines(out, src):
    """The lines cl's errors point at: the model never sees the assembled file, so a bare line number says nothing."""
    lines = src.splitlines()
    at = [n for n in dict.fromkeys(int(x) for x in _ERROR_AT.findall(str(out))) if 0 < n <= len(lines)]
    if not at:
        return ''
    return '\nThose lines of the assembled file:\n' + '\n'.join(
        '(%d) %s' % (n, lines[n - 1].strip()[:160]) for n in at[:MAX_ERROR_LINES])


def assemble_source(skeleton, filled_bodies, extra_decls=(), finalize=False):
    """Assemble whole file from skeleton, extra shared declarations, and filled regions."""
    src = _insert_declarations(skeleton, extra_decls)

    def repl(match):
        rid = match.group(1)
        if rid in filled_bodies:
            return filled_bodies[rid]
        return match.group(0)

    src = UNRESOLVED_MARKER_RE.sub(repl, src)
    if finalize and DECL_MARKER in src:
        src = src.replace(DECL_MARKER + '\n', '').replace(DECL_MARKER, '')
    return src


def _check_cross_region_labels(skeleton, assembled):
    """Ensure cross-region labels present in the skeleton were not dropped or duplicated."""
    skel_labels = LABEL_DEF.findall(skeleton)
    if not skel_labels:
        return ''
    asm_labels = LABEL_DEF.findall(assembled)
    for lbl in skel_labels:
        if asm_labels.count(lbl) != skel_labels.count(lbl):
            return 'cross-region label %s was altered or duplicated during assembly' % lbl
    return ''


def _format_damage(damages):
    parts = []
    for d in damages:
        lost = []
        if d.lost_calls:
            lost.append('calls ' + ', '.join('+0x%X Sub_%s' % c for c in d.lost_calls))
        if d.lost_exits:
            lost.append('exits ' + ', '.join('+0x%X' % off for off in d.lost_exits))
        if d.lost_switches:
            lost.append('switches ' + ', '.join('+0x%X' % off for off in d.lost_switches))
        parts.append('%s (%d->%d anchors; lost %s)' % (d.rid, d.before, d.after, '; '.join(lost)))
    return 'Filling this region damaged completed region(s): %s. Keep completed regions intact.' % ' | '.join(parts)


def _source_error(wt, src, addr):
    if source_rules.banned(src):
        return ('Inline asm, naked functions, __emit, __gregister_get/set, #pragma optimize, __pragma, _Pragma, '
                '##, \\u or \\U escapes, trigraphs and %: are not allowed.')
    if not source_rules.includes_ok(src):
        return 'Only plain #include <name.h>, "common.h", "<ADDRESS>.cpp" or "structs/<folder>/<name>.h" are allowed.'
    if why := compile_compare.team_refused(wt, src, addr):
        return 'REFUSED by tools/match.py: %s. %s' % (why, compile_compare.TEAM_FIX)
    return ''


def _ask_one(args, talk, usage, info, prompt_text):
    """Send one single-file/region turn through model_calls.ask, preserving talk.log."""
    effort = {'effort': info['effort']} if info.get('effort') else {}
    messages = talk.messages(prompt_text)
    prior_variants = getattr(model_calls.CALLER, 'variants', None)
    model_calls.CALLER.variants = 0
    try:
        reply = model_calls.ask(args.worker, messages, usage, **effort)
    finally:
        model_calls.CALLER.variants = prior_variants
    return reply


def _reset_talk_for_search(talk, packet, note, s, frontier, cov, extra_note=''):
    """Hand conversation state cleanly back to standard Search while keeping talk.log intact."""
    talk.tail = []
    talk.full_feedback = None
    talk.head = packet + note
    if extra_note:
        talk.head += '\n\n' + extra_note
    if s.best:
        from lsc4fleet.matching import search
        talk.head += '\n\n' + search.shown(s.best, 'Your best source so far', frontier, packet, coverage=cov)


def _stats_dict(active, fallback, block_map, completed, complete_compiles, partial_compiles,
                damage_events, snapshots, usage_start, usage_now, t_start, quality=None):
    total_anchors = (
        sum(len(r.calls) + len(r.exits) + len(r.switches) for r in block_map.regions)
        if block_map and block_map.regions else 0
    )
    preserved = sum(snapshots[rid].covered_anchors for rid in completed if rid in snapshots)
    return {
        'regional_assembly': active,
        'regional_fallback': fallback,
        'regional_regions_total': len(block_map.regions) if block_map else 0,
        'regional_regions_completed': len(completed),
        'regional_unresolved_remaining': max(0, (len(block_map.regions) if block_map else 0) - len(completed)),
        'regional_complete_compilations': complete_compiles,
        'regional_partial_compilations': partial_compiles,
        'regional_damage_events': damage_events,
        'regional_preserved_anchors': preserved,
        'regional_total_anchors': total_anchors,
        'regional_tokens': [usage_now[0] - usage_start[0], usage_now[1] - usage_start[1]],
        'regional_secs': round(time.time() - t_start, 4),
        'regional_hollow_replies': (quality or {}).get('hollow', 0),
        'regional_thin_regions': (quality or {}).get('thin', 0),
        'regional_skeleton_salvaged': (quality or {}).get('salvaged', 0),
    }


def _check_eligibility(size, best, note, packet, limit, most, replies, runs):
    """Return (block_map, fallback_reason) before spending any model reply or compile."""
    if note:
        return None, 'review-note-present'
    if size < MIN_SIZE:
        return None, 'below-min-size'
    if best[1]:
        return None, 'seeded-row'
    if most - replies < 2 or limit - runs < 1:
        return None, 'insufficient-budget'
    bmap = extract_map(packet)
    if not bmap.ok:
        return bmap, 'ambiguous:' + bmap.ambiguous
    # Every region plus its skeleton needs one reply and one compile, even with no retries.
    if 1 + len(bmap.regions) > min(most - replies, limit - runs):
        return bmap, 'insufficient-budget'
    return bmap, ''


def run(args, row, info, packet, guide, s, talk, best, files, usage, *,
        limit, most, replies, used, t0, frontier, cov, note, out_dir, seen_attempts=''):
    """Run the opt-in multi-reply regional assembly phase before standard Search.

    Returns (best, exact, replies, regional_stats).
    Unresolved assemblies are never promoted to best, s.best, <ADDR>.cpp, or EXACT.
    """
    from lsc4fleet.matching import search

    n, addr, size, _ = row
    t_reg = time.time()
    usage_start = list(usage)
    block_map, reason = _check_eligibility(size, best, note, packet, limit, most, replies, s.runs)
    if reason:
        stats = _stats_dict(False, reason, block_map, [], 0, 0, 0, {}, usage_start, usage, t_reg)
        return best, False, replies, stats

    completed = []
    filled_bodies = {}
    snapshots = {}
    emitted = 0
    quality = {'hollow': 0, 'thin': 0, 'salvaged': 0}
    complete_compiles = 0
    partial_compiles = 0
    damage_events = 0
    fallback = ''
    skeleton = sym = flags = None
    exact = False
    base_packet = packet + note + seen_attempts

    def budget_ok():
        if replies >= most or s.runs >= limit:
            return False
        if search.hopeless(s, info.get('early_stop'), time.time() - t0, used):
            return False
        return True

    def compile_partial(src, why):
        """Compile an unresolved intermediate assembly: charges budget, never eligible for submission."""
        nonlocal partial_compiles
        src = scaffold_partial(src, sym)
        key = (src.strip(), sym, flags)
        if key in files:
            return files[key], False
        out = compile_compare.compile_text(args.wt, src, addr, sym, flags)
        files[key] = out
        s.runs += 1
        eq, tot, _ = compile_compare.score(out)
        if tot:
            partial_compiles += 1
            s.ledger.append('%d. %s [regional partial %d/%d] %s: %d/%d (ineligible; unresolved)' % (
                s.runs, flags, len(completed), len(block_map.regions), why, eq, tot))
        else:
            err_line = next((l.strip()[-90:] for l in out.splitlines() if 'error' in l or 'no function' in l),
                            'did not compile')
            s.ledger.append('%d. %s [regional partial] %s: no listing (%s)' % (s.runs, flags, why, err_line))
        return out, True

    # Phase 1: obtain and validate shared declaration table + control-flow skeleton.
    skel_feedback = ''
    for attempt in range(MAX_SKELETON_RETRIES + 1):
        if not budget_ok():
            fallback = 'budget-exhausted'
            break
        before = usage[0]
        prompt = (skel_feedback + '\n' if skel_feedback else '') + skeleton_prompt(block_map, addr, limit - s.runs)
        reply = _ask_one(args, talk, usage, info, prompt)
        replies += 1
        src, r_sym, r_flags = harness.parse_reply(reply)
        if not reply.strip():
            model_calls.log_event(args, 'empty', addr, rnd=replies, out='', best=best, usage=usage,
                                  input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
            talk.add(reply, 'Your reply was empty. Send the skeleton with all region markers.', s)
            skel_feedback = 'Retry skeleton after empty reply.'
            continue
        if not src or not r_sym:
            model_calls.log_event(args, 'format', addr, rnd=replies, out='', best=best, usage=usage,
                                  input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
            talk.add(reply, 'I need one ```cpp block, `symbol:` and `flags:` for the skeleton.', s)
            skel_feedback = 'Previous reply lacked a valid ```cpp block or symbol line.'
            continue
        refusal = _source_error(args.wt, src, addr)
        if refusal:
            model_calls.log_event(args, 'banned', addr, rnd=replies, out='', best=best, usage=usage,
                                  input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
            talk.add(reply, refusal, s)
            skel_feedback = refusal
            continue
        status, err_msg = validate_skeleton(src, block_map)
        if status == 'full_file':
            # Model ignored skeleton mode and produced a full resolved file: compile once & fall back cleanly.
            options = [r_flags, '/O1'] if r_flags == '/O2' and int(addr, 16) >= harness.O1_FROM else [r_flags]
            built = 0
            top = None
            for opt in options:
                if s.runs >= limit:
                    break
                t, _ = s.add(src, r_sym, opt, 'regional full-file fallback',
                             compile_compare.compile_text(args.wt, src, addr, r_sym, opt))
                built += 1
                if cov and s.cov_80 is None and compile_compare.score(t.out)[1]:
                    if compile_compare.coverage(t.out).get('covers_80_anchors'):
                        s.cov_80 = (s.runs, round(time.time() - t0, 4))
                if compile_compare.score(t.out)[1]:
                    complete_compiles += 1
                if s.best is t and t.rank > best[0]:
                    best = (t.rank, src, r_sym, opt, t.out)
                    search.write('%s/%s.cpp' % (out_dir, addr), src)
                if not top or t.rank > top.rank:
                    top = t
                if compile_compare.score(t.out)[2]:
                    exact = True
                    break
            key = harness_feedback.fingerprint(
                [l for l in top.out.splitlines() if compile_compare.ROW.match(l)]) if top else ''
            model_calls.log_event(args, 'compile' if built else 'repeat', addr, rnd=replies,
                                  out=top.out if top else '', best=best, usage=usage,
                                  flags=top.flags if top else '', input_tokens=usage[0] - before,
                                  listing_id=key, builds=built, fresh=int(bool(key)), loop='search')
            talk.log.append({'role': 'assistant', 'content': reply})
            fallback = 'model-sent-full-file'
            break
        if status == 'invalid':
            # The markers are ours to place: keep what only the model can supply, and its retry for real errors.
            rebuilt = salvage_skeleton(src, r_sym, block_map)
            if rebuilt and validate_skeleton(rebuilt, block_map)[0] == 'ok' and not _source_error(args.wt, rebuilt, addr):
                src, status = rebuilt, 'ok'
                quality['salvaged'] = 1
        if status == 'invalid':
            model_calls.log_event(args, 'format', addr, rnd=replies, out='', best=best, usage=usage,
                                  input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
            talk.add(reply, err_msg, s)
            skel_feedback = err_msg
            continue
        # Valid skeleton with all unresolved markers: compile-check declarations & control-flow skeleton.
        sym, flags = r_sym, r_flags
        out, built = compile_partial(src, 'skeleton')
        eq, tot, _ = compile_compare.score(out)
        key = harness_feedback.fingerprint([l for l in out.splitlines() if compile_compare.ROW.match(l)])
        model_calls.log_event(args, 'compile' if built else 'repeat', addr, rnd=replies,
                              out=out if not compile_compare.score(out)[2] else '', best=best, regional_partial=True,
                              usage=usage, flags=flags, input_tokens=usage[0] - before, listing_id=key,
                              builds=int(built), fresh=int(bool(tot)), loop='search')
        if not tot:
            err_fb = compile_compare.feedback(out, packet, frontier=frontier, coverage=cov)[:1200]
            talk.add(reply, 'Skeleton did not compile:\n' + err_fb + _error_lines(out, scaffold_partial(src, sym)) + '\n', s)
            skel_feedback = 'Previous skeleton did not compile; fix declarations/syntax and keep all markers.'
            continue
        skeleton = src
        emitted = coverage_feedback.analyze(out)['emitted']
        snapshots, _ = evaluate_regions(block_map, out, (), {})
        talk.add(reply, 'Skeleton compiled (%d/%d; unresolved regions stay ineligible for submission).' % (eq, tot), s)
        break
    else:
        fallback = 'skeleton-failed'

    if skeleton is None:
        if not fallback:
            fallback = 'skeleton-failed'
        if not exact:
            _reset_talk_for_search(talk, base_packet, '', s, frontier, cov)
        stats = _stats_dict(True, fallback, block_map, completed, complete_compiles, partial_compiles,
                            damage_events, snapshots, usage_start, usage, t_reg, quality)
        return best, exact, replies, stats

    # Phase 2: fill one complete region per reply, assemble whole file, check anchors & damage.
    for r_idx, reg in enumerate(block_map.regions, 1):
        if fallback or exact:
            break
        reg_feedback = ''
        filled_ok = False
        thin = None         # a build that compiled but is mostly missing: kept if the retry does no better
        draft = skeleton    # the skeleton with this region's declarations
        sent_decls = sent_locals = ''   # what its failed attempt declared: the model counts on it
        for attempt in range(MAX_REGION_RETRIES + 1):
            if not budget_ok():
                fallback = 'budget-exhausted'
                break
            unresolved_now = [r.rid for r in block_map.regions if r.rid not in completed]
            before = usage[0]
            decl_summary = _shared_decl_summary(draft, sym)
            prompt = region_prompt(
                block_map, reg, r_idx, completed, unresolved_now, limit - s.runs, reg_feedback, decl_summary)
            reply = _ask_one(args, talk, usage, info, prompt)
            replies += 1
            if not reply.strip():
                model_calls.log_event(args, 'empty', addr, rnd=replies, out='', best=best, usage=usage,
                                      input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
                talk.add(reply, 'Your reply was empty while filling %s.' % reg.rid, s)
                reg_feedback = 'Previous reply was empty; send a concise C++ body for %s.' % reg.rid
                continue
            body, extra_decl, why, perr = parse_region_reply(reply)
            kept_notes = []
            if not contains_unresolved(extra_decl):
                sent_decls = carry_over(sent_decls, extra_decl, body)
            sent_locals = carry_over(sent_locals, parse_locals(reply), body)
            draft, kept_notes = merge_declarations(skeleton, sent_decls, sym)
            draft = add_locals(draft, sent_locals, sym)
            kept = ('\nDeclarations: ' + '; '.join(kept_notes) + '.') if kept_notes else ''
            if perr:
                quality['hollow'] += 'holds no code' in perr
                model_calls.log_event(args, 'format', addr, rnd=replies, out='', best=best, usage=usage,
                                      input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
                talk.add(reply, perr, s)
                reg_feedback = perr
                continue

            trial_bodies = dict(filled_bodies, **{reg.rid: body})
            remaining_after = [r.rid for r in block_map.regions if r.rid not in trial_bodies]
            final_region = len(remaining_after) == 0
            assembled = assemble_source(draft, trial_bodies, finalize=final_region)

            # Enforce explicit unresolved markers invariant and cross-region label preservation.
            if final_region and not is_submission_eligible(assembled, remaining_after):
                err_msg = 'Assembled final source still contains an unresolved marker; rejecting.'
                model_calls.log_event(args, 'format', addr, rnd=replies, out='', best=best, usage=usage,
                                      input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
                talk.add(reply, err_msg, s)
                reg_feedback = err_msg
                continue
            lbl_err = _check_cross_region_labels(skeleton, assembled)
            if lbl_err:
                model_calls.log_event(args, 'format', addr, rnd=replies, out='', best=best, usage=usage,
                                      input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
                talk.add(reply, lbl_err, s)
                reg_feedback = lbl_err
                continue
            refusal = _source_error(args.wt, assembled, addr)
            if refusal:
                model_calls.log_event(args, 'banned', addr, rnd=replies, out='', best=best, usage=usage,
                                      input_tokens=usage[0] - before, builds=0, fresh=0, loop='search')
                talk.add(reply, refusal, s)
                reg_feedback = refusal
                draft, sent_decls, sent_locals = skeleton, '', ''   # what was refused may be in the declarations
                continue

            if not final_region:
                out, built = compile_partial(assembled, 'fill %s%s' % (reg.rid, ' (%s)' % why if why else ''))
                eq, tot, _ = compile_compare.score(out)
                key = harness_feedback.fingerprint([l for l in out.splitlines() if compile_compare.ROW.match(l)])
                model_calls.log_event(args, 'compile' if built else 'repeat', addr, rnd=replies,
                                      out='' if compile_compare.score(out)[2] else out, best=best,
                                      regional_partial=True,
                                      usage=usage, flags=flags, input_tokens=usage[0] - before, listing_id=key,
                                      builds=int(built), fresh=int(bool(tot)), loop='search')
                if not tot:
                    err_fb = compile_compare.feedback(out, packet, frontier=frontier, coverage=cov)[:1200]
                    talk.add(reply, 'Region %s failed to compile (body rolled back, declarations kept):\n%s%s%s\n' % (
                        reg.rid, err_fb, _error_lines(out, scaffold_partial(assembled, sym)), kept), s)
                    reg_feedback = ('Region %s failed to compile; fix syntax/types without altering other regions.'
                                    % reg.rid)
                    continue
                new_snaps, damages = evaluate_regions(block_map, out, completed, snapshots)
                if damages and net_loss(snapshots, new_snaps):
                    damage_events += len(damages)
                    dmg_msg = _format_damage(damages)
                    talk.add(reply, dmg_msg + ' Rolled back %s.' % reg.rid, s)
                    reg_feedback = dmg_msg
                    continue
                now = coverage_feedback.analyze(out)['emitted']
                if now - emitted < THIN_SHARE * reg.word_count:
                    if thin is None or now > thin[3]:
                        thin = (trial_bodies, draft, new_snaps, now)
                    if attempt < MAX_REGION_RETRIES:
                        missing = [c for c in reg.calls if c not in new_snaps[reg.rid].covered_calls] \
                            if reg.rid in new_snaps else []
                        reg_feedback = ('Region %s compiled but added only %d instructions for its %d words%s. Send the '
                                        'whole region.' % (reg.rid, max(0, now - emitted), reg.word_count, (
                                            '; calls still missing: ' + ', '.join('+0x%X Sub_%s' % c for c in missing[:8]))
                                            if missing else ''))
                        talk.add(reply, reg_feedback + kept + '\n', s)
                        continue
                    talk.add(reply, 'Region %s is incomplete; going on with the fuller build of it.%s\n' % (reg.rid, kept), s)
                    break   # committed below
                # Commit non-damaging partial region (still ineligible for submission!).
                filled_bodies, skeleton, snapshots, emitted = trial_bodies, draft, new_snaps, now
                completed.append(reg.rid)
                fb = compile_compare.feedback(out, packet, frontier=frontier, coverage=cov)[:1000]
                talk.add(reply, 'Region %s compiled (%d/%d; %d/%d regions done, ineligible until all resolved).\n%s%s\n'
                         % (reg.rid, eq, tot, len(completed), len(block_map.regions), fb, kept), s)
                filled_ok = True
                break

            # Final region: all regions resolved -> eligible for normal Search recording and stock match.py EXACT.
            options = [flags, '/O1'] if flags == '/O2' and int(addr, 16) >= harness.O1_FROM else [flags]
            built = 0
            compiled_opts = []
            for opt in options:
                key_opt = (assembled.strip(), sym, opt)
                if key_opt in files:
                    compiled_opts.append((opt, files[key_opt], False))
                    continue
                if s.runs + built >= limit:
                    break
                out = compile_compare.compile_text(args.wt, assembled, addr, sym, opt)
                built += 1
                compiled_opts.append((opt, out, True))
                if compile_compare.score(out)[2] and is_submission_eligible(assembled, remaining_after):
                    break

            best_opt = max(compiled_opts, key=lambda x: compile_compare.rank(x[1])) if compiled_opts else None
            best_out = best_opt[1] if best_opt else ''
            eq, tot, is_exact = compile_compare.score(best_out) if best_opt else (0, 0, False)
            if not is_submission_eligible(assembled, remaining_after):
                is_exact = False
            new_snaps, damages = evaluate_regions(block_map, best_out, completed, snapshots) if tot else ({}, [])
            rollback_damage = bool(tot and damages and not is_exact and net_loss(snapshots, new_snaps))

            if rollback_damage:
                # Charge budget honestly and record in ledger, but do not promote damaged build to s.best.
                for opt, out, was_new in compiled_opts:
                    files[(assembled.strip(), sym, opt)] = out
                    if was_new:
                        s.runs += 1
                        s.ledger.append('%d. %s [regional rolled back %s]: damaged completed region(s)' % (
                            s.runs, opt, reg.rid))
                key = harness_feedback.fingerprint(
                    [l for l in best_out.splitlines() if compile_compare.ROW.match(l)])
                model_calls.log_event(args, 'compile' if built else 'repeat', addr, rnd=replies,
                                      out=best_out, best=best, usage=usage,
                                      flags=best_opt[0], input_tokens=usage[0] - before,
                                      listing_id=key, builds=built, fresh=int(bool(tot)), loop='search')
                damage_events += len(damages)
                dmg_msg = _format_damage(damages)
                talk.add(reply, dmg_msg + ' Rolled back %s.' % reg.rid, s)
                reg_feedback = dmg_msg
                continue

            top = None
            for opt, out, was_new in compiled_opts:
                t, _ = s.add(assembled, sym, opt, 'regional assembled (%s)' % (why or reg.rid), out, counts=was_new)
                if cov and s.cov_80 is None and compile_compare.score(t.out)[1]:
                    if compile_compare.coverage(t.out).get('covers_80_anchors'):
                        s.cov_80 = (s.runs, round(time.time() - t0, 4))
                if not top or t.rank > top.rank:
                    top = t
            key = harness_feedback.fingerprint(
                [l for l in top.out.splitlines() if compile_compare.ROW.match(l)]) if top else ''
            model_calls.log_event(args, 'compile' if built else 'repeat', addr, rnd=replies,
                                  out=top.out if top else '', best=best, usage=usage,
                                  flags=top.flags if top else flags, input_tokens=usage[0] - before,
                                  listing_id=key, builds=built, fresh=int(bool(tot)), loop='search')
            if not top or not tot:
                err_fb = (compile_compare.feedback(top.out, packet, frontier=frontier, coverage=cov)[:1200]
                          if top else '')
                talk.add(reply, 'Final region %s failed to compile (body rolled back, declarations kept):\n%s%s%s\n' % (
                    reg.rid, err_fb, _error_lines(top.out, assembled) if top else '', kept), s)
                reg_feedback = ('Final region %s failed to compile; fix syntax/types without altering other regions.'
                                % reg.rid)
                continue
            complete_compiles += 1
            if damages and not is_exact:
                damage_events += len(damages)
            filled_bodies, skeleton, snapshots = trial_bodies, draft, new_snaps
            completed.append(reg.rid)
            exact = is_exact
            if s.best is top and top.rank > best[0]:
                best = (top.rank, assembled, sym, top.flags, top.out)
                search.write('%s/%s.cpp' % (out_dir, addr), assembled)
            if exact:
                talk.log.append({'role': 'assistant', 'content': reply})
            else:
                talk.add(reply, 'All %d regions assembled and compiled (%d/%d). Continuing normal Search refinement.'
                         % (len(block_map.regions), eq, tot), s)
            filled_ok = True
            break

        if not filled_ok and not fallback and thin:
            filled_bodies, skeleton, snapshots, emitted = thin
            completed.append(reg.rid)
            quality['thin'] += 1
            filled_ok = True
        if not filled_ok and not fallback:
            fallback = 'region-failed:' + reg.rid
            break

    if not exact:
        handoff_note = (
            'Regional assembly completed all %d regions (%d/%d anchors preserved); refine this full file.'
            % (len(block_map.regions),
               sum(snapshots[rid].covered_anchors for rid in completed if rid in snapshots),
               sum(len(r.calls) + len(r.exits) + len(r.switches) for r in block_map.regions))
            if not fallback else
            'Regional assembly fell back (%s); continue in standard full-file Search mode with no region markers.'
            % fallback
        )
        _reset_talk_for_search(talk, base_packet, '', s, frontier, cov, extra_note=handoff_note)

    stats = _stats_dict(True, fallback, block_map, completed, complete_compiles, partial_compiles,
                        damage_events, snapshots, usage_start, usage, t_reg, quality)
    return best, exact, replies, stats
