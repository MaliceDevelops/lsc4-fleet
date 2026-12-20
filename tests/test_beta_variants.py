"""Local-only beta source families and the actual search loop with a deterministic compiler double.

Run: python -B -I tests/test_beta_variants.py. No provider, compiler, sockets or network required.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import test_search as stock
from lsc4fleet.matching import beta_variants as beta, compile_compare, search, seeds


def axis(*pairs):
    return {'replace': [list(pair) for pair in pairs]}


class Composition(unittest.TestCase):
    base = 'int f() { int a = 1; int b = 2; int c = 3; return a + b + c; }'
    a, b, c = axis(('a = 1;', 'a = 111;')), axis(('b = 2;', 'b = 4;')), axis(('c = 3;', 'c = 5;'))

    def test_original_offsets_bundles_order_and_cap(self):
        combined = self.base.replace('a = 1;', 'a = 111;').replace('b = 2;', 'b = 4;')
        other = self.base.replace('a = 1;', 'a = 111;').replace('c = 3;', 'c = 5;')
        out = beta.compositions(self.base, [self.a, self.b, self.c], limit=50)
        self.assertEqual(out, [(combined, 'combined reply variants 1+2'), (other, 'combined reply variants 1+3')])
        self.assertEqual(beta.compositions(self.base, [self.a, self.b, self.c], limit=1), out[:1])
        self.assertEqual(beta.compositions(self.base, [self.a, self.b], limit=0), [])
        # Multiple replacements in either member are inseparable; apply changing lengths using original positions.
        joint = axis(('c = 3;', 'c = 5555;'), ('a = 1;', 'a = 111;'))
        self.assertEqual(beta.compositions(self.base, [joint, self.b])[0][0], combined.replace('c = 3;', 'c = 5555;'))
        self.assertEqual(beta.compositions(self.base, [self.b, joint])[0][0], combined.replace('c = 3;', 'c = 5555;'))

    def test_rejections_and_dedup(self):
        # Overlap/shared anchor, missing/ambiguous original, new anchor from a preceding substitution,
        # partial identifier, shared data name, or a different flag/path/symbol in an axis: abstain.
        for pair in ([self.a, self.a], [self.a, axis(('1;', '7;'))], [self.a, axis(('missing', 'found'))],
                     [self.a, axis(('int', 'long'))], [self.a, axis(('a = 111;', 'a = 22;'))],
                     [self.a, axis(('c = 3;', 'c = a;'))], [self.a, axis(('b = 2;', 'b = 2;'))],
                     [self.a, axis(('b = 2;', 'b = 6;'), ('b = 6;', 'b = 7;'))],
                     [self.a, axis(('b = 2;', 'b = 6;'), ('2;', '7;'))],
                     [self.a, dict(self.b, flags='/O1')], [self.a, dict(self.b, path='other.cpp')],
                     [self.a, {'replace': 'bad'}], [self.a, {'replace': [[1, 2]]}],
                     [self.a, axis(('', 'anything'))], [self.a, None], [self.a, []]):
            with self.subTest(pair=pair):
                self.assertEqual(beta.compositions(self.base, pair), [])
        self.assertEqual(beta.compositions(self.base, [self.a, None, None, self.b]), [])
        self.assertEqual(len(beta.compositions(self.base, [self.a, self.a, self.b])), 1)
        self.assertEqual(beta.compositions(self.base, [self.a, self.b, axis(*self.a['replace'], *self.b['replace'])]), [])
        # Each unrelated literal's old text must remain unique if the other variant were applied first.
        self.assertEqual(beta.compositions(self.base, [axis(('1;', '2;')), axis(('2;', '9;'))]), [])
        self.assertEqual(beta._unique('aaa', 'aa'), -1)
        self.assertEqual(beta.compositions(self.base.replace('a = 1;', 'data = 1;'), [self.a, self.b]), [])

    def test_code_only_and_all_vetoes(self):
        for base, change in [('// r = 2;\n' + self.base, ('r = 2;', 'r = 9;')),
                             ('/* r = 2; */\n' + self.base, ('r = 2;', 'r = 9;')),
                             ('const char* s = "r = 2;";\n' + self.base, ('r = 2;', 'r = 9;')),
                             ('#define A 42\n' + self.base, ('42', '2')),
                             (self.base, ('b = 2;', '__asm;')),
                             (self.base, ('b = 2;', '#pragma message("unwanted")')),
                             (self.base, ('b = 2;', 'if (1) { b = 3; }')),
                             ('#include "../no/file"\n' + self.base, ('b = 2;', 'b = 9;'))]:
            with self.subTest(change=change):
                self.assertEqual(beta.compositions(base, [self.a, axis(change)]), [])
        # The caller's actual repository rules may refuse the original, one parent or only the pair.
        for veto in (lambda s: s == self.base, lambda s: 'a = 111;' in s and 'b = 2;' in s,
                     lambda s: 'a = 111;' in s and 'b = 4;' in s):
            self.assertEqual(beta.compositions(self.base, [self.a, self.b], veto=veto), [])


class Primitives(unittest.TestCase):
    src = '// address: ordinary code\nunsigned int Fun(unsigned int x) {\n    int a;\n    unsigned b;\n    a = 1;\n    b = x;\n    return x + (x << 2);\n}\n'

    def test_tiny_proven_leaf_operators(self):
        out = beta.primitive_variants(self.src, kind='unsigned-add-shift')
        self.assertEqual(out, [(self.src.replace('x + (x << 2)', '(x << 2) + x'), 'local unsigned-add-shift')])
        self.assertEqual(beta.primitive_variants(out[0][0], kind='unsigned-add-shift')[0][0], self.src)
        self.assertEqual(beta.primitive_variants(self.src, kind='declaration-order'), [(
            self.src.replace('int a;\n    unsigned b;', 'unsigned b;\n    int a;'), 'local declaration-order')])
        # An initialized, by-value unsigned local is also provable.
        local = 'int f() { unsigned x = 4; return x + (x << 31); }'
        self.assertTrue(beta.primitive_variants(local, kind='unsigned-add-shift'))
        self.assertEqual(beta.primitive_variants(local, kind='unsigned-add-shift', veto=lambda s: 'return (' in s), [])

    def test_unsupported_cpp_abstains_even_after_an_apparent_hit(self):
        bad_both = ['#include "common.h"\n' + self.src, '#define x 5\n' + self.src, 'typedef int T;\n' + self.src,
                    self.src + 'void other() {}', self.src.replace('int a;', 'volatile int a;'),
                    self.src.replace('int a;', 'Widget a;'), self.src.replace('int a;', 'int *a;'),
                    self.src.replace('int a;', 'int &a = x;'), self.src.replace('int a;', 'int a[2];'),
                    self.src.replace('b = x;', 'b = field(x);'), self.src.replace('b = x;', 'b = x++;'),
                    self.src.replace('a = 1;', 'a = b;'), self.src.replace('b = x;', '{ int x = 1; b = x; }'),
                    self.src.replace('b = x;', 'b = x && x;'), self.src.replace('int a;', 'int a, c;'),
                    self.src.replace('b = x;', 'b = "x + (x << 2)";'), self.src.replace('int a;', 'int x;'),
                    self.src.replace('}', 'unrecognized(); }'), self.src.replace('x << 2', 'x << 32'),
                    self.src.replace('x << 2', 'x << -1'), self.src.replace('unsigned int x)', 'float x)'),
                    self.src.replace('unsigned int x)', 'int x)'), self.src.replace('unsigned int x)', 'volatile unsigned x)'),
                    self.src.replace('unsigned int x)', 'unsigned int& x)'), self.src.replace('b = x;', 'b = &x;')]
        for s in bad_both:
            with self.subTest(code=s):
                self.assertEqual(beta.primitive_variants(s, kind='unsigned-add-shift'), [])
                self.assertEqual(beta.primitive_variants(s, kind='declaration-order'), [])
        self.assertEqual(beta.primitive_variants(self.src.replace('int a;', 'int a = 0;'), kind='declaration-order'), [])
        self.assertEqual(beta.primitive_variants(self.src.replace('unsigned b;', '/* note */ unsigned b;'), kind='declaration-order'), [])
        self.assertEqual(beta.primitive_variants(self.src.replace('x + (', 'x /* note */ + ('), kind='unsigned-add-shift'), [])
        self.assertEqual(beta.primitive_variants('int f() { unsigned x; return x + (x << 2); }', kind='unsigned-add-shift'), [])


class LifetimeAndTypedInit(unittest.TestCase):
    """M09: opt-in 'lifetime' and 'typed-init' candidates, one factor each, on adjacent statements only."""
    head = 'unsigned int Fun(unsigned int x) {\n    '
    life = head + 'unsigned int y;\n    unsigned int t = x;\n    y = 7;\n    return t;\n}\n'
    typed = head + 'unsigned int y;\n    y = x;\n    return y;\n}\n'

    def test_lifetime_moves_a_declaration_below_an_independent_store(self):
        self.assertEqual(beta.primitive_variants(self.life, kind='lifetime'), [(
            self.life.replace('unsigned int t = x;\n    y = 7;', 'y = 7;\n    unsigned int t = x;'), 'local lifetime')])
        self.assertEqual(beta.primitive_variants(self.life, kind='lifetime', veto=lambda s: 'y = 7;\n' in s), [])

    def test_typed_init_sets_the_value_at_the_declaration(self):
        self.assertEqual(beta.primitive_variants(self.typed, kind='typed-init'), [(
            self.typed.replace('unsigned int y;\n    y = x;', 'unsigned int y = x;'), 'local typed-init')])

    def test_new_kinds_abstain_on_unsafe_or_uncertain_cases(self):
        cases = {
            'store reads the moved declaration': (self.life.replace('y = 7;', 'y = t;').replace('return t;', 'return y;'), 'lifetime'),
            'store writes an operand of the initialiser': (self.life.replace('y = 7;', 'x = 7;'), 'lifetime'),
            'store writes the declared name itself': (self.life.replace('y = 7;', 't = 7;'), 'lifetime'),
            'comment between the adjacent statements': (self.typed.replace('y = x;', '/* note */ y = x;'), 'typed-init'),
            'a declaration sits between decl and store': (self.typed.replace('    y = x;', '    unsigned int z = x;\n    y = z;'), 'typed-init'),
            'volatile local': (self.typed.replace('unsigned int y;', 'volatile unsigned int y;'), 'typed-init'),
        }
        for name, (code, kind) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(beta.primitive_variants(code, kind=kind), [])
        self.assertEqual(beta.primitive_variants(self.typed, kind='unknown-kind'), [])
        self.assertEqual(beta.primitive_variants(self.life, kind='typed-init'), [])
        self.assertEqual(beta.primitive_variants(self.typed, kind='lifetime'), [])


class Loop(unittest.TestCase):
    # Reuse the stock public work() -> search.work_row() mock setup without inheriting unrelated tests.
    def row(self, enabled, answers, **kwargs):
        kwargs.setdefault('harness_profile', 'frontier')
        with patch.dict(os.environ, {'LSC4_COMBINED_BETA': '1' if enabled else '0'}), \
                patch.object(search, 'STRETCH', 0), patch.object(search.tricks.Hints, 'before_reply', return_value=''), \
                patch.object(stock.harness, 'profile_packet', return_value=('the packet', '', 0)):
            return stock.Tests.run_row(self, answers, **kwargs)

    def test_composed_winner_is_last_and_counted(self):
        base = stock.code((3, 9), (4, 9), (5, 3), (6, 4))
        aa, bb = axis(('r3 = 9;', 'r3 = 1;')), axis(('r4 = 9;', 'r4 = 2;'))
        answers = [stock.reply(stock.code((3, 0), (4, 0), (5, 3), (6, 4))), stock.reply(base, aa, bb)]
        def run(enabled, **kw):
            calls = []
            def compiler(wt, text, addr, sym, flags):
                calls.append((text.strip(), flags, compile_compare.beta_verifier.enabled()))
                return stock.build(wt, text, addr, sym, flags)
            return self.row(enabled, answers, compiler=compiler, **kw), calls
        (off, _, _), control = run(False)
        (on, _, events), treatment = run(True)
        (standard, _, _), existing = run(True, harness_profile='standard')
        (dropdown, _, _), dropdown_calls = run(False, harness_profile='combined-beta')
        self.assertEqual(dropdown_calls, treatment)
        self.assertEqual((dropdown['harness_profile'], dropdown['exact'], dropdown['beta_composition_runs']),
                         ('combined-beta', True, 1))
        self.assertNotIn('beta_composition_runs', off)
        self.assertNotIn('beta_composition_runs', standard)
        self.assertEqual(existing, control)
        self.assertEqual((off['exact'], on['exact'], on['beta_composition_runs'], on['beta_primitive_runs']), (False, True, 1, 0))
        self.assertEqual([(src, flags, False) for src, flags, enabled in treatment[:-1]], control)
        self.assertTrue(all(enabled for _, _, enabled in treatment))
        self.assertEqual(treatment[-1][0], base.replace('r3 = 9;', 'r3 = 1;').replace('r4 = 9;', 'r4 = 2;'))
        self.assertEqual((on['runs'], sum(e.get('builds', 0) for e in events)), (5, 5))
        self.assertEqual(on['before'].strip(), base)
        (no_room, _, _), limited = run(True, runs=4)
        self.assertEqual((no_room['exact'], no_room['runs'], no_room['beta_composition_runs'], limited), (False, 4, 0, treatment[:-1]))
        # Even a completely aligned synthesized candidate is NOT exact if the stock checker says no.
        r, _, _ = self.row(True, answers, compiler=lambda *a: stock.build(*a).replace('-> EXACT', '-> NOT EXACT'))
        self.assertEqual((r['exact'], r['score'], r['beta_composition_runs']), (False, '5/5', 1))

    def test_focused_variants_require_opt_in_evidence_and_budget(self):
        mine = ['li r8, 7', 'mr r3, r8', 'blr']
        game = ['li r9, 7', 'mr r3, r9', 'blr']
        for code in (LifetimeAndTypedInit.life, LifetimeAndTypedInit.typed):
            code = code.replace('Fun', 'f')
            for enabled, limit, expected in (('0', 2, 0), ('1', 1, 0), ('1', 2, 1)):
                with patch.dict(os.environ, {'LSC4_FOCUSED_VARIANTS': enabled}):
                    def compiler(wt, text, addr, sym, flags):
                        return stock.listing(mine if text.strip() == code.strip() else game, game)
                    result = self.row(True, [stock.reply(code)], compiler=compiler, runs=limit)[0]
                    self.assertEqual(result['beta_primitive_runs'], expected, (enabled, limit, result['runs']))
                    self.assertEqual(result['runs'], 1 + expected)
        with patch.dict(os.environ, {'LSC4_FOCUSED_VARIANTS': '1'}):
            out = stock.compiled(stock.listing(mine, [game[0], 'mr r3, r10', 'blr']))
            self.assertEqual(search.primitive_kind(out, 'f', '/O2'), '')

    def test_real_flag_policy_and_remaining_single_slot(self):
        code = 'unsigned f(unsigned x) { return x + (x << 2); }'
        want = ['add r3, r4, r5', 'blr']
        def run(limit):
            calls = []
            def compiler(wt, text, addr, sym, flags):
                changed = 'return (x << 2) + x;' in text
                calls.append((changed, flags))
                return stock.listing(want if changed and flags == '/O1' else ['add r3, r5, r4', 'blr'], want)
            return self.row(True, [stock.reply(code)], compiler=compiler, row=('-', '82A00004', 64, ''), runs=limit)[0], calls
        result, calls = run(4)
        self.assertEqual(calls, [(False, '/O2'), (False, '/O1'), (True, '/O2'), (True, '/O1')])
        self.assertEqual((result['runs'], result['beta_primitive_runs'], result['exact'], result['flags']), (4, 2, True, '/O1'))
        result, limited = run(3)
        self.assertEqual((limited, result['beta_primitive_runs'], result['exact']), (calls[:3], 1, False))

    def test_only_verified_straight_line_evidence_selects_a_primitive(self):
        mine = ['lwz r3, 8(r1)', 'stw r3, 8(r1)', 'blr']
        game = ['lwz r3, 16(r1)', 'stw r3, 16(r1)', 'blr']
        kind = lambda l, r: search.primitive_kind(stock.compiled(stock.listing(l, r)), 'f', '/O2')
        self.assertEqual(kind(mine, game), 'declaration-order')
        self.assertEqual(kind(mine, [game[0], mine[1], 'blr']), '')
        self.assertEqual(kind(['stwu r1, -32(r1)'] + mine, ['stwu r1, -32(r1)'] + game), '')
        self.assertEqual(kind([mine[0], 'bl 0x100', *mine[1:]], [game[0], 'bl 0x100', *game[1:]]), '')
        self.assertEqual(kind(mine, game[:-1]), '')
        wrong = stock.compiled(stock.listing(mine, game))
        self.assertEqual(search.primitive_kind(wrong, 'f', '/O1'), '')
        self.assertEqual(search.primitive_kind(wrong, 'other', '/O2'), '')
        self.assertEqual(search.primitive_kind(str(wrong), 'f', '/O2'), '')  # no trusted stock verdict

    def test_same_caps_for_real_sibling_attempt(self):
        original, calls = search.work_row, []
        def pinned(args, *a):
            args.row_pin = ('frozen-decoder', 'frozen-index')
            return original(args, *a)
        def seed(args, addr, seen, **opts):
            calls.append(opts)
            if not opts:
                return (-1., None, None, None, '')
            text = stock.code((3, 9), (4, 9), (5, 9), (6, 9))
            out = stock.compiled(stock.build('', text, addr, 'f', '/O2'))
            seen['src'][text.strip(), 'f', '/O2'] = out
            seen['sibling_probes'] = 1
            return (compile_compare.rank(out), text, 'f', '/O2', out)
        answers = lambda i: stock.reply(stock.code((3, i), (4, 9), (5, 7), (6, 5)))
        with patch.object(search, 'work_row', pinned), patch.object(seeds, 'seed', seed):
            result, _, events = self.row(True, answers, runs=7)
            self.assertEqual((result['runs'], result['sibling_probes'], result['seed_probes'],
                              sum(e.get('builds', 0) for e in events)), (7, 1, 0, 7))
            self.row(True, answers, runs=7, used=7)
            self.row(False, answers, runs=7)
            # after a restart (fleet.history carried the probe, and counted it in used) it isn't run or charged again
            restarted, _, again = self.row(True, answers, runs=7, used=1, carry={'sibling_probes': 1})
        self.assertEqual(calls, [{'sibling_row': (64, ('frozen-decoder', 'frozen-index'))}, {}, {}, {}])
        self.assertEqual([e['builds'] for e in events if e['what'] == 'sibling_probe'], [1])
        self.assertEqual([e for e in again if e['what'] == 'sibling_probe'], [])
        self.assertEqual((restarted['runs'], restarted['sibling_probes']), (7, 1))

    def test_automatic_proposals_leave_the_models_streaks_alone(self):
        # The composition of the second reply's two variants compiles to the first reply's listing: a known listing,
        # but not one the model sent again. Counted as its repeat, it would restart the talk (REPEATS at 1 here).
        first = stock.code((3, 1), (4, 1), (5, 3), (6, 4)).replace('{', '{ // the same listing, another file', 1)
        base = stock.code((3, 9), (4, 9), (5, 3), (6, 4))
        aa, bb = axis(('r3 = 9;', 'r3 = 1;')), axis(('r4 = 9;', 'r4 = 1;'))
        exact = stock.code((3, 1), (4, 2), (5, 3), (6, 4))
        answers = [stock.reply(first), stock.reply(base, aa, bb), stock.reply(exact)]
        with patch.object(search, 'REPEATS', 1):
            r, sent, _ = self.row(True, answers)
        self.assertEqual((r['exact'], r['beta_composition_runs'], r['restarts']), (True, 1, 0))
        self.assertNotIn('Your experiments on this function so far', sent[2][-1]['content'])


if __name__ == '__main__':
    with stock.config.scratch():
        unittest.main()
