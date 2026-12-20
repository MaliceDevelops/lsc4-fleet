"""Offline tests, routing/fallback checks, and paired M02-vs-M04 simulation for M04."""
import json
import os
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from lsc4fleet.matching import (
    compile_compare,
    coverage_feedback,
    harness,
    model_calls,
    moonshot,
    regional_assembly,
    search,
)
from tests import harnessparts
from tests.test_structural_feedback import stock


# --- Minimal real 32-bit PowerPC encoder for authentic offline packet fixtures ---

def _imm16(v):
    return v & 0xffff


def enc_nop():
    return 0x60000000, 'nop'


def enc_li(rD, simm):
    return (14 << 26) | (rD << 21) | _imm16(simm), 'li r%d, %d' % (rD, simm)


def enc_addi(rD, rA, simm):
    return (14 << 26) | (rD << 21) | (rA << 16) | _imm16(simm), 'addi r%d, r%d, %s' % (
        rD, rA, hex(simm) if abs(simm) >= 16 else str(simm))


def enc_lis(rD, simm):
    return (15 << 26) | (rD << 21) | _imm16(simm), 'lis r%d, %s' % (rD, hex(simm))


def enc_mr(rA, rS):
    return (31 << 26) | (rS << 21) | (rA << 16) | (rS << 11) | (444 << 1), 'mr r%d, r%d' % (rA, rS)


def enc_add(rD, rA, rB):
    return (31 << 26) | (rD << 21) | (rA << 16) | (rB << 11) | (266 << 1), 'add r%d, r%d, r%d' % (rD, rA, rB)


def enc_lwz(rD, d, rA):
    return (32 << 26) | (rD << 21) | (rA << 16) | _imm16(d), 'lwz r%d, %s(r%d)' % (rD, hex(d), rA)


def enc_stw(rS, d, rA):
    return (36 << 26) | (rS << 21) | (rA << 16) | _imm16(d), 'stw r%d, %s(r%d)' % (rS, hex(d), rA)


def enc_cmplwi(cr, rA, uimm):
    return (10 << 26) | (cr << 23) | (rA << 16) | (uimm & 0xffff), 'cmplwi cr%d, r%d, %d' % (cr, rA, uimm)


def enc_cmpwi(cr, rA, simm):
    return (11 << 26) | (cr << 23) | (rA << 16) | _imm16(simm), 'cmpwi cr%d, r%d, %d' % (cr, rA, simm)


def enc_slwi(rA, rS, n):
    return (21 << 26) | (rS << 21) | (rA << 16) | (n << 11) | ((31 - n) << 1), 'slwi r%d, r%d, %d' % (rA, rS, n)


def enc_lwzx(rD, rA, rB):
    return (31 << 26) | (rD << 21) | (rA << 16) | (rB << 11) | (23 << 1), 'lwzx r%d, r%d, r%d' % (rD, rA, rB)


def enc_mtctr(rS):
    return 0x7c0903a6 | (rS << 21), 'mtctr r%d' % rS


def enc_bctr():
    return 0x4e800420, 'bctr'


def enc_bcctr(bo, bi):
    return (19 << 26) | (bo << 21) | (bi << 16) | (528 << 1), 'bcctr %d, %d' % (bo, bi)


def enc_bctrl():
    return 0x4e800421, 'bctrl'


def enc_blr():
    return 0x4e800020, 'blr'


def enc_beqlr(cr=6):
    bi = 4 * cr + 2
    return (19 << 26) | (12 << 21) | (bi << 16) | (16 << 1), 'beqlr cr%d' % cr


def enc_b(pc, target, lk=0):
    disp = (target - pc) & 0x03fffffc
    op = 'bl' if lk else 'b'
    return (18 << 26) | disp | lk, '%s 0x%08x' % (op, target)


def enc_bc(pc, target, bo, bi, name, lk=0):
    disp = (target - pc) & 0xfffc
    return (16 << 26) | (bo << 21) | (bi << 16) | disp | lk, '%s 0x%08x' % (name, target)


def enc_bne(pc, target, cr=6):
    return enc_bc(pc, target, 4, 4 * cr + 2, 'bne cr%d,' % cr)


def enc_beq(pc, target, cr=6):
    return enc_bc(pc, target, 12, 4 * cr + 2, 'beq cr%d,' % cr)


def enc_bgt(pc, target, cr=6):
    return enc_bc(pc, target, 12, 4 * cr + 1, 'bgt cr%d,' % cr)


def enc_blt(pc, target, cr=6):
    return enc_bc(pc, target, 12, 4 * cr + 0, 'blt cr%d,' % cr)


def make_packet(base, items):
    """Build a validated gx.py-style packet string from [(word, text), ...]."""
    addr = '%08X' % base
    size = 4 * len(items)
    lines = ['%08X  %08x  %s' % (base + 4 * i, w, txt) for i, (w, txt) in enumerate(items)]
    return (
        'Function 0x%s, %d bytes (%d instructions).\n'
        "The game's words (address, word, instruction, note):\n"
        '%s\n\nMatched examples: none\n'
        'Name the function Sub_%s unless you know its real name.'
        % (addr, size, len(items), '\n'.join(lines), addr)
    )


def _pad_body(items, target_len, reg=10):
    while len(items) < target_len:
        items.append(enc_addi(reg, reg, 1))


def build_nested_loop_fixture(base=0x82100000, min_words=520):
    """2 KiB+ function: prologue -> nested loop (outer + inner) -> epilogue."""
    items = []
    # Prologue (straight-line)
    items.append(enc_mr(31, 3))
    items.append(enc_mr(30, 4))
    items.append(enc_b(base + 4 * len(items), 0x82200100, lk=1))
    items.append(enc_stw(3, 0x10, 31))
    _pad_body(items, 90, reg=28)

    # Outer loop header
    outer_hdr = len(items)
    items.append(enc_li(27, 0))
    items.append(enc_b(base + 4 * len(items), 0x82200200, lk=1))
    _pad_body(items, outer_hdr + 60, reg=27)

    # Inner loop header
    inner_hdr = len(items)
    items.append(enc_b(base + 4 * len(items), 0x82200300, lk=1))
    items.append(enc_stw(3, 0x20, 31))
    _pad_body(items, inner_hdr + 120, reg=26)
    items.append(enc_cmpwi(6, 26, 16))
    items.append(enc_blt(base + 4 * len(items), base + 4 * inner_hdr, cr=6))

    # Outer loop latch
    _pad_body(items, len(items) + 60, reg=25)
    items.append(enc_cmpwi(6, 25, 8))
    items.append(enc_blt(base + 4 * len(items), base + 4 * outer_hdr, cr=6))

    # Epilogue (straight-line)
    items.append(enc_b(base + 4 * len(items), 0x82200400, lk=1))
    items.append(enc_stw(3, 0x30, 31))
    _pad_body(items, min_words - 2, reg=3)
    items.append(enc_blr())
    items.append(enc_nop())  # trailing 16-byte alignment nop padding
    return make_packet(base, items), items


