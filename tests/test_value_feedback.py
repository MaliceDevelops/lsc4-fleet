"""match.py's value check (the C++ repo's #1629): a load marked for the value it reads, and the other reasons it prints."""
import unittest

from lsc4fleet.matching import beta_verifier, compile_compare, harness_feedback, structural_feedback


def listing(rows, *, address=0x82000000, symbol='Sub_82000000', flags='/O2', exact=False):
    """match.py's own format: '%s %08x  %-36s | %s%s', the reason after the game's word, then its summary line."""
    lines = []
    for i, (mark, mine, game, why) in enumerate(rows):
        lines.append('%s %08x  %-36s | %s%s' % ('**' if mark else '  ', address + 4*i, mine, game, '   <- ' + why if why else ''))
    eq = sum(not r[0] for r in rows)
    lines.append('%08X %s %s: %d/%d equal, mine %d, theirs %d, same order 100%% -> %s' %
                 (address, symbol, flags, eq, len(rows), len(rows), len(rows), 'EXACT' if exact else 'NOT EXACT'))
    out = compile_compare.Run('\n'.join(lines))
    out.verdict = compile_compare.verdict('%08X' % address, 0 if exact else 1, out)
    return out


ONE_STEP = 'loads 0.01 where the original loads 0.010000001'
VALUE = listing([(False, 'lis r11, 0', 'lis r11, 0x820c', ''),
                 (True, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP),
                 (False, 'blr', 'blr', '')])


class AlignedTests(unittest.TestCase):
    def test_a_loaded_value_is_said_on_its_line_not_inside_the_games_word(self):
        eq, total, lines = compile_compare.aligned(VALUE)
        self.assertEqual((eq, total), (2, 3))
        self.assertEqual(lines, ["+0x4: yours `lfs f1, 0(r11)` | the game's `lfs f1, 0x2520(r11)`: "
                                 "yours loads 0.01, the game's 0.010000001"])

    def test_a_rejected_call_stays_visible_once_its_reason_is_out_of_the_key(self):
        why = 'calls Sub_82100000; the original goes to 82123450'
        out = listing([(True, 'bl 0', 'bl 0x82123450', why), (False, 'blr', 'blr', '')])
        self.assertEqual(compile_compare.aligned(out),
                         (1, 2, ["+0x0: yours `bl 0` | the game's `bl 0x82123450` (match.py: %s)" % why]))

    def test_a_row_matched_before_the_check_still_counts_as_equal(self):
        out = listing([(False, 'lis r11, 0', 'lis r11, 0x820c', ''),
                       (False, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP + ' (known: #1616)'),
                       (False, 'blr', 'blr', '')], exact=True)
        self.assertEqual(compile_compare.aligned(out), (3, 3, []))

    def test_the_rank_counts_the_value_as_a_difference(self):
        self.assertLess(compile_compare.rank(VALUE), 1.0)


