"""Offline regression tests. Run python -I test_harness.py. No real worker configuration or API."""
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config   # the real one: the harness's checks (paths, keys, flags) are config's; config.scratch() keeps this PC's own state out
import harness as h
import harness_feedback as hf


def as_text(build, d):
    """The harness compiles a model's text with compile_text, alone in a fresh folder as <ADDR>.cpp: hand build such a file."""
    def compile_text(wt, src, addr, sym, flags):
        p = Path(tempfile.mkdtemp(dir=d)) / (addr + '.cpp')
        p.write_text(src)
        return build(wt, str(p), sym, flags)
    return compile_text


class Tests(unittest.TestCase):
    def test_existing(self):
        h.selftest()

    def test_local_branches(self):
        for i, mine, game in [(0, '0xc', '0x82000008'), (3, '0xfffffffffffffff4', '0x82000004')]:
            lines = ['li r3, 1', 'mr r4, r3', 'li r4, 1', 'blr']
            rows = list(zip(lines, lines))
            rows[i] = 'bne cr6, '+mine, 'bne cr6, '+game
            out = listing(rows)
            self.assertEqual(h.aligned(out)[:2], (3, 4))
            self.assertIn('local branch', h.feedback(out))
            self.assertLess(h.rank(out), 1)
        out = listing([('bl 0', 'bl 0x82999999'), ('b 8', 'b 0x8200000c'),
                       ('li r3, 1', 'li r3, 2'), ('blr', 'blr')], {0, 1})
        self.assertEqual(h.aligned(out)[:2], (3, 4))
        self.assertNotIn('local branch', h.feedback(out))

    def test_shifted_block(self):
        out = listing([('bne cr6, 0xc', 'bne cr6, 0x82000008'), ('li r5, 1', 'li r3, 1'),
                       ('li r3, 1', 'blr'), ('blr', '')])
        self.assertEqual(h.aligned(out)[:2], (3, 4))
        self.assertNotIn('local branch', h.feedback(out))

    def test_register_feedback(self):
        out = listing([('lwz r11, 4(r3)', 'lwz r10, 4(r3)'), ('slwi r10, r4, 2', 'slwi r11, r4, 2'),
                       ('lwzx r3, r10, r11', 'lwzx r3, r10, r11')] + [('blr', 'blr')]*5)
        note = h.feedback(out)
        for text in ('exchanged temporaries', 'def +0x0', 'use +0x8', 'r10', 'r11'):
            self.assertIn(text, note)
        out = listing([('lwz r11, 4(r3)',)*2, ('slwi r10, r4, 2',)*2,
                       ('lwzx r3, r10, r11', 'lwzx r3, r11, r10'), ('blr',)*2])
        self.assertIn('reversed inputs', h.feedback(out))
        out = listing([('li r5, 32', 'mr r3, r4'), ('mr r3, r4', 'li r5, 32')] + [('blr',)*2]*6)
        self.assertIn('Moved instruction, yours +0x0 | game +0x4', h.feedback(out))
        self.assertIn('By position', h.feedback(out))

    def test_image(self):
        buf = io.BytesIO(bytes(16) + bytes.fromhex('3f8000004008000000000000'))
        words = ['82000000  3d608200  lis r11, -0x7e00', '82000004  c00b0010  lfs f0, 16(r11)',
                 '82000008  c80b0014  lfd f0, 20(r11)', '8200000C  81630004  lwz r11,4(r3)',
                 '82000010  c00b0010  lfs f0, 16(r11)', '82000014  4bfffff1  bl 0x82000004']
        calls, notes = hf.image_notes(words, buf)
        self.assertEqual(calls, ['82000004'])
        self.assertEqual(notes, ['82000004 loads 82000010 bits 0x3f800000 = 1',
                                 '82000008 loads 82000014 bits 0x4008000000000000 = 3'])
        self.assertEqual(hf.image_notes(words, None), (calls, []))

    def test_examples(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d, 'src')
            src.mkdir()
            matched = {'82000004':'/O2', '82000008':'/O2', '82000120':'/O2', '82000200':'/O2'}
            for key in matched:
                code = '// line\n'*50 + 'void Sub_%s(int id) {\n' % key + '    // pad\n'*40
                if key == '82000120':
                    code += '    Sub_82000200(id);\n'
                (src/(key+'.cpp')).write_text(code+'}\n')
            text = hf.examples(d, matched, '82000000', ['82000200'], [], None)
            self.assertIn('direct callee', text)
            self.assertIn('void Sub_82000200(int id)', text)
            self.assertIn('Sub_82000200(id);', text)
            self.assertEqual(text.count('--- src/'), 2)

    def run_row(self, d, row, reply, build, rounds=4, passes=2):
        cfg = types.SimpleNamespace(worker='w', issue='105', wt='', seed=True, rounds=rounds, passes=passes)
        Path(d, 'w/harness').mkdir(parents=True, exist_ok=True)
        with patch.multiple(h, TOOLS=d, MAPLE=d, packet=lambda *a:'game words', ask=reply, compile_text=as_text(build, d)):
            return h.work_row(cfg, '', {}, row)

    def test_seeds_cache_and_reset(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, '82A00004-codex-tricks.cpp').write_text('int saved;')
            builds, prompts = [], []
            def build(wt, path, sym, flag):
                builds.append((Path(path).read_text().strip(), flag))
                self.assertEqual(Path(path).name, '82A00004.cpp')
                return listing([('li r3, 1', 'li r3, 2'), ('blr', 'blr')])
            def reply(w, messages, usage):
                prompts.append(messages[-1]['content'])
                return response('82A00004', 'int saved;' if len(prompts) % 2 else 'int fresh;')
            r = self.run_row(d, ['-', '82A00004', 156, ''], reply, build)
            self.assertEqual((len(builds), r['seed_probes'], r['runs']), (4, 2, 2))
            self.assertEqual(len(set(builds)), 4)
            self.assertEqual(r['src'], 'int saved;')
            self.assertIn('int saved;', prompts[0])
            self.assertIn('Reconstruct', prompts[4])
            self.assertNotIn('cpp\nint saved;', prompts[4])
            self.assertIn('int saved;', prompts[5])
            self.assertIn('listing IDs', prompts[4])
            self.assertEqual(r['seed_resets'], 1)

    def test_reserve_and_history(self):
        with tempfile.TemporaryDirectory() as d:
            prompts = []
            def reply(w, msgs, usage):
                prompts.append(msgs[-1]['content'])
                return response('82000004', 'int x%d;' % len(prompts))
            def build(*args):
                return listing([('li r5, 32', 'li r5, 1')] + [('blr', 'blr')]*4)
            r = self.run_row(d, ['-', '82000004', 156, ''], reply, build, 8, 1)
            self.assertEqual((r['runs'], r['rounds']), (8, 8))
            self.assertEqual(sum('Flat near match' in x for x in prompts), 2)
            self.assertIn('byte array', prompts[-2])
            self.assertIn('typed pointer', prompts[-1])
            self.assertIn('Base rounds left 1, base compiles left 5', prompts[-1])
            self.assertIn('same listing x3', prompts[3])

    def test_automatic_second_flag(self):
        with tempfile.TemporaryDirectory() as d:
            def build(wt, path, sym, flag):
                return listing([('li r3, 1', 'li r3, 2'), ('blr', 'blr' if flag == '/O1' else 'blrl')])
            r = self.run_row(d, ['-', '82A00004', 156, ''],
                             lambda *args: response('82A00004', 'int f();'), build)
            self.assertEqual((r['flags'], r['runs']), ('/O1', 2))

    def test_seed_exact_shortcut(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, '82000004-codex-tricks.cpp').write_text('int f();')
            r = self.run_row(d, ['-', '82000004', 156, ''], lambda *a: self.fail('model called'),
                             lambda *a: exact_run('x: 1/1 equal, mine 1, theirs 1 -> EXACT'))
            self.assertEqual((r['seed_probes'], r['runs'], r['exact']), (1, 0, True))

    def test_clobbered_input(self):
        code = ['lwz r11, 4(r3)', 'slwi r10, r4, 2', 'lwzx r11, r11, r10']
        self.assertIn('def +0x0 lwz', hf.context(code, 2, 'r11', True))

    def test_close_second_pass(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, '82000004-codex-tricks.cpp').write_text('int saved;')
            prompts = []
            def reply(w, msgs, usage):
                prompts.append(msgs[-1]['content'])
                return response('82000004', 'int fresh;')
            def build(*args):
                return listing([('li r3, 0', 'li r3, 1')] + [('blr',)*2]*3)
            r = self.run_row(d, ['-', '82000004', 156, ''], reply, build, 1, 2)
            self.assertIn('int saved;', prompts[-1])
            self.assertFalse(r['seed_eligible'])
            self.assertEqual(r['runs'], 1)

    def test_two_flags_count_separately(self):
        with tempfile.TemporaryDirectory() as d:
            def build(*args):
                return listing([('li r3, 0', 'li r3, 1'), ('blr', 'blr')])
            seen = {}
            a = types.SimpleNamespace(wt='', worker='w')
            with patch.multiple(h, ask=lambda *a:response('82A00004', 'int f();'),
                                compile_text=as_text(build, d), log_event=lambda *a, **kw:None):
                best = (-1.0, None, None, None, '')
                for rnd, want in [(1, 2), (2, 0)]:
                    best, _, used, _ = h.one_round(a, d, '82A00004', [], [0, 0], best, rnd, 2, seen)
                    self.assertEqual(used, want)
                    self.assertEqual(len(seen['hist']), 2)

    def test_conditional_hints(self):
        load = [('lwz r3, 0(r11)', 'lfs f9, 0x20(r11)'), ('lfs f9, 0x20(r11)', 'lwz r3, 0(r11)')]
        tape = listing(load + [('blr',)*2]*8)
        self.assertNotIn('literal', h.feedback(tape))
        self.assertNotIn('literal', h.feedback(tape, '82000008 loads 82001234 bits 0x3f800000 = 1'))
        self.assertIn('verified literal', h.feedback(tape, '82000000 loads 82001234 bits 0x3f800000 = 1'))
        arg = listing([('mr r31, r3', 'mr r29, r3')] + [('blr',)*2]*5)
        self.assertNotIn('shown callee', h.feedback(arg))
        self.assertIn('shown callee', h.feedback(arg, '--- src/8236BCF0.cpp (matched, /O2, direct callee) ---'))
        self.assertNotIn('. Try:', h.feedback(arg, repeated=True))
        self.assertIn('register choice', h.feedback(arg, repeated=True))

    def test_exchange_must_be_definition(self):
        arg = listing([('lwz r10, 0(r3)', 'lwz r9, 0(r3)'), ('stw r9, 0(r5)', 'stw r10, 4(r5)')]
                      + [('blr',)*2]*5)
        self.assertNotIn('exchanged temporaries', h.feedback(arg))

    def test_compact_packet(self):
        a = 'game\nImage reads\nMatched examples:'
        callee = '\n--- src/8236BCF0.cpp (matched, /O2, direct callee) ---\nvoid f();'
        shared = '\n--- src/8236BCF1.cpp (matched, /O2, shared call) ---\nvoid g();'
        near = '\n--- src/8236BCF2.cpp (matched, /O2, nearby) ---\nvoid h();'
        end = '\nName the function Sub_12345678'
        self.assertEqual(hf.compact_retry(a+callee+near+end), a+callee+end)
        self.assertEqual(hf.compact_retry(a+callee+shared+end), a+callee+shared+end)
        self.assertEqual(hf.compact_retry(a+near+end), 'game\nImage reads'+end)
        self.assertEqual(hf.compact_retry('game'), 'game')
        self.assertEqual({hf.compact_arm(str(i), '5-2') for i in range(20)}, {True, False})
        self.assertEqual(hf.edit('// old\nint i;', '// new\n int j;'), '-int i; +int j;')

    def test_pivot_names_best_after_regression(self):
        with tempfile.TemporaryDirectory() as d:
            prompts = []
            def reply(w, msgs, usage):
                prompts.append(msgs[-1]['content'])
                return response('82000004', 'int x%d;' % len(prompts))
            def build(*args):
                changed = 1 if len(prompts) == 1 else 4
                return listing([('li r3, 1', 'li r3, 2')]*changed + [('blr',)*2]*(5-changed))
            self.run_row(d, ['-', '82000004', 156, ''], reply, build, 8, 1)
            self.assertIn('Return to the 4/5 best', prompts[-2])
            self.assertIn('Flat near match', prompts[-2])

    def test_reply_accounting(self):
        with tempfile.TemporaryDirectory() as d:
            def reply(w, msgs, usage):
                usage[0] += 101
                return response('82000004', 'int x;')
            r = self.run_row(d, ['-', '82000004', 156, ''], reply,
                             lambda *a:listing([('li r3, 1', 'li r3, 2'), ('blr', 'blr')]), 2)
            self.assertEqual((r['replies'], r['rounds'], r['pass_replies']), (4, 2, [2, 2]))
            self.assertFalse(r['compact_trial'])
            events = [h.json.loads(t) for t in Path(d,'w/harness/events.jsonl').read_text().splitlines()]
            es = [e for e in events if e['what'] in ('repeat', 'compile')]
            self.assertEqual([e['pass_no'] for e in es], [1, 1, 2, 2])
            self.assertEqual([e['builds'] for e in es], [1, 0, 0, 0])
            self.assertTrue(es[0]['listing_id'])
            self.assertTrue(all(e['input_tokens']==101 and e['listing_id']==es[0]['listing_id'] for e in es))

    def test_flat_trial(self):
        for improve,arm,want in [(False,True,6),(True,True,8),(False,False,8)]:
            with tempfile.TemporaryDirectory() as d, patch.object(hf, 'compact_arm', return_value=arm):
                Path(d,'flat-ab.enabled').touch()
                Path(d,'82000004-codex-tricks.cpp').write_text('int seed;')
                calls=[]
                def reply(w, msgs, usage):
                    calls.append(1)
                    return response('82000004','int x%d;' % len(calls))
                def build(*args):
                    m=1 if improve and len(calls)>=9 else 2
                    return listing([('li r3, 1','li r3, 2')]*m + [('blr',)*2]*(10-m))
                r=self.run_row(d,['-','82000004',156,''],reply,build,8,2)
                self.assertEqual(r['pass_replies'],[8,want])
                self.assertEqual(r['flat_stopped'], want==6)
                self.assertEqual(r['flat_arm'],arm)
                self.assertFalse(r['compact_trial'])

    def test_experiment(self):
        args = [('82%06X' % k, 180, .67, True) for k in range(64)]
        a = [hf.experiment(*x) for x in args]
        self.assertEqual(a, [hf.experiment(*x) for x in args])
        self.assertEqual({arm for _, arm in a}, {'adaptive', 'always-seed'})


def response(addr, src):
    return '```'+'cpp\n'+src+'\n'+'```'+'\nsymbol: Sub_'+addr+'\nflags: /O2'


def exact_run(text):
    out = h.Run(text)
    out.verdict = (1, 1, True)   # match.py said EXACT (its exit code): score() reads only this
    return out


def listing(pairs, relocated=()):
    rows = ['%s %08x  %-36s | %s' % ('  ' if u == v or i in relocated else '**', 0x82000000+4*i, u, v)
            for i, (u, v) in enumerate(pairs)]
    a, b = (sum(bool(p[k]) for p in pairs) for k in (0, 1))
    eq = sum(l.startswith('  ') for l in rows)
    out = h.Run('\n'.join(rows+['x: %d/%d equal, mine %d, theirs %d -> NOT EXACT' % (eq, max(a,b), a,b)]))
    out.verdict = (eq, max(a, b), False)   # as match.py's run: score() reads only this, never the text
    return out


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
