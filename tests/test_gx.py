"""gx.py's register-tracking helpers.   python -I tests/test_gx.py

gx.py reads the game image and dispatches on sys.argv at import time, so this test uses ast
to pull out the module-level helpers (_NO_GPR_WRITE, _VOLATILES, _DFORM_UPDATE, _CALL_XL_XO,
_dest_gpr) without executing anything else. It then covers both the text-operand classifier
and the raw-word call / update-form detection the main loop uses."""
import ast
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GX = os.path.join(HERE, 'scripts', 'gx.py')


def helpers():
    """Pull the four tuples and _dest_gpr out of scripts/gx.py into a fresh namespace."""
    tree = ast.parse(open(GX, encoding='utf-8').read())
    wanted = {'_NO_GPR_WRITE', '_VOLATILES', '_DFORM_UPDATE', '_CALL_XL_XO', '_dest_gpr'}
    picked = [n for n in tree.body if isinstance(n, ast.Assign) and any(t.id in wanted for t in n.targets if isinstance(t, ast.Name))
              or isinstance(n, ast.FunctionDef) and n.name in wanted]
    ns = {}
    exec(compile(ast.Module(body=picked, type_ignores=[]), GX, 'exec'), ns)
    assert wanted <= set(ns), 'helpers missing: %s' % (wanted - set(ns))
    return ns


H = helpers()
_dest_gpr = H['_dest_gpr']
_DFORM_UPDATE = H['_DFORM_UPDATE']
_CALL_XL_XO = H['_CALL_XL_XO']
_VOLATILES = H['_VOLATILES']


def is_call(w):
    """Mirror the gx.py call-detect expression for raw-word unit tests."""
    op = w >> 26
    return bool((w & 1) and (op in (16, 18) or (op == 19 and ((w >> 1) & 0x3ff) in _CALL_XL_XO)))


def is_dform_update(w):
    """Mirror the gx.py update-form detect expression."""
    op = w >> 26
    return op in _DFORM_UPDATE or (op in (58, 62) and (w & 3) == 1)


