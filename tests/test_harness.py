"""Offline regression tests. Run python -I tests/test_harness.py. No real worker configuration or API."""
import io
import sys
import tempfile
import types
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
# the real one: the harness's checks (paths, keys, flags) are config's; config.scratch() keeps this PC's own state out
from lsc4fleet.core import config
from lsc4fleet.matching import compile_compare, model_calls, harness
from lsc4fleet.matching import harness_feedback
from tests import harnessparts


def as_text(build, d):
    """The harness compiles a model's text with compile_text, alone in a fresh folder as <ADDR>.cpp: hand build such a file."""
    def compile_text(wt, src, addr, sym, flags):
        p = Path(tempfile.mkdtemp(dir=d)) / (addr + '.cpp')
        p.write_text(src)
        return build(wt, str(p), sym, flags)
    return compile_text


class Tests(unittest.TestCase):
    def test_local_branches(self):
        for i, mine, game in [(0, '0xc', '0x82000008'), (3, '0xfffffffffffffff4', '0x82000004')]:
            lines = ['li r3, 1', 'mr r4, r3', 'li r4, 1', 'blr']
            rows = list(zip(lines, lines))
            rows[i] = 'bne cr6, '+mine, 'bne cr6, '+game
            out = listing(rows)
            self.assertEqual(compile_compare.aligned(out)[:2], (3, 4))
            self.assertIn('local branch', compile_compare.feedback(out))
            self.assertLess(compile_compare.rank(out), 1)
        out = listing([('bl 0', 'bl 0x82999999'), ('b 8', 'b 0x8200000c'),
                       ('li r3, 1', 'li r3, 2'), ('blr', 'blr')], {0, 1})
        self.assertEqual(compile_compare.aligned(out)[:2], (3, 4))
        self.assertNotIn('local branch', compile_compare.feedback(out))

    def test_shifted_block(self):
        out = listing([('bne cr6, 0xc', 'bne cr6, 0x82000008'), ('li r5, 1', 'li r3, 1'),
                       ('li r3, 1', 'blr'), ('blr', '')])
        self.assertEqual(compile_compare.aligned(out)[:2], (3, 4))
        self.assertNotIn('local branch', compile_compare.feedback(out))

    def test_register_feedback(self):
        out = listing([('lwz r11, 4(r3)', 'lwz r10, 4(r3)'), ('slwi r10, r4, 2', 'slwi r11, r4, 2'),
                       ('lwzx r3, r10, r11', 'lwzx r3, r10, r11')] + [('blr', 'blr')]*5)
        note = compile_compare.feedback(out)
        for text in ('exchanged temporaries', 'def +0x0', 'use +0x8', 'r10', 'r11'):
            self.assertIn(text, note)
        out = listing([('lwz r11, 4(r3)',)*2, ('slwi r10, r4, 2',)*2,
                       ('lwzx r3, r10, r11', 'lwzx r3, r11, r10'), ('blr',)*2])
        self.assertIn('reversed inputs', compile_compare.feedback(out))
        out = listing([('li r5, 32', 'mr r3, r4'), ('mr r3, r4', 'li r5, 32')] + [('blr',)*2]*6)
        self.assertIn('Moved instruction, yours +0x0 | game +0x4', compile_compare.feedback(out))
        self.assertIn('By position', compile_compare.feedback(out))

    def test_history_fixes(self):
        # a decorated name is a symbol (a vcall thunk ??_9C, a scalar deleting destructor ??_GC): match.py looks it up as given
        for line, sym in (('symbol: ??_9C', '??_9C'), ('symbol: `??_9C@@$BIM@AA`', '??_9C@@$BIM@AA'), ('symbol: ??_GFoo@@UAAPAXI@Z', '??_GFoo@@UAAPAXI@Z'),
                          ('symbol: Sub_82A75784', 'Sub_82A75784'), ('symbol: C::~C', 'C::~C'), ('symbol: -x', None)):
            self.assertEqual(harness.parse_reply('```cpp\nint x;\n```\n' + line + '\nflags: /O2')[1], sym, line)
        # a VMX128 word match.py prints as .long is told as its instruction, by the batch's pinned decoder
        out = listing([('.long 0x100058c3', 'vor v0, v13, v13'), ('blr', 'blr')])
        self.assertIn('`.long 0x100058c3`', compile_compare.feedback(out))   # no row pin: as it was
        with patch.dict(compile_compare.VMX, {'a' * 40: lambda w: 'lvx128 v0, r0, r11' if w == 0x100058c3 else None}):
            model_calls.CALLER.pin = 'a' * 40
            try:
                note = compile_compare.feedback(out)
            finally:
                model_calls.CALLER.pin = None
        self.assertIn('`lvx128 v0, r0, r11`', note); self.assertNotIn('.long', note)
        with patch.dict(compile_compare.VMX, {'b' * 40: None}):   # a decoder that can't be read changes nothing
            model_calls.CALLER.pin = 'b' * 40
            try:
                self.assertIn('.long 0x100058c3', compile_compare.feedback(out))
            finally:
                model_calls.CALLER.pin = None
        # one that capstone reads as a later PowerPC instruction is told as its VMX128 one too, in the listing only
        words = {0x100000c7: 'lvx128 v32, r0, r0', 0x10000030: 'vsldoi128 v0, v32, v0, 0',
                 0x10001507: 'stvlx128 v32, r0, r0'}
        out = listing([('vcmpequd v0, v0, v0', 'vcmpequd v0, v0, v0'), ('maddhd r0, r0, r0, r0', 'vor v0, v13, v13'),
                       ('vcmpnezb. v0, v0, v2', 'vcmpnezb. v0, v0, v2'), ('blr', 'blr')])
        with patch.dict(compile_compare.VMX, {'c' * 40: words.get}):
            model_calls.CALLER.pin = 'c' * 40
            try:
                text = str(compile_compare.decoded(out))
                note = compile_compare.feedback(out)
            finally:
                model_calls.CALLER.pin = None
        self.assertEqual(text.count('lvx128 v32, r0, r0'), 2)
        self.assertIn('stvlx128 v32, r0, r0', text)
        self.assertIn('`vsldoi128 v0, v32, v0, 0`', note)
        self.assertNotIn('vcmpequd', text); self.assertNotIn('maddhd', note); self.assertNotIn('vcmpnezb', text)
        self.assertIn('vcmpequd v0, v0, v0', str(compile_compare.decoded(out)))   # no row pin: as it was
        # an instruction in both listings, far apart, is named once as moved
        rows = [('li r3, 1',)*2, ('mr r30, r28', 'lwz r4, 0(r3)'), ('lwz r4, 0(r3)', 'li r5, 2'), ('li r5, 2', 'li r6, 3'),
                ('li r6, 3', 'mr r30, r28'), ('blr',)*2]
        note = compile_compare.feedback(listing(rows))
        self.assertIn("Moved: `mr r30, r28` is at +0x4 in yours and +0x10 in the game's", note)
        self.assertEqual(harness_feedback.moved(['+0x4: extra in yours: `a`', "+0x8: missing from yours (the game has): `a`"], 'Moved instruction, yours +0x4 | game +0x8'), [])
        # one register choice seen at every use is one line; a line with anything else different stays as it is (#28)
        use = lambda k, a, b: "+0x%X: yours `%s` | the game's `%s`" % (k, a, b)
        diff = [use(0x1C, 'lwz r28, 0x48(r31)', 'lwz r26, 0x48(r31)'),
                use(0x20, 'lhz r10, 0x2e(r28)', 'lhz r10, 0x2e(r26)'),
                use(0x40, 'mr r3, r28', 'mr r3, r26'), use(0x60, 'addi r29, r31, 1', 'lfs f0, 0xa34(r28)'),
                use(0x64, 'mr r4, r30', 'mr r4, r27'), use(0x68, 'lwz r28, 0(r3)', 'lwz r26, 4(r3)')]
        regs, rest = harness_feedback.renamed(diff)
        self.assertEqual(len(regs), 1); self.assertIn("your r28 is the game's r26 on 3 lines", regs[0])
        self.assertIn('(+0x1C, +0x20, +0x40)', regs[0])
        self.assertEqual(rest, diff[3:])   # (r30 | r27 only once; +0x68 also differs in its offset)
        self.assertEqual(harness_feedback.renamed(diff[:2]), ([], diff[:2]))   # under 3: shown as they are
        # an instruction extra and missing at the same offset is where the game has it: not shown, nor named as moved
        pair = ['+0x4C: missing from yours (the game has): `lis r28, -0x7e00`',
                '+0x50: missing from yours (the game has): `addi r11, r11, 0x30`',
                '+0x50: extra in yours: `addi r11, r11, 0x30`', '+0x74: extra in yours: `lis r11, 0`']
        self.assertEqual(harness_feedback.in_place(pair), [pair[0], pair[3]])
        many = [use(4 * k, 'mr r3, r28', 'mr r3, r26') for k in range(50)]
        rows = [('mr r3, r28', 'mr r3, r26')] * 50 + [('li r4, 1', 'li r4, 2'), ('blr',) * 2]
        note = compile_compare.feedback(listing(rows))
        self.assertIn("Register: your r28 is the game's r26 on 50 lines", note)
        self.assertIn("+0xC8: yours `li r4, 1` | the game's `li r4, 2`", note); self.assertNotIn('more not shown', note)
        self.assertEqual(len(harness_feedback.renamed(many)[1]), 0)
        # the team's match.py refuses any #pragma and a decompiler's names: the model is told so up front (#24)
        self.assertIn('No #pragma of any kind', harness.RULES); self.assertIn('param_1', harness.RULES)
        self.assertIn('A `Register:` line stands for every line', harness.RULES)
        # the inside of another function: it reads a saved register first, or pops a frame it never pushed
        words = lambda *ins: '\n'.join('%08X  00000000  %-34s ' % (0x82000000 + 4 * k, t) for k, t in enumerate(ins))
        self.assertIn('reads r30', harness_feedback.inside(words('lwz r11, 0x2c(r30)', 'li r29, 0', 'blr')))
        self.assertIn('pops a stack frame', harness_feedback.inside(words('li r3, 0', 'addi r1, r1, 0xa0', 'b 0x829ff808')))
        self.assertIn('reads r30', harness_feedback.inside(words('mr r3, r30', 'bl 0x8248a368', 'addi r1, r31, 0x140')))
        self.assertIn('pops a stack frame', harness_feedback.inside(words('lwz r1, 0(r1)', 'lwz r12, -8(r1)', 'mtlr r12', 'blr')))
        # SEH funclet cl places after its parent: cl hands the funclet the parent's frame in r12 and rebuilds r31 from it;
        # starting the function without r12 set catches it (82A04D18's __except filter: std r31; addi r31, r12, -0x60; ...).
        self.assertIn('reads r12', harness_feedback.inside(words('std r31, -8(r1)', 'addi r31, r12, -0x60', 'lbz r11, 0x7f(r31)', 'cntlzw r11, r11', 'blr')))
        # switch case body cl places after the jump table: parent threads `this` to the case through r11 (parent's first
        # instruction `mr r11, r3`), case body's first instruction `mr r3, r11` (8260CF24, 8260CF34: cases of 8260CEE0).
        self.assertIn('reads r11', harness_feedback.inside(words('mr r3, r11', 'b 0x8260ca48')))
        self.assertIn('no PowerPC instruction', harness_feedback.cannot_match('82A75784  01010088  .long 0x01010088 \n82A75788  02010088  .long 0x02010088 '))
        self.assertEqual(harness_feedback.odd_word('82000000  4e800020  blr \n82000004  00000000  .long 0x00000000 \n82000008  01010088  .long 0x01010088 '), '')
        for whole in (words('mflr r12', 'std r30, -0x18(r1)', 'stw r31, -0x14(r1)', 'stwu r1, -0x80(r1)', 'mr r31, r3', 'lwz r3, 4(r31)',
                            'addi r1, r1, 0x80', 'blr'),
                      words('lwz r11, 0(r3)', 'lwz r11, 0x88(r11)', 'mtctr r11', 'bctr'),
                      words('cmpwi cr6, r3, 0', 'beqlr cr6', 'lwz r3, 0(r13)', 'blr'),
                      words('b 0x82000040', 'lwz r3, 0(r31)')):
            self.assertEqual(harness_feedback.inside(whole), '', whole)

    def test_misread_table_gives_capstones_words_back(self):
        # each MISREAD mnemonic with random registers: capstone prints that mnemonic, and its text gives the word back
        import random, struct
        capstone = __import__('capstone')
        md = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_BIG_ENDIAN | capstone.CS_MODE_64)
        rng = random.Random(1)
        for mnemonic, (fixed, n) in compile_compare.MISREAD.items():
            for _ in range(200):
                w = fixed | sum(rng.getrandbits(5) << s for s in compile_compare.SHIFTS[n])
                ins = list(md.disasm(struct.pack('>I', w), 0))
                self.assertEqual(ins[0].mnemonic if ins else None, mnemonic, hex(w))
                m = compile_compare.MISREAD_TEXT.fullmatch('%s %s' % (ins[0].mnemonic, ins[0].op_str))
                self.assertEqual(compile_compare.misread(m), w, hex(w))

    def test_image(self):
        buf = io.BytesIO(bytes(16) + bytes.fromhex('3f8000004008000000000000'))
        words = ['82000000  3d608200  lis r11, -0x7e00', '82000004  c00b0010  lfs f0, 16(r11)',
                 '82000008  c80b0014  lfd f0, 20(r11)', '8200000C  81630004  lwz r11,4(r3)',
                 '82000010  c00b0010  lfs f0, 16(r11)', '82000014  4bfffff1  bl 0x82000004']
        calls, notes = harness_feedback.image_notes(words, buf)
        self.assertEqual(calls, ['82000004'])
        self.assertEqual(notes, ['82000004 loads 82000010 bits 0x3f800000 = 1',
                                 '82000008 loads 82000014 bits 0x4008000000000000 = 3'])
        self.assertEqual(harness_feedback.image_notes(words, None), (calls, []))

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
            text = harness_feedback.examples(d, matched, '82000000', ['82000200'], [], None)
            self.assertIn('direct callee', text)
            self.assertIn('void Sub_82000200(int id)', text)
            self.assertIn('Sub_82000200(id);', text)
            self.assertEqual(text.count('--- src/'), 2)

    def run_row(self, d, row, reply, build, rounds=4, passes=2):
        cfg = types.SimpleNamespace(worker='w', issue='105', wt='', seed=True, rounds=rounds, passes=passes)
        Path(d, 'w/harness').mkdir(parents=True, exist_ok=True)
        with harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a:'game words', ask=reply, compile_text=as_text(build, d)):
            return harness.work_row(cfg, '', {}, row)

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

    def test_local_miss_preserves_symbol_and_notes_only_for_same_source(self):
        from lsc4fleet.matching import seeds
        with tempfile.TemporaryDirectory() as root, patch.object(harness, 'STATE_DIR', root), patch.object(harness, 'MAPLE', root):
            d = Path(root, 'w', 'harness')
            d.mkdir(parents=True)
            p = d / '82000004.cpp'
            p.write_text('int mine() { return 0; }')
            seeds.save_miss(d, dict(addr='82000004', exact=False, src=p.read_text(), sym='mine', flags='/O1', tried=['use a short']))
            with patch.object(compile_compare, 'compile_text', return_value='') as build:
                seen = {}
                seeds.seed(types.SimpleNamespace(wt=''), '82000004', seen)
                self.assertEqual(build.call_args_list[0].args[-2:], ('mine', '/O1'))
                self.assertIn('use a short', seen['attempts'])
                p.write_text('int other;')
                build.reset_mock()
                seeds.seed(types.SimpleNamespace(wt=''), '82000004', seen)
                self.assertEqual(build.call_args_list[0].args[-2:], ('Sub_82000004', '/O2'))
                self.assertFalse(seen['attempts'])

    def test_seed_exact_shortcut(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, '82000004-codex-tricks.cpp').write_text('int f();')
            r = self.run_row(d, ['-', '82000004', 156, ''], lambda *a: self.fail('model called'),
                             lambda *a: exact_run('x: 1/1 equal, mine 1, theirs 1 -> EXACT'))
            self.assertEqual((r['seed_probes'], r['runs'], r['exact']), (1, 0, True))

    def test_inside_another_function(self):   # its own loop: no model call for a row no compile can match
        tail = "82000004  38600000  li r3, 0                           \n82000008  382100a0  addi r1, r1, 0xa0   \n8200000C  4bfffff8  b 0x829ff808  ?"
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'w/harness').mkdir(parents=True)
            cfg = types.SimpleNamespace(worker='w', issue='105', wt='', seed=True, rounds=4, passes=2)
            with harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a: 'game words\n' + tail, ask=lambda *a: self.fail('model called'),
                                compile_text=as_text(lambda *a: listing([('li r3, 1', 'li r3, 2')]), d)):
                r = harness.work_row(cfg, '', {}, ['-', '82000004', 64, ''])
        self.assertEqual((r['exact'], r['runs'], r['replies']), (False, 0, 0))
        self.assertIn('pops a stack frame', r['skipped'])
        self.assertIn('pops a stack frame', harness_feedback.cannot_match(tail))

    def test_clobbered_input(self):
        code = ['lwz r11, 4(r3)', 'slwi r10, r4, 2', 'lwzx r11, r11, r10']
        self.assertIn('def +0x0 lwz', harness_feedback.context(code, 2, 'r11', True))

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
            with harnessparts.patch(ask=lambda *a:response('82A00004', 'int f();'),
                                compile_text=as_text(build, d), log_event=lambda *a, **kw:None):
                best = (-1.0, None, None, None, '')
                for rnd, want in [(1, 2), (2, 0)]:
                    best, _, used, _ = harness.one_round(a, d, '82A00004', [], [0, 0], best, rnd, 2, seen)
                    self.assertEqual(used, want)
                    self.assertEqual(len(seen['hist']), 2)

    def test_conditional_hints(self):
        load = [('lwz r3, 0(r11)', 'lfs f9, 0x20(r11)'), ('lfs f9, 0x20(r11)', 'lwz r3, 0(r11)')]
        tape = listing(load + [('blr',)*2]*8)
        self.assertNotIn('literal', compile_compare.feedback(tape))
        self.assertNotIn('literal', compile_compare.feedback(tape, '82000008 loads 82001234 bits 0x3f800000 = 1'))
        self.assertIn('verified literal', compile_compare.feedback(tape, '82000000 loads 82001234 bits 0x3f800000 = 1'))
        arg = listing([('mr r31, r3', 'mr r29, r3')] + [('blr',)*2]*5)
        self.assertNotIn('shown callee', compile_compare.feedback(arg))
        self.assertIn('shown callee', compile_compare.feedback(arg, '--- src/8236BCF0.cpp (matched, /O2, direct callee) ---'))
        self.assertNotIn('. Try:', compile_compare.feedback(arg, repeated=True))
        self.assertIn('register choice', compile_compare.feedback(arg, repeated=True))

    def test_exchange_must_be_definition(self):
        arg = listing([('lwz r10, 0(r3)', 'lwz r9, 0(r3)'), ('stw r9, 0(r5)', 'stw r10, 4(r5)')]
                      + [('blr',)*2]*5)
        self.assertNotIn('exchanged temporaries', compile_compare.feedback(arg))

    def test_compact_packet(self):
        a = 'game\nImage reads\nMatched examples:'
        callee = '\n--- src/8236BCF0.cpp (matched, /O2, direct callee) ---\nvoid f();'
        shared = '\n--- src/8236BCF1.cpp (matched, /O2, shared call) ---\nvoid g();'
        near = '\n--- src/8236BCF2.cpp (matched, /O2, nearby) ---\nvoid h();'
        end = '\nName the function Sub_12345678'
        self.assertEqual(harness_feedback.compact_retry(a+callee+near+end), a+callee+end)
        self.assertEqual(harness_feedback.compact_retry(a+callee+shared+end), a+callee+shared+end)
        self.assertEqual(harness_feedback.compact_retry(a+near+end), 'game\nImage reads'+end)
        self.assertEqual(harness_feedback.compact_retry('game'), 'game')
        self.assertEqual({harness_feedback.compact_arm(str(i), '5-2') for i in range(20)}, {True, False})
        self.assertEqual(harness_feedback.edit('// old\nint i;', '// new\n int j;'), '-int i; +int j;')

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
            events = [harness.json.loads(t) for t in Path(d,'w/harness/events.jsonl').read_text().splitlines()]
            es = [e for e in events if e['what'] in ('repeat', 'compile')]
            self.assertEqual([e['pass_no'] for e in es], [1, 1, 2, 2])
            self.assertEqual([e['builds'] for e in es], [1, 0, 0, 0])
            self.assertTrue(es[0]['listing_id'])
            self.assertTrue(all(e['input_tokens']==101 and e['listing_id']==es[0]['listing_id'] for e in es))

    def test_flat_trial(self):
        for improve,arm,want in [(False,True,6),(True,True,8),(False,False,8)]:
            with tempfile.TemporaryDirectory() as d, patch.object(harness_feedback, 'compact_arm', return_value=arm):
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

    def test_frontier_feedback_and_examples(self):
        out = listing([('li r3, %d' % i, 'li r4, %d' % (i+1)) for i in range(115)])
        standard = compile_compare.feedback(out)
        frontier = compile_compare.feedback(out, frontier=True)
        self.assertNotIn('li r3, 114', standard)
        self.assertIn('li r3, 114', frontier)
        self.assertIn('19 more not shown', frontier)
        self.assertIn('** marks a mismatch', frontier)
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'src').mkdir()
            matches = {'820000%02X' % k: '/O2' for k in range(4, 44, 4)}
            for a in matches:
                Path(d, 'src', a+'.cpp').write_text('void Sub_%s(); // Sub_82000004' % a + 'a'*5000)
            text = harness_feedback.examples(d, matches, '82000000', list(matches), [], None, True)
            self.assertEqual(text.count('direct callee'), 4)
            self.assertIn('shared call', text)
            self.assertLessEqual(len(text), 20000)

    def test_both_loops_receive_the_verified_miss_and_notes(self):
        from lsc4fleet.matching import seeds, tricks
        addr = '82000004'
        shared = ('int backup;', 'backup', '/O2', ['shared idea', 'shared idea'])
        prior = dict(addr=addr, src='int handoff;', sym='Special::f', flags='/O1', tried=['earlier idea'])
        for loop, profile in product(('', 'search'), ('auto', 'standard', 'standard-rust', 'frontier', 'frontier-rust')):
            with self.subTest(loop=loop, profile=profile), tempfile.TemporaryDirectory() as d:
                Path(d, 'w/harness').mkdir(parents=True)
                Path(d, 'w/harness', addr+'.cpp').write_text(prior['src'])
                args = types.SimpleNamespace(worker='w', issue='1', wt='', seed=True, rounds=1, passes=1, prior=prior)
                prompts, probes = [], []
                def ask(worker, messages, usage):
                    prompts.append(messages[-1]['content'])
                    return response(addr, 'int fresh;')
                def build(wt, src, a, sym, flags):
                    probes.append((sym, flags))
                    good = sym == prior['sym'] and flags == '/O1'
                    return listing([('li r3, 1','li r3, 2')] + [('blr','blr')]*(4 if good else 1))
                info = dict(loop=loop, api_model='claude-fable-5-2', harness_profile=profile)
                with harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a: 'listing', ask=ask, compile_text=build,
                                        BACKENDS={'w': info}), \
                     patch.object(harness.rust_context, 'note', return_value='\nRust hint') as rust, \
                     patch.object(seeds, 'near_shared', return_value=shared) as read, \
                     patch.object(tricks, 'note', return_value=('related fix', ['82000088'])):
                    r = harness.work(args, '', {}, ['-', addr, 64, ''])
                read.assert_called_once()
                self.assertEqual(probes[0], ('Special::f', '/O1'))
                expected = 'standard' if profile == 'auto' else profile
                self.assertEqual((r['seed_probes'], r['runs'], r['harness_profile']), (4, 1, expected))
                self.assertEqual('Rust hint' in prompts[0], profile.endswith('-rust'))
                self.assertEqual(rust.call_count, int(profile.endswith('-rust')))
                self.assertEqual(r['rust_chars'], len('\nRust hint') * rust.call_count)
                self.assertIn('earlier idea', prompts[0])
                self.assertEqual(prompts[0].count('shared idea'), 1)
                self.assertEqual('related fix' in prompts[0], expected.startswith('frontier'))
                self.assertEqual('** marks a mismatch' in prompts[0], expected.startswith('frontier'))
                for phrase in ['int handoff;', 'Special::f', '/O1', '4 of 5']:
                    self.assertIn(phrase, prompts[0])

    def test_experiment(self):
        args = [('82%06X' % k, 180, .67, True) for k in range(64)]
        a = [harness_feedback.experiment(*x) for x in args]
        self.assertEqual(a, [harness_feedback.experiment(*x) for x in args])
        self.assertEqual({arm for _, arm in a}, {'adaptive', 'always-seed'})


def response(addr, src):
    return '```'+'cpp\n'+src+'\n'+'```'+'\nsymbol: Sub_'+addr+'\nflags: /O2'


def exact_run(text):
    out = compile_compare.Run(text)
    out.verdict = (1, 1, True)   # match.py said EXACT (its exit code): score() reads only this
    return out


def listing(pairs, relocated=()):
    rows = ['%s %08x  %-36s | %s' % ('  ' if u == v or i in relocated else '**', 0x82000000+4*i, u, v)
            for i, (u, v) in enumerate(pairs)]
    a, b = (sum(bool(p[k]) for p in pairs) for k in (0, 1))
    eq = sum(l.startswith('  ') for l in rows)
    out = compile_compare.Run('\n'.join(rows+['x: %d/%d equal, mine %d, theirs %d -> NOT EXACT' % (eq, max(a,b), a,b)]))
    out.verdict = (eq, max(a, b), False)   # as match.py's run: score() reads only this, never the text
    return out


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
