"""Stock-listing evidence only. No COFF data is supplied, so no test may establish a data binding."""
import os
import unittest
from unittest.mock import patch

from lsc4fleet.matching import beta_verifier, compile_compare
from tests.test_structural_feedback import stock


def with_text(out, text):
    x = compile_compare.Run(text)
    x.verdict = out.verdict
    return x


@patch.dict(os.environ, LSC4_COMBINED_BETA='1')
class StockEvidenceTests(unittest.TestCase):
    def test_positive_stock_status_is_not_typed_data_or_callee_proof(self):
        out = stock([('bl 0', 'bl 0x82001234'),
                     ('lis r11, 0', 'lis r11, -0x7e00'), ('addi r11, r11, 0', 'addi r11, r11, -0x30'),
                     ('lwz r3, 0(r11)', 'lwz r3, 64(r11)'), ('.long 0x00000000', '.long 0x82001100'),
                     ('blr', 'blr')], accepted=range(6), exact=True)
        report = compile_compare.beta_shadow(out)
        self.assertEqual(report['accepted_direct_link_pairs_without_printed_binding'], 1)
        self.assertEqual((report['target_conflicts'], report['accepted_zero_half_shapes'],
                          report['accepted_zero_word_shapes'], report['first_data_offset']), (0, 3, 1, 4))
        self.assertIn('unknown', report['typed_data_binding'])
        self.assertTrue(compile_compare.score(out)[2])         # unchanged canonical authority
        self.assertNotIn('Relocation observations', compile_compare.feedback(out, frontier=True))
        # Even exchanging payloads under an accepted zero word cannot be detected
        # from this input. Do not invent a (favorable or unfavorable) binding.
        other = with_text(out, out.replace('0x82001100', '0x82009900'))
        self.assertEqual(compile_compare.beta_shadow(other), report)

    def test_unmasked_constants_and_changed_registers_are_not_relocation_candidates(self):
        out = stock([('lis r3, 0', 'lis r3, 4'), ('li r3, 0', 'li r3, 7'),
                     ('addi r3, r4, 0', 'addi r3, r7, 4'), ('lwz r3, 0(r4)', 'lwz r3, 4(r7)')],
                    accepted=[1, 2, 3])
        self.assertEqual(compile_compare.beta_shadow(out)['accepted_zero_half_shapes'], 0)

    def test_known_local_conflict_outside_and_unknown_annotations_distinct(self):
        out = stock([('b 0', 'b 0x82000004'), ('b 0', 'b 0x82000008'), ('b 0', 'b 0x82000000'),
                     ('blr', 'blr')],
                    notes={0:'branches to 82000008; the original goes to 82000004',
                           1:'calls ?helper@@YAXXZ out of the function; the original branches within it, to 82000008',
                           2:'unrecognized reason'})
        report = compile_compare.beta_shadow(out)
        self.assertEqual((report['target_conflicts'], report['unclassified_notes']), (2, 1))
        self.assertEqual([(s['kind'], s['candidate_target'], s['retail_target']) for s in report['conflict_samples']],
                         [('same-section', 0x82000008, 0x82000004), ('external-vs-local', None, 0x82000008)])
        bad = with_text(out, out.replace('the original goes to 82000004', 'the original goes to 82000020'))
        self.assertEqual(compile_compare.beta_shadow(bad)['unclassified_notes'], 2)

    def test_checker_annotation_works_with_stock_raw_words_without_decoding_data_as_branches(self):
        out = stock([('.long 0x48000001', '.long 0x4bfffff9')], address=0x82000008,
                    notes={0:'calls Sub_82000010; the original goes to 82000000'})
        self.assertEqual(compile_compare.beta_shadow(out)['target_conflicts'], 1)
        bad = with_text(out, out.replace('0x4bfffff9', '0x4bfffff8'))  # branch no longer has link bit
        self.assertEqual(compile_compare.beta_shadow(bad)['target_conflicts'], 0)

    def test_missing_inconsistent_or_untrusted_outputs_abstain(self):
        out = stock([('mr r3, r5', 'li r3, 1'), ('blr', 'blr')])
        self.assertIsNone(compile_compare.beta_shadow(str(out)))  # text pretending to be a verdict
        for invalid in [out.replace('82000004  blr', '82000008  blr'), out.replace(' | ', ' : '),
                        out.replace('1/2 equal', '2/2 equal'), out.replace('theirs 2', 'theirs 3'),
                        out.replace('NOT EXACT', 'EXACT'), out.split('\n',1)[1],
                        out.replace('   82000004  ', '** 82000004  '), out + '\nnon-listing trailer']:
            with self.subTest(invalid=invalid):
                x = with_text(out, invalid)
                self.assertIsNone(compile_compare.beta_shadow(x))
                self.assertNotIn('First stock mismatch', compile_compare.feedback(x, frontier=True))

    def test_flag_evidence_needs_both_actual_verified_recipes_for_identical_inputs(self):
        src, sym = 'int f() { return 0; }', 'Sub_82000000'
        pairs = [('bl 0', 'bl 0x82000020'), ('li r3, 0', 'li r3, 1'), ('blr', 'blr')]
        a = stock(pairs, flags='/O1', accepted=[0])
        b = stock([pairs[0], ('mr r3, r4','li r3, 1'), pairs[2], ('nop','')], flags='/O2', accepted=[0])
        sid = beta_verifier.source_id('82000000.cpp', src.encode(), {'common.h': b'// a'})
        a.beta_source_id = b.beta_source_id = sid
        files = {(src, sym, '/O1'): a, (src, sym, '/O2'): b}
        note = lambda *args, **kw: compile_compare.beta_flag_note(files, src, sym, '/O2', *args, **kw)
        self.assertEqual(note(), '')
        self.assertEqual(note(frontier=True, repeated=True), '')
        text = note(frontier=True)
        self.assertIn('/O1: 3 words, 1 decoded bl/bla, 2/3 positional', text)
        self.assertIn('/O2: 4 words, 1 decoded bl/bla, 2/4 positional', text)
        self.assertLessEqual(len(text), 300)
        with patch.dict(os.environ, LSC4_COMBINED_BETA='0'):
            self.assertEqual(note(frontier=True), '')
        same = files[src, sym, '/O2'] = stock(pairs, flags='/O2', accepted=[0])
        same.beta_source_id = sid
        self.assertIn('identical candidate instructions', note(frontier=True))
        for bad in [str(b).replace('/O2:', '/O1:'), str(b).replace('0x82000020', '0x82000030'),
                    str(b).replace('/O2:', '/O2 /GR:'), str(b).replace('Sub_82000000 ', 'Other ')]:
            variant = files[src, sym, '/O2'] = with_text(b, bad)
            variant.beta_source_id = sid
            self.assertEqual(note(frontier=True), '')
        files[src, sym, '/O2'] = b
        for data, hdrs in [(src.encode(), {'common.h':b'// b'}), (b'\n' + src.encode(), {'common.h':b'// a'})]:
            b.beta_source_id = beta_verifier.source_id('82000000.cpp', data, hdrs)
            self.assertEqual(note(frontier=True), '')
        files.pop((src, sym, '/O2'))
        self.assertEqual(note(frontier=True), '')
