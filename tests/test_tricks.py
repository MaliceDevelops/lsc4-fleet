"""Offline tests of tricks.py, and of search.py sending its fix lines to a close row that stopped gaining.
Run python -I tests/test_tricks.py. No settings, model, compiler, GitHub or Docker."""
import os, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from tests import test_search as ts   # its stub model and compiler; it keeps this PC's settings and keys out
from lsc4fleet.core import config
from lsc4fleet.matching import search, tricks


def setUpModule():
    p = patch.multiple(config, **ts.STUBS)
    p.start()
    unittest.addModuleCleanup(p.stop)


BODY = '''- `82449698` (31/42 -> EXACT, 25 runs): `// a comment` in place of `// another`.
- `826C3258` (29/31 -> EXACT, 22 runs): `*(volatile int*)p = -1;` in place of `*(int*)p = -1;`.
- `82518A78` (41/43 -> EXACT, 24 runs): `int count = 0;` in place of `int total = 0;`.
- `82348618` (149/162 -> EXACT, 47 runs): `M* __restrict m = Sub_8217DA38(e);` in place of `M* m = Sub_8217DA38(e);`.
- `82585720` (50/53 -> EXACT, 180 runs): `float a = ((float*)c)[8];` in place of `float a = ((volatile float*)c)[8];`.
- 82437378 (EXACT, 24 runs): defining it before the call pinned it in r29; `cmpw` not `cmplw` after `extsb`
'''


class Library(unittest.TestCase):
    def test_parse(self):
        fixes = tricks.parse([BODY])
        # the comment-only and the rename-only lines are left out
        self.assertEqual([e['addr'] for e in fixes], ['82348618', '82437378', '82585720', '826C3258'])
        by = {e['addr']: e for e in fixes}
        self.assertEqual((by['82585720']['old'], by['82585720']['new']), (['volatile'], []))
        self.assertEqual((by['826C3258']['new'], by['82348618']['names']), (['volatile'], ['8217DA38']))
        self.assertEqual((by['82437378']['prose'], by['82437378']['ops']), (True, ['cmplw', 'cmpw', 'extsb']))
        newer = tricks.parse([BODY, '- `826C3258` (30/31 -> EXACT, 9 runs): `int a;` in place of `char a;`.'])
        self.assertEqual(next(e for e in newer if e['addr'] == '826C3258')['runs'], 9)   # the newest line counts

    def test_pick(self):
        fixes = tricks.parse([BODY])
        src = 'void f(M* p) { volatile float* q = (volatile float*)p; Sub_8217DA38(p); }'
        got = tricks.pick('829F0000', src, fixes=fixes)
        self.assertEqual([e['addr'] for e in got], ['82348618'])   # a callee only it names; one volatile is too weak
        got = tricks.pick('82586000', 'void f(C* c) { float a = ((volatile float*)c)[8]; }', fixes=fixes)
        self.assertEqual([e['addr'] for e in got], ['82585720'])   # a neighbour that took out a volatile this has
        diff = ['+0x8: yours `cmplw r3, r4` | the game\'s `cmpw r3, r4`']
        got = tricks.pick('829F0000', 'int f(char c) { return c; }', diff, fixes=fixes)
        self.assertEqual([e['addr'] for e in got], ['82437378'])   # an instruction that still differs
        self.assertEqual(tricks.pick('82000000', 'int f() { return 0; }', fixes=fixes), [])
        common = [dict(e, addr='83%06X' % k, names=['82000A34']) for k, e in enumerate(fixes * 10)]
        self.assertEqual(tricks.pick('82000000', 'float f() { return g_82000A34; }', fixes=common), [])
        drops = [dict(fixes[2], addr='8258%04X' % (0x5000 + k)) for k in range(10)]   # ten volatile drops near it
        self.assertEqual(len(tricks.pick('82586000', 'volatile int x;', fixes=drops)), 3)

    def test_note(self):
        fixes = tricks.parse([BODY])
        with patch.object(tricks, 'library', lambda: (fixes, tricks.name_uses(fixes))):
            text, picked = tricks.note('829F0000', 'void f(M* p) { Sub_8217DA38(p); }')
            self.assertEqual(picked, ['82348618'])
            self.assertIn('- 82348618 (149/162 -> EXACT, 47 runs): `M* __restrict m', text)
            self.assertEqual(tricks.note('82000000', 'int f() { return 0; }'), ('', []))
            long = [dict(e, addr='8217%04X' % k, text='x' * 2000) for k, e in enumerate(fixes)]
        with patch.object(tricks, 'library', lambda: (long, tricks.name_uses(long))):
            text, picked = tricks.note('82170000', 'void f() {}')
            self.assertLessEqual(len(text), tricks.LIMIT + 300)
            self.assertTrue(text.endswith('…'))

    def test_refresh_once_across_processes(self):
        with tempfile.TemporaryDirectory() as d:
            built = []

            def build():
                built.append(1)
                Path(tricks.PATH).write_text('{"fixes": %s}' % '[]')
            with patch.object(tricks, 'PATH', os.path.join(d, 'tricks.json')), patch.object(tricks, 'build', build):
                self.assertEqual(tricks.library(), ([], {}))   # none yet: the row goes on without
                for _ in range(100):
                    if os.path.exists(tricks.PATH) and not os.path.exists(tricks.PATH + '.lock'):
                        break
                    time.sleep(0.02)
                self.assertEqual(tricks.library()[0], [])
                self.assertEqual(len(built), 1)
                old = time.time() - tricks.REFRESH - 5
                os.utime(tricks.PATH, (old, old))
                Path(tricks.PATH + '.lock').write_text('')   # another process is building
                self.assertFalse(tricks.rebuild())
                os.utime(tricks.PATH + '.lock', (old, old))   # one that died
                self.assertTrue(tricks.rebuild())