class DestGpr(unittest.TestCase):
    """_dest_gpr returns the destination GPR index, or None for non-GPR-writing instructions."""

    def test_plain_gpr_writers(self):
        # Instructions that write a GPR as their first operand return its index.
        self.assertEqual(_dest_gpr('lwz', 'r11, 0x4028(r11)'), 11)
        self.assertEqual(_dest_gpr('lbz', 'r3, 0(r4)'), 3)
        self.assertEqual(_dest_gpr('lhz', 'r5, 0x10(r6)'), 5)
        self.assertEqual(_dest_gpr('ld', 'r9, 0(r1)'), 9)
        self.assertEqual(_dest_gpr('addi', 'r12, r11, 8'), 12)
        self.assertEqual(_dest_gpr('addis', 'r11, 0, 0x831a'), 11)
        self.assertEqual(_dest_gpr('mr', 'r11, r3'), 11)
        self.assertEqual(_dest_gpr('or', 'r0, r3, r3'), 0)
        self.assertEqual(_dest_gpr('neg', 'r4, r5'), 4)
        self.assertEqual(_dest_gpr('extsw', 'r4, r5'), 4)
        self.assertEqual(_dest_gpr('cntlzw', 'r4, r5'), 4)
        self.assertEqual(_dest_gpr('rlwinm', 'r11, r11, 2, 0, 29'), 11)
        self.assertEqual(_dest_gpr('slwi', 'r11, r11, 2'), 11)

    def test_mf_variants_are_gpr_writers(self):
        # mflr/mfcr/mfspr/mfmsr write the first r operand. mt* are blocked (mt prefix).
        self.assertEqual(_dest_gpr('mflr', 'r12'), 12)
        self.assertEqual(_dest_gpr('mfcr', 'r0'), 0)
        self.assertEqual(_dest_gpr('mfspr', 'r11, 0x100'), 11)

    def test_record_form_rstrip_dot(self):
        # add. (record form) still writes rd — rstrip('.') on the mnemonic lets it through.
        self.assertEqual(_dest_gpr('add.', 'r3, r11, r11'), 3)

    def test_stores_blocked(self):
        for m, op_str in [('stw', 'r11, 0(r1)'), ('stb', 'r3, 0(r4)'), ('std', 'r5, 0(r1)'),
                          ('stwu', 'r1, -0x50(r1)'), ('stwx', 'r3, r4, r5'),
                          ('stfs', 'f1, 0(r3)'), ('stfd', 'f2, 0(r3)')]:
            self.assertIsNone(_dest_gpr(m, op_str), 'store %s should be blocked' % m)

    def test_branches_blocked(self):
        for m, op_str in [('b', 'loc_80000000'), ('bl', '0x82146790'), ('bne', 'cr0, loc_x'),
                          ('beq', 'cr0, loc_y'), ('blr', ''), ('bctr', ''), ('bctrl', '')]:
            self.assertIsNone(_dest_gpr(m, op_str), 'branch %s should be blocked' % m)

    def test_compares_blocked(self):
        self.assertIsNone(_dest_gpr('cmpwi', 'cr6, r11, 0'))
        self.assertIsNone(_dest_gpr('cmpw', 'cr0, r3, r4'))
        self.assertIsNone(_dest_gpr('cmpd', 'cr0, r3, r4'))
        self.assertIsNone(_dest_gpr('cmpldi', 'cr6, r3, 0'))

    def test_move_to_spr_blocked(self):
        self.assertIsNone(_dest_gpr('mtlr', 'r0'))
        self.assertIsNone(_dest_gpr('mtctr', 'r3'))
        self.assertIsNone(_dest_gpr('mtcr', 'r0'))
        self.assertIsNone(_dest_gpr('mtspr', '0x100, r11'))

    def test_traps_and_barriers_blocked(self):
        self.assertIsNone(_dest_gpr('trap', ''))
        self.assertIsNone(_dest_gpr('twui', 'r0, 0x16'))
        self.assertIsNone(_dest_gpr('tdi', '31, r3, 0'))
        self.assertIsNone(_dest_gpr('sync', ''))
        self.assertIsNone(_dest_gpr('isync', ''))
        self.assertIsNone(_dest_gpr('eieio', ''))

    def test_floats_blocked(self):
        # fp register names (f1, fr1) don't look like GPRs; f-prefixed mnemonics are blocked.
        self.assertIsNone(_dest_gpr('fmr', 'f1, f2'))
        self.assertIsNone(_dest_gpr('fadd', 'f1, f2, f3'))
        self.assertIsNone(_dest_gpr('fcmpu', 'cr0, f1, f2'))
        self.assertIsNone(_dest_gpr('lfs', 'f1, 0(r3)'))
        self.assertIsNone(_dest_gpr('lfd', 'f1, 0(r3)'))

    def test_vmx128_blocked_by_operand(self):
        # VMX128 mnemonics (lvx128, stvx128, vadduwm) take vector registers; first operand is v0,
        # not r\d+, so _dest_gpr returns None without needing them in the prefix list.
        self.assertIsNone(_dest_gpr('lvx128', 'v0, r3, r4'))
        self.assertIsNone(_dest_gpr('vadduwm', 'v0, v1, v2'))
        self.assertIsNone(_dest_gpr('vsldoi128', 'v0, v1, v2, 4'))

    def test_bad_operand_shapes(self):
        # Odd first-operand shapes don't produce false positives.
        self.assertIsNone(_dest_gpr('lwz', ''))
        self.assertIsNone(_dest_gpr('addi', 'r32, r0, 0'))   # r32 is out of range
        self.assertIsNone(_dest_gpr('addi', 'rA, r0, 0'))    # not numeric
        self.assertIsNone(_dest_gpr('.long', '0x12345678'))  # the caller already filters this


