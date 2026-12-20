"""Offline tests of edit_protocol.py (M05) and its hooks in search.py. Run python -I tests/test_edit_protocol.py.
No settings, model, compiler or Docker: search.work_row() runs on stub replies and a stub compiler."""
import contextlib, json, os, re, sys, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from tests import test_search
from tests.test_search import GAME, build, code, compiled, listing
from lsc4fleet.matching import compile_compare, edit_protocol, harness, model_calls, search, structural_challengers
from tests.test_structural_challengers import SearchChallengerIntegrationTests as Challengers

setUpModule = test_search.setUpModule
ENV = {edit_protocol.ENV: '1'}
D = edit_protocol.digest


def edit(base_src, *pairs, why='idea', digest=None, **more):
    """An edit block against base_src's digest (or another one, to test refusals)."""
    return '```edit\n%s\n```\n' % json.dumps(dict(base=digest or D(base_src), why=why, replace=[list(p) for p in pairs], **more))


def reply(src, why='first'):
    return test_search.reply(src, why=why)


class Rows(unittest.TestCase):
    """work_row() on stub answers, edit protocol on unless stated."""
    runner = test_search.Tests('test_candidates')

    def row(self, answers, env=ENV, **info):
        with patch.dict(os.environ, env):
            return self.runner.run_row(answers, local_tries=0, **info)

    def edit_events(self, ev):
        return [e for e in ev if e['what'] in ('compile', 'repeat', 'empty', 'format', 'banned')]


