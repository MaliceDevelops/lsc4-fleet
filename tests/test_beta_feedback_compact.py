"""Only fresh, visible, full feedback can anchor a compact beta Search duplicate."""
import os
import unittest
from unittest.mock import patch

from tests import test_search as stock
from lsc4fleet.matching import compile_compare, search


def data(last=120, mismatch=7):
    game = ['li r3, %d' % (i + 1) for i in range(22)] + ['blr']
    mine = [line if i >= mismatch else 'li r3, %d' % (100 + i) for i, line in enumerate(game)]
    if mismatch > 2:
        mine[2] = 'li r3, %d' % last
    return stock.listing(mine, game)


def trial(n=1, out=None, sym='f', flags='/O2'):
    return search.Trial(n, .8, '', sym, flags, 'candidate', out if out is not None else stock.compiled(data()), None)


class BetaFeedbackTests(unittest.TestCase):
    def add(self, talk, t, beta=True):
        body, anchor = talk.comparison(t, '', True, beta)
        talk.add('a reply', 'Run %d:\n%s' % (t.n, body), search.Search({}), full_feedback=anchor)
        return body

    def test_identical_duplicate_uses_visible_anchor_and_then_full_again(self):
        with compile_compare.beta_verifier.row_scope(True):
            t = search.Talk('rules', 'packet')
            full = self.add(t, trial())
            short = self.add(t, trial(2))
            self.assertIn(full, t.messages('')[-3]['content'])
            self.assertEqual(short.splitlines()[0], full.splitlines()[0])
            self.assertIn('First stock mismatch', short)
            self.assertIn('as run 1', short)
            self.assertGreaterEqual(len(full.encode()) - len(short.encode()), 128)
            self.assertEqual(self.add(t, trial(3)), full)   # no references to references

    def test_symbol_flags_unshown_raw_changes_errors_and_small_diffs_stay_full(self):
        with compile_compare.beta_verifier.row_scope(True):
            plain = stock.compiled(data())
            for changed in (trial(2, flags='/O1'), trial(2, sym='other'),
                            trial(2, out=stock.compiled(data(last=121))),
                            trial(2, out=stock.compiled('ignored extra raw line\n' + data()))):
                with self.subTest(changed=changed):
                    t = search.Talk('rules', 'packet')
                    self.add(t, trial(out=plain))
                    full = self.add(t, changed)
                    self.assertNotIn('Same disassembly feedback', full)
                    self.assertEqual(full, compile_compare.feedback(changed.out, frontier=True))
            for out in (stock.compiled(data(mismatch=2)), stock.compiled('error C2059: syntax error')):
                t = search.Talk('rules', 'packet')
                self.assertEqual(self.add(t, trial(out=out)), self.add(t, trial(2, out=out)))

    def test_fold_never_leaves_a_reference_without_its_full_feedback_and_restart_clears(self):
        with compile_compare.beta_verifier.row_scope(True):
            t = search.Talk('rules', 'packet')
            full = compile_compare.feedback(trial().out, frontier=True)
            refs = 0
            for n in range(1, 16):
                result = self.add(t, trial(n))
                refs += 'Same disassembly feedback' in result
                content = [m['content'] for m in t.messages('') if m['role'] == 'user']
                for i, turn in enumerate(content):
                    if 'Same disassembly feedback' in turn:
                        self.assertGreater(i, 0)
                        self.assertIn(full, content[i-1])
            self.assertGreater(refs, 3)
            t.restart('restart', search.Search({}), True)
            self.assertEqual(self.add(t, trial(16)), full)

    def test_real_search_entry_point_changes_only_beta_repeat_feedback(self):
        def run(profile):
            sources = ['void f() { int count = %d; }' % i for i in range(3)]
            answers = [stock.reply(src, why='proposal %d' % i) for i, src in enumerate(sources)]
            def compiler(wt, src, addr, sym, flags):
                return data(last=121 if src.strip() == sources[2] else 120)
            with (patch.dict(os.environ, LSC4_COMBINED_BETA='0'),
                  patch.object(search, 'beta_extras', return_value=()),
                  patch.object(search.tricks.Hints, 'before_reply', return_value=''),
                  patch.object(stock.harness, 'profile_packet', return_value=('the listing packet', '', 0))):
                return stock.Tests.run_row(self, answers, compiler=compiler, harness_profile=profile, runs=4)
        a, plain, ae = run('frontier')
        b, beta, be = run('combined-beta')
        self.assertEqual((a['runs'], a['replies'], a['exact'], a['score']),
                         (b['runs'], b['replies'], b['exact'], b['score']))
        self.assertEqual([e.get('builds') for e in ae], [e.get('builds') for e in be])
        self.assertNotIn('Same disassembly feedback', plain[2][-1]['content'])
        self.assertIn('Same disassembly feedback as run 1', beta[2][-1]['content'])
        self.assertIn('First stock mismatch', beta[2][-1]['content'])
        self.assertNotIn('Same disassembly feedback', beta[1][-1]['content'])
        self.assertNotIn('Same disassembly feedback', beta[3][-1]['content'])
        self.assertEqual(beta[0][0], plain[0][0])   # system guide remains intact


if __name__ == '__main__':
    unittest.main()
