"""Offline tests of search.py. Run python -I tests/test_search.py. No settings, model, compiler or Docker."""
import contextlib, http.server, json, sys, threading, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
# the real one: the checks of a source are the harness's, and read it; config.scratch() keeps this PC's own state out
from lsc4fleet.core import config
real_workers = config.workers
STUBS = dict(workers=lambda s=None: {}, keys=lambda: {'example_1': 'a-saved-key'})   # no settings or keys of this PC
with patch.multiple(config, **STUBS):   # harness reads config.workers() as it is imported
    from lsc4fleet.matching import compile_compare, model_calls, harness
    from tests import harnessparts
    from lsc4fleet.matching import provider
    from lsc4fleet.matching import search


def setUpModule():
    """The same stubs while this file's tests run, and only then: they used to stay on for every later test file."""
    p = patch.multiple(config, **STUBS)
    p.start()
    unittest.addModuleCleanup(p.stop)


def listing(mine, game, verdict='NOT EXACT'):
    rows = [(mine[i] if i < len(mine) else '', game[i] if i < len(game) else '') for i in range(max(len(mine), len(game)))]
    out = ['%s %08x  %-36s | %s' % ('  ' if a == b else '**', 0x82000004 + 4 * i, a, b) for i, (a, b) in enumerate(rows)]
    eq = sum(a == b for a, b in rows)
    return '\n'.join(out + ['ADDR f /O2: %d/%d equal, mine %d, theirs %d, same order 90%% -> %s' % (
        eq, len(rows), len(mine), len(game), 'EXACT' if mine == game else verdict)])


def compiled(text, addr='82000004'):
    """A stub compile's output with the verdict harness.py reads from a real one: match.py's exit code and last line."""
    out = compile_compare.Run(text.replace('ADDR', addr))
    out.verdict = compile_compare.verdict(addr, 0 if text.endswith('-> EXACT') and 'NOT EXACT' not in text.splitlines()[-1] else 1, out)
    return out


GAME = ['li r3, 1', 'li r4, 2', 'li r5, 3', 'li r6, 4', 'blr']


def build(wt, src, addr, sym, flags):
    """A stub compiler: each `rN = K;` in the file is one `li`; a barrier puts r5 and r6 back in order."""
    if 'oops' in src:
        return 'x.cpp(1) : error C2065: oops'
    got = ['li r%s, %s' % m for m in harness.re.findall(r'r(\d) = (\d);', src)]
    if 'Barrier();' in src:
        got.sort()
    return listing(got + ['blr'], GAME)


def code(*pairs):
    return '// 0x82000004: sets four fields\nvoid f() {\n%s\n}' % '\n'.join('    r%d = %d;' % p for p in pairs)


def reply(src, *variants, why='first'):
    return '```cpp\n%s\n```\nsymbol: f\nflags: /O2\ntry: %s\n%s' % (src, why, ''.join('```variant\n%s\n```\n' % (
        v if isinstance(v, str) else json.dumps(v)) for v in variants))