class ApplyTests(unittest.TestCase):
    def test_exactly_once_counts_overlaps(self):
        self.assertEqual(edit_protocol.occurrences('aaa', 'aa'), 2)   # str.count says 1
        self.assertEqual(edit_protocol.apply('aaa', [['aa', 'b']], 'x')[0], None)
        self.assertEqual(edit_protocol.apply('x = 1;\nx = 1;\nf();', [['x = 1;', 'x = 2;']], 'f')[0], None)
        got, _ = edit_protocol.apply('x = 1;\nx = 1;\nf();', [['x = 1;\nx = 1;', 'x = 1;'], ['f();', 'f(1);']], 'f')
        self.assertEqual(got, 'x = 1;\nf(1);')   # context makes a repeated statement unique
        got, _ = edit_protocol.apply('x = 1;\nx = 1;\nf();', [['x = 1;\nf', 'x = 3;\nf']], 'f')
        self.assertEqual(got, 'x = 1;\nx = 3;\nf();')   # the second one only
    def test_refusals(self):
        src = 'void f() { a = 1; b = 2; c = 3; }'
        for pairs, word in (([['zzz', 'y']], 'not in'), ([['', 'y']], 'empty'), ([['a = 1;', 'a = 1;']], 'nothing'),
                            ([['a = 1; b', 'q'], ['b = 2;', 'r']], 'overlap'), ([['b = 2;', 'r'], ['b = 2;', 's']], 'overlap'), ([['= ', 'r']], 'more than once'),
                            ([['void f', 'void g']], 'symbol'), ([['a = 1;']], 'old, new'), ([[1, 2]], 'old, new'),
                            ('a', 'list'), ([], 'list'), ([['a = 1;', 'x']] * 13, 'list')):
            got, why = edit_protocol.apply(src, pairs, 'f')
            self.assertEqual(got, None, pairs)
            self.assertIn(word, why)

    def test_a_whole_block_or_nothing_and_order_free(self):
        src = 'void f() { a = 1; b = 2; c = 3; }'
        self.assertEqual(edit_protocol.apply(src, [['a = 1;', 'x;'], ['nope', 'y']], 'f')[0], None)   # no half edit
        one = edit_protocol.apply(src, [['a = 1;', 'x;'], ['c = 3;', 'z;']], 'f')[0]
        two = edit_protocol.apply(src, [['c = 3;', 'z;'], ['a = 1;', 'x;']], 'f')[0]
        self.assertEqual((one, one == two), ('void f() { x; b = 2; z; }', True))
        self.assertEqual(edit_protocol.apply(src, [['a = 1;', 'b = 2;']], 'f')[0], 'void f() { b = 2; b = 2; c = 3; }')   # a new copy
        self.assertEqual(edit_protocol.apply(src, [['a = 1;', 'a = 1; a = 1;'], ['b = 2;', 'q;']], 'f')[0],
                         'void f() { a = 1; a = 1; q; c = 3; }')   # located in the original, never in an edited text
        self.assertIsNotNone(edit_protocol.apply(src, [['a = 1;', 'x;'], [' b = 2;', 'y;']], 'f')[0])   # touching spans are fine

    def test_a_decorated_symbol_is_not_looked_for_in_the_text(self):
        self.assertEqual(edit_protocol.apply('void f() {}', [['f', 'g']], '??_GC')[0], 'void g() {}')
        self.assertIsNone(edit_protocol.apply('void f() {}', [['f', 'g']], 'f')[0])   # a plain one must stay
        self.assertEqual(edit_protocol.apply('int f; void f2() {}', [['int f;', 'int g;']], 'f2')[0], 'int g; void f2() {}')

    def test_digest_is_of_the_stripped_source(self):
        self.assertEqual(D(' int a;\n'), D('int a;'))
        self.assertNotEqual(D('int a;'), D('int b;'))
        self.assertRegex(D('x'), r'^[0-9a-f]{16}$')

    def test_enabled_is_opt_in(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(edit_protocol.ENV, None)
            self.assertFalse(edit_protocol.enabled({}))
            self.assertFalse(edit_protocol.enabled({'moonshot': True}))   # not a moonshot default
            self.assertTrue(edit_protocol.enabled({'edit_protocol': True}))
            self.assertFalse(edit_protocol.enabled({'edit_protocol': 'yes'}))
            with patch.dict(os.environ, {edit_protocol.ENV: '1'}):
                self.assertTrue(edit_protocol.enabled({}))
            with patch.dict(os.environ, {edit_protocol.ENV: '0'}):
                self.assertFalse(edit_protocol.enabled({}))
                self.assertFalse(edit_protocol.enabled({'edit_protocol': True}))


class ViewTests(unittest.TestCase):
    DIFF = ["+0x40: yours `lwz r3, 0x18(r31)` | the game's `lwz r3, 0x1C(r31)`"]

    def source(self, n=200):
        body = '\n'.join('    v%d = g_%d + %d;' % (i, i, i) for i in range(n))
        return '#include "common.h"\nextern int g_0;\nstruct S { int a; };\n\nvoid Sub_82000004(S* s) {\n%s\n    s->a = 0x1C;\n}\n' % body

    def test_a_small_source_is_shown_whole(self):
        src = 'void f() { a = 1; }\n'
        self.assertEqual(edit_protocol.view(src, self.DIFF, 'f'), ('void f() { a = 1; }', True))

    def test_declarations_and_the_lines_nearest_a_difference(self):
        src = self.source()
        text, whole = edit_protocol.view(src, self.DIFF, 'Sub_82000004')
        self.assertFalse(whole)
        for line in ('#include "common.h"', 'extern int g_0;', 'void Sub_82000004(S* s) {', 's->a = 0x1C;'):
            self.assertIn(line, text)   # the declarations, and the offset the difference names
        self.assertIn('left out', text)
        self.assertLess(len(text), len(src) // 3)
        self.assertNotIn('v100 = g_100', text)   # a heuristic: lines that merely contain 24 or 28 are shown too, the rest is left out

    def test_no_hit_shows_declarations_then_the_start_of_the_body_within_the_limit(self):
        text, whole = edit_protocol.view(self.source(400), ['+0x4: extra in yours: `nop`'], 'Sub_82000004')
        self.assertFalse(whole)
        self.assertIn('extern int g_0;', text)
        self.assertIn('v0 = g_0 + 0;', text)
        self.assertNotIn('v300 = ', text)
        self.assertLess(len(text), edit_protocol.DECL_BYTES + 2 * edit_protocol.VIEW_BYTES)

    def test_huge_declarations_are_cut(self):
        decls = '\n'.join('extern int g_%d;' % i for i in range(2000))
        src = decls + '\nvoid f(S* s) {\n' + '\n'.join('    x%d = 1;' % i for i in range(100)) + '\n}\n'
        text, whole = edit_protocol.view(src, self.DIFF, 'f')
        self.assertFalse(whole)
        self.assertIn('extern int g_0;', text)
        self.assertNotIn('extern int g_1999;', text)
        self.assertIn('void f(S* s) {', text)
        self.assertLess(len(text), 2 * edit_protocol.DECL_BYTES + 2 * edit_protocol.VIEW_BYTES)

    def test_every_shown_line_is_exact_text_of_the_source(self):
        src = self.source()
        text, _ = edit_protocol.view(src, self.DIFF, 'Sub_82000004')
        for line in text.splitlines():
            self.assertTrue(line.startswith('// ... lines') or line in src.splitlines(), line)
        marks = [tuple(map(int, re.findall(r'\d+', l))) for l in text.splitlines() if l.startswith('// ...')]
        shown = {l for l in text.splitlines() if not l.startswith('// ...')}
        left = sum(b - a + 1 for a, b in marks)
        self.assertEqual(left + len(shown), len(src.strip().splitlines()))   # every line is either shown or in a marked gap

class RoutingTests(Rows):
    BAD = code((3, 1), (4, 9), (5, 3), (6, 4))   # r4 wrong: three of five lines up

    def test_off_by_default_stock_prompt_and_edits_unread(self):
        r, sent, ev = self.row([reply(self.BAD), edit(self.BAD, ['r4 = 9;', 'r4 = 2;']), reply(code((3, 1), (4, 2), (5, 3), (6, 4)))], env={})
        self.assertTrue(r['exact'])
        self.assertNotIn('Edit mode', sent[1][-1]['content'])
        self.assertIn('Send a complete file', sent[1][-1]['content'])
        self.assertEqual(self.edit_events(ev)[1]['what'], 'format')   # an edit block is no reply here
        self.assertNotIn('edit_mode', ev[1])
        self.assertNotIn('edit_protocol', r)

    def test_first_reply_is_full_file_then_edits_win(self):
        wrong = code((3, 1), (4, 9), (5, 8), (6, 4))
        right = code((3, 1), (4, 2), (5, 3), (6, 4))
        answers = [reply(wrong),   # no baseline yet: a full file
                   edit(wrong, ['r4 = 9;', 'r4 = 7;'], why='dud'),
                   edit(wrong, ['r4 = 9;', 'r4 = 2;'], ['r5 = 8;', 'r5 = 3;'], why='both constants')]
        r, sent, ev = self.row(answers)
        first, second = sent[0][-1]['content'], sent[1][-1]['content']
        self.assertTrue(r['exact'])
        self.assertIn('Send one complete file', first)
        self.assertNotIn('Edit mode', first)   # nothing to edit yet
        self.assertIn('Edit mode', second)
        self.assertIn(D(wrong), second)
        self.assertIn('run 1', second)
        self.assertIn('Send up to 4 alternatives', second)
        self.assertNotIn('variants are welcome', second)
        self.assertEqual(r['before'].strip(), wrong.strip())   # the PR's fix line: the edit's own source
        self.assertEqual(r['src'].strip(), right.strip())
        e = self.edit_events(ev)
        self.assertEqual([x.get('edit_mode') for x in e], ['off', 'edit', 'edit'])
        self.assertEqual((e[1]['edit_ok'], e[1]['edit_bad'], e[1]['builds']), (1, 0, 1))
        self.assertEqual(r['edits_ok'], 2)
        self.assertTrue(r['edit_protocol'])
        self.assertEqual(ev[-1]['what'], 'done')
        self.assertEqual(ev[-1]['edits_rejected'], 0)

    def test_alternatives_are_independent(self):
        wrong = code((3, 1), (4, 9), (5, 8), (6, 4))
        fix4 = wrong.replace('r4 = 9;', 'r4 = 2;')
        mixed = (edit(wrong, ['r4 = 9;', 'r4 = 2;'], why='one fix')   # 4 of 5 now
                 + edit(wrong, ['zzz', 'q'], why='gone')   # refused: not there
                 + edit(wrong, ['r5 = 8;', 'r5 = 3;'], why='the other')   # 4 of 5 too, built on the base and not on the first
                 + edit(wrong, ['r6 = 4;', 'r6 = 5;'], digest='0' * 16, why='stale'))
        r, sent, ev = self.row([reply(wrong), mixed, edit(fix4, ['r5 = 8;', 'r5 = 3;'])], rounds=3)
        e = self.edit_events(ev)[1]
        self.assertEqual((e['edit_blocks'], e['edit_ok'], e['edit_bad'], e['builds']), (4, 2, 2, 2))
        note = sent[2][-2]['content'] + sent[2][-1]['content']
        self.assertIn('Edit 2 was not used: "zzz" is not in the source', note)
        self.assertIn('Edit 4 was not used: its base 0000000000000000', note)
        self.assertIn('edit of run 1: one fix', json.dumps(r) + str(r['tried']) + note)
        self.assertIn(D(fix4), sent[2][-1]['content'])   # the best is now the first edit, and that is what is offered
        self.assertTrue(r['exact'])   # the second edit, made again on the new best
        self.assertIn('r5 = 3;', r['src'])
        self.assertEqual(r['before'].strip(), fix4.strip())

    def test_the_offer_carries_the_exact_source_it_names(self):
        """After an edit wins, the model never printed that source: the next offer must show it."""
        wrong = code((3, 1), (4, 9), (5, 8), (6, 4))
        fix4 = wrong.replace('r4 = 9;', 'r4 = 2;')
        r, sent, ev = self.row([reply(wrong), edit(wrong, ['r4 = 9;', 'r4 = 2;']), edit(fix4, ['r5 = 8;', 'r5 = 3;'])])
        second, third = sent[1][-1]['content'], sent[2][-1]['content']
        self.assertIn(edit_protocol.WHOLE + '\n```cpp\n' + wrong.strip() + '\n```', second)
        self.assertIn(edit_protocol.WHOLE + '\n```cpp\n' + fix4.strip() + '\n```', third)
        self.assertIn(D(fix4), third)
        self.assertTrue(r['exact'])

    def test_a_large_base_is_offered_as_an_excerpt_and_edits_inside_it_apply(self):
        pad = '\n'.join('extern int g_%04d;' % i for i in range(400))   # 7 KiB of declarations
        base = pad + '\n' + code((3, 1), (4, 9), (5, 3), (6, 4))
        right = base.replace('r4 = 9;', 'r4 = 2;')
        r, sent, ev = self.row([reply(base), edit(base, ['r4 = 9;', 'r4 = 2;'])])
        offer = sent[1][-1]['content']
        self.assertIn(edit_protocol.PART, offer)
        self.assertIn('r4 = 9;', offer)
        self.assertIn('extern int g_0000;', offer)
        self.assertNotIn('extern int g_0399;', offer)
        self.assertIn('left out', offer)
        self.assertLess(len(offer), len(base) // 2)
        self.assertTrue(r['exact'])
        self.assertEqual(r['src'].strip(), right.strip())
        self.assertEqual(r['excerpt_offers'], 1)
    def test_each_refusal_names_its_reason(self):
        base = code((3, 1), (4, 9), (5, 9), (6, 9))
        sess = edit_protocol.Session(search.candidates, search.refused)
        s = search.Search({})
        s.add(base, 'f', '/O2', 'x', compiled(build('', base, '82000004', 'f', '/O2')))
        sess.offer(s, 8, [0, 0])
        other = code((3, 1), (4, 2), (5, 9), (6, 9))
        s.add(other, 'f', '/O2', 'x', compiled(build('', other, '82000004', 'f', '/O2')))
        sess.offer(s, 8, [0, 0])   # the offered base is run 2 now; run 1's digest is stale
        blocks = (edit(other, ['r5 = 9;', 'r5 = 3;'], why='fine')
                  + edit(base, ['r5 = 9;', 'r5 = 3;'])
                  + edit(other, ['r5 = 9;', 'r5 = 3;'], digest='f' * 16)
                  + edit(other, ['r5 = 9;', 'r5 = 3;'], digest='nope')
                  + '```edit\n{"replace": [["a", "b"]]}\n```\n```edit\n[1]\n```\n```edit\nnot json\n```\n'
                  + edit(other, ['r', 'q'])
                  + edit(other, ['r5 = 9;', 'r5 = 3;'], ['r5 = 9;\n    r6', 'q'])
                  + edit(other, ['r6 = 9;', 'r6 = 9;'])
                  + edit(other, ['r5 = 9;', 'r5 = 3;'], why='same source again')
                  + edit(other, ['r6 = 9;', 'r6 = 3;', 'extra']))
        got, sym, flags, notes = sess.candidates(blocks, 20, [0, 7])
        self.assertEqual([w for _, w in got], ['edit of run 2: fine'])
        self.assertEqual((sym, flags), ('f', '/O2'))
        said = '\n'.join(notes)
        for word in ('run 1, an older source', 'not a digest offered on this row', 'missing or not a digest', 'not a JSON object',
                     'Expecting value', 'occurs more than once', 'overlap', 'changes nothing', 'same source as edit 1', 'old, new'):
            self.assertIn(word, said)
        self.assertEqual((sess.total['edits_ok'], sess.total['edits_bad']), (1, len(notes)))
        self.assertEqual(sess.last['edit_bad'], len(notes))
        self.assertEqual(len(notes), 11)
        self.assertEqual(sess.last['out_tokens'], 7)

    def test_beyond_few_is_not_read(self):
        base = code((3, 1), (4, 9), (5, 9), (6, 9))
        sess = edit_protocol.Session(search.candidates, search.refused)
        s = search.Search({})
        s.add(base, 'f', '/O2', 'x', compiled(build('', base, '82000004', 'f', '/O2')))
        sess.offer(s, 2, [0, 0])
        got, _, _, notes = sess.candidates(''.join(edit(base, ['r4 = 9;', 'r4 = %d;' % v]) for v in (1, 2, 3)), 2, [0, 0])
        self.assertEqual((len(got), notes), (2, ['Edit 3 was not used: only 2 alternatives are welcome.']))
    def test_ordinary_checks_still_apply(self):
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        bad = (edit(base, ['r4 = 9;', 'r4 = 2;\n    __asm { nop }'], why='asm')
               + edit(base, ['void f()', '#include "../../keys.json"\nvoid f()'], why='path')
               + edit(base, ['r4 = 9;', 'r4 = 2;\n#pragma optimize("", off)'], why='pragma'))
        r, sent, ev = self.row([reply(base), bad, reply(base)], rounds=2)
        e = self.edit_events(ev)[1]
        self.assertEqual((e['edit_ok'], e['edit_bad'], e['builds']), (0, 3, 0))
        self.assertEqual(e['what'], 'format')
        self.assertEqual(r['runs'], 1)   # nothing refused was compiled, nothing was charged

    def test_budget_and_caps(self):
        base = code((3, 1), (4, 9), (5, 9), (6, 9))
        many = lambda lo: ''.join(edit(base, ['r4 = 9;', 'r4 = %d;' % v], why='v%d' % v) for v in range(lo, lo + 9))   # nine, four welcome
        r, sent, ev = self.row([reply(base), many(3)], rounds=2, runs=40)
        e = self.edit_events(ev)[1]
        self.assertEqual((e['edit_blocks'], e['edit_ok'], e['edit_bad'], e['builds']), (9, 4, 5, 4))   # `few`, as variants are
        # a small `runs`: the first compile, then four, then what is left of the budget and its stretch
        r, sent, ev = self.row([reply(base), many(3), many(12), many(21)], rounds=4, runs=6)
        self.assertEqual([x['builds'] for x in self.edit_events(ev)][:3], [1, 4, 2])
        self.assertEqual(r['runs'], 7)   # as for variants: the budget and its stretch, never more
        self.assertEqual(r['runs'], sum(x.get('builds') or 0 for x in ev))

    def test_o1_second_compile_is_charged_for_edits_too(self):
        base = code((3, 1), (4, 9), (5, 9), (6, 4))
        with patch.object(harness, 'O1_FROM', 0):
            r, sent, ev = self.row([reply(base), edit(base, ['r4 = 9;', 'r4 = 2;'])], rounds=2)
        e = self.edit_events(ev)
        self.assertEqual([x['builds'] for x in e][:2], [2, 2])   # /O2 and /O1, as for any source
        self.assertIn('Send up to 2 alternatives', sent[1][-1]['content'])
    def test_fallback_to_full_file_after_two_unusable_replies(self):
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        right = code((3, 1), (4, 2), (5, 3), (6, 4))
        junk = edit(base, ['nope', 'x'])
        r, sent, ev = self.row([reply(base), junk, junk, reply(right)], rounds=4)
        self.assertTrue(r['exact'])
        self.assertIn('Edit mode', sent[1][-1]['content'])
        self.assertIn('Edit mode', sent[2][-1]['content'])   # one failure does not end it
        third = sent[3][-1]['content']
        self.assertNotIn('Edit mode', third)   # the second does
        self.assertIn('Edit-only replies are off for this row', third)
        self.assertIn('Send one complete file', third)
        self.assertEqual(r['edit_off'], 'edit replies gave nothing usable 2 times in a row')
        self.assertEqual(r['edits_rejected'], 2)

    def test_one_failure_then_success_resets(self):
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        junk, good = edit(base, ['nope', 'x']), edit(base, ['r4 = 9;', 'r4 = 8;'])
        r, sent, ev = self.row([reply(base), junk, good, junk, good], rounds=5)
        self.assertEqual(r['edit_off'], '')   # never two in a row
        self.assertIn('Edit mode', sent[4][-1]['content'])

    def test_a_full_file_reply_in_edit_mode_is_ordinary_and_not_a_failure(self):
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        r, sent, ev = self.row([reply(base), reply(code((3, 1), (4, 8), (5, 3), (6, 4))), reply(code((3, 1), (4, 2), (5, 3), (6, 4)))], rounds=3)
        self.assertTrue(r['exact'])
        e = self.edit_events(ev)
        self.assertEqual([x['edit_mode'] for x in e], ['off', 'full', 'full'])
        self.assertEqual(r['full_replies_in_edit_mode'], 2)
        self.assertEqual(r['edit_off'], '')

    def test_edit_blocks_when_none_were_offered_are_not_read_as_code(self):
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        # the first reply has no baseline to edit: the model sends edits anyway, with a file that is also a fence
        r, sent, ev = self.row([edit(base, ['a', 'b']) + reply(base), reply(base)], rounds=1)
        e = self.edit_events(ev)[0]
        self.assertEqual((e['what'], e['builds']), ('compile', 1))   # the file compiled; the edit was ignored
        self.assertIn('Edit blocks are not accepted this turn', sent[1][-1]['content'])   # and the model is told

    def test_restart_from_a_seed_edits_the_seed(self):
        """A fleet restart: the seed is the baseline, so the first reply of the new process is already edit-only."""
        seed = code((3, 1), (4, 9), (5, 3), (6, 4)).replace('void f()', 'void Sub_82000004()')
        r, sent, ev = self.row([edit(seed, ['r4 = 9;', 'r4 = 2;'])], seed=seed, used=3, carry={'replies': 2, 'secs': 10, 'flat': 0}, runs=20)
        self.assertTrue(r['exact'])
        self.assertIn(D(seed), sent[0][-1]['content'])
        self.assertEqual(len(sent), 1)
        self.assertEqual((r['edit_offers'], r['edits_ok']), (1, 1))
    def test_after_an_unseeded_restart_no_baseline_means_full_file(self):
        sess = edit_protocol.Session(search.candidates, search.refused)
        s = search.Search({})
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        s.add(base, 'f', '/O2', 'x', compiled(build('', base, '82000004', 'f', '/O2')))
        self.assertIn('Edit mode', sess.offer(s, 4, [0, 0]))
        s.local = None   # search.py's restart from scratch (a different structure is asked for)
        self.assertEqual(sess.offer(s, 4, [0, 0]), '')
        self.assertIsNone(sess.base)
        s.local = s.best   # a restart from the best source keeps the baseline
        self.assertIn(D(base), sess.offer(s, 4, [0, 0]))
        s.local = search.Trial(9, 0.0, 'x', 'f', '/O2', 'not compiled', compiled('x.cpp(1) : error C2065: oops'), None)
        self.assertEqual(sess.offer(s, 4, [0, 0]), '')   # a compile with no listing is no baseline
        sess.off = 'x'
        s.local = s.best
        self.assertIn('Edit-only replies are off', sess.offer(s, 4, [0, 0]))   # said once
        self.assertEqual(sess.offer(s, 4, [0, 0]), '')

    def test_folded_history_keeps_one_current_digest(self):
        """Ten improving edits fold the early exchanges away: an old digest is stale, the current one works."""
        def src(k):
            return 'void f() { int k%d; }' % k

        def rising(wt, source, addr, sym, flags):
            k = int(re.search(r'k(\d+)', source)[1])
            long = ['li r3, %d' % i for i in range(40)] + ['blr']
            return listing(long[:k + 1] + ['nop'] * (40 - k), long)

        def answers(k):
            if k == 0:
                return reply(src(0))
            if k == 10:   # the first source's digest, from a turn that has been folded away
                return edit(src(0), ['k0', 'k30'])
            n = min(k, 10)
            return edit(src(n - 1), ['k%d;' % (n - 1), 'k%d;' % n], why='step')
        r, sent, ev = self.row(answers, compiler=rising, rounds=6)
        self.assertEqual(len(sent), 12)
        self.assertLessEqual(len(sent[-1]), 2 + 2 * (search.KEEP + search.FOLD))   # folded
        last = sent[-1][-1]['content']
        self.assertIn(D(src(9)), last)
        self.assertEqual(last.count('Edit mode'), 1)
        self.assertNotIn('run 1, digest', json.dumps(sent[-1]))   # the folded turn's offer is gone from the prompt
        self.assertIn('Your experiments on this function so far', sent[-1][1]['content'])
        e = self.edit_events(ev)
        self.assertEqual((e[10]['edit_ok'], e[10]['edit_bad'], e[10]['builds']), (0, 1, 0))   # stale: nothing was built
        self.assertIn('run 1, an older source', last)   # the rejection is in the note that carries the new offer
        self.assertEqual(sum(x.get('edit_ok', 0) for x in e), 10)
        self.assertEqual(r['edits_rejected'], 1)
    def test_events_support_the_paired_summary(self):
        wrong = code((3, 1), (4, 9), (5, 8), (6, 4))
        r, sent, ev = self.row([reply(wrong), edit(wrong, ['r4 = 9;', 'r4 = 2;'], ['r5 = 8;', 'r5 = 3;'])])
        out = edit_protocol.summarize(ev)
        self.assertEqual((out['edit']['rows'], out['edit']['exact'], out['full']['rows']), (1, 1, 0))
        self.assertEqual(out['edit']['ok'], 1)
        self.assertEqual(out['edit']['out_tokens'], 0)   # the stub's usage only counts input
        self.assertIsNone(out['full']['listings_per_min'])

    def test_result_is_unchanged_when_off(self):
        """Same answers, protocol off: byte-identical result keys and events to a run that never imported it."""
        base = code((3, 1), (4, 9), (5, 3), (6, 4))
        right = code((3, 1), (4, 2), (5, 3), (6, 4))
        r, sent, ev = self.row([reply(base), reply(right)], env={})
        self.assertFalse([k for k in r if k.startswith('edit')])
        self.assertFalse([k for e in ev for k in e if k.startswith('edit')])


class ComposesWithOtherExperiments(unittest.TestCase):
    """M10's challenger turns and M13's one-shot rows have their own instruction: edits are not offered there."""
    def test_challenger_turns_get_no_edit_offer_and_the_others_do(self):
        def scripted(k, msgs):
            last = msgs[-1]['content']
            if k == 0:
                return test_search.reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=1 */', why='champ0')
            if 'Structural challenger run' in last:
                return test_search.reply('/* FRAME80 CALL_A IF_FWD MID_OK RET=%d */' % (40 + k), why='from challenger')
            found = re.search(r'digest ([0-9a-f]{16})', last)
            if not found:   # no baseline to edit (a restart from scratch): a whole file, as stock
                return test_search.reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=%d */' % (60 + k), why='full')
            digest = found[1]
            if k == 1:
                return (json_edit(digest, 'alt-loop', ['CALL_A', 'CALL_B'], ['IF_FWD', 'LOOP'], ['MID_OK', 'MID_BAD'], ['RET=1', 'RET=9'])
                        + json_edit(digest, 'alt-call', ['FRAME60', 'FRAME80'], ['MID_OK', 'MID_BAD'], ['RET=1', 'RET=8']))
            return json_edit(digest, 'step %d' % k, ['RET=1', 'RET=%d' % (50 + k)])

        def json_edit(digest, why, *pairs):
            return '```edit\n%s\n```\n' % json.dumps(dict(base=digest, why=why, replace=[list(p) for p in pairs]))
        env = {structural_challengers.ENV_VAR: '1', edit_protocol.ENV: '1'}
        r, sent = Challengers('test_disabled_parity')._run_row(scripted, env=env, rounds=8, runs=30)
        prompts = [m[-1]['content'] for m in sent]
        challenger = [p for p in prompts if 'Structural challenger run' in p]
        edits = [p for p in prompts if 'Edit mode' in p]
        self.assertTrue(challenger and edits)
        self.assertFalse([p for p in challenger if 'Edit mode' in p])   # one instruction per turn
        self.assertNotIn('Edit mode', prompts[0])
        self.assertTrue(r['edit_protocol'])
        self.assertGreaterEqual(r['edits_ok'], 2)
        self.assertEqual(r['edit_offers'], len(edits))

    def test_edits_that_repeat_a_failed_source_are_answered_by_memory_not_built(self):
        """M08's cross-visit cache: an edit that lands on a source known to have failed is not built, nor charged."""
        from tests import test_m08_experiment_memory as m8
        with tempfile.TemporaryDirectory() as d:
            env = m8.PinnedEnv(d)
            src = lambda tag, r4: '// 0x82000004: %s\n#include "common.h"\nvoid Sub_82000004() {\n    r3 = 1; r4 = %d; r5 = 3; r6 = 4;\n}' % (tag, r4)
            calls = []

            def compiler(wt, text, addr, sym, flags):
                calls.append(text.strip())
                got = ['li r%s, %s' % m for m in harness.re.findall(r'r(\d) = (\d);', text)]
                return m8._listing_out(got + ['blr'], GAME, addr=addr, sym=sym, flags=flags)

            def full(text):
                return '```cpp\n%s\n```\nsymbol: Sub_82000004\nflags: /O2\ntry: t\n' % text
            patches = env.patches() + [patch.object(harness, 'MAPLE', str(env.state)),
                                       patch.object(harness, 'BACKENDS', {'w': {'loop': 'search', 'runs': 3}}),
                                       patch.object(harness, 'profile_packet', return_value=(m8.PACKET_WITH_WORDS, '', 0)),
                                       patch.object(compile_compare, 'compile_text', side_effect=compiler)]
            with contextlib.ExitStack() as stack:
                for each in patches:
                    stack.enter_context(each)
                first = iter([full(src('v1', 9)), full(src('v2', 8))] + [full(src('v2', 8))] * 20)   # visit 1, protocol off: two failed sources
                with patch.dict(os.environ, {edit_protocol.ENV: '0'}), \
                        patch.object(model_calls, 'ask', side_effect=lambda w, m, u, **k: next(first)):
                    a1 = types.SimpleNamespace(worker='w', issue='1', wt=str(env.wt), seed=False, rounds=2, passes=1)
                    self.assertFalse(search.work_row(a1, '', {}, (1, m8.ADDR, m8.SIZE, ''))['exact'])
                self.assertEqual(len(calls), 2)
                calls.clear()
                sent = []
                digest = [None]

                def second(w, msgs, u, **k):
                    sent.append(msgs[-1]['content'])
                    if len(sent) == 1:
                        return full(src('v1', 9))   # a known failed source: the baseline, from memory
                    base = D(src('v1', 9) + '\n')
                    if len(sent) == 2:   # lands on visit 1's second source
                        return edit_block(base, ['v1', 'v2'], ['r4 = 9;', 'r4 = 8;'])
                    return edit_block(base, ['v1', 'win'], ['r4 = 9;', 'r4 = 2;'])

                def edit_block(base, *pairs):
                    return '```edit\n%s\n```\n' % json.dumps(dict(base=base, why='e', replace=[list(x) for x in pairs]))
                with patch.dict(os.environ, {edit_protocol.ENV: '1'}), patch.object(model_calls, 'ask', side_effect=second):
                    a2 = types.SimpleNamespace(worker='w', issue='1', wt=str(env.wt), seed=False, rounds=4, passes=1,
                                               used=1, carry={'replies': 1, 'flat': 1, 'secs': 2})
                    r = search.work_row(a2, '', {}, (1, m8.ADDR, m8.SIZE, ''))
        self.assertTrue(r['exact'])
        self.assertEqual(len(calls), 1)   # only the winner was built
        self.assertEqual((r['avoided_builds'], r['edits_ok'], r['edit_offers']), (2, 2, 2))
        self.assertEqual(r['runs'], 2)   # one carried, one build: the avoided ones are not charged
        self.assertNotIn('Edit mode', sent[0])
        self.assertIn('Edit mode', sent[1])
    def test_adaptive_budget_rows_edit_within_their_grants(self):
        """M12 on a 2 KiB+ row: edits are compiled and charged against the same plan as any source."""
        def rising(wt, source, addr, sym, flags):
            k = int(re.search(r'k(\d+)', source)[1])
            long = ['li r3, %d' % i for i in range(60)] + ['blr']
            return listing(long[:k + 1] + ['nop'] * (60 - k), long)
        src = lambda k: 'void f() { int k%d; }' % k

        def answers(k):
            return reply(src(0)) if k == 0 else edit(src(k - 1), ['k%d;' % (k - 1), 'k%d;' % k])
        env = {edit_protocol.ENV: '1', 'LSC4_ADAPTIVE_BUDGET': '1'}
        with patch.dict(os.environ, env):
            r, sent, ev = Rows.runner.run_row(answers, row=('-', '82000004', 4096, ''), compiler=rising, rounds=6, runs=8,
                                              local_tries=0)
        self.assertEqual(r['edit_replies'], len(sent) - 1)
        self.assertEqual(r['edits_rejected'], 0)
        self.assertEqual(r['runs'], sum(e.get('builds') or 0 for e in ev))   # every build was charged once
        self.assertIn('adaptive_budget', r)
    def test_one_shot_rows_never_edit(self):
        """M13's cold-start row keeps its own protocol: with both on, no turn offers edits and edit blocks are not read."""
        from tests import test_one_shot_initial as shot
        case = shot.RoutingTests('test_first_prompt_routing_and_blank_retry')
        case.setUp()
        self.addCleanup(case.doCleanups)
        os.environ.update({edit_protocol.ENV: '1'})
        self.addCleanup(os.environ.pop, edit_protocol.ENV, None)
        first = shot.reply('// 0x82000000: ANCHOR80 first', 'ANCHOR80')
        res, sent, ev, meta = case.run_row([first, '```edit\n{"base": "0000000000000000", "replace": [["ANCHOR80", "EXACT"]]}\n```',
                                            shot.reply('// 0x82000000: EXACT', 'EXACT')], enabled=True, rounds=4)
        self.assertTrue(res['one_shot_initial'])
        self.assertTrue(res['exact'])
        self.assertFalse([p for m in sent for p in (x['content'] for x in m) if 'Edit mode' in p])
        self.assertFalse([k for k in res if k.startswith('edit')])
        self.assertFalse([k for e in ev for k in e if k.startswith('edit')])

class SummaryTests(unittest.TestCase):
    def test_revisits_do_not_mix_modes_or_count_interrupted_attempts(self):
        events = [dict(addr='A', what=what, t=i*60, fresh=1, edit_protocol=i == 5)
                  for i, what in enumerate(('start', 'compile', 'done', 'start', 'compile', 'done',
                                             'start', 'compile', 'start', 'compile'))]
        for group in edit_protocol.summarize(events).values():
            self.assertEqual((group['rows'], group['minutes'], group['fresh']), (1, 2, 1))

    def test_per_row_groups_and_rates(self):
        ev = [dict(addr='A', what='start', t=0), dict(addr='A', what='compile', t=30, fresh=1),
              dict(addr='A', what='compile', t=60, fresh=2),
              dict(addr='A', what='done', t=60, exact=True, tok=[100, 400], edit_protocol=True, edits_ok=3, edits_rejected=2),
              dict(addr='B', what='start', t=0), dict(addr='B', what='compile', t=120, fresh=4),
              dict(addr='B', what='done', t=120, exact=False, tok=[10, 1000]),
              dict(addr='C', what='start', t=0)]   # no done: not counted
        out = edit_protocol.summarize(ev)
        self.assertEqual(out['edit'], dict(rows=1, exact=1, fresh=3, minutes=1.0, out_tokens=400, rejected=2, ok=3,
                                           listings_per_min=3.0, out_tokens_per_exact=400.0))
        self.assertEqual((out['full']['rows'], out['full']['exact'], out['full']['out_tokens_per_exact']), (1, 0, None))
        self.assertEqual(out['full']['listings_per_min'], 2.0)


if __name__ == '__main__':
    unittest.main()