CLOSE = lambda k: ts.reply(ts.code((3, 1), (4, 2), (5, 3), (6, 9)) + '\n// %d' % k)   # a new file each reply


def near(wt, src, addr, sym, flags):   # 4 of 5 right, never better, a new listing each time
    last = 100 + int(src.rsplit('// ', 1)[1])
    return ts.listing(['li r3, 1', 'li r4, 2', 'li r5, 3', 'li r6, %d' % last, 'blr'], ts.GAME)


class Search(unittest.TestCase):
    run_row = ts.Tests.run_row

    def given(self, answers, compiler, **info):
        """A row with tricks.note and tricks.given stubbed: (result, note's calls, given's calls, messages with it)."""
        calls, notes = [], []

        def note(addr, src, diff=()):
            calls.append((addr, src, list(diff)))
            return '\nTRICKS for %s' % addr, ['82348618']
        with patch.object(tricks, 'note', note), patch.object(tricks, 'given', lambda *a: notes.append(a)):
            r, _, _ = self.run_row(answers, compiler=compiler, local_tries=0, rounds=500, runs=info.pop('runs', 60),
                                   packet='the packet Base budget per pass: 30 compiles.', **info)
        users = [m['content'] for m in self.log if m['role'] == 'user' and 'TRICKS for' in m['content']]
        return r, calls, notes, users

    def test_close_and_stuck_gets_them_once(self):
        r, calls, notes, users = self.given(CLOSE, near)
        self.assertEqual((len(calls), len(notes), len(users)), (1, 1, 1))
        self.assertEqual(calls[0][0], '82000004')
        self.assertTrue(calls[0][1].rstrip().endswith('// 0'))   # the best source: the first of them
        self.assertEqual(calls[0][2], ["+0xC: yours `li r6, 100` | the game's `li r6, 4`"])
        self.assertEqual(notes[0][1:], ('82000004', ['82348618'], '80%'))
        r, calls, _, users = self.given(CLOSE, near, tricks=0)
        self.assertEqual((calls, users), ([], []))   # off for an agent with "tricks": 0

    def test_close_when_lined_up_only(self):   # one extra word in front: 10 of 11 lined up, none by position
        game = ['li r3, %d' % i for i in range(10)]

        def shifted(wt, src, addr, sym, flags):
            return ts.listing(['li r9, %s' % src.rsplit('// ', 1)[1].strip()] + game, game + ['blr'])
        r, calls, notes, _ = self.given(CLOSE, shifted)
        self.assertEqual((len(calls), notes[0][3]), (1, '90%'))

    def test_not_for_far_or_rising_rows(self):
        def far(wt, src, addr, sym, flags):   # 2 of 5
            return ts.listing(['li r3, 1', 'li r4, 2'] + ['nop %s' % src[-3:]] * 2 + ['blr'], ts.GAME)
        r, calls, _, _ = self.given(CLOSE, far)
        self.assertEqual(calls, [])
        k, game = iter(range(10 ** 6)), ['li r3, %d' % i for i in range(200)]

        def rising(wt, src, addr, sym, flags):   # 161 of 200 right, one more each compile: close and gaining all along
            wrong = max(0, 39 - next(k))
            return ts.listing(['nop'] * wrong + game[wrong:], game)
        r, calls, _, _ = self.given(CLOSE, rising)
        self.assertEqual((calls, r['exact'], r['runs']), ([], True, 40))


if __name__ == '__main__':
    unittest.main()