class LoadedValuesTests(unittest.TestCase):
    def rows(self, pairs):
        return [l for l in listing(pairs).splitlines() if compile_compare.ROW.match(l)]

    def test_constants_say_how_to_write_the_games_value(self):
        line = harness_feedback.loaded_values(self.rows([
            (True, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP),
            (True, 'lfd f2, 0(r10)', 'lfd f2, 0x3d8(r10)', 'loads -0.4 where the original loads -0.4000000059604645'),
            (True, 'lfd f3, 0(r9)', 'lfd f3, 0x10(r9)', 'loads 1 where the original loads 0.1'),
            (True, 'lfs f4, 0(r8)', 'lfs f4, 0x84(r8)', 'loads 1 where the original loads 10'),
        ]))
        self.assertIn("+0x0 yours 0.01, the game's 0.010000001: write 0.010000001f", line)
        self.assertIn("+0x4 yours -0.4, the game's -0.4000000059604645: a float widened, (double)-0.4f", line)
        self.assertIn("+0x8 yours 1, the game's 0.1: write 0.1;", line)   # a double that is no float: as is
        self.assertIn("+0xC yours 1, the game's 10: write 10.0f.", line)
        self.assertTrue(line.startswith('Loaded values') and line.endswith('change nothing else.'))

    def test_strings_and_data_are_not_given_a_literal(self):
        line = harness_feedback.loaded_values(self.rows([
            (True, 'addi r4, r11, 0', 'addi r4, r11, 0x7c', "loads 'v0' where the original loads 'Per'"),
            (True, 'lwz r3, 0(r11)', 'lwz r3, 0x40(r11)', 'loads 01000000 where the original loads 02000000'),
        ]))
        self.assertIn("+0x0 yours 'v0', the game's starts 'Per'", line)   # match.py reads only as many bytes as ours has
        self.assertIn("+0x4 yours 01000000, the game's 02000000. Give", line)
        self.assertNotIn('write', line)

    def test_at_most_four_and_none_without_a_value_note(self):
        many = self.rows([(True, 'lfs f1, 0(r11)', 'lfs f1, 0x%x(r11)' % (4*k), ONE_STEP) for k in range(6)])
        self.assertIn('(and 2 more)', harness_feedback.loaded_values(many))
        why = 'calls Sub_82100000; the original goes to 82123450'
        self.assertEqual(harness_feedback.loaded_values(self.rows([(True, 'bl 0', 'bl 0x82123450', why)])), '')
        self.assertEqual(harness_feedback.loaded_values(self.rows([(True, 'li r3, 1', 'li r3, 2', '')])), '')

    def test_positional_keeps_the_reason_out_of_the_games_word(self):
        rows = self.rows([(True, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP)])
        self.assertEqual(harness_feedback.positional(rows), [(0, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)')])

    def test_symptom_does_not_call_a_value_a_load_order(self):
        rows = self.rows([(True, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP),
                          (False, 'li r3, 0', 'li r3, 0', ''),
                          (True, 'addi r4, r4, 8', 'addi r4, r4, 12', '')])
        self.assertEqual(harness_feedback.symptom(rows, harness_feedback.positional(rows)), ('', ''))


class FeedbackTests(unittest.TestCase):
    def test_the_values_line_comes_before_the_differences(self):
        text = compile_compare.feedback(VALUE)
        lines = text.splitlines()
        first = next(i for i, l in enumerate(lines) if l.startswith('Loaded values'))
        self.assertLess(first, next(i for i, l in enumerate(lines) if l.startswith('+0x')))
        self.assertIn('write 0.010000001f', text)

    def test_no_values_line_when_exact(self):
        out = listing([(False, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP + ' (known: #1616)')], exact=True)
        self.assertNotIn('Loaded values', compile_compare.feedback(out))


class TargetsTests(unittest.TestCase):
    CALL = 'calls Sub_82100000; the original goes to 82123450'
    # one extra instruction in ours: the marked call at +0x4 lines up with the game's +0x0, so no diff line can name it
    SHIFTED = listing([(True, 'li r4, 1', 'bl 0x82100000', ''),
                       (True, 'bl 0', 'bl 0x82123450', CALL),
                       (True, 'bl 0', 'blr', ''),
                       (True, 'blr', '', '')])

    def test_a_reason_the_alignment_cannot_place_is_still_said(self):
        self.assertFalse([l for l in compile_compare.aligned(self.SHIFTED)[2] if 'Sub_82100000' in l])
        text = compile_compare.feedback(self.SHIFTED)
        self.assertIn('Targets (match.py checks where each call, branch and jump-table entry goes; '
                      "the instructions are the game's): +0x4 %s." % self.CALL, text)
        self.assertNotIn('   <- ', next(l for l in text.splitlines() if l.startswith('Targets')))

    def test_values_stay_on_their_own_line_and_at_most_four_targets(self):
        rows = [l for l in VALUE.splitlines() if compile_compare.ROW.match(l)]
        self.assertEqual(harness_feedback.marked_targets(rows), '')
        jumps = listing([(True, '.long 0x00000000', 'lwz r16, 0x%x(r29)' % (0x1d94 + 4*k),
                          'jumps to 821D1D40; the original jumps to 821D%04X' % (0x1d94 + 4*k)) for k in range(6)])
        line = harness_feedback.marked_targets([l for l in jumps.splitlines() if compile_compare.ROW.match(l)])
        self.assertEqual(line.count('jumps to 821D1D40'), 4)
        self.assertTrue(line.endswith('the original jumps to 821D1DA0 (and 2 more).'))


class BetaTests(unittest.TestCase):
    def test_listing_accepts_a_known_note_on_an_accepted_row_and_nothing_else(self):
        known = listing([(False, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', ONE_STEP + ' (known: #1616)'),
                         (False, 'blr', 'blr', '')], exact=True)
        s = beta_verifier.listing(known, compile_compare.score(known))
        self.assertIsNotNone(s)
        self.assertEqual(s.notes, {})
        for why in (ONE_STEP, 'calls Sub_82100000; the original goes to 82123450'):   # an accepted row has no other reason
            with self.subTest(why=why):
                out = listing([(False, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', why), (False, 'blr', 'blr', '')], exact=True)
                self.assertIsNone(beta_verifier.listing(out, compile_compare.score(out)))

    def test_frontier_and_shadow_name_the_loaded_value(self):
        s = beta_verifier.listing(VALUE, compile_compare.score(VALUE))
        evidence = beta_verifier.shadow(s)
        self.assertEqual((evidence['loaded_value_conflicts'], evidence['unclassified_notes']), (1, 0))
        self.assertIn("1 load(s) reading another value than the game's", beta_verifier.reason_note(evidence))
        edits = compile_compare._diagnostic_edits(s.mine, s.game, s.marks[0])
        lines = structural_feedback.frontier(s, s, edits, 1, '')
        self.assertIn('(/O2, loaded value)', lines[0])
        self.assertEqual(lines[1], "It loads 0.01; the game's loads 0.010000001. Give that load the game's value.")


if __name__ == '__main__':
    unittest.main()
