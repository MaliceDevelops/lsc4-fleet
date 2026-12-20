"""Offline tests of M14's inverse draft. Run python -I tests/test_inverse_draft.py. No settings, model, compiler or Docker."""
import json, os, re, sys, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from tests import test_search
from tests import test_regional_assembly as ppc
from lsc4fleet.batches import near_share
from lsc4fleet.fleet import fleet
from lsc4fleet.matching import inverse_draft, regional_assembly

setUpModule = test_search.setUpModule
BASE = 0x82100000
ADDR = '%08X' % BASE


def packet(*items):
    return ppc.make_packet(BASE, list(items))


def lifted(*items, **kw):
    bm = regional_assembly.extract_map(packet(*items))
    assert bm.blocks, bm.ambiguous
    return inverse_draft.lift(bm, **kw)


BRANCHY = (ppc.enc_lwz(11, 0x20, 3), ppc.enc_cmpwi(6, 11, 0), ppc.enc_beq(BASE + 8, BASE + 24), ppc.enc_addi(11, 11, 5),
           ppc.enc_stw(11, 0x20, 3), ppc.enc_b(BASE + 20, BASE + 28), ppc.enc_stw(4, 0x24, 3), ppc.enc_blr())


class Lift(unittest.TestCase):
    def test_if_else_with_fields(self):
        src, stats = lifted(*BRANCHY)
        self.assertEqual(stats['missed'], [])
        self.assertRegex(src, r'void Sub_82100000\(int dr_arg1, int dr_arg2\)')
        self.assertIn('= *(int*)(dr_arg1 + 0x20);', src)
        self.assertRegex(src, r'if \(dr_n\d+ != 0\) \{')
        self.assertIn('} else {', src)
        self.assertIn('*(int*)(dr_arg1 + 0x24) = dr_arg2;', src)
        self.assertNotIn('goto', src)

    def test_folding_keeps_the_loads_order(self):
        # r11 is loaded before the store to the same place: folding it into the later use would read the new value
        src, _ = lifted(ppc.enc_lwz(11, 0, 3), ppc.enc_stw(4, 0, 3), ppc.enc_stw(11, 4, 3), ppc.enc_blr(), fold=True)
        self.assertLess(src.index('= *(int*)dr_arg1;'), src.index('*(int*)dr_arg1 = dr_arg2;'))

    def test_every_made_up_name_is_marked(self):
        src, _ = lifted(*BRANCHY)
        body = src[src.index('\n{'):]
        words = set(re.findall(r'\b[a-zA-Z_]\w*\b', body)) - {'if', 'else', 'return', 'int'}
        self.assertTrue(words and all(w.startswith('dr_') for w in words), words)
        self.assertTrue(inverse_draft.mechanical(src))

    def test_vector_forms(self):
        src, _ = lifted((0x1bff077c, 'vspltisw128 v127, v0, 31'), (0x17e8535c, 'vsel128 v127, v8, v10'),
                        (0x1800fe33, 'vrefp128 v0, v127, 0'), (0x7c0019ce, 'stvx v0, r0, r3'), ppc.enc_blr())
        self.assertIn('__vspltisw(-1)', src)     # a 5-bit signed field
        self.assertRegex(src, r'__vsel\(\w+, \w+, \w+\)')     # the 128 form's mask is its own register
        self.assertRegex(src, r'__vrefp\(\w+\)')

    def test_what_it_cannot_translate_stays_as_a_comment(self):
        src, stats = lifted((0x7c6b5a15, 'mystery r3, r11'), ppc.enc_blr())
        self.assertIn('// not translated: mystery r3, r11', src)
        self.assertEqual(stats['missed'], ['mystery r3, r11'])

    def test_drafts_say_why_there_are_none(self):
        got, why = inverse_draft.drafts('', packet(ppc.enc_mtctr(3), ppc.enc_bctr()), 4)
        self.assertEqual(got, [])
        self.assertIn('control flow', why)
        with patch.object(inverse_draft, 'lift', side_effect=KeyError('r99')):
            self.assertIn('translation: KeyError', inverse_draft.drafts('', packet(*BRANCHY), 4)[1])


class Switch(unittest.TestCase):
    def test_enabled(self):
        with patch.dict(os.environ):
            os.environ.pop(inverse_draft.ENV, None)
            self.assertFalse(inverse_draft.enabled({}) or inverse_draft.enabled(None))
            self.assertFalse(inverse_draft.enabled({'inverse_draft': 'yes'}))
            self.assertTrue(inverse_draft.enabled({'inverse_draft': True}))
            self.assertFalse(inverse_draft.enabled({'inverse_draft': True, 'trial_group': 0}))
            os.environ[inverse_draft.ENV] = '1'
            self.assertTrue(inverse_draft.enabled({}))
            self.assertFalse(inverse_draft.enabled({'trial_group': 1}))
            os.environ[inverse_draft.ENV] = '0'
            self.assertFalse(inverse_draft.enabled({'inverse_draft': True}))

    def test_eligible(self):
        none, poor, good = (-1.0, None), (0.2, 'x'), (0.7, 'x')
        ok = inverse_draft.eligible
        self.assertTrue(ok(2048, none) and ok(4096, poor))
        self.assertFalse(ok(2047, none) or ok(4096, good) or ok(4096, none, carry={'used': 3})
                         or ok(4096, none, note='review') or ok(4096, none, replies=1))