def build_jump_table_fixture(base=0x82110000, n_arms=6, min_words=528):
    """2 KiB+ function: prologue -> validated inline jump table (6 arms) -> join epilogue."""
    items = []
    # Prologue
    items.append(enc_mr(31, 3))
    items.append(enc_b(base + 4 * len(items), 0x82210100, lk=1))
    _pad_body(items, 72, reg=29)

    # Switch dispatch setup (placeholders patched once arm & join indices are known)
    cmp_idx = len(items)
    items.append(enc_cmplwi(6, 3, n_arms - 1))
    bgt_idx = len(items)
    items.append(enc_nop())  # patched to bgt default_join
    lis_idx = len(items)
    items.append(enc_nop())  # patched to lis r11, hi
    addi_idx = len(items)
    items.append(enc_nop())  # patched to addi r11, r11, lo
    items.append(enc_slwi(10, 3, 2))
    items.append(enc_lwzx(10, 11, 10))
    items.append(enc_mtctr(10))
    bctr_idx = len(items)
    items.append(enc_bctr())

    table_start = len(items)
    for _ in range(n_arms):
        items.append(enc_nop())  # patched to arm addresses

    arm_starts = []
    arm_jumps = []
    arm_words = max(48, (min_words - table_start - n_arms - 80) // n_arms)
    for k in range(n_arms):
        arm_starts.append(len(items))
        items.append(enc_b(base + 4 * len(items), 0x82210200 + 0x10 * k, lk=1))
        items.append(enc_stw(3, 0x10 + 4 * k, 31))
        _pad_body(items, arm_starts[-1] + arm_words - 1, reg=20 + (k % 6))
        arm_jumps.append(len(items))
        items.append(enc_nop())  # patched to b join

    join_idx = len(items)
    items.append(enc_b(base + 4 * len(items), 0x82210900, lk=1))
    _pad_body(items, max(min_words - 1, join_idx + 40), reg=3)
    items.append(enc_blr())

    # Patch switch guard, table base, table entries, and arm break jumps.
    items[bgt_idx] = enc_bgt(base + 4 * bgt_idx, base + 4 * join_idx, cr=6)
    table_addr = base + 4 * table_start
    lo = table_addr & 0xffff
    hi = (table_addr >> 16) + (1 if lo >= 0x8000 else 0)
    lo_s = lo - 0x10000 if lo >= 0x8000 else lo
    items[lis_idx] = enc_lis(11, hi - 0x10000 if hi >= 0x8000 else hi)
    items[addi_idx] = enc_addi(11, 11, lo_s)
    for k, a_idx in enumerate(arm_starts):
        target = base + 4 * a_idx
        items[table_start + k] = (target, '.long 0x%08x' % target)
    for j_idx in arm_jumps:
        items[j_idx] = enc_b(base + 4 * j_idx, base + 4 * join_idx, lk=0)
    return make_packet(base, items), items


def build_combined_loop_switch_fixture(base=0x82120000, min_words=540):
    """2 KiB+ function with prologue + nested loop + 4-arm jump table + epilogue."""
    items = []
    items.append(enc_mr(31, 3))
    items.append(enc_b(base + 4 * len(items), 0x82220100, lk=1))
    _pad_body(items, 50, reg=28)

    # Outer + inner loop
    outer_hdr = len(items)
    items.append(enc_b(base + 4 * len(items), 0x82220200, lk=1))
    _pad_body(items, outer_hdr + 30, reg=27)
    inner_hdr = len(items)
    items.append(enc_b(base + 4 * len(items), 0x82220300, lk=1))
    _pad_body(items, inner_hdr + 60, reg=26)
    items.append(enc_cmpwi(6, 26, 4))
    items.append(enc_blt(base + 4 * len(items), base + 4 * inner_hdr, cr=6))
    items.append(enc_cmpwi(6, 27, 4))
    items.append(enc_blt(base + 4 * len(items), base + 4 * outer_hdr, cr=6))

    # 4-arm inline jump table
    n_arms = 4
    items.append(enc_cmplwi(6, 3, n_arms - 1))
    bgt_idx = len(items)
    items.append(enc_nop())
    lis_idx = len(items)
    items.append(enc_nop())
    addi_idx = len(items)
    items.append(enc_nop())
    items.append(enc_slwi(10, 3, 2))
    items.append(enc_lwzx(10, 11, 10))
    items.append(enc_mtctr(10))
    items.append(enc_bctr())
    table_start = len(items)
    for _ in range(n_arms):
        items.append(enc_nop())
    arm_starts, arm_jumps = [], []
    for k in range(n_arms):
        arm_starts.append(len(items))
        items.append(enc_b(base + 4 * len(items), 0x82220400 + 0x10 * k, lk=1))
        _pad_body(items, arm_starts[-1] + 55, reg=20 + k)
        arm_jumps.append(len(items))
        items.append(enc_nop())
    join_idx = len(items)
    items.append(enc_b(base + 4 * len(items), 0x82220900, lk=1))
    _pad_body(items, max(min_words - 1, join_idx + 40), reg=3)
    items.append(enc_blr())

    items[bgt_idx] = enc_bgt(base + 4 * bgt_idx, base + 4 * join_idx, cr=6)
    table_addr = base + 4 * table_start
    lo = table_addr & 0xffff
    hi = (table_addr >> 16) + (1 if lo >= 0x8000 else 0)
    lo_s = lo - 0x10000 if lo >= 0x8000 else lo
    items[lis_idx] = enc_lis(11, hi - 0x10000 if hi >= 0x8000 else hi)
    items[addi_idx] = enc_addi(11, 11, lo_s)
    for k, a_idx in enumerate(arm_starts):
        target = base + 4 * a_idx
        items[table_start + k] = (target, '.long 0x%08x' % target)
    for j_idx in arm_jumps:
        items[j_idx] = enc_b(base + 4 * j_idx, base + 4 * join_idx, lk=0)
    return make_packet(base, items), items


def _stock_from_items(base, items, covered_regions, block_map, *, exact=False, drop_offsets=()):
    """Synthesize a stock match.py listing reflecting which regions are implemented."""
    drop = set(drop_offsets)
    covered_idxs = set()
    for reg in block_map.regions:
        if reg.rid in covered_regions:
            for bid in reg.block_ids:
                blk = block_map.blocks[bid]
                covered_idxs.update(range(blk.start_idx, blk.end_idx))
    pairs = []
    accepted = []
    for i, (_, txt) in enumerate(items):
        if i in block_map.table_indices:
            mine = compile_compare.EMPTY if exact or covered_regions else ''
            pairs.append((mine, txt))
            if exact:
                accepted.append(i)
            continue
        if exact:
            pairs.append((txt, txt))
            accepted.append(i)
        elif i in covered_idxs and (4 * i) not in drop:
            pairs.append((txt, txt))
            accepted.append(i)
        elif i in covered_idxs and (4 * i) in drop:
            pairs.append(('li r9, 0', txt))
        else:
            pairs.append(('', txt))
    # Compact mine to match match.py's packed listing shape while keeping game at full length.
    mine_seq = [a for a, _ in pairs if a]
    game_seq = [b for _, b in pairs]
    n = max(len(mine_seq), len(game_seq))
    out_pairs = [(mine_seq[i] if i < len(mine_seq) else '', game_seq[i] if i < len(game_seq) else '')
                 for i in range(n)]
    if exact:
        return stock(out_pairs, accepted=range(len(game_seq)), exact=True, address=base, symbol='Sub_%08X' % base)
    acc = [i for i in range(min(len(mine_seq), len(game_seq))) if mine_seq[i] == game_seq[i]]
    return stock(out_pairs, accepted=acc, exact=False, address=base, symbol='Sub_%08X' % base)


class OptInAndDefaultsTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(regional_assembly.ENV_FLAG, None)

    def test_strictly_opt_in_even_on_moonshot_branch(self):
        with patch('lsc4fleet.matching.moonshot.on_branch', return_value=True):
            with moonshot.row({'moonshot': True}):
                self.assertFalse(regional_assembly.enabled())
                self.assertFalse(regional_assembly.enabled({'moonshot': True}, types.SimpleNamespace()))
        with patch.dict(os.environ, {regional_assembly.ENV_FLAG: '1'}):
            self.assertTrue(regional_assembly.enabled())
        # Explicit env=0 overrides info/args for instant rollback.
        self.assertTrue(regional_assembly.enabled({'regional_assembly': True}, None))
        self.assertTrue(regional_assembly.enabled(None, types.SimpleNamespace(regional_assembly=True)))
        with patch.dict(os.environ, {regional_assembly.ENV_FLAG: '0'}):
            self.assertFalse(regional_assembly.enabled({'regional_assembly': True},
                                                       types.SimpleNamespace(regional_assembly=True)))

    def test_disabled_flag_leaves_search_unchanged(self):
        pkt, items = build_nested_loop_fixture()
        addr = '82100000'
        bmap = regional_assembly.extract_map(pkt)
        exact_out = _stock_from_items(0x82100000, items, {r.rid for r in bmap.regions}, bmap, exact=True)
        seen_prompts = []

        def fake_ask(worker, msgs, usage, **kw):
            seen_prompts.append(msgs[-1]['content'])
            usage[0] += 100
            usage[1] += 40
            return '```cpp\n// 0x82100000: full\nvoid Sub_82100000() {}\n```\nsymbol: Sub_82100000\nflags: /O2\n'

        with tempfile.TemporaryDirectory() as d:
            args = types.SimpleNamespace(wt=d, worker='w', passes=1, rounds=4, seed=False)
            with harnessparts.patch(STATE_DIR=d, BACKENDS={'w': {'loop': 'search'}}, ask=fake_ask,
                                    compile_text=lambda *a: exact_out,
                                    profile_packet=lambda *a: (pkt, '', 0),
                                    deep_search=lambda a, r, b: (b, {}),
                                    log_event=lambda *a, **kw: None):
                r = search.work_row(args, '', set(), (1, addr, 4 * len(items), ''))
        self.assertTrue(r['exact'])
        self.assertNotIn('regional_assembly', r)
        self.assertNotIn('Regional assembly mode', seen_prompts[0])


class BlockMapTests(unittest.TestCase):
    def test_nested_loops_extracted_with_depths_and_liveness(self):
        pkt, _ = build_nested_loop_fixture()
        bmap = regional_assembly.extract_map(pkt)
        self.assertTrue(bmap.ok, bmap.ambiguous)
        self.assertEqual(len(bmap.loops), 2)
        depths = sorted(lp.depth for lp in bmap.loops)
        self.assertEqual(depths, [0, 1])
        inner = next(lp for lp in bmap.loops if lp.depth == 1)
        outer = next(lp for lp in bmap.loops if lp.depth == 0)
        self.assertEqual(inner.parent_header, outer.header_bid)
        self.assertTrue(inner.blocks < outer.blocks)
        kinds = [r.kind for r in bmap.regions]
        self.assertIn('loop', kinds)
        loop_reg = next(r for r in bmap.regions if r.kind == 'loop')
        self.assertEqual(len(loop_reg.nested_loops), 2)
        self.assertIn('r31', loop_reg.live_in_regs)
        self.assertIn('r31', loop_reg.live_out_regs)
        # Calls inside prologue, loops, and epilogue are all preserved in region anchors.
        all_calls = {c for _, c in sum((r.calls for r in bmap.regions), ())}
        self.assertEqual(all_calls, {'82200100', '82200200', '82200300', '82200400'})

    def test_inline_jump_table_extracted_into_switch_arm_groups(self):
        pkt, _ = build_jump_table_fixture(n_arms=6)
        bmap = regional_assembly.extract_map(pkt)
        self.assertTrue(bmap.ok, bmap.ambiguous)
        self.assertEqual(len(bmap.switches), 1)
        self.assertEqual(len(bmap.table_indices), 6)
        sw_regions = [r for r in bmap.regions if r.kind == 'switch-arms']
        self.assertGreaterEqual(len(sw_regions), 2)
        seen_ordinals = []
        for reg in sw_regions:
            for _, _, arms in reg.switch_arms:
                for ords, _, _ in arms:
                    seen_ordinals.extend(ords)
        self.assertEqual(sorted(seen_ordinals), [0, 1, 2, 3, 4, 5])

    def test_combined_nested_loops_and_jump_table(self):
        pkt, _ = build_combined_loop_switch_fixture()
        bmap = regional_assembly.extract_map(pkt)
        self.assertTrue(bmap.ok, bmap.ambiguous)
        kinds = [r.kind for r in bmap.regions]
        self.assertIn('loop', kinds)
        self.assertIn('switch-arms', kinds)
        self.assertIn('straight-line', kinds)

    def test_ambiguous_control_flow_triggers_conservative_rejection(self):
        base = 0x82130000

        # 1. Unvalidated bare bctr without guard/inline table
        items_bctr = [enc_mr(31, 3), enc_mtctr(3), enc_bctr(), enc_blr()]
        b1 = regional_assembly.extract_map(make_packet(base, items_bctr))
        self.assertFalse(b1.ok)
        self.assertIn('indirect jump', b1.ambiguous)

        # 2. Conditional bcctr
        items_bcctr = [enc_cmpwi(6, 3, 0), enc_bcctr(12, 26), enc_blr()]
        b2 = regional_assembly.extract_map(make_packet(base, items_bcctr))
        self.assertFalse(b2.ok)
        self.assertIn('bcctr', b2.ambiguous)

        # 3. Internal linked branch (bl targeting inside the function)
        items_ibl = [enc_mr(31, 3), enc_b(base + 4, base + 12, lk=1), enc_blr(), enc_blr()]
        b3 = regional_assembly.extract_map(make_packet(base, items_ibl))
        self.assertFalse(b3.ok)
        self.assertIn('internal linked branch', b3.ambiguous)

        # 4. Linked conditional branch (bcl)
        items_bcl = [enc_bc(base, base + 8, 12, 26, 'beql cr6,', lk=1), enc_blr(), enc_blr()]
        b4 = regional_assembly.extract_map(make_packet(base, items_bcl))
        self.assertFalse(b4.ok)
        self.assertIn('linked conditional branch', b4.ambiguous)

        # 5. Irreducible multi-entry loop:
        # B0 (0..1): beq -> B2 (4) else fallthrough to B1 (2)
        # B1 (2..3): b -> B2 (4)
        # B2 (4..5): bne -> B1 (2) else fallthrough to B3 (6: blr)
        items_irr = [
            enc_cmpwi(6, 3, 0),
            enc_beq(base + 4, base + 16, cr=6),
            enc_addi(3, 3, 1),
            enc_b(base + 12, base + 16, lk=0),
            enc_cmpwi(6, 3, 10),
            enc_bne(base + 20, base + 8, cr=6),
            enc_blr(),
        ]
        b5 = regional_assembly.extract_map(make_packet(base, items_irr))
        self.assertFalse(b5.ok)
        self.assertIn('irreducible', b5.ambiguous)

        # 6. Unreachable non-nop code after blr
        items_dead = [enc_li(3, 0), enc_blr(), enc_li(4, 1), enc_blr()]
        b6 = regional_assembly.extract_map(make_packet(base, items_dead))
        self.assertFalse(b6.ok)
        self.assertIn('unreachable', b6.ambiguous)

        # 7. Non-instruction word (opcode 0)
        items_zero = [(0x01010088, '.long 0x01010088'), enc_blr()]
        b7 = regional_assembly.extract_map(make_packet(base, items_zero))
        self.assertFalse(b7.ok)
        self.assertIn('non-instruction', b7.ambiguous)

        # 8. Single straight-line block (< 2 regions, not decomposable)
        items_one = [enc_addi(3, 3, 1)] * 20 + [enc_blr()]
        b8 = regional_assembly.extract_map(make_packet(base, items_one))
        self.assertFalse(b8.ok)
        self.assertIn('not decomposable', b8.ambiguous)


class RegionalSearchRoutingTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ[regional_assembly.ENV_FLAG] = '1'
        os.environ['LSC4_COVERAGE_FEEDBACK'] = '1'

    def _run_search(self, pkt, items, addr, ask_fn, compile_fn, *, info=None, rounds=8, passes=2,
                    seed=False, note='', team_refused_fn=None):
        info = dict({'loop': 'search', 'runs': 20}, **(info or {}))
        events = []
        with tempfile.TemporaryDirectory() as d:
            args = types.SimpleNamespace(wt=d, worker='w', passes=passes, rounds=rounds, seed=seed, note=note)
            with harnessparts.patch(
                STATE_DIR=d,
                BACKENDS={'w': info},
                ask=ask_fn,
                compile_text=compile_fn,
                profile_packet=lambda *a: (pkt, '', 0),
                deep_search=lambda a, r, b: (b, {}),
                log_event=lambda *a, **kw: events.append((a[1], kw)),
                team_refused=team_refused_fn or (lambda *a: ''),
            ):
                res = search.work_row(args, '', set(), (1, addr, 4 * len(items), ''))
            exact_file = Path(d, 'w/harness/%s.exact.json' % addr).exists()
            cpp_path = Path(d, 'w/harness/%s.cpp' % addr)
            cpp_text = cpp_path.read_text(encoding='utf-8') if cpp_path.exists() else None
            log_path = Path(d, 'w/harness/%s.json' % addr)
            log_data = json.loads(log_path.read_text(encoding='utf-8')) if log_path.exists() else []
        return res, events, exact_file, cpp_text, log_data

    def test_end_to_end_nested_loop_and_switch_assembly_to_stock_exact(self):
        os.environ['LSC4_ONE_SHOT_INITIAL'] = '1'
        base = 0x82120000
        addr = '%08X' % base
        pkt, items = build_combined_loop_switch_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        self.assertTrue(bmap.ok)
        rids = [r.rid for r in bmap.regions]

        skel_lines = [
            '// 0x82120000: combined nested loop and switch',
            'extern void Sub_82220100();',
            regional_assembly.DECL_MARKER,
            'void Sub_82120000(int a) {',
        ] + ['    ' + (regional_assembly.UNRESOLVED_FMT % rid) for rid in rids] + ['}']
        skeleton_src = '\n'.join(skel_lines)

        step = {'i': 0}

        def fake_ask(worker, msgs, usage, **kw):
            usage[0] += 300
            usage[1] += 120
            idx = step['i']
            step['i'] += 1
            if idx == 0:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skeleton_src, addr)
            rid = rids[idx - 1]
            decl = '```declarations\nextern void Sub_extra_%s();\n```\n' % rid if idx == 2 else ''
            return '%s```region\n// body_%s\nint v_%s = %d;\n```\ntry: fill %s\n' % (decl, rid, rid, idx, rid)

        compiled_sources = []

        def fake_compile(wt, src, a, sym, flags):
            compiled_sources.append(src)
            done = {rid for rid in rids if ('// body_' + rid) in src}
            is_exact = (done == set(rids)) and not regional_assembly.contains_unresolved(src)
            return _stock_from_items(base, items, done, bmap, exact=is_exact)

        r, events, exact_file, cpp_text, log_data = self._run_search(pkt, items, addr, fake_ask, fake_compile)
        self.assertTrue(r['exact'])
        self.assertTrue(exact_file)
        self.assertTrue(r['regional_assembly'])
        self.assertEqual(r['regional_fallback'], '')
        self.assertEqual(r['regional_regions_completed'], len(rids))
        self.assertEqual(r['regional_unresolved_remaining'], 0)
        self.assertEqual(r['regional_complete_compilations'], 1)
        self.assertEqual(r['regional_partial_compilations'], len(rids))  # skeleton + R1..R(k-1)
        self.assertEqual(r['regional_damage_events'], 0)
        self.assertEqual(r['regional_preserved_anchors'], r['regional_total_anchors'])
        self.assertNotIn('one_shot_initial', r)
        self.assertEqual(r['replies'], len(rids) + 1)
        self.assertEqual(r['runs'], len(rids) + 1)
        self.assertEqual(sum(m['role'] == 'assistant' for m in log_data), r['replies'])
        self.assertFalse(regional_assembly.contains_unresolved(r['src']))
        self.assertIn('extern void Sub_extra_%s();' % rids[1], r['src'])
        self.assertEqual(cpp_text, r['src'])
        # Intermediate compiles explicitly kept unresolved markers; final compile had none.
        for partial in compiled_sources[:-1]:
            self.assertTrue(regional_assembly.contains_unresolved(partial))
        self.assertFalse(regional_assembly.contains_unresolved(compiled_sources[-1]))

    def test_unresolved_regions_strictly_ineligible_even_if_compiler_says_exact(self):
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        skel = '\n'.join(['// 0x82100000: skel', 'void Sub_82100000() {'] +
                         [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])

        calls = {'n': 0}

        def fake_ask(worker, msgs, usage, **kw):
            calls['n'] += 1
            usage[0] += 100
            usage[1] += 40
            if calls['n'] == 1:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            return '```region\n// body_%s\nSub_work();\n```\n' % rids[0]

        def fake_compile(wt, src, a, sym, flags):
            # Maliciously return EXACT even when unresolved markers are still present!
            return _stock_from_items(base, items, set(rids), bmap, exact=True)

        # Decline a budget that cannot complete even a perfect skeleton and all regions.
        _, reason = regional_assembly._check_eligibility(4 * len(items), (-1, None), '', pkt, 2, 2, 0, 0)
        self.assertEqual(reason, 'insufficient-budget')
        # A bad region after a valid skeleton must not let a partial EXACT escape into event logs.
        original = fake_ask
        def fake_ask(worker, msgs, usage, **kw):
            return original(worker, msgs, usage, **kw) if calls['n'] < 2 else ''

        r, events, exact_file, cpp_text, _ = self._run_search(
            pkt, items, addr, fake_ask, fake_compile, info={'runs': 12}, rounds=8, passes=1)
        partial = [kw for _, kw in events if kw.get('regional_partial')]
        self.assertTrue(partial)
        self.assertTrue(all(not kw['out'] for kw in partial))
        self.assertFalse(r['exact'])
        self.assertFalse(exact_file)
        self.assertIsNone(r['src'])
        self.assertIsNone(cpp_text)
        self.assertGreater(r['regional_unresolved_remaining'], 0)
        self.assertEqual(r['regional_complete_compilations'], 0)
        self.assertLessEqual(r['runs'], 2)

    def test_damage_to_completed_region_detected_rolled_back_and_recovered(self):
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        # The bad R2 loses every call of both regions: a net loss, not a call the aligner paired elsewhere.
        lost = tuple(off for reg in bmap.regions[:2] for off, _ in reg.calls)
        skel = '\n'.join(['// 0x82100000: skel', 'void Sub_82100000() {'] +
                         [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])

        seen_prompts = []
        r2_attempts = {'n': 0}

        def fake_ask(worker, msgs, usage, **kw):
            p = msgs[-1]['content']
            seen_prompts.append(p)
            usage[0] += 150
            usage[1] += 50
            if 'Step 1 (skeleton)' in p:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            m = re.search(r'fill ONLY region (R\d+)', p)
            rid = m.group(1)
            if rid == rids[1]:
                r2_attempts['n'] += 1
                if r2_attempts['n'] == 1:
                    return '```region\n// bad_%s_breaks_r1\nSub_work();\n```\n' % rid
            return '```region\n// good_%s\nSub_work();\n```\n' % rid

        def fake_compile(wt, src, a, sym, flags):
            done = {rid for rid in rids if ('// good_' + rid) in src or ('// bad_' + rid) in src}
            broken = '// bad_%s_breaks_r1' % rids[1] in src
            is_exact = (done == set(rids)) and not broken and not regional_assembly.contains_unresolved(src)
            return _stock_from_items(base, items, done, bmap, exact=is_exact,
                                     drop_offsets=lost if broken else ())

        r, _, exact_file, _, _ = self._run_search(pkt, items, addr, fake_ask, fake_compile)
        self.assertTrue(r['exact'])
        self.assertTrue(exact_file)
        self.assertEqual(r['regional_damage_events'], 1)
        self.assertEqual(r2_attempts['n'], 2)
        self.assertTrue(any('damaged completed region(s)' in p and rids[0] in p for p in seen_prompts))

    def test_source_rules_and_team_refused_block_banned_region_before_compile(self):
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        skel = '\n'.join(['// 0x82100000: skel', 'void Sub_82100000() {'] +
                         [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])

        r1_tries = {'n': 0}
        compiles = []

        def fake_ask(worker, msgs, usage, **kw):
            p = msgs[-1]['content']
            usage[0] += 100
            usage[1] += 30
            if 'Step 1 (skeleton)' in p:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            rid = re.search(r'fill ONLY region (R\d+)', p).group(1)
            if rid == rids[0]:
                r1_tries['n'] += 1
                if r1_tries['n'] == 1:
                    return '```region\n__asm { nop }\n```\n'
            return '```region\n// clean_%s\nSub_work();\n```\n' % rid

        def fake_compile(wt, src, a, sym, flags):
            compiles.append(src)
            self.assertNotIn('__asm', src)
            done = {rid for rid in rids if ('// clean_' + rid) in src}
            is_exact = (done == set(rids)) and not regional_assembly.contains_unresolved(src)
            return _stock_from_items(base, items, done, bmap, exact=is_exact)

        r, events, _, _, _ = self._run_search(pkt, items, addr, fake_ask, fake_compile)
        self.assertTrue(r['exact'])
        self.assertIn('banned', [w for w, _ in events])
        self.assertEqual(r1_tries['n'], 2)

    def test_ambiguous_flow_falls_back_immediately_to_standard_search(self):
        base = 0x82140000
        addr = '%08X' % base
        # 2 KiB+ function containing an unvalidated bctr (ambiguous control flow)
        items = [enc_mr(31, 3)] + [enc_addi(10, 10, 1)] * 510 + [enc_mtctr(3), enc_bctr(), enc_blr()]
        pkt = make_packet(base, items)
        exact_out = stock([('blr', 'blr')], accepted=[0], exact=True, address=base, symbol='Sub_' + addr)
        prompts = []

        def fake_ask(worker, msgs, usage, **kw):
            prompts.append(msgs[-1]['content'])
            usage[0] += 100
            usage[1] += 40
            return '```cpp\n// 0x82140000: fallback\nvoid Sub_82140000() {}\n```\nsymbol: Sub_82140000\nflags: /O2\n'

        r, _, exact_file, _, _ = self._run_search(pkt, items, addr, fake_ask, lambda *a: exact_out)
        self.assertTrue(r['exact'])
        self.assertTrue(exact_file)
        self.assertFalse(r['regional_assembly'])
        self.assertIn('ambiguous:', r['regional_fallback'])
        self.assertEqual(r['replies'], 1)
        self.assertNotIn('Regional assembly mode', prompts[0])

    def test_skeleton_failure_falls_back_and_search_completes_within_caps(self):
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        exact_out = _stock_from_items(base, items, {r.rid for r in bmap.regions}, bmap, exact=True)
        calls = {'n': 0}

        def fake_ask(worker, msgs, usage, **kw):
            calls['n'] += 1
            usage[0] += 100
            usage[1] += 40
            if calls['n'] <= 2:
                # Missing all but R1, and no definition of the named symbol to rebuild from -> invalid skeleton twice
                return ('```cpp\nvoid other() { /* M04_UNRESOLVED_REGION: R1 */ }\n'
                        '```\nsymbol: Sub_82100000\nflags: /O2\n')
            # Standard Search takes over and succeeds
            return '```cpp\n// 0x82100000: standard\nvoid Sub_82100000() {}\n```\nsymbol: Sub_82100000\nflags: /O2\n'

        r, _, exact_file, _, log_data = self._run_search(pkt, items, addr, fake_ask, lambda *a: exact_out,
                                                         info={'runs': 6}, rounds=5, passes=1)
        self.assertTrue(r['exact'])
        self.assertTrue(exact_file)
        self.assertEqual(r['regional_fallback'], 'skeleton-failed')
        self.assertEqual(r['replies'], 3)
        self.assertEqual(r['runs'], 1)
        self.assertEqual(sum(m['role'] == 'assistant' for m in log_data), r['replies'])

    def test_complete_non_exact_assembly_hands_off_to_search_refinement(self):
        base = 0x82110000
        addr = '%08X' % base
        pkt, items = build_jump_table_fixture(base, n_arms=4)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        skel = '\n'.join(['// 0x82110000: skel', 'void Sub_82110000(int x) {'] +
                         [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])

        def fake_ask(worker, msgs, usage, **kw):
            p = msgs[-1]['content']
            usage[0] += 150
            usage[1] += 60
            if 'Step 1 (skeleton)' in p:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            if m := re.search(r'fill ONLY region (R\d+)', p):
                return '```region\n// near_%s\nSub_work();\n```\n' % m.group(1)
            # Standard Search receives the complete assembled draft and refines it to EXACT!
            self.assertIn('Regional assembly completed all', p)
            return ('```cpp\n// 0x82110000: refined_exact\nvoid Sub_82110000(int x) {}\n'
                    '```\nsymbol: Sub_%s\nflags: /O2\n' % addr)

        def fake_compile(wt, src, a, sym, flags):
            if 'refined_exact' in src:
                return _stock_from_items(base, items, set(rids), bmap, exact=True)
            done = {rid for rid in rids if ('// near_' + rid) in src}
            # Final assembled file has all anchors covered but 1 non-anchor word off (not yet EXACT).
            return _stock_from_items(base, items, done, bmap, exact=False, drop_offsets=(12,))

        r, _, exact_file, _, _ = self._run_search(pkt, items, addr, fake_ask, fake_compile)
        self.assertTrue(r['exact'])
        self.assertTrue(exact_file)
        self.assertEqual(r['regional_fallback'], '')
        self.assertEqual(r['regional_complete_compilations'], 1)
        self.assertEqual(r['replies'], len(rids) + 2)  # skeleton + K regions + 1 Search refinement

    def test_cross_region_label_deletion_and_team_refused_blocked(self):
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        skel = '\n'.join([
            '// 0x82100000: skel with cross-region label',
            'void Sub_82100000() {',
            '    ' + (regional_assembly.UNRESOLVED_FMT % rids[0]),
            'L_82100168:',
        ] + ['    ' + (regional_assembly.UNRESOLVED_FMT % rid) for rid in rids[1:]] + ['}'])

        r1_tries = {'n': 0}
        r2_tries = {'n': 0}

        def fake_ask(worker, msgs, usage, **kw):
            p = msgs[-1]['content']
            usage[0] += 100
            usage[1] += 40
            if 'Step 1 (skeleton)' in p:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            rid = re.search(r'fill ONLY region (R\d+)', p).group(1)
            if rid == rids[0]:
                r1_tries['n'] += 1
                if r1_tries['n'] == 1:
                    # Duplicates skeleton cross-region label L_82100168:
                    return '```region\nL_82100168:\nint x = 1;\n```\n'
            if rid == rids[1]:
                r2_tries['n'] += 1
                if r2_tries['n'] == 1:
                    # Decompiler name refused by team_refused
                    return '```region\nint local_50 = 0;\n```\n'
            return '```region\n// ok_%s\nSub_work();\n```\n' % rid

        def fake_compile(wt, src, a, sym, flags):
            self.assertNotIn('local_50', src)
            self.assertEqual(src.count('L_82100168:'), 1)
            done = {rid for rid in rids if ('// ok_' + rid) in src}
            is_exact = (done == set(rids)) and not regional_assembly.contains_unresolved(src)
            return _stock_from_items(base, items, done, bmap, exact=is_exact)

        r, events, _, _, _ = self._run_search(
            pkt, items, addr, fake_ask, fake_compile,
            team_refused_fn=lambda wt, src, a: 'decompiler name local_50 (line 5)' if 'local_50' in src else '',
        )
        self.assertTrue(r['exact'])
        self.assertEqual(r1_tries['n'], 2)
        self.assertEqual(r2_tries['n'], 2)
        self.assertIn('format', [w for w, _ in events])
        self.assertIn('banned', [w for w, _ in events])

    def test_small_row_and_review_note_and_full_file_fallbacks(self):
        # 1. Small row (< 2 KiB) falls back before any regional reply.
        small_base = 0x82150000
        small_addr = '%08X' % small_base
        small_items = [enc_mr(31, 3)] + [enc_addi(3, 3, 1)] * 30 + [enc_blr()]
        small_pkt = make_packet(small_base, small_items)
        ok_small = stock([('blr', 'blr')], accepted=[0], exact=True, address=small_base, symbol='Sub_' + small_addr)
        r_small, _, _, _, _ = self._run_search(
            small_pkt, small_items, small_addr,
            lambda w, m, u, **k: ('```cpp\nvoid Sub_%s() {}\n```\nsymbol: Sub_%s\nflags: /O2\n'
                                  % (small_addr, small_addr)),
            lambda *a: ok_small,
        )
        self.assertTrue(r_small['exact'])
        self.assertFalse(r_small['regional_assembly'])
        self.assertEqual(r_small['regional_fallback'], 'below-min-size')

        # 2. Review note present falls back immediately.
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        ok_big = _stock_from_items(base, items, {r.rid for r in bmap.regions}, bmap, exact=True)
        r_note, _, _, _, _ = self._run_search(
            pkt, items, addr,
            lambda w, m, u, **k: '```cpp\nvoid Sub_%s() {}\n```\nsymbol: Sub_%s\nflags: /O2\n' % (addr, addr),
            lambda *a: ok_big,
            note='\nReview note: keep existing PR source.',
        )
        self.assertTrue(r_note['exact'])
        self.assertFalse(r_note['regional_assembly'])
        self.assertEqual(r_note['regional_fallback'], 'review-note-present')

        # 3. Model ignores skeleton markers and emits a complete resolved file -> compiled once, zero wasted work.
        r_full, _, _, _, _ = self._run_search(
            pkt, items, addr,
            lambda w, m, u, **k: ('```cpp\n// 0x82100000: full\nvoid Sub_%s() {}\n'
                                  '```\nsymbol: Sub_%s\nflags: /O2\n' % (addr, addr)),
            lambda *a: ok_big,
        )
        self.assertTrue(r_full['exact'])
        self.assertTrue(r_full['regional_assembly'])
        self.assertEqual(r_full['regional_fallback'], 'model-sent-full-file')
        self.assertEqual(r_full['replies'], 1)
        self.assertEqual(r_full['runs'], 1)

    def test_region_compile_failure_rolls_back_and_falls_back_to_search(self):
        base = 0x82100000
        addr = '%08X' % base
        pkt, items = build_nested_loop_fixture(base)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        skel = '\n'.join(['// 0x82100000: skel', 'void Sub_82100000() {'] +
                         [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])
        bad_err = compile_compare.Run('82100000.cpp(12) : error C2065: undeclared identifier\n')
        bad_err.verdict = (0, 0, False)

        def fake_ask(worker, msgs, usage, **kw):
            p = msgs[-1]['content']
            usage[0] += 100
            usage[1] += 40
            if 'Step 1 (skeleton)' in p:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            if m := re.search(r'fill ONLY region (R\d+)', p):
                rid = m.group(1)
                if rid == rids[1]:
                    return '```region\n// syntax_err\nundeclared_var = 1;\n```\n'
                return '```region\n// ok_%s\nSub_work();\n```\n' % rid
            return ('```cpp\n// 0x82100000: fallback_exact\nvoid Sub_%s() {}\n'
                    '```\nsymbol: Sub_%s\nflags: /O2\n' % (addr, addr))

        def fake_compile(wt, src, a, sym, flags):
            if 'syntax_err' in src:
                return bad_err
            if 'fallback_exact' in src:
                return _stock_from_items(base, items, set(rids), bmap, exact=True)
            done = {rid for rid in rids if ('// ok_' + rid) in src}
            return _stock_from_items(base, items, done, bmap, exact=False)

        r, _, exact_file, _, log_data = self._run_search(pkt, items, addr, fake_ask, fake_compile)
        self.assertTrue(r['exact'])
        self.assertTrue(exact_file)
        self.assertEqual(r['regional_fallback'], 'region-failed:' + rids[1])
        self.assertEqual(r['regional_regions_completed'], 1)
        self.assertEqual(sum(m['role'] == 'assistant' for m in log_data), r['replies'])