class CallDetect(unittest.TestCase):
    """is_call distinguishes calls (which clobber volatiles) from returns and non-call branches."""

    def test_bl_is_call(self):
        # 0x4BFFFFFD = bl .-4 (op 18, LK=1)
        self.assertTrue(is_call(0x4BFFFFFD))

    def test_bla_is_call(self):
        # bl absolute (op 18, AA=1, LK=1): 0x48000002 | 1 = 0x48000003
        self.assertTrue(is_call(0x48000003))

    def test_bcl_is_call(self):
        # bc with LK=1 (op 16, LK=1). 0x40820001 = bne- cr0, .+0 with LK=1.
        self.assertTrue(is_call(0x40820001))

    def test_blrl_is_call(self):
        # blrl: 0x4E800021 (op 19, XO=16, LK=1).
        self.assertTrue(is_call(0x4E800021))

    def test_bctrl_is_call(self):
        # bctrl: 0x4E800421 (op 19, XO=528, LK=1).
        self.assertTrue(is_call(0x4E800421))

    def test_returns_are_not_calls(self):
        # blr: 0x4E800020 (op 19, XO=16, LK=0). bctr: 0x4E800420 (op 19, XO=528, LK=0).
        self.assertFalse(is_call(0x4E800020))
        self.assertFalse(is_call(0x4E800420))

    def test_plain_branch_is_not_call(self):
        # b .+4 : op 18, LK=0.
        self.assertFalse(is_call(0x48000004))
        # bne without LK: op 16, LK=0.
        self.assertFalse(is_call(0x40820000))

    def test_non_branch_opcodes_not_calls(self):
        # addi r3, r4, 1  (op 14) — LK bit is part of its immediate, don't false-positive.
        self.assertFalse(is_call(0x38640001))
        # lwz r3, 1(r4)   (op 32, d=1). The low bit of w is a data bit, not LK.
        self.assertFalse(is_call(0x80640001))


class DformUpdate(unittest.TestCase):
    """is_dform_update picks out the loads/stores that write back ra."""

    def test_lwzu_matches(self):
        # lwzu r3, 8(r4) : op 33, rt=3, ra=4, d=8  → 0x84640008
        self.assertTrue(is_dform_update(0x84640008))

    def test_stwu_matches(self):
        # stwu r1, -0x50(r1) : op 37  → 0x9421FFB0
        self.assertTrue(is_dform_update(0x9421FFB0))

    def test_lfsu_matches(self):
        # lfsu f1, 4(r3) : op 49  → 0xC4230004
        self.assertTrue(is_dform_update(0xC4230004))

    def test_ldu_matches(self):
        # ldu r3, 0x10(r4) : op 58, suffix bits = 01  → 0xE8640011
        self.assertTrue(is_dform_update(0xE8640011))

    def test_stdu_matches(self):
        # stdu r1, -0x80(r1) : op 62, suffix bits = 01  → 0xF821FF81
        self.assertTrue(is_dform_update(0xF821FF81))

    def test_non_update_variants_dont_match(self):
        # lwz (op 32), stw (op 36), ld (op 58 suffix=00), std (op 62 suffix=00) — no writeback.
        self.assertFalse(is_dform_update(0x80640000))  # lwz
        self.assertFalse(is_dform_update(0x90640000))  # stw
        self.assertFalse(is_dform_update(0xE8640000))  # ld
        self.assertFalse(is_dform_update(0xF8640000))  # std
        # lmw / stmw (op 46 / 47) also don't update ra; stmw (47) is deliberately NOT in the list.
        self.assertFalse(is_dform_update(0xB8640000))  # lmw
        self.assertFalse(is_dform_update(0xBC640000))  # stmw

    def test_lwa_not_classified_as_update(self):
        # op 58 suffix=10 = lwa (sign-extending load, no writeback). Must not match.
        self.assertFalse(is_dform_update(0xE8640002))


class Volatiles(unittest.TestCase):
    def test_r0_and_r3_through_r12(self):
        self.assertEqual(set(_VOLATILES), {0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12})

    def test_r1_r2_r13_and_above_preserved(self):
        for r in (1, 2, 13, 14, 15, 20, 31):
            self.assertNotIn(r, _VOLATILES)


if __name__ == '__main__':
    unittest.main()
