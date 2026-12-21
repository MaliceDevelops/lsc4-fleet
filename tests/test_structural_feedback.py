"""Offline fixtures for the beta, frontier-only PPC mismatch observations."""
import os
import unittest
from unittest.mock import patch

from lsc4fleet.matching import beta_verifier, compile_compare, structural_feedback


def stock(pairs, *, flags='/O2', address=0x82000000, symbol='Sub_82000000', accepted=(), exact=False, notes=None):
    """Synthetic stock format, including match.py's zero-based candidate and absolute retail disassembly."""
    notes = notes or {}
    rows = []
    for i, (left, right) in enumerate(pairs):
        yes = i in accepted or (left == right and left and i not in notes)
        rows.append('%s %08x  %-36s | %s%s' % ('  ' if yes else '**', address + i*4, left, right,
                                                '   <- ' + notes[i] if i in notes else ''))
    nm, ng = (sum(bool(p[k]) for p in pairs) for k in (0, 1))
    eq = sum(r.startswith('  ') for r in rows)
    rows.append('%08X %s %s: %d/%d equal, mine %d, theirs %d, same order 90%% -> %s' %
                (address, symbol, flags, eq, ng, nm, ng, 'EXACT' if exact else 'NOT EXACT'))
    out = compile_compare.Run('\n'.join(rows))
    out.verdict = compile_compare.verdict('%08X' % address, 0 if exact else 1, out)
    return out


def pair(mine, game):
    assert len(mine) == len(game)
    return [('replace', 0, len(mine), 0, len(game))]