class SourceHelperTests(unittest.TestCase):
    """The source-level failures of the 2026-12-19 trial, each reduced to its shape."""
    marker = staticmethod(lambda rid: regional_assembly.UNRESOLVED_FMT % rid)

    def test_hollow_bodies(self):
        for body in ('{\n}', '{\n  /* clamp heading; placeholder */\n}', '// later', '(void)f27; (void) f28;', 'L_82100010:\n;',
                     '{ ; }'):
            self.assertTrue(regional_assembly.is_hollow(body), body)
            self.assertIn('holds no code', regional_assembly.parse_region_reply('```region\n%s\n```' % body)[3])
        for body in ('return;', 'x = 1;', 'Sub_82100000();', 'if (a) { }', 'switch (a) { default: break; }', 'f("//");'):
            self.assertFalse(regional_assembly.is_hollow(body), body)

    def test_scaffold_supplies_only_what_missing_regions_will(self):
        # 82542F80 and 823139F8: the return is in the last region (C4716)
        src = 'int Sub_1(int a) {\n%s\n%s\n}\n' % (self.marker('R1'), self.marker('R2'))
        self.assertTrue(regional_assembly.scaffold_partial(src, 'Sub_1').endswith('    return 0;\n}\n'))
        # 8222F3C0: a label before an unresolved region (C2143); and a goto into one (C2094)
        src = 'void Sub_1(int a) {\nif (a) goto L_2;\nif (!a) goto L_9;\nL_2:\n%s\n}\n' % self.marker('R2')
        out = regional_assembly.scaffold_partial(src, 'Sub_1')
        self.assertIn(self.marker('R2') + ' ;', out)
        self.assertIn('L_9: ;', out)
        self.assertNotIn('L_2: ;', out)
        self.assertNotIn('return 0;', out)
        self.assertTrue(regional_assembly.contains_unresolved(out))
        # pointers return 0 too; an unknown type (maybe a struct) is left to cl
        for ret, has in (('Foo*', True), ('unsigned __int64', True), ('Vec3', False), ('void', False)):
            src = '%s Sub_1()\n{\n%s\n}\n' % (ret, self.marker('R1'))
            self.assertEqual('return 0;' in regional_assembly.scaffold_partial(src, 'Sub_1'), has, ret)
        # a finished file is never touched
        done = 'int Sub_1() {\n}\n'
        self.assertEqual(regional_assembly.scaffold_partial(done, 'Sub_1'), done)

    def test_salvage_keeps_declarations_and_places_each_marker_once(self):
        bmap = types.SimpleNamespace(regions=[types.SimpleNamespace(rid='R%d' % i) for i in (1, 2, 3)])
        src = ('// 0x1: thing\nstruct S { int field_0; };\nextern float g_1;\nint Sub_1(S* s)\n{\n  goto L_A;\nL_A:\n  %s\n  { %s }\n}\n'
               % (self.marker('R2'), self.marker('R2')))
        self.assertEqual(regional_assembly.validate_skeleton(src, bmap)[0], 'invalid')
        out = regional_assembly.salvage_skeleton(src, 'Sub_1', bmap)
        self.assertEqual(regional_assembly.validate_skeleton(out, bmap)[0], 'ok')
        self.assertIn('struct S { int field_0; };\nextern float g_1;', out)
        self.assertIn('int Sub_1(S* s)\n{', out)
        self.assertNotIn('L_A', out)
        self.assertEqual(out.count(regional_assembly.DECL_MARKER), 1)
        self.assertEqual(regional_assembly.salvage_skeleton(src, 'Sub_2', bmap), '')

    def test_declarations_extend_structs_and_keep_types(self):
        skel = ('// 0x1: thing\nstruct Ent {\n  char pad_0[0x28];\n  int field_28;\n};\nextern float g_1[];\nvoid Sub_2(int);\n%s\n'
                'void Sub_1(Ent* e) {\n%s\n}\n' % (regional_assembly.DECL_MARKER, self.marker('R1')))
        # 82542F80 R7: a later region needs one more field of a struct declared before
        grown = 'struct Ent { char pad_0[0x28]; int field_28; char pad_2C[0x1B8]; float field_1E4; };'
        out, notes = regional_assembly.merge_declarations(skel, grown + '\nextern int g_7;\nextern int g_7;', 'Sub_1')
        self.assertEqual((out.count('struct Ent {'), out.count('extern int g_7;'), notes), (1, 1, []))
        self.assertIn('field_1E4', out)
        self.assertLess(out.index('g_7'), out.index('void Sub_1('))
        # a definition that would break finished regions is refused, and said so
        out, notes = regional_assembly.merge_declarations(skel, 'struct Ent { float field_4; };', 'Sub_1')
        self.assertEqual(out, skel)
        self.assertIn('drops field_28', notes[0])
        # 829925B8 R4: redeclared with another type (C2371, C2732)
        out, notes = regional_assembly.merge_declarations(skel, 'extern int* g_1;\nextern "C" int Sub_2(void*);', 'Sub_1')
        self.assertEqual(out, skel)
        self.assertEqual(len(notes), 2)
        self.assertIn('extern float g_1[];', notes[0])

    def test_cross_region_locals_are_declared_once_at_the_top(self):
        skel = 'void Sub_1(int a, int r31) {\n    int r30;\n%s\n}\n' % self.marker('R1')
        text = regional_assembly.parse_locals('```locals\nint r28;\nint r30;\nint r31;\nfloat f1, f2;\n```\n```region\nr28 = a;\n```')
        out = regional_assembly.add_locals(skel, text, 'Sub_1')
        self.assertEqual([out.count(x) for x in ('int r28;', 'int r30;', 'int r31', 'float f1, f2;')], [1, 1, 1, 1])
        self.assertLess(out.index('int r28;'), out.index(self.marker('R1')))
        self.assertEqual(regional_assembly.parse_locals('```locals\n%s\n```' % self.marker('R1')), '')

    def test_retry_corrections_win_over_the_failed_attempt(self):
        failed = 'extern int* g_1;\nvoid Sub_2(int);\nvoid Sub_3(int);\nextern int g_bad[;'
        out = regional_assembly.carry_over(failed, 'extern float g_1[];', 'Sub_2(g_1[0]);')
        self.assertEqual(out, 'void Sub_2(int);\nextern float g_1[];')
        self.assertEqual(regional_assembly.carry_over('', '', 'x = 1;'), '')

    def test_errors_quote_the_assembled_line(self):
        out = '1.cpp(2) : error C2039: x\n        1.cpp(1) : see declaration\n1.cpp(2) : error C2065: y\n1.cpp(99) : error C1: z\n'
        said = regional_assembly._error_lines(out, 'struct S;\n  e->field_1E4 = 0;\n')
        self.assertEqual(said, '\nThose lines of the assembled file:\n(2) e->field_1E4 = 0;')