class InSearch(unittest.TestCase):
    run_row = test_search.Tests.run_row
    row = ('-', ADDR, 2048, '')
    good = test_search.code((3, 1), (4, 2), (5, 3), (6, 4))
    bad = test_search.code((3, 1), (4, 9), (5, 9), (6, 9))

    def go(self, answers, compiler, **kw):
        with patch.dict(os.environ):
            os.environ.pop(inverse_draft.ENV, None)
            return self.run_row(answers, row=self.row, compiler=compiler, packet=packet(*BRANCHY), **kw)

    @staticmethod
    def build(*draft):
        """Drafts compile to these registers; every other file as test_search's stub has it."""
        text = test_search.code(*draft)
        return lambda wt, src, *a: test_search.build(wt, text if inverse_draft.mechanical(src) else src, *a)

    def test_off_is_the_stock_row(self):
        r, sent, ev = self.go([test_search.reply(self.good)], test_search.build)
        self.assertTrue(r['exact'])
        self.assertEqual(r['runs'], 1)
        self.assertNotIn('inverse_draft', r)
        self.assertNotIn('dr_', json.dumps(sent))
        self.assertNotIn('inverse_draft', [e['what'] for e in ev])

    def test_a_draft_is_the_first_prompts_source_and_is_charged(self):
        r, sent, ev = self.go([test_search.reply(self.good)], self.build((3, 1), (4, 2), (5, 9)), inverse_draft=True)
        self.assertTrue(r['exact'] and r['inverse_draft'])
        self.assertEqual(r['src'].strip(), self.good)
        self.assertIn('dr_arg1', sent[0][-1]['content'])
        self.assertIn('never accepted', sent[0][-1]['content'])
        n = r['inverse_draft_builds']
        self.assertGreater(n, 0)
        self.assertLessEqual(n, inverse_draft.BUILDS)
        self.assertEqual(r['runs'], n + 1)
        mine = [e for e in ev if e['what'] == 'inverse_draft']
        self.assertEqual([e['builds'] for e in mine], [n])
        self.assertFalse(mine[0]['exact'])

    def test_an_exact_draft_waits_for_its_names(self):
        exact = self.build((3, 1), (4, 2), (5, 3), (6, 4))
        r, sent, _ = self.go([test_search.reply(self.good)], exact, inverse_draft=True)
        self.assertEqual(len(sent), 1)           # asked, though the draft itself already compiled EXACT
        self.assertTrue(r['exact'])
        self.assertFalse(inverse_draft.mechanical(r['src']))
        still = '// 0x%s: x\nvoid f(int dr_arg1) {}' % ADDR
        r, sent, _ = self.go([test_search.reply(still), test_search.reply(self.good)], exact, inverse_draft=True)
        self.assertIn('still has the draft', sent[1][-1]['content'])
        self.assertTrue(r['exact'])
        self.assertEqual(r['src'].strip(), self.good)

    def test_a_row_that_ends_on_a_draft_is_a_miss(self):
        r, _, _ = self.go([test_search.reply(self.bad)], self.build((3, 1), (4, 2), (5, 3), (6, 4)), inverse_draft=True, rounds=1)
        self.assertFalse(r['exact'])
        self.assertTrue(inverse_draft.mechanical(r['src']))

    def test_a_draft_that_does_not_build_changes_nothing_else(self):
        build = lambda wt, src, *a: 'x.cpp(1) : error C2065: oops' if inverse_draft.mechanical(src) else test_search.build(wt, src, *a)
        r, sent, _ = self.go([test_search.reply(self.good)], build, inverse_draft=True)
        self.assertTrue(r['exact'])
        self.assertFalse(r['inverse_draft'])
        self.assertEqual(r['inverse_draft_reason'], 'no draft compiled')
        self.assertNotIn('never accepted', sent[0][-1]['content'])

    def test_a_restart_and_a_trial_row_get_none(self):
        for extra in (dict(carry={'replies': 1}, used=2), dict(trial_group=0)):
            r, _, ev = self.go([test_search.reply(self.good)], test_search.build, inverse_draft=True, **extra)
            self.assertTrue(r['exact'])
            self.assertNotIn('inverse_draft', [e['what'] for e in ev])


class Around(unittest.TestCase):
    def test_a_restart_counts_the_drafts(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fleet.common, 'STATE_DIR', d):
            Path(d, 'w/harness').mkdir(parents=True)
            Path(d, 'w/harness/events.jsonl').write_text('\n'.join(json.dumps(dict(addr=ADDR, **e)) for e in (
                dict(t=1, what='start'), dict(t=2, what='inverse_draft', builds=4, best=.5),
                dict(t=3, what='compile', builds=2, best=.6))))
            got = fleet.history(types.SimpleNamespace(keys=['w']), {'running': {ADDR: 'w'}})
        self.assertEqual((got[ADDR]['used'], got[ADDR]['replies']), (6, 1))

    def test_a_draft_is_not_shared_as_a_near_miss(self):
        row = lambda src: dict(addr=ADDR, exact=False, score='95/100', runs=99, src=src)
        ag = lambda src: types.SimpleNamespace(keys=['w'], batches=[{'results': {ADDR: row(src)}, 'released': [ADDR]}])
        with patch.object(near_share.common, 'git', return_value=''), patch.object(near_share.claiming, 'full_tries', return_value=10), \
                patch.dict(near_share.harness.BACKENDS, {'w': {}}):
            self.assertEqual(len(near_share.near_misses(ag('int width;'), 'tip')), 1)
            self.assertEqual(near_share.near_misses(ag('int dr_n4;'), 'tip'), [])


if __name__ == '__main__':
    unittest.main()