class StructuralFeedbackTests(unittest.TestCase):
    def test_stack_offsets_with_two_aligned_same_width_accesses(self):
        mine = ['stw r4, 16(r1)', 'lwz r5, 0x10(r1)']
        game = ['stw r4, 0x20(r1)', 'lwz r5, 32(r1)']
        out = structural_feedback.stack_relations(mine, game, pair(mine, game))
        self.assertIn('yours +0x10 | game +0x20 (2 paired 4-byte accesses)', out)
        self.assertIn('Not variable identities', out)
        self.assertEqual(structural_feedback.stack_relations(mine, game, [('replace', 0, 2, 0, 1)]), '')
        self.assertEqual(structural_feedback.stack_relations(mine[:1], game[:1], pair(mine[:1], game[:1])), '')

    def test_conflicts_in_both_directions_and_equal_offsets(self):
        mine = ['stw r4, 16(r1)', 'lwz r5, 16(r1)']
        game = ['stw r4, 32(r1)', 'lwz r5, 32(r1)']
        for lhs, rhs in [('lwz r3, 16(r1)', 'lwz r3, 48(r1)'),    # one source offset, two game offsets
                         ('lwz r3, 48(r1)', 'lwz r9, 32(r1)'),    # one game offset, two source offsets
                         ('lwz r3, 16(r1)', 'lwz r3, 16(r1)'),    # an unchanged offset contradicts the relation
                         ('stfd f3, 16(r1)', 'stfd f3, 32(r1)')]:  # observed widths disagree
            with self.subTest(lhs=lhs, rhs=rhs):
                m, g = mine + [lhs], game + [rhs]
                self.assertEqual(structural_feedback.stack_relations(m, g, pair(m, g)), '')

    def test_unrecognized_update_indirect_or_changed_registers_do_not_support_relations(self):
        for m, g in [
            (['stw r4, 16(r31)', 'lwz r5, 16(r31)'], ['stw r4, 32(r31)', 'lwz r5, 32(r31)']),
            (['stwu r1, -64(r1)', 'stwu r1, -64(r1)'], ['stwu r1, -96(r1)', 'stwu r1, -96(r1)']),
            (['stw r4, 16(r1)', 'lwz r5, 16(r1)'], ['sth r4, 32(r1)', 'lhz r5, 32(r1)']),
            (['stw r4, 16(r1)', 'lwz r5, 16(r1)'], ['stw r6, 32(r1)', 'lwz r7, 32(r1)']),
            (['std r4, 65536(r1)', 'ld r5, 65536(r1)'], ['std r4, 32(r1)', 'ld r5, 32(r1)']),
        ]:
            with self.subTest(m=m, g=g):
                self.assertEqual(structural_feedback.stack_relations(m, g, pair(m, g)), '')

    def test_stack_relations_are_bounded_and_sorted_by_number_of_observations(self):
        m = [f'lwz r3, {8*k}(r1)' for k in range(1, 6) for _ in range(k + 1)]
        g = [f'lwz r3, {0x80+8*k}(r1)' for k in range(1, 6) for _ in range(k + 1)]
        out = structural_feedback.stack_relations(m, g, pair(m, g))
        self.assertEqual(out.count('paired 4-byte accesses'), 3)
        self.assertLess(out.index('(6 paired'), out.index('(5 paired'))
        self.assertNotIn('yours +0x8 |', out)

    def test_inventory_distinguishes_order_from_net_counts_and_is_bounded(self):
        m, g = ['mr r3, r4', 'lwz r5, 8(r3)', 'blr'], ['lwz r5, 8(r3)', 'mr r3, r4', 'blr']
        order = structural_feedback.mnemonic_inventory(m, g)
        self.assertIn('order differs with the same counts', order)
        self.assertIn('equivalence', order)
        self.assertNotIn('missing', order)
        self.assertEqual(structural_feedback.mnemonic_inventory(m, ['mr r3, r5', *m[1:]]), '')
        out = structural_feedback.mnemonic_inventory(m, ['sth r5, 8(r3)', 'mr r3, r4', 'blr'])
        self.assertIn('missing sth x1; extra lwz x1', out)
        self.assertNotIn('order differs', out)
        out = structural_feedback.mnemonic_inventory(['mr'] * 5, ['lwz', 'lbz', 'sth', 'std', 'blr'])
        self.assertIn('(+1 more types)', out)
        self.assertIn('extra mr x5', out)
        self.assertNotIn('sth x1', out)
        self.assertEqual(structural_feedback.mnemonic_inventory(['.long 0x1', 'mr'], ['mr', '.long 0x2']), '')

    def test_frontier_only_on_eligible_verified_mismatches(self):
        pairs = [
            ('stw r4, 16(r1)', 'stw r4, 32(r1)'),
            ('lwz r5, 16(r1)', 'lwz r5, 32(r1)'),
            ('lbz r3, 0(r5)', 'lhz r3, 0(r5)'),
            ('blr', 'blr'),
        ]
        out = stock(pairs)
        before_score = compile_compare.score(out)
        before_align = compile_compare.aligned(out)
        with patch.dict(os.environ, LSC4_COMBINED_BETA='1'):
            frontier = compile_compare.feedback(out, frontier=True)
        self.assertIn('Observed r1 stack offsets: yours +0x10 | game +0x20', frontier)
        self.assertIn('missing lhz x1; extra lbz x1', frontier)
        incomplete = compile_compare.Run(out.replace('mine 4, theirs 4', 'mine 5, theirs 5'))
        incomplete.verdict = before_score
        exact = stock(pairs)
        exact.verdict = (4, 4, True)
        small = stock([('lbz r3, 0(r5)', 'lhz r3, 0(r5)'), ('blr', 'blr')])
        with patch.dict(os.environ, LSC4_COMBINED_BETA='1'):
            ordinary = [
            compile_compare.feedback(out),
            compile_compare.feedback(out, frontier=True, repeated=True),
            compile_compare.feedback(exact, frontier=True),
            compile_compare.feedback('error C2065: x', frontier=True),
            compile_compare.feedback(incomplete, frontier=True),
            compile_compare.feedback(small, frontier=True),
            ]
        for feedback in ordinary:
            self.assertNotIn('Observed r1 stack offsets', feedback)
            self.assertNotIn('Mnemonic inventory', feedback)
        self.assertEqual(compile_compare.score(out), before_score)
        self.assertEqual(compile_compare.aligned(out), before_align)

    def test_disabled_frontier_matches_pre_beta_transcript_and_standard_untouched(self):
        pairs = [('li r3, 2', 'li r3, 1'), ('blr', 'blr')]
        out = stock(pairs)
        summary = out.splitlines()[-1]
        old_standard = ("Lined up: 1 of 2 lined up (by position: 1/2 equal).\n" + summary
                        + "\nDifferences:\n+0x0: yours \x60li r3, 2\x60 | the game's \x60li r3, 1\x60")
        old_frontier = old_standard + '\nBy position, ** marks a mismatch (offset, yours | game):\n' + '\n'.join(
            '%s +0x%X %s' % (row[:2], 4*i, row[13:].rstrip()) for i, row in enumerate(out.splitlines()[:-1]))
        for flag in ['', '0', 'true', '1']:
            with self.subTest(flag=flag), patch.dict(os.environ, LSC4_COMBINED_BETA=flag):
                self.assertEqual(compile_compare.feedback(out), old_standard)
                text = compile_compare.feedback(out, frontier=True)
                if flag != '1':
                    self.assertEqual(text, old_frontier)
                    self.assertIsNone(compile_compare.beta_shadow(out))
                else:
                    self.assertIn('First stock mismatch +0x0', text)
                    self.assertEqual(compile_compare.feedback(out, frontier=True, repeated=True), old_standard)

    @patch.dict(os.environ, LSC4_COMBINED_BETA='1')
    def test_length_changing_hunk_has_a_real_retail_call_anchor_not_a_helper_claim(self):
        pairs = [('bl 0', 'bl 0x82000080'), ('mr r4, r3', 'bl 0x82000100'),
                 ('blr', 'mr r4, r3'), ('', 'blr')]
        out = stock(pairs, accepted=[0])
        packet = 'Matched examples:\n--- src/82000100.cpp (matched, /O2, direct callee) ---\nvoid f();'
        text = compile_compare.feedback(out, packet, frontier=True)
        self.assertIn('First stock mismatch +0x4', text)
        self.assertIn('Aligned hunk touching this offset:', text)
        self.assertIn('preceding retail bl/bla +0x0 -> 82000080', text)
        self.assertIn('yours/game 1/2, here 0/1', text)
        self.assertIn('retail +0x4 -> 82000100; see its packet direct-callee example', text)
        self.assertNotIn('direct-callee example', compile_compare.feedback(out, packet.replace('direct callee', 'nearby'),
                                                                           frontier=True))

    @patch.dict(os.environ, LSC4_COMBINED_BETA='1')
    def test_known_target_contradiction_stays_visible_with_same_link_count(self):
        out = stock([('bl 0', 'bl 0x82001230'), ('blr', 'blr')],
                    notes={0:'calls sub_82003450; the original goes to 82001230'})
        before = (compile_compare.score(out), compile_compare.aligned(out), compile_compare.rank(out))
        self.assertFalse(before[0][2])
        self.assertLess(before[2], 1)
        text = compile_compare.feedback(out, frontier=True)
        self.assertIn('NOT EXACT', text)
        self.assertIn('reject', text)
        self.assertIn('named 82003450 vs retail 82001230', text)
        self.assertIn('yours/game 1/1', text)
        self.assertIn('calls sub_82003450', text)  # the canonical listing itself is still shown
        self.assertEqual((compile_compare.score(out), compile_compare.aligned(out), compile_compare.rank(out)), before)

    @patch.dict(os.environ, LSC4_COMBINED_BETA='1')
    def test_control_flow_and_unknowns_not_counted_as_direct_calls(self):
        for a, b, kind in [('bctrl', 'blr', 'indirect/conditional transfer vs return form'),
                           ('blr', 'bnelr cr6', 'return form vs indirect/conditional transfer'),
                           ('bctr', 'beq cr6, 0x82000004', 'branch into printed range'),
                           ('blr', 'b 0x82000080', 'branch outside printed range'),
                           ('lwz r3, 4(r3)', '.long 0x04831000', 'undecoded word; cause unknown')]:
            with self.subTest(a=a, b=b):
                text = compile_compare.feedback(stock([(a, b), ('blr','blr')]), frontier=True)
                self.assertIn(kind, text)
                self.assertNotIn('Decoded direct-link residual', text)
        out = stock([('.long 0x00000000', 'bl 0x82000040'), ('li r3, 2', 'li r3, 1'), ('blr','blr')], accepted=[0])
        self.assertNotIn('Decoded direct-link residual', compile_compare.feedback(out, frontier=True))

    @patch.dict(os.environ, LSC4_COMBINED_BETA='1')
    def test_extra_diagnostics_are_bounded_and_lead_long_lists(self):
        out = stock([('bl 0', 'bl 0x82001234')] * 150,
                    notes={i:'calls Sub_82000040; the original goes to 82001234' for i in range(150)})
        s = beta_verifier.listing(out, out.verdict)
        notes = structural_feedback.frontier(s, s, [('equal', 0, 150, 0, 150)], 150, '')
        self.assertLessEqual(len('\n'.join(notes)), structural_feedback.DIAGNOSTIC_CHARS)
        self.assertEqual('\n'.join(notes).count('82000040'), 1)
        self.assertIn('stock checker rejected 150 target(s)', '\n'.join(notes))
        text = compile_compare.feedback(out, frontier=True)
        self.assertLess(text.index('First stock mismatch'), text.index('+0x0: yours'))