class RegionCompletenessTests(unittest.TestCase):
    """Whole-loop behavior for what the trial showed: hollow and thin regions, and a retry that counts on its declarations."""
    setUp, _run_search = RegionalSearchRoutingTests.setUp, RegionalSearchRoutingTests._run_search

    def _setup(self, reply_for, compile_hook=None):
        base = 0x82110000
        addr = '%08X' % base
        pkt, items = build_jump_table_fixture(base, n_arms=6)
        bmap = regional_assembly.extract_map(pkt)
        rids = [r.rid for r in bmap.regions]
        skel = '\n'.join(['// 0x82110000: skel', 'void Sub_82110000(int x) {'] +
                         [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])
        tries, prompts = {}, []

        def ask(worker, msgs, usage, **kw):
            p = msgs[-1]['content']
            prompts.append(p)
            if 'Step 1 (skeleton)' in p:
                return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
            if not (m := re.search(r'fill ONLY region (R\d+)', p)):
                return ''
            rid = m.group(1)
            tries[rid] = tries.get(rid, 0) + 1
            return reply_for(rids, rid, tries[rid]) or '```region\n// ok_%s\nSub_work();\n```\n' % rid

        def compiled(wt, src, a, sym, flags):
            if compile_hook and (bad := compile_hook(src)):
                out = compile_compare.Run(bad)
                out.verdict = (0, 0, False)
                return out
            done = {rid for rid in rids if '// ok_%s\n' % rid in src}
            return _stock_from_items(base, items, done, bmap, exact=done == set(rids))

        r, events, *_ = self._run_search(pkt, items, addr, ask, compiled)
        return r, events, tries, prompts, rids

    def test_hollow_region_is_refused_before_compiling(self):
        r, events, tries, prompts, rids = self._setup(
            lambda rids, rid, n: '```region\n{\n}\n```\n' if rid == rids[1] and n == 1 else '')
        self.assertTrue(r['exact'])
        self.assertEqual((r['regional_hollow_replies'], r['regional_thin_regions'], tries[rids[1]]), (1, 0, 2))
        self.assertEqual(r['runs'], len(rids) + 1)
        self.assertTrue(any('holds no code' in p for p in prompts))

    def test_always_hollow_region_never_counts_as_completed(self):
        r, *_, rids = self._setup(lambda rids, rid, n: '```region\n{ }\n```\n' if rid == rids[1] else '')
        self.assertFalse(r['exact'])
        self.assertEqual(r['regional_fallback'], 'region-failed:' + rids[1])
        self.assertEqual(r['regional_regions_completed'], 1)

    def test_thin_region_gets_one_retry_then_goes_on(self):
        thin = lambda rids, rid, n: '```region\n// stub\nSub_work();\n```\n' if rid == rids[1] else ''
        r, _, tries, prompts, rids = self._setup(thin)
        self.assertEqual((tries[rids[1]], r['regional_thin_regions'], r['regional_fallback']), (2, 1, ''))
        self.assertEqual(r['regional_regions_completed'], len(rids))
        self.assertEqual(r['regional_complete_compilations'], 1)
        self.assertTrue(any('added only 0 instructions' in p for p in prompts))
        # a retry that is worse still leaves the thin build
        r, *_ = self._setup(lambda rids, rid, n: ('' if rid != rids[1] else thin(rids, rid, n) if n == 1 else '```region\n```\n'))
        self.assertEqual((r['regional_thin_regions'], r['regional_fallback']), (1, ''))

    def test_failed_attempts_declarations_reach_the_retry(self):
        # 82542F80 R7: the retry used a prototype its rolled-back first attempt had declared
        def reply(rids, rid, n):
            if rid != rids[-1]:
                return ''
            decl = '```declarations\nvoid Sub_82371000(int);\n```\n' if n == 1 else ''
            return decl + '```region\n// ok_%s\nSub_82371000(%s);\n```\n' % (rid, 'bad' if n == 1 else '1')

        def hook(src):
            if 'Sub_82371000(bad)' in src:
                return "82110000.cpp(%d) : error C2065: 'bad' : undeclared identifier\n" % (
                    1 + src[:src.index('Sub_82371000(bad)')].count('\n'))
            if 'Sub_82371000(1)' in src and 'void Sub_82371000(int);' not in src:
                return "82110000.cpp(3) : error C3861: 'Sub_82371000': identifier not found\n"
        r, _, tries, prompts, rids = self._setup(reply, hook)
        self.assertTrue(r['exact'])
        self.assertEqual(tries[rids[-1]], 2)
        self.assertTrue(any('Sub_82371000(bad);' in p and 'Those lines' in p for p in prompts))