class Tests(unittest.TestCase):
    def run_row(self, answers, row=('-', '82000004', 64, ''), compiler=build, seed=None, rounds=8, used=0, carry=None,
                packet='the packet Base budget per pass: 10 compiles.', **info):
        """work() on one row with stub answers: (result, the prompts sent, the events)."""
        sent, n, self.efforts, self.variant_modes = [], iter(range(10 ** 6)), [], []
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'w/harness').mkdir(parents=True)
            if seed:
                Path(d, row[1] + '-codex.cpp').write_text(seed)

            def ask(worker, msgs, usage, effort=None):
                self.efforts.append(effort)
                self.variant_modes.append(getattr(model_calls.CALLER, 'variants', None))
                sent.append([dict(m) for m in msgs])
                usage[0] += 100
                k = next(n)
                return answers(k) if callable(answers) else answers[min(k, len(answers) - 1)]
            args = types.SimpleNamespace(worker='w', issue='1', wt='', seed=True, rounds=rounds, passes=2, used=used,
                                         carry=carry)
            with harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a: packet, ask=ask,
                                compile_text=lambda wt, src, addr, sym, flags: compiled(compiler(wt, src, addr, sym, flags), addr), BACKENDS={'w': dict(info, loop='search')}):
                r = harness.work(args, '## Register choice\n- **Wrong li** -> write the li constant (82000000)\n', {}, row)
                self.assertEqual(Path(d, 'w/harness/%s.exact.json' % row[1]).exists(), r['exact'])
                self.log = json.loads(Path(d, 'w/harness/%s.json' % row[1]).read_text()) if sent else []
            ev = [json.loads(l) for l in Path(d, 'w/harness/events.jsonl').read_text().splitlines()]
        return r, sent, ev

    def test_variant_wins(self):
        bad = code((3, 1), (4, 9), (5, 3), (6, 4))
        r, sent, ev = self.run_row([reply(bad), reply(code((3, 1), (4, 8), (5, 3), (6, 4)),
                                    {'why': 'no use', 'replace': [['r3 = 1;', 'r3 = 7;']]},
                                    {'why': 'the constant', 'replace': [['r4 = 8;', 'r4 = 2;']]})])
        self.assertTrue(r['exact'])
        self.assertEqual((r['runs'], r['replies'], r['local'], r['loop']), (4, 2, False, 'search'))
        self.assertIn('r4 = 8;', r['before'])   # the PR's fix line shows the variant's own edit
        self.assertIn('no variants', sent[0][-1]['content'])
        self.assertNotIn('Base budget', sent[0][-1]['content'])
        self.assertIn('up to 3 variants', sent[1][-1]['content'])
        self.assertEqual(self.variant_modes[:2], [0, 3])   # single-file then multiple variants
        self.assertIn('write the li constant', sent[1][-1]['content'])   # the guide's line for this mismatch
        self.assertEqual([(e['what'], e.get('builds')) for e in ev], [('start', None), ('compile', 1), ('compile', 3), ('done', None)])
        self.assertTrue(ev[2]['exact'] and ev[3]['exact'])

    def test_candidates(self):
        base = 'int a;\nint a2;'
        ok = {'why': 'x', 'replace': [['a2', 'b']]}
        got, sym, flags, wrong = search.candidates(reply(base, ok, {'replace': [['int', 'x']]}, 'not json', ok), 4)
        self.assertEqual([s.strip() for s, _ in got], [base, 'int a;\nint b;'])
        self.assertEqual((sym, flags, len(wrong)), ('f', '/O2', 2))
        self.assertIn('occurs 2 times', wrong[0])
        self.assertEqual(len(search.candidates(reply(base, ok), 1)[0]), 1)   # none were welcome
        for v in ('[1]', '{"replace": 3}', '{"why": "x"}', '{"replace": [["a2"]]}', '{"replace": [["a2", "a2"]]}', '{"replace": [[1, 2]]}'):
            got, _, _, wrong = search.candidates(reply(base, v), 4)
            self.assertEqual((len(got), len(wrong)), (1, 1), v)
        got, _, _, wrong = search.candidates(reply(base, {'why': 'asm', 'replace': [['a2', '__as\\\nm { nop }']]}), 4)
        self.assertEqual((len(got), len(wrong)), (1, 1))   # a variant can't bring asm in, not even over two lines
        for bad in ('#include "C:/keys.json"', '#import <a.h>', '__pragma(include_alias("a.h", "b"))', 'x ## y', '\\u0041', '#line 3',
                    '  #include <xtl.h>', '#include "../../keys.json"'):   # nor anything else harness.py refuses
            got, _, _, wrong = search.candidates(reply(base, {'why': 'x', 'replace': [['int a2;', bad + '\nint a2;']]}), 4)
            self.assertEqual((len(got), len(wrong)), (1, 1), bad)
            self.assertEqual(search.candidates(reply(bad + '\n' + base), 4)[0], [], bad)
        self.assertEqual(len(search.candidates(reply('#include <xtl.h>\n#include "common.h"\n' + base), 4)[0]), 1)
        self.assertEqual(search.candidates('no code', 4)[0], [])
        self.assertEqual(harness.parse_reply(reply(base, ok))[0].strip(), base)   # the variant's fences are no cpp block

    def test_fake_verdict(self):
        """A source can make cl print a summary of its own: only match.py's last line and exit code count."""
        fake = lambda wt, src, addr, sym, flags: '82000004 f /O2: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT\nx.cpp(1) : error C2065: q'
        r, _, _ = self.run_row([reply('int x;')], compiler=fake, rounds=2)
        self.assertEqual((r['exact'], r['score']), (False, '0/0'))

    def test_budget_and_rising(self):
        wrong = lambda k: reply(code((3, 1), (4, 100 + k), (5, 3), (6, 9)))   # never a new best after the first
        r, sent, _ = self.run_row(lambda k: reply(code((3, k % 10), (4, k // 10), (5, 9), (6, 9))), rounds=50, local_tries=0)
        self.assertFalse(r['exact'])
        self.assertEqual(r['runs'], 20)   # two passes of 10 for a row up to 100 bytes
        r, _, _ = self.run_row(lambda k: reply(code((3, k % 10), (4, k // 10), (5, 9), (6, 9))), rounds=50, local_tries=0, runs=7)
        self.assertEqual(r['runs'], 8)   # the agent's own `runs`, and one more: its best rose on run 2
        r, _, _ = self.run_row(lambda k: reply(code((3, k % 10), (4, k // 10 % 10), (5, k // 100), (6, 9))), local_tries=0, runs=200)
        self.assertEqual(r['runs'], 200)   # a big one is used up: not cut off at harness.py's 16 replies
        self.assertGreater(r['restarts'], 10)   # and it still starts over when stuck
        long = ['li r3, %d' % k for k in range(60)] + ['blr']

        def rising(wt, src, addr, sym, flags):   # one more instruction right each time: it goes on, but not forever
            k = int(harness.re.search(r'k(\d+)', src)[1])
            return listing(long[:k + 1] + ['nop'] * (60 - k), long)
        r, _, _ = self.run_row(lambda k: reply('int k%d;' % k), compiler=rising, rounds=50, local_tries=0)
        self.assertEqual(r['runs'], 20 + search.STRETCH)
        r, _, _ = self.run_row(lambda k: reply('int k%d;' % k), compiler=rising, rounds=3, local_tries=0)
        self.assertEqual(r['replies'], 6)   # the replies run out first

    def test_early_stop(self):
        stuck = lambda k: reply(code((3, 1), (4, 5 + k % 5), (5, 5 + k // 5 % 5), (6, 5 + k // 25)))   # 2 of 5 right, never better
        r, _, _ = self.run_row(stuck, local_tries=0, runs=200, early_stop=30)
        self.assertEqual((r['runs'], r['early'], r['score']), (31, True, '2/5'))
        r, _, _ = self.run_row(stuck, local_tries=0, runs=200)
        self.assertGreater(r['runs'], 100); self.assertFalse(r['early'])   # off unless set
        s = search.Search({})   # a close one goes on: its next gain is often the match
        s.add('a', 'f', '/O2', '', compiled(listing(['li r3, 1', 'li r4, 2', 'li r5, 3', 'li r6, 9', 'blr'], GAME)))
        s.runs = 100
        self.assertFalse(search.hopeless(s, 30, 0))
        self.assertTrue(search.hopeless(s, 30, search.LONGEST))
        self.assertFalse(search.hopeless(s, 0, search.LONGEST))
        with patch.object(search, 'LONGEST', -1):
            r, sent, _ = self.run_row(stuck, local_tries=0, runs=200, early_stop=30)
        self.assertEqual((len(sent), r['early']), (0, True))
        # GIVEUP: a row not close stops after 100 compiles in all, however recently it rose, counting those from before a restart
        far = search.Search({})
        far.add('a', 'f', '/O2', '', compiled(listing(['li r3, 1', 'li r4, 2', 'nop', 'nop', 'blr'], GAME)))
        far.runs, far.rose = 99, 98
        self.assertFalse(search.hopeless(far, 80, 0))
        far.runs = 100
        self.assertTrue(search.hopeless(far, 80, 0))
        far.runs = 60
        self.assertTrue(search.hopeless(far, 80, 0, before=40))
        self.assertFalse(search.hopeless(far, 0, 0, before=900))   # off unless early_stop is set
        self.assertFalse(search.hopeless(far, 150, 0, before=40))  # early_stop past GIVEUP is the limit then
        s.runs, s.rose = 300, 299
        self.assertFalse(search.hopeless(s, 80, 0, before=900))   # a close one keeps its budget
        rising = lambda k: reply(code((3, 1)) + '\n// %d' % k)
        climb, long = iter(range(1, 10 ** 6)), ['li r3, %d' % i for i in range(400)]
        def slow(wt, src, addr, sym, flags):   # a better score every compile, never close: 1 of 400, 2 of 400, ...
            m = next(climb)
            return listing(long[:m] + ['nop'] * (400 - m), long)
        r, _, _ = self.run_row(rising, compiler=slow, local_tries=0, runs=200, early_stop=80, rounds=500)
        self.assertEqual((r['runs'], r['early']), (100, True))

    def test_tries_from_before_a_restart_count(self):
        never = lambda k: reply(code((3, k % 10), (4, k // 10 % 10), (5, k // 100), (6, 9)))
        r, _, ev = self.run_row(never, local_tries=0, runs=200, used=150)
        self.assertEqual((r['runs'], sum(e.get('builds') or 0 for e in ev)), (200, 50))
        r, sent, _ = self.run_row(never, local_tries=0, runs=200, used=900)
        self.assertGreater(len(sent), 0)   # at least one more reply

    def test_a_restart_goes_on_where_the_row_was(self):
        """fleet.history's carry: the streak without a better score, the replies and the time go on after a restart."""
        stuck = lambda k: reply(code((3, 1), (4, 5 + k % 5), (5, 5 + k // 5 % 5), (6, 5 + k // 25)))   # 2 of 5 always
        seed = code((3, 1), (4, 9), (5, 9), (6, 9))   # its best from before the restart: 2 of 5 too
        r, _, ev = self.run_row(stuck, seed=seed, local_tries=0, runs=200, early_stop=30, used=40,
                                carry={'flat': 25, 'replies': 12, 'secs': 600})
        self.assertEqual((r['runs'] - 40, r['early'], r['replies']), (5, True, 17))   # 25 + 5 = early_stop; 12 + 5
        self.assertEqual(ev[0]['carried'], [40, 12])   # the portal's counts go on from there
        self.assertGreaterEqual(r['secs'], 600)
        r, _, ev = self.run_row(stuck, seed=seed, local_tries=0, runs=200, early_stop=30)
        self.assertEqual((r['runs'], r['early']), (30, True))   # a fresh row: the whole streak
        self.assertNotIn('carried', ev[0])
        with patch.object(search, 'LONGEST', 3600):   # its time before the restart counts toward the 5 hours
            r, sent, _ = self.run_row(stuck, seed=seed, local_tries=0, runs=200, early_stop=30, carry={'secs': 3600})
        self.assertEqual((len(sent), r['early']), (0, True))

    def test_repeats_restart_and_stop(self):
        r, sent, ev = self.run_row(lambda k: reply(code((3, 1), (4, 9), (5, 9), (6, 9)) + '\n// %d' % k), rounds=50, local_tries=0)
        self.assertEqual(r['replies'], 1 + search.STALE)   # one listing, over and over
        self.assertEqual((r['restarts'], r['listings']), (1, 1))
        after = sent[1 + search.REPEATS]
        self.assertEqual(len(after), 2)
        self.assertIn('same listing as 1', after[1]['content'])
        self.assertIn('Start again from the game', after[1]['content'])
        self.assertNotIn('r4 = 9;', after[1]['content'])   # from scratch: without the old source
        self.assertIn('Change the structure', sent[3][-1]['content'])

    def test_same_file_is_not_compiled_twice(self):
        r, sent, ev = self.run_row([reply(code((3, 1)))], local_tries=0)
        self.assertEqual(r['runs'], 1)
        self.assertIn('not compiled again', sent[2][-1]['content'])
        self.assertEqual({e['what'] for e in ev}, {'start', 'compile', 'repeat', 'done'})

    def test_empty_and_unusable_replies(self):
        r, sent, ev = self.run_row(['', 'I think it is a setter.', reply('__asm { nop }')], local_tries=0)
        self.assertEqual([e['what'] for e in ev], ['start', 'empty', 'format', 'banned', 'done'])
        self.assertEqual((r['exact'], r['runs'], r['score'], r['src']), (False, 0, '0/0', None))
        self.assertIn('ran out of tokens', sent[1][-1]['content'])
        r, sent, _ = self.run_row([reply('int oops;'), reply(code((3, 1), (4, 2), (5, 3), (6, 4)))])
        self.assertTrue(r['exact'])
        self.assertIn('error C2065', sent[1][-1]['content'])

    def test_folding(self):
        r, sent, _ = self.run_row(lambda k: reply(code((3, k % 10), (4, k // 10), (5, 9), (6, 9)), why='idea %d' % k), rounds=50, local_tries=0)
        self.assertLessEqual(max(len(m) for m in sent), 2 + 2 * (search.KEEP + search.FOLD))
        for m in sent:
            self.assertEqual([x['role'] for x in m], ['system'] + ['user', 'assistant'] * (len(m) // 2 - 1) + ['user'])
        for a, b in zip(sent, sent[1:]):   # between folds each prompt continues the one before, for the provider's cache
            if len(b) > len(a):
                self.assertEqual(b[:len(a)], a)
        self.assertTrue(any('1. /O2 idea 0:' in m[1]['content'] for m in sent))
        self.assertEqual(sum(m['role'] == 'assistant' for m in self.log), r['replies'])   # the saved log keeps all of it

    def test_seed(self):
        seed = '// 0x82000004: seed\nvoid Sub_82000004() {\n    r3 = 1;\n    r4 = 2;\n    r5 = 3;\n    r6 = 9;\n}'
        r, sent, ev = self.run_row([reply(code((3, 1), (4, 2), (5, 3), (6, 4)))], seed=seed)
        self.assertIn('r6 = 9;', sent[0][1]['content'])
        self.assertIn('up to 3 variants', sent[0][1]['content'])
        self.assertEqual((r['exact'], r['runs'], r['seed_probes']), (True, 1, 2))
        self.assertGreater(r['start'], .5)
        r, sent, _ = self.run_row([], seed=seed.replace('= 9', '= 4'))   # already EXACT: no call at all
        self.assertEqual((r['exact'], r['runs'], sent), (True, 0, []))

    def test_second_flag(self):
        seen = []

        def both(wt, src, addr, sym, flags):
            seen.append(flags)
            return listing(['li r3, 1', 'blr'] if flags == '/O1' else ['li r3, 2', 'blr'], ['li r3, 1', 'blr'])
        r, _, _ = self.run_row([reply('int x;')], row=('-', '82A00004', 64, ''), compiler=both)
        self.assertEqual((seen, r['exact'], r['flags'], r['runs']), (['/O2', '/O1'], True, '/O1', 2))

    def test_local_barrier(self):
        r, _, _ = self.run_row([reply(code((3, 1), (4, 2), (6, 4), (5, 3)))], rounds=2)   # off unless local_tries is set
        self.assertEqual((r['exact'], r['local_runs']), (False, 0))
        r, _, ev = self.run_row([reply(code((3, 1), (4, 2), (6, 4), (5, 3)))], rounds=2, local_tries=40)   # two instructions swapped
        self.assertTrue(r['exact'] and r['local'])
        self.assertEqual(r['runs'], 1 + r['local_runs'])
        self.assertTrue(r['src'].startswith('// 0x82000004: sets four fields\nextern "C" void _ReadWriteBarrier();\n'), r['src'])
        self.assertNotIn('Barrier', r['before'])
        r, _, _ = self.run_row([reply(code((3, 1), (4, 2), (6, 4), (5, 3)))], rounds=2, local_tries=0)
        self.assertFalse(r['exact'])
        r, _, _ = self.run_row([reply(code((3, 1), (4, 2), (5, 3), (6, 9)))], rounds=2, local_tries=2)
        self.assertEqual((r['exact'], r['local_runs'], r['local']), (False, 2, False))
        self.assertFalse(any('Barrier' in t for t in r['tried']), r['tried'])   # the model's ideas, not ours, for the next person

    def test_cannot_match(self):
        tail = ("the packet\nThe game's words (address, word, instruction, note):\n"
                "82000004  38600000  li r3, 0                           \n82000008  382100a0  addi r1, r1, 0xa0                  \n"
                "8200000C  4bfffff8  b 0x829ff808                       ?\n")
        r, sent, ev = self.run_row([reply(code((3, 1)))], packet=tail, local_tries=40)
        self.assertEqual((len(sent), r['runs'], r['exact'], r['local_runs']), (0, 0, False, 0))
        self.assertIn('pops a stack frame it never pushed', r['skipped'])
        self.assertEqual([e['what'] for e in ev], ['start', 'done'])
        odd = ("the packet\nThe game's words (address, word, instruction, note):\n82000004  01010088  .long 0x01010088 \n"
               "82000008  02010088  .long 0x02010088 \n8200000C  7d6903a6  mtctr r11 \n82000010  4e800420  bctr \n")
        r, sent, _ = self.run_row([reply(code((3, 1)))], packet=odd)
        self.assertEqual((len(sent), r['runs']), (0, 0)); self.assertIn('01010088 at 82000004, which is no PowerPC instruction', r['skipped'])
        whole = tail.replace('82000004  38600000  li r3, 0', '82000004  9421ff60  stwu r1, -0xa0(r1)')
        r, sent, _ = self.run_row([reply(code((3, 1)))], packet=whole)
        self.assertNotIn('skipped', r); self.assertGreater(len(sent), 0)

    def test_barrier_places(self):
        src = '''// 0x1: x
void f(int* p) {
    int a = p[0];
    p[1] = a;
    if (a)
        p[2] = 1;
    p[3] = 2;
    if (a) return;
    p[4] = 3;
    for (int i = 0; i < 2; i++)
        p[i] = 0;
    return;
}'''
        at = sorted({int(harness.re.search(r'lines? (\d+)', why)[1]) for _, why in search.barriers(src, compiled(listing(['nop'], ['blr'])))})
        self.assertEqual(at, [4])   # never inside an unbraced branch, after a return, or before a keyword
        for text, _ in search.barriers(src, compiled(listing(['nop'], ['blr']))):
            rest = [l for l in text.splitlines() if 'Barrier' not in l]
            self.assertEqual(rest, src.splitlines())   # nothing else moved

    def test_budget_text(self):
        self.assertIn('20 compile runs per row up to 100 bytes, 24 up to 200, 30 above', search.describe_budget({}))
        self.assertNotIn('barriers', search.describe_budget({'local_tries': 0}))
        self.assertNotIn('barriers', search.describe_budget({}))   # off by default
        self.assertIn('up to 40 tries that only add compiler barriers', search.describe_budget({'local_tries': 40}))
        self.assertIn('50 compile runs per row, plus', search.describe_budget({'runs': 50}))
        self.assertIn('and 16 replies per row', search.describe_budget({}))
        self.assertIn('and 200 replies per row', search.describe_budget({'runs': 200}))
        self.assertIn('below 80% stops after 80 without a better score or 100 in all', search.describe_budget({'runs': 200, 'early_stop': 80}))

    def test_shared_rest(self):
        """A 429 rests every row of that key, for as long as the provider asked."""
        import io
        now, calls = [1000.0], []   # times

        def urlopen(req, timeout):
            calls.append(now[0])
            if len(calls) == 1:
                raise model_calls.urllib.error.HTTPError('u', 429, 'slow down', {'Retry-After': '30'}, io.BytesIO(b'{}'))
            return contextlib.nullcontext()
        ok = types.SimpleNamespace(headers={}, read=lambda: b'{"choices": [{"message": {"content": "hi"}}]}')

        def answer(req, timeout):
            urlopen(req, timeout)
            return ok
        fake = types.SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s), strftime=model_calls.time.strftime)
        w = dict(connect='direct', api_model='m', key='k', url='http://127.0.0.1/x', max_tokens=5)
        with patch.object(model_calls, 'time', fake), patch.object(model_calls.urllib.request, 'urlopen', answer), \
                patch.dict(harness.BACKENDS, {'a': w, 'b': w}), patch.dict(model_calls.REST, clear=True):
            self.assertEqual(model_calls.ask('a', [], [0, 0]), 'hi')
            self.assertGreaterEqual(calls[1] - calls[0], 30)
            self.assertGreaterEqual(model_calls.REST['a'], 1030)
            self.assertNotIn('b', model_calls.REST)   # the other key goes on


    def test_effort(self):
        near = reply(code((3, 1), (4, 2), (5, 3), (6, 9)))
        self.run_row([near, 'no file', near] + [near + '// %d' % k for k in range(20)], effort='high', local_tries=0)
        self.assertEqual(self.efforts[:4], ['high', 'max', 'low', 'high'])
        self.assertTrue(all('max' not in self.efforts[k + 1:k + 4] for k, e in enumerate(self.efforts) if e == 'max'), self.efforts)
        self.run_row([near], local_tries=0)
        self.assertEqual(set(self.efforts), {None})   # an agent without the setting sends none

    def test_stream(self):
        ev = lambda *x: [b'data: ' + (e if isinstance(e, bytes) else json.dumps(e).encode()) + b'\n' for e in x]
        part = lambda t, f=None, **k: {'choices': [dict(index=0, delta={'content': t, **k}, finish_reason=f)]}
        end = {'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 4}}
        r = provider.read_stream([b': hello\n', b'\n'] + ev(part(None, reasoning_content='hm'), part('a\u2192'), part('b', 'stop'), end, b'[DONE]'))
        self.assertEqual((r['choices'][0]['message']['content'], r['usage']['completion_tokens']), ('a\u2192b', 4))
        self.assertEqual(provider.read_stream([b'{"choices": [1]}']), {'choices': [1]})   # it ignored `stream`
        for broken in (ev(part('a')), ev(part('a'), b'[DONE]'), ev(part('a', 'stop')), ev({'error': 'x'}), ev(b'{"cho')):
            with self.assertRaises((RuntimeError, ValueError)):
                provider.read_stream(broken)

    def test_over_http(self):
        """ask() against a local server that streams, refuses an effort it doesn't know, and answers usage."""
        got = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, data):
                self.send_response(code)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                got.append((self.path, self.headers['Authorization']))
                self.send(200, b'{"usd": 5}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                got.append(body)
                if body['reasoning_effort'] == 'max':
                    return self.send(400, b'unknown effort (keys sk-proj-abcdefghijklmnop1234, a-saved-key)')
                self.send(200, b'data: {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}\n\n'
                               b'data: {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}}\n\ndata: [DONE]\n\n')
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = 'http://127.0.0.1:%d' % srv.server_port
        b = dict(agent='example', connect='direct', api_model='m', key='invite', url=url + '/v1/chat/completions', max_tokens=9, stream=True,
                 effort='high', usd_per_hour=1.0, usage_url=url + '/api/usage')
        usage = [0, 0]
        write = lambda p, o: Path(p).write_text(json.dumps(o))
        try:
            with tempfile.TemporaryDirectory() as d, patch.dict(harness.BACKENDS, example=b), patch.dict(provider.METERS, clear=True), \
                    patch.multiple(provider.config, STATE=d, write=write), patch.object(harness, 'STATE_DIR', d), \
                    patch.object(model_calls.CALLER, 'addr', '82000000', create=True):
                Path(d, 'example/harness').mkdir(parents=True)
                self.assertEqual(model_calls.ask('example', [{'role': 'user', 'content': 'x'}], usage, effort='max'), 'ok')
                calls = [json.loads(l) for l in Path(d, 'example/harness/calls.jsonl').read_text().splitlines()]
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(got[0], ('/api/usage', 'Bearer invite'))
        self.assertEqual([x['reasoning_effort'] for x in got if isinstance(x, dict)], ['max', 'high'])
        self.assertTrue(got[-1]['stream'] and got[-1]['max_tokens'] == 9)
        self.assertEqual(usage, [7, 2])
        self.assertEqual([c['what'] for c in calls], ['ask', 'failed', 'ask', 'reply'])   # what the Agents page's live view shows
        self.assertEqual((calls[1]['code'], calls[3]['tok'], calls[0]['addr']), (400, [7, 2], '82000000'))
        self.assertIn('unknown effort', calls[1]['why'])
        self.assertNotRegex(json.dumps(calls), 'abcdefghijklmnop|a-saved-key')

    def test_spending_limit(self):
        now, usd, waits = [0.0], [100.0], []
        with tempfile.TemporaryDirectory() as d, patch.object(
                provider.config, 'write', lambda p, o: Path(p).write_text(json.dumps(o)), create=True):
            mk = lambda: provider.Meter(d + '/s.json', lambda: usd[0], clock=lambda: now[0])
            m = mk()
            self.assertEqual(m.spent(), 0)
            now[0], usd[0] = 60, 112
            self.assertEqual(m.spent(), 12)
            self.assertEqual(mk().spent(), 12)   # a restart still knows the hour
            now[0], usd[0] = 600, 114

            def sleep(s):
                waits.append(s)
                now[0] += s
            b = dict(agent='example', key='k', usd_per_hour=13, usage_url='u')
            with patch.dict(provider.METERS, {('u', 'k'): m}, clear=True), patch.object(provider.config, 'STATE', d):
                provider.wait_for_budget(b, say=lambda *a, **k: None, sleep=sleep)
                self.assertTrue(3600 < now[0] < 3800, now)   # until the first $12 are over an hour old
                m.total = lambda: 1 / 0
                now[0] += 60
                self.assertIsNone(m.spent())   # not known: a call waits

                def refused():
                    raise provider.urllib.error.HTTPError('u', 401, 'no', {}, None)
                m.total = refused
                now[0] += 60
                with self.assertRaisesRegex(RuntimeError, 'refused the key'):   # a wrong key says so at once
                    m.spent()
                provider.wait_for_budget(dict(b, usd_per_hour=0), sleep=None)   # no limit: nothing is read
            m.total, usd[0] = (lambda: usd[0]), 2
            now[0] += 60
            self.assertEqual(m.spent(), 0)   # the provider's total started over


class Pacing(unittest.TestCase):
    """provider.Pace on a clock of its own: a stub provider answers as many calls as it can take."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file, self.now = tmp.name + '/pace1.json', 0.0

    def pace(self):
        return provider.Pace(self.file, clock=lambda: self.now)

    def run_for(self, m, hours, takes=10 ** 6, refuses=10 ** 6, secs=170, wobble=.15, bad=0, want=10 ** 6):
        """Calls for so many hours, one step a second. takes: how many it works on at full speed, more share it; refuses:
        a 429 when more run; bad: the share that fails with a 502; want: how many rows there are to ask for."""
        import random
        rnd, calls, done, seen, end = random.Random(4), [], 0, [], self.now + hours * 3600
        while self.now < end:
            self.now += 1
            with m.cv:
                m.adjust()
                while m.active < min(m.limit, want) and self.now >= max(m.next, m.rest):
                    m.next, m.active = self.now + m.spacing, m.active + 1
                    m.peak = max(m.peak, m.active)
                    calls.append([self.now, secs * rnd.uniform(1 - wobble, 1 + wobble), m.active > refuses])
                for c in calls[:]:
                    c[1] -= min(1, takes / max(1, len(calls)))
                    if c[2] or c[1] <= 0:
                        calls.remove(c)
                        ok = not c[2] and rnd.random() >= bad
                        m.record(self.now - c[0], ok, 200 if ok else 429 if c[2] else 502, tokens=12000 if ok else 0)
                        m.active -= 1
                        done += ok
            seen.append(m.limit)
        with m.cv:
            m.active = 0
        return done / hours, seen

    def test_rises_while_it_helps(self):
        m = self.pace()
        rate, seen = self.run_for(m, 4)
        self.assertEqual((seen[0], seen[-1]), (10, m.MOST))   # a provider with room to spare: up to the most the fleet runs
        self.assertGreater(m.rows(), m.limit)

    def test_long_replies(self):
        m = self.pace()   # 12-14: at 10 calls only 7 replies came in 5 minutes; under 8 each window was thrown away, for good
        _, seen = self.run_for(m, 3, secs=430)
        self.assertGreater(seen[-1], 20)

    def test_stops_where_more_brings_nothing(self):
        m = self.pace()
        rate, seen = self.run_for(m, 8, takes=18)   # it works on 18 at once; more only wait there
        late = seen[len(seen) // 2:]
        self.assertTrue(15 < sum(late) / len(late) < 22 and max(late) < 30, (min(late), max(late)))
        self.assertGreater(rate, .85 * 18 * 3600 / 170)

    def test_hard_limit(self):
        m = self.pace()
        rate, seen = self.run_for(m, 8, refuses=14)
        late = seen[len(seen) // 4:]
        self.assertGreater(sum(late) / len(late), 13)   # it stays at the limit, and seldom tries one more
        self.assertLessEqual(max(late), 15)
        m = self.pace()
        rate, seen = self.run_for(m, 3, refuses=5)   # fewer than it starts with
        self.assertLessEqual(max(seen[len(seen) // 3:]), 6)
        self.assertGreaterEqual(min(seen), m.LOW)

    def test_errors_and_few_rows(self):
        m = self.pace()
        _, seen = self.run_for(m, 3, bad=.35)   # a provider with 502s isn't full: no rise, and never under the start
        self.assertEqual((min(seen), max(seen) <= 12), (10, True))
        m = self.pace()
        m.limit = 10
        _, seen = self.run_for(m, 2, want=6)   # too few rows to fill it says nothing about more
        self.assertEqual(set(seen), {10})

    def test_one_burst_is_one_cut(self):
        m = self.pace()
        m.active = 10
        with m.cv:
            for _ in range(4):
                m.record(1, status=429, retry_after=120)
                m.active -= 1
        self.assertEqual((m.limit, m.wall, m.rest), (8, 9, 120))
        self.now, m.active = 400, 8
        m.record(1, status=429)
        self.assertEqual(m.limit, 6)   # later, under the limit it had shown: a cut of its own
        m.wall, m.limit, m.active, self.now = 14, 15, 15, 3000
        m.record(1, status=429)
        self.assertEqual((m.limit, m.walled), (14, 3000 + 4 * m.WALL))   # one more was tried: only that one goes
        self.now = 600
        m.record(1, ok=True, tokens=5)
        self.assertEqual(m.burst, 0)

    def test_line_and_restart(self):
        m = provider.Pace(self.file)
        m.spacing, m.limit, order, waits = 0, 1, [], []
        go = threading.Event()

        def row(i):
            with m.call(lambda: waits.append(i)) as out:
                order.append(i)
                if i == 0:
                    go.wait(5)
                out.update(ok=True, tokens=1)
        ts = []
        for i in range(4):
            ts.append(threading.Thread(target=row, args=(i,), daemon=True))
            ts[-1].start()
            for _ in range(400):
                if len(order) + len(m.waiting) > i:
                    break
                harness.time.sleep(.005)
        go.set()
        for t in ts:
            t.join(10)
        self.assertEqual((order, waits, m.active, len(m.waiting)), ([0, 1, 2, 3], [1, 2, 3], 0, 0))   # in the order they came
        with self.assertRaises(ValueError):
            with m.call():
                raise ValueError   # not counted, and its place is free again
        self.assertEqual((m.active, len(m.events)), (0, 4))
        m.limit, m.saved = 17, float('-inf')
        m.save()
        self.assertEqual((self.pace().limit, self.pace().note), (17, 'as before the restart'))
        o = json.loads(Path(self.file).read_text())
        Path(self.file).write_text(json.dumps(dict(o, at=o['at'] - 13 * 3600)))
        self.assertEqual(self.pace().limit, 10)   # too long ago
        Path(self.file).write_text('{')
        self.assertEqual(self.pace().limit, 10)

    def test_ask_and_slots(self):
        """model_calls.ask() tells the Pace what came back, and the fleet takes as many rows as it says."""
        import io
        from lsc4fleet.core import common
        from lsc4fleet.batches import claiming
        m = provider.Pace(self.file)
        m.spacing = 0
        answers = [model_calls.urllib.error.HTTPError('u', 502, 'bad gateway', {}, io.BytesIO(b'')), None,
                   model_calls.urllib.error.HTTPError('u', 401, 'no', {}, io.BytesIO(b'{}'))]

        def urlopen(req, timeout):
            self.assertEqual(m.active, 1)
            if e := answers.pop(0):
                raise e
            return types.SimpleNamespace(headers={}, read=lambda: b'{"choices": [{"message": {"content": "hi"}}], "usage": {"completion_tokens": 7}}')
        w = dict(agent='a', connect='direct', api_model='m', key='k', url='http://127.0.0.1/x', max_tokens=5, adaptive=True)
        with patch.object(provider, 'pace', lambda b: m if b and b.get('adaptive') else None), patch.object(model_calls.urllib.request, 'urlopen', urlopen), \
                patch.object(harness.time, 'sleep', lambda s: self.assertEqual(m.active, 0)), patch.dict(harness.BACKENDS, {'a': w, 'b': dict(w, adaptive=False)}):
            self.assertEqual(model_calls.ask('a', [], [0, 0]), 'hi')
            self.assertEqual([(e[0], e[1], e[3]) for e in m.events], [(False, 502, 0), (True, 0, 7)])
            with self.assertRaisesRegex(RuntimeError, '401'):
                model_calls.ask('a', [], [0, 0])
            self.assertEqual((len(m.events), m.active), (2, 0))   # a refused key says nothing about how many calls it takes
            ag = types.SimpleNamespace(jobs=3, keys=['a', 'b'], count=1)
            m.limit = 16
            self.assertEqual([common.slots(ag, k) for k in ag.keys], [20, 3])
            self.assertEqual(claiming.claim_budget(ag)[1], 23)
        self.assertIsNone(provider.pace(dict(w, adaptive=False)))

    def test_agents(self):
        agent = dict(name='mk', preset='custom', connect='direct', base_url='https://x/v1')
        mk = lambda **k: real_workers(dict(config.DEFAULTS, agents=[dict(agent, **k)]))['mk']
        self.assertTrue(mk(adaptive=True)['adaptive'])
        self.assertFalse(mk()['adaptive'] or mk(adaptive=True, connect='claude-cli')['adaptive'])


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
