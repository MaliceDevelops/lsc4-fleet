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
              patch.object(compile_compare, 'compile_bytes', side_effect=cpu) as checked):
            args = [stock.reply(MODEL)]
            result, messages, events = stock.Tests.run_row(self, args, compiler=build, seed=seed,
                                                           carry=carry, packet=packet, cpu_preflight=enabled, **opts)
        return result, messages, events, checked

    def test_opt_in_exact_before_any_model_reply(self):
        def cpu(wt, name, raw, sym, flags, *, require_sandbox):
            self.assertTrue(require_sandbox)
            self.assertEqual((name, sym, flags), ('82000004.cpp', 'Sub_82000004', '/O2'))
            self.assertIn(b'const int& a = (int)(1);', raw)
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
        self.assertEqual((r['runs'], r['replies'], r['cpu_preflight_builds']), (2, 1, 1))
        _, stock_messages, _, _ = self.row(enabled=False, runs=1)
        budget = stock_messages[0][-1]['content'].splitlines()[-1]
        self.assertIn('compiles left', budget)
        self.assertEqual(messages[0][-1]['content'].splitlines()[-1], budget)
        self.assertIn('## Register choice', messages[0][0]['content'])
        self.assertFalse(next(e for e in events if e['what'] == 'cpu_preflight_result')['exact'])
        checked.assert_called_once()

    def test_never_on_default_no_box_no_seed_or_restart(self):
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
        self.assertEqual((r['cpu_preflight_attempts'], r['cpu_preflight_builds'], checked.call_count), (12, 0, 12))
        self.assertEqual((r['runs'], r['replies'], len(messages)), (1, 1, 1))

    def test_require_sandbox_skips_before_reaching_runner(self):
        with (patch.object(compile_compare.config, 'load', return_value={}),
              patch.object(compile_compare.runner, 'match') as runner):
            msg = compile_compare.compile_bytes('', ADDR+'.cpp', b'int f() {}', 'f', '/O2', require_sandbox=True)
            self.assertIn('not compiled', msg)
            runner.assert_not_called()

    def test_only_simple_immediate_body_local_copies(self):
        src = ('struct Foo {\n    int member = 2;\n};\nvoid f() {\n'
               '    // int comment = 2;\n'
               '    float in = slots[10];\n'
               '    int altered = 1;\n'
               '    altered += 2;\n'
               '    int addressed = 2;\n'
               '    consume(&addressed);\n'
               '    int unknown = g();\n'
               '    consume(in, unknown);\n'
               '    if (c) {\n        int nested = 3;\n        consume(nested);\n    }\n'
               '}\n')
        v = list(cpu_preflight.const_reference(src))
        self.assertEqual(v, [(src.replace('float in = slots[10]', 'const float& in = (float)(slots[10])'), 'in')])
        self.assertEqual(list(cpu_preflight.const_reference('#if A\n'+src+'#endif\n')), [])
        self.assertEqual(list(cpu_preflight.const_reference(src.replace('slots[10]', 'slots[0] + 1.0f'))), [])


if __name__ == '__main__':
    unittest.main()