class PairedOfflineBenchmarkTests(unittest.TestCase):
    """Offline paired A/B simulation: M02 coverage-only Search vs M02+M04 regional Search.

    Uses scripted model + synthetic compiler strictly offline to verify routing,
    measurements, and invariants. Does NOT measure live Flash performance.
    """

    def test_paired_cold_large_rows_m02_vs_m02_m04(self):
        cohort = [
            ('82100000', *build_nested_loop_fixture(0x82100000)),
            ('82102000', *build_nested_loop_fixture(0x82102000, min_words=560)),
            ('82110000', *build_jump_table_fixture(0x82110000, n_arms=6)),
            ('82112000', *build_jump_table_fixture(0x82112000, n_arms=4)),
            ('82120000', *build_combined_loop_switch_fixture(0x82120000)),
            ('82122000', *build_combined_loop_switch_fixture(0x82122000, min_words=580)),
        ]

        def run_arm(regional_on):
            summary = dict(
                rows=len(cohort),
                complete_compilations=0,
                preserved_anchors=0,
                total_anchors=0,
                tokens_in=0,
                tokens_out=0,
                sim_secs=0.0,
                verified_wins=0,
            )
            env = {
                'LSC4_COVERAGE_FEEDBACK': '1',
                regional_assembly.ENV_FLAG: '1' if regional_on else '0',
            }
            with patch.dict(os.environ, env):
                for row_no, (addr, pkt, items) in enumerate(cohort, 1):
                    base = int(addr, 16)
                    bmap = regional_assembly.extract_map(pkt)
                    rids = [r.rid for r in bmap.regions]
                    total_anchors = sum(len(r.calls) + len(r.exits) + len(r.switches) for r in bmap.regions)
                    summary['total_anchors'] += total_anchors

                    skel = '\n'.join(['// 0x%s: skel' % addr, 'void Sub_%s(int x) {' % addr] +
                                     [regional_assembly.UNRESOLVED_FMT % rid for rid in rids] + ['}'])
                    clock = {'t': 1000.0}
                    state = {'turn': 0, 'complete': 0, 'best_anchors': 0}

                    def fake_time():
                        return clock['t']

                    def fake_ask(worker, msgs, usage, **kw):
                        p = msgs[-1]['content']
                        state['turn'] += 1
                        clock['t'] += 1.5
                        if 'Step 1 (skeleton)' in p:
                            usage[0] += 400
                            usage[1] += 180
                            return '```cpp\n%s\n```\nsymbol: Sub_%s\nflags: /O2\n' % (skel, addr)
                        if m := re.search(r'fill ONLY region (R\d+)', p):
                            usage[0] += 320
                            usage[1] += 140
                            return '```region\n// sec_%s\nSub_work();\n```\n' % m.group(1)
                        # Single-file cold model under M02 alone: can add ~1 region per full-file reprint
                        # (higher output tokens per reply, and stalls on complex 5+ region functions before full).
                        usage[0] += 500
                        usage[1] += 420
                        k = min(state['turn'], max(2, len(rids) - 1))
                        done_tags = '\n'.join('// sec_%s' % rid for rid in rids[:k])
                        return (
                            '```cpp\n// 0x%s: single\nvoid Sub_%s(int x) {\n%s\n}\n'
                            '```\nsymbol: Sub_%s\nflags: /O2\n' % (addr, addr, done_tags, addr)
                        )

                    def fake_compile(wt, src, a, sym, flags):
                        clock['t'] += 0.25
                        done = {rid for rid in rids if ('// sec_' + rid) in src}
                        unresolved = regional_assembly.contains_unresolved(src)
                        is_exact = (done == set(rids)) and not unresolved
                        out = _stock_from_items(base, items, done, bmap, exact=is_exact)
                        if not unresolved and compile_compare.score(out)[1]:
                            state['complete'] += 1
                            snaps, _ = regional_assembly.evaluate_regions(bmap, out, rids, {})
                            cov_a = sum(snaps[rid].covered_anchors for rid in snaps)
                            state['best_anchors'] = max(state['best_anchors'], cov_a)
                        return out

                    with tempfile.TemporaryDirectory() as d:
                        args = types.SimpleNamespace(wt=d, worker='w', passes=1, rounds=8, seed=False)
                        with harnessparts.patch(
                            STATE_DIR=d,
                            BACKENDS={'w': {'loop': 'search', 'runs': 12}},
                            ask=fake_ask,
                            compile_text=fake_compile,
                            profile_packet=lambda *a: (pkt, '', 0),
                            deep_search=lambda a, r, b: (b, {}),
                            log_event=lambda *a, **kw: None,
                        ), patch('lsc4fleet.matching.search.time.time', side_effect=fake_time), \
                           patch('lsc4fleet.matching.regional_assembly.time.time', side_effect=fake_time):
                            r = search.work_row(args, '', set(), (row_no, addr, 4 * len(items), ''))
                    summary['complete_compilations'] += state['complete']
                    summary['preserved_anchors'] += (
                        r['regional_preserved_anchors'] if regional_on else state['best_anchors'])
                    summary['tokens_in'] += r['tokens'][0]
                    summary['tokens_out'] += r['tokens'][1]
                    summary['sim_secs'] += round(clock['t'] - 1000.0, 2)
                    summary['verified_wins'] += int(r['exact'])
            return summary

        control = run_arm(regional_on=False)
        treatment = run_arm(regional_on=True)
        print('\nM04 Offline Simulation Summary (unmeasured live):',
              {'control_m02_only': control, 'treatment_m02_m04': treatment})
        self.assertGreater(treatment['verified_wins'], control['verified_wins'])
        self.assertEqual(treatment['verified_wins'], len(cohort))
        self.assertEqual(treatment['preserved_anchors'], treatment['total_anchors'])
        self.assertGreater(treatment['preserved_anchors'], control['preserved_anchors'])
        self.assertLess(treatment['tokens_out'], control['tokens_out'])


if __name__ == '__main__':
    unittest.main()
