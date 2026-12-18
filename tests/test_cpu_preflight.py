"""CPU preflight is separately bounded, emits real stock verdicts, and never dispatches on the host."""
import unittest
from unittest.mock import patch

from tests import test_search as stock
from lsc4fleet.matching import cpu_preflight
from lsc4fleet.matching import compile_compare, search

ADDR = '82000004'
SEED = 'void f() {\n    int a = 1;\n    consume(a);\n}'
MODEL = 'void f() { consume(2); }'
WANT = stock.GAME
NEAR = [*WANT[:3], 'li r6, 5', WANT[-1]]


class PreflightTests(unittest.TestCase):
    def row(self, *, enabled=True, seed=SEED, boxed=True, cpu=None, carry=None, packet='the packet', **opts):
        def build(wt, src, addr, sym, flags):
            return stock.listing(WANT if MODEL in src else NEAR, WANT)
        with (patch.object(search.runner, 'boxed', return_value='docker' if boxed else ''),
              patch.object(search, 'borrowed', return_value={}),
              patch.object(compile_compare, 'compile_bytes', side_effect=cpu) as checked):
            args = [stock.reply(MODEL)]
            result, messages, events = stock.Tests.run_row(self, args, compiler=build, seed=seed,
                                                           carry=carry, packet=packet, cpu_preflight=enabled, **opts)
        return result, messages, events, checked

    def test_opt_in_exact_before_any_model_reply(self):
        def cpu(wt, name, raw, sym, flags, *, require_sandbox):
            self.assertTrue(require_sandbox)
            self.assertEqual((name, sym, flags), ('82000004.cpp', 'Sub_82000004', '/O2'))
            self.assertIn(b'consume(1);', raw)   # reread: the use of `a` reads its value again
            return stock.compiled(stock.listing(WANT, WANT))
        r, messages, events, checked = self.row(cpu=cpu)
        self.assertEqual((r['exact'], r['runs'], r['replies'], r['tokens'], r['before']),
                         (True, 1, 0, [0, 0], SEED))
        self.assertEqual((r['cpu_preflight_attempts'], r['cpu_preflight_builds'], r['seed_probes']), (1, 1, 2))
        self.assertEqual(messages, [])
        self.assertEqual([e['what'] for e in events],
                         ['start', 'cpu_preflight_start', 'cpu_preflight_attempt', 'cpu_preflight_result', 'done'])
        checked.assert_called_once()

    def test_failed_candidate_does_not_spend_model_budget_or_remove_guide(self):
        rejected_exact = stock.compiled(stock.listing(WANT, WANT))
        rejected_exact.verdict = (5, 5, False)  # textual EXACT is not evidence
        r, messages, events, checked = self.row(cpu=lambda *_, **kw: rejected_exact, runs=1)
        self.assertTrue(r['exact'])  # only the model's upcoming genuine EXACT won
        self.assertEqual(r['src'].strip(), MODEL)
        tried = len(list(cpu_preflight.candidates(SEED, 'Sub_' + ADDR, addr=ADDR)))   # every one, each built once
        self.assertEqual((r['runs'], r['replies'], r['cpu_preflight_builds']), (tried + 1, 1, tried))
        _, stock_messages, _, _ = self.row(enabled=False, runs=1)
        budget = stock_messages[0][-1]['content'].splitlines()[-1]
        self.assertIn('compiles left', budget)
        self.assertEqual(messages[0][-1]['content'].splitlines()[-1], budget)
        self.assertIn('## Register choice', messages[0][0]['content'])
        self.assertFalse(next(e for e in events if e['what'] == 'cpu_preflight_result')['exact'])
        self.assertEqual(checked.call_count, tried)

    def test_after_the_last_reply_it_rewords_the_best_source(self):
        best = 'void f() {\n    int b = 2;\n    consume(b);\n}'
        for loop in ('search', ''):
            with self.subTest(loop=loop or 'one file per reply'):
                def cpu(wt, name, raw, sym, flags, *, require_sandbox):
                    won = b'const int& b = (int)(2);' in raw
                    return stock.compiled(stock.listing(WANT if won else NEAR, WANT))

                def build(wt, src, addr, sym, flags):
                    return stock.listing(NEAR, WANT)
                with (patch.object(search.runner, 'boxed', return_value='docker'),
                      patch.object(search, 'borrowed', return_value={}),
                      patch.object(compile_compare, 'compile_bytes', side_effect=cpu)):
                    r, messages, events = self.one_row(loop, [stock.reply(best)], build)
                self.assertTrue(messages)   # the model had its turn first
                self.assertEqual(r.get('loop', ''), loop)
                self.assertTrue(r['exact'])
                self.assertIn('const int& b = (int)(2);', r['src'])
                self.assertGreater(r['cpu_preflight_builds'], 0)
                self.assertEqual([e['what'] for e in events][-2:], ['cpu_preflight_result', 'done'])

    def one_row(self, loop, answers, build):
        work = stock.harness.work

        def run(args, guide, matched, row):
            stock.harness.BACKENDS['w']['loop'] = loop
            return work(args, guide, matched, row)
        with patch.object(stock.harness, 'work', run):
            return stock.Tests.run_row(self, answers, compiler=build, cpu_preflight=True, runs=2, rounds=2)

    def test_a_second_pass_goes_on_where_the_first_stopped(self):
        src = 'void f() {\n' + ''.join('    int a%d = %d;\n    consume(a%d);\n' % (k, k, k) for k in range(20)) + '}'
        built, files = [], {}
        out = stock.compiled(stock.listing(NEAR, WANT))

        def cpu(wt, name, raw, sym, flags, **kw):
            built.append(raw)
            return out
        with (patch.object(search.runner, 'boxed', return_value='docker'), patch.object(search, 'borrowed', return_value={}),
              patch.object(search.model_calls, 'log_event'), patch.object(compile_compare, 'compile_bytes', side_effect=cpu)):
            for most in (10, 15):
                search.preflight(stock.types.SimpleNamespace(wt=''), ('-', ADDR, 64, ''),
                                 (compile_compare.rank(out), src, 'f', '/O2', out), files, most)
        self.assertEqual((len(built), len(set(built))), (25, 25))

    def test_rewordings_that_need_the_parser(self):
        src = ('struct O { int a; int b; };\nvoid Sub_82000008(O* o, int a, int b);\n'
               'void Sub_82000004(O* o) {\n    Sub_82000008(o, o->a, o->b);\n}\n')
        labels = [label for _, label in cpu_preflight.candidates(src, 'Sub_82000004', addr=ADDR)]
        self.assertTrue(labels[0].startswith('callargs'))
        self.assertFalse([k for _, k in cpu_preflight.candidates(src, 'Sub_82000004') if k.startswith('callargs')])   # no address
        with patch.object(cpu_preflight.rewordings, 'missing', return_value='tree-sitter'):
            self.assertFalse([k for _, k in cpu_preflight.candidates(src, 'Sub_82000004', addr=ADDR) if k.startswith('callargs')])
        with patch.object(cpu_preflight.rewordings, 'edits', side_effect=RuntimeError):   # one that fails costs only itself
            self.assertTrue(list(cpu_preflight.candidates(src, 'Sub_82000004', addr=ADDR)))

    def test_never_when_off_no_box_no_seed_or_restart(self):
        for kw in ({'enabled': False}, {'boxed': False}, {'seed': None},
                   {'carry': {'cpu_preflight_started': True, 'cpu_preflight_attempts': 2,
                              'cpu_preflight_builds': 1}}):
            with self.subTest(kw=kw):
                r, messages, _, checked = self.row(**kw)
                checked.assert_not_called()
                self.assertEqual(len(messages), 1)
                self.assertEqual(r.get('cpu_preflight_builds', 0),
                                 1 if 'carry' in kw else 0)

    def test_candidate_cap_counts_refusals_as_attempts_not_builds(self):
        many = 'void f() {\n' + ''.join(f'    int a{k} = {k};\n' for k in range(24))
        many += '    consume(' + ', '.join('a'+str(k) for k in range(24)) + ');\n}'
        r, messages, _, checked = self.row(seed=many, cpu=lambda *_, **kw: 'error: refused', runs=1)
        most = cpu_preflight.MAX_BUILDS
        self.assertEqual((r['cpu_preflight_attempts'], r['cpu_preflight_builds'], checked.call_count), (most, 0, most))
        self.assertEqual((r['runs'], r['replies'], len(messages)), (1, 1, 1))

    def test_require_sandbox_skips_before_reaching_runner(self):
        with (patch.object(compile_compare.config, 'load', return_value={}),
              patch.object(compile_compare.runner, 'match') as runner):
            msg = compile_compare.compile_bytes('', ADDR+'.cpp', b'int f() {}', 'f', '/O2', require_sandbox=True)
            self.assertIn('not compiled', msg)
            runner.assert_not_called()

    def test_const_reference_only_where_it_compiles(self):
        src = ('struct Foo {\n    int member = 2;\n};\nvoid f() {\n'
               '    // int comment = 2;\n'
               '    float in = slots[10];\n'
               '    int altered = 1;\n'
               '    altered += 2;\n'
               '    int addressed = 2;\n'
               '    consume(&addressed);\n'
               '    float fv = Sub_82505790(in, 2);\n'
               '    __vector4 low = q.low;\n'
               '    Obj* obj = in_obj;\n'
               '    obj->count = 3;\n'
               '    if (c) {\n        int nested = 3;\n        consume(nested);\n    }\n'
               '    consume(in, fv, low.x, altered);\n'
               '}\n')
        got = {label: text for text, label in cpu_preflight.candidates(src, 'f')
               if label.startswith('constref') and ' + ' not in label}
        self.assertEqual(list(got), ['constref in', 'constref fv', 'constref low',   # float and __vector4 first
                                     'constref obj', 'constref nested'])
        for label, line in (('constref in', 'const float& in = (float)(slots[10]);'),   # #1582's 8247C598
                            ('constref fv', 'const float& fv = (float)(Sub_82505790(in, 2));'),   # 8251E3E8
                            ('constref low', 'const __vector4& low = (__vector4)(q.low);'),   # 8245B678
                            ('constref obj', 'Obj* const& obj = (Obj*)(in_obj);')):   # its target can still change
            self.assertIn(line, got[label])
        self.assertEqual(list(cpu_preflight.candidates('#if A\n' + src + '#endif\n', 'f')), [])

    def test_each_trick_pass_kind(self):
        src = ('#include "common.h"\n'
               'struct Src { Src** link; };\n'
               'struct Obj {\n    int count;\n    Src** field_4;\n    int pad_0010;\n};\n'
               'extern float g_82000A34;\n'
               'extern "C" void Sub_8250E700(unsigned char a, Obj* b);\n'
               'extern int Sub_82500000(int a);\n'
               'void Sub_82000004(Obj* self) {\n'
               '    Obj* obj = self;\n'
               '    float scale = g_82000A34; /* "x" */\n'
               '    char* label = "a;b";\n'
               '    Sub_8250E700(1, obj);\n'
               '    obj->count = Sub_82500000(2) + *(int*)self + (int)scale;\n'
               '    consume(label, obj->field_4);\n'
               '}\n')
        borrowed = cpu_preflight.forms('extern "C" void Sub_8250E700(unsigned int a, Obj* b);\n' * 3
                                       + 'extern "C" void Sub_8250E700(int, Obj* b);\n'
                                       + 'void Caller() { Sub_8250E700(1, 0); }\n')
        self.assertEqual(cpu_preflight.declared(src), ['82000A34', '82500000', '8250E700'])
        got = {label: text for text, label in cpu_preflight.candidates(src, 'Sub_82000004', borrowed)
               if ' + ' not in label}
        for label, old, new in (   # the 17 trick_pass matches of #1577 and #1582 had these shapes
                ('volatile g_82000A34', 'extern float g_82000A34;', 'extern volatile float g_82000A34;'),   # 825A7060
                ('volatile field_4', '    Src** field_4;', '    Src** volatile field_4;'),   # 8282ECB8
                ('restrict obj', '    Obj* obj = self;', '    Obj* __restrict obj = self;'),   # 8243E1C0
                ('borrow Sub_8250E700: extern "C" void Sub_8250E700(unsigned int a, Obj* b);',   # 821CBA70
                 '(unsigned char a, Obj* b);', '(unsigned int a, Obj* b);'),
                ('borrow Sub_8250E700: extern "C" void Sub_8250E700(int, Obj* b);',
                 'void Sub_8250E700(unsigned char a, Obj* b);', 'void Sub_8250E700(int, Obj* b);'),
                ('functype Sub_82500000 returns unsigned int', 'extern int Sub_82500000',
                 'extern unsigned int Sub_82500000'),
                ('functype Sub_8250E700 parameter unsigned char->int', '(unsigned char a, Obj* b)', '(int a, Obj* b)'),
                ('tempcopy obj', '    Obj* obj = self;', '    Obj* obj_t = self; Obj* obj = obj_t;'),
                ('volatile read *(int*) at line 16', '*(int*)self', '*(volatile int*)self'),
                ('constref scale', 'float scale = g_82000A34; /* "x" */',   # the comment after it stays
                 'const float& scale = (float)(g_82000A34); /* "x" */'),
                ('dummies 3', '(Obj* self) {\n    Obj*',   # 821AA810
                 '(Obj* self) {\n    int unused_0 = 0;\n    int unused_1 = 1;\n    int unused_2 = 2;\n    Obj*')):
            with self.subTest(label):
                self.assertIn(label, got)
                self.assertEqual(got[label], src.replace(old, new, 1))
        self.assertFalse([k for k in got if 'label' in k])   # a string in its initialiser: never edited
        self.assertNotIn('volatile link', got)   # a one-line struct isn't read
        self.assertNotIn('volatile pad_0010', got)   # nor a field no code reads
        # in turn: each kind's first place before any kind's second, then pairs of different kinds
        labels = [label for _, label in cpu_preflight.candidates(src, 'Sub_82000004', borrowed)]
        firsts = [next(k for k in labels if k.startswith(kind)) for kind in cpu_preflight.KINDS]
        self.assertEqual(sorted(labels.index(k) for k in firsts), list(range(len(firsts))))
        pairs = [k for k in labels if ' + ' in k]
        self.assertTrue(pairs and labels.index(pairs[0]) == len(labels) - len(pairs))
        self.assertFalse([k for k in pairs if k.split()[0] == k.split(' + ')[1].split()[0]])
        self.assertLessEqual(len(pairs), cpu_preflight.PAIRS)

    def test_dummies_go_in_the_rows_function(self):
        src = 'int helper(int a) {\n  return a;\n}\nint C::Get(int a) {\n  return helper(a);\n}\n'
        for symbol in ('C::Get', '?Get@C@@QAAHH@Z'):
            got = dict((label, text) for text, label in cpu_preflight.candidates(src, symbol))
            want = src.replace('(int a) {\n  return helper', '(int a) {\n  int unused_0 = 0;\n  return helper')
            self.assertEqual(got['dummies 1'], want)
        self.assertFalse([1 for _, label in cpu_preflight.candidates(src, '??_GC@@QAAPAXI@Z') if 'dummies' in label])

    def test_borrowed_reads_matched_files_through_git_grep(self):
        src = 'extern int g_82000A34;\nvoid Sub_82000004() {}\n'
        lines = 'extern volatile int g_82000A34;\nextern volatile int g_82000A34;\n  x = g_82000A34;\n'
        with patch.object(search.config, 'git', return_value=lines) as git:
            got = search.borrowed('wt', src)
        self.assertEqual(got, {'82000A34': {('g', 'extern volatile int {N};'): 2}})
        self.assertEqual(git.call_args.args[-3:], ('-e82000A34', '--', 'src/*.cpp'))
        with patch.object(search.config, 'git', side_effect=RuntimeError('git grep: exit 1')):
            self.assertEqual(search.borrowed('wt', src), {})
        with patch.object(search.config, 'git') as git:
            self.assertEqual(search.borrowed('wt', 'void f() {}'), {})
            git.assert_not_called()

if __name__ == '__main__':
    unittest.main()
