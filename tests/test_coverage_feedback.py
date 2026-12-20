"""Offline tests and paired A/B measures for M02 coverage feedback in both loops."""
import os
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from lsc4fleet.core import config
from lsc4fleet.matching import compile_compare, coverage_feedback, harness, model_calls, search, seeds
from tests import harnessparts
from tests.test_structural_feedback import stock


def _resp(addr, src, *, variant=None, sym=None, flags='/O2'):
    sym = sym or ('Sub_' + addr)
    extra = ('\ntry: test\n```variant\n%s\n```' % variant) if variant else ''
    return '```cpp\n%s\n```\nsymbol: %s\nflags: %s%s' % (src, sym, flags, extra)


class CoverageUnitTests(unittest.TestCase):
    def test_opt_in_disabled_by_default_across_modes(self):
        pairs = [('mr r28, r3', 'mr r26, r3')] * 4 + [('', 'bl 0x82100000'), ('', 'blr')] * 10
        out = stock(pairs)
        with patch.dict(os.environ, {'LSC4_COVERAGE_FEEDBACK': ''}):
            plain = compile_compare.feedback(out)
            self.assertNotIn('Coverage:', plain)
            self.assertNotIn('Missing anchored calls', plain)
            self.assertIn("Register: your r28 is the game's r26", plain)
            with patch.dict(os.environ, {'LSC4_COMBINED_BETA': '1'}):
                beta_plain = compile_compare.feedback(out, frontier=True)
                self.assertNotIn('Coverage:', beta_plain)
                self.assertIn('First stock mismatch', beta_plain)

    def test_tiny_stub_requests_completion_and_suppresses_register_tuning(self):
        # 5-insn prefix with 3 register swaps + moved insn, missing 11 insns (calls, exits, stores).
        pairs = [
            ('stw r28, 16(r3)', 'stw r26, 16(r3)'),
            ('lwz r28, 20(r3)', 'lwz r26, 20(r3)'),
            ('mr r4, r28', 'mr r4, r26'),
            ('li r5, 1', 'li r6, 2'),
            ('li r6, 2', 'li r5, 1'),
            ('', 'bl 0x82100100'),
            ('', 'cmpwi cr6, r3, 0'),
            ('', 'beqlr cr6'),
            ('', 'stw r3, 0x20(r31)'),
            ('', 'stw r4, 0x24(r31)'),
            ('', 'bl 0x82100200'),
            ('', 'blr'),
        ] + [('', 'nop')] * 4
        out = stock(pairs)
        before = (compile_compare.score(out), compile_compare.rank(out), compile_compare.aligned(out))
        baseline = compile_compare.feedback(out, coverage=False)
        self.assertIn("Register: your r28 is the game's r26", baseline)
        text = compile_compare.feedback(out, coverage=True)
        self.assertEqual((compile_compare.score(out), compile_compare.rank(out), compile_compare.aligned(out)), before)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith('Lined up: '))
        self.assertTrue(compile_compare.SUMMARY.search(lines[1]))
        self.assertEqual(lines[2], 'Differences:')
        self.assertIn('Coverage: emitted 5 vs target 16 instructions (31%); anchored calls 0/2, exits 0/2, store groups 1/2.', text)
        self.assertIn('Complete missing behavior starting at +0xC before tuning registers or instruction order', text)
        self.assertIn('Missing anchored calls (2): +0x14 Sub_82100100, +0x28 Sub_82100200.', text)
        self.assertIn('Missing exits (2): +0x1C beqlr cr6, +0x2C blr.', text)
        self.assertIn('Missing store groups (1): +0x20..+0x24 (2 stores).', text)
        self.assertIn('Earliest uncovered region: +0xC (1 target instruction).', text)
        self.assertNotIn('Register:', text)
        self.assertNotIn('Moved:', text)

    def test_below_half_without_missing_anchors_does_not_gate_register_advice(self):
        # Target has undecoded .long words only after a 4-insn prefix: no corroborating missing anchors.
        pairs = [
            ('mr r28, r3', 'mr r26, r3'),
            ('lwz r4, 0(r28)', 'lwz r4, 0(r26)'),
            ('addi r5, r28, 4', 'addi r5, r26, 4'),
            ('mr r3, r4', 'mr r3, r4'),
        ] + [('', '.long 0x04831000')] * 8
        out = stock(pairs)
        text = compile_compare.feedback(out, coverage=True)
        self.assertIn('8 undecoded target word(s) unknown', text)
        self.assertNotIn('Complete missing behavior', text)
        self.assertIn("Register: your r28 is the game's r26", text)

    def test_padding_never_rewarded_or_used_as_verdict(self):
        # Candidate padded with 20 nops (> 50% length), still missing call, store group, and exit.
        game = [
            'stwu r1, -0x80(r1)',
            'stw r31, -4(r1)',
            'mr r31, r3',
            'bl 0x82100000',
            'stw r3, 0x10(r31)',
            'stw r4, 0x14(r31)',
            'addi r1, r1, 0x80',
            'blr',
        ]
        mine = ['nop'] * 12
        pairs = [(mine[i] if i < len(mine) else '', game[i] if i < len(game) else '')
                 for i in range(max(len(mine), len(game)))]
        out = stock(pairs)
        cov = compile_compare.coverage(out)
        self.assertFalse(cov['below_half_gate'])
        self.assertFalse(cov['covers_80_anchors'])
        self.assertEqual((cov['calls_covered'], cov['calls_total']), (0, 1))
        self.assertEqual((cov['exits_covered'], cov['exits_total']), (0, 1))
        self.assertEqual((cov['store_groups_covered'], cov['store_groups_total']), (0, 1))
        self.assertLess(compile_compare.rank(out), 0.1)
        text = compile_compare.feedback(out, coverage=True)
        self.assertIn('emitted 12 vs target 8 instructions (150%)', text)
        self.assertIn('Missing anchored calls (1): +0xC Sub_82100000.', text)
        self.assertIn('Missing store groups (1): +0x10..+0x14 (2 stores).', text)
        self.assertIn('Earliest uncovered region: +0x0..+0x1C (8 target instructions).', text)

    def test_full_length_wrong_code(self):
        # 100% length (8 vs 8) with prologue matching and wrong body missing call and store group.
        pairs = [
            ('mr r31, r3', 'mr r31, r3'),
            ('li r3, 0', 'bl 0x82100050'),
            ('li r4, 1', 'stw r3, 8(r31)'),
            ('li r5, 2', 'stw r4, 12(r31)'),
            ('li r6, 3', 'cmpwi cr6, r3, 0'),
            ('li r7, 4', 'beqlr cr6'),
            ('li r3, 9', 'li r3, 1'),
            ('blr', 'blr'),
        ]
        out = stock(pairs, accepted=[0, 7])
        cov = compile_compare.coverage(out)
        self.assertFalse(cov['below_half_gate'])
        self.assertFalse(cov['covers_80_anchors'])
        self.assertEqual((cov['emitted'], cov['target']), (8, 8))
        self.assertEqual(cov['missing_calls'], [(4, '82100050')])
        self.assertEqual(cov['missing_exits'], [(20, 'beqlr cr6')])
        self.assertEqual(cov['missing_store_groups'], [(8, 12, 2)])
        self.assertEqual(cov['earliest_uncovered'], (4, 24, 6))
        text = compile_compare.feedback(out, coverage=True)
        self.assertNotIn('Complete missing behavior', text)
        self.assertIn('Earliest uncovered region: +0x4..+0x18 (6 target instructions).', text)

    def test_inlining_both_directions(self):
        # Case A: candidate inlined a helper so it emits full length with 0 calls where game calls Sub_82100080.
        pairs_a = [
            ('mr r31, r3', 'mr r31, r3'),
            ('lwz r4, 0(r3)', 'bl 0x82100080'),
            ('addi r4, r4, 1', 'stw r3, 4(r31)'),
            ('stw r4, 4(r31)', 'blr'),
            ('blr', ''),
        ]
        text_a = compile_compare.feedback(stock(pairs_a, accepted=[0]), coverage=True)
        self.assertIn('anchored calls 0/1', text_a)
        self.assertIn('Missing anchored calls (1): +0x4 Sub_82100080.', text_a)

        # Case B: game inlined helper (stores + exit), candidate called a helper (1 bl + blr).
        pairs_b = [
            ('mr r31, r3', 'mr r31, r3'),
            ('bl 0', 'lwz r4, 8(r31)'),
            ('blr', 'addi r4, r4, 4'),
            ('', 'stw r4, 8(r31)'),
            ('', 'stw r4, 12(r31)'),
            ('', 'blr'),
        ]
        text_b = compile_compare.feedback(stock(pairs_b, accepted=[0]), coverage=True)
        self.assertIn('emitted 3 vs target 6 instructions (50%)', text_b)
        self.assertIn('Missing store groups (1): +0xC..+0x10 (2 stores).', text_b)

    def test_repeated_calls_counted_per_site_and_rejected_target_not_covered(self):
        pairs = [
            ('bl 0', 'bl 0x82100000'),
            ('li r3, 1', 'li r3, 1'),
            ('bl 0', 'bl 0x82100000'),
            ('blr', 'li r3, 2'),
            ('', 'bl 0x82100000'),
            ('', 'blr'),
        ]
        # Row 0 accepted; row 2 explicitly rejected by match.py; row 4 missing.
        out = stock(pairs, accepted=[0, 1], notes={2: 'calls Sub_82999999; the original goes to 82100000'})
        cov = compile_compare.coverage(out)
        self.assertEqual((cov['calls_covered'], cov['calls_total']), (1, 3))
        self.assertEqual(cov['missing_calls'], [(8, '82100000'), (16, '82100000')])
        self.assertFalse(cov['covers_80_anchors'])
        text = compile_compare.feedback(out, coverage=True)
        self.assertIn('anchored calls 1/3', text)
        self.assertIn('Missing anchored calls (2): +0x8 Sub_82100000, +0x10 Sub_82100000.', text)

    def test_switches_and_jump_tables(self):
        # Inline jump table right after mtctr/bctr; candidate is a tiny stub without EMPTY.
        game = [
            'cmplwi cr6, r3, 1',
            'bgt cr6, 0x82000024',
            'lis r11, -0x7e00',
            'addi r11, r11, 0x18',
            'slwi r10, r3, 2',
            'lwzx r10, r11, r10',
            'mtctr r10',
            'bctr',
            'lwz r16, 0x20(r0)',    # 0x82000020 (table entry 0)
            'lwz r16, 0x24(r0)',    # 0x82000024 (table entry 1)
            'bl 0x82100300',
            'blr',
        ]
        mine = ['li r3, 0', 'blr']
        pairs = [(mine[i] if i < len(mine) else '', game[i]) for i in range(len(game))]
        cov = compile_compare.coverage(stock(pairs))
        self.assertEqual(cov['table_words'], 2)
        self.assertEqual(cov['missing_switches'], [0x1C])
        self.assertEqual(cov['missing_calls'], [(0x28, '82100300')])
        self.assertEqual(cov['store_groups_total'], 0)
        text = compile_compare.feedback(stock(pairs), coverage=True)
        self.assertIn('2 switch-table words', text)
        self.assertIn('Missing switch dispatch (1): +0x1C bctr.', text)

    def test_unknown_targets_never_fabricated(self):
        # Indirect call (bctrl), bl 0, and undecoded .long.
        pairs = [
            ('li r3, 0', 'bctrl'),
            ('blr', 'bl 0'),
            ('', '.long 0x04831000'),
            ('', 'blr'),
        ]
        cov = compile_compare.coverage(stock(pairs))
        self.assertEqual(cov['calls_total'], 0)
        self.assertEqual(cov['indirect_calls'], 1)
        self.assertEqual(cov['missing_indirect_calls'], [0])
        self.assertEqual(cov['unknown_words'], 2)
        text = compile_compare.feedback(stock(pairs), coverage=True)
        self.assertIn('1 indirect call(s) with unknown target', text)
        self.assertIn('Missing indirect calls (1): +0x0 bctrl (target unknown).', text)
        self.assertNotIn('Sub_00000000', text)

        # Truncated / zero-target listing treated as unknown.
        bad = compile_compare.Run('82000000 f /O2: 0/0 equal, mine 0, theirs 0, same order 0% -> NOT EXACT')
        bad.verdict = (0, 0, False)
        self.assertFalse(coverage_feedback.analyze(bad)['known_target'])

    def test_vmx128_decoding_runs_before_coverage(self):
        out = stock([('', '.long 0x10001507'), ('', 'blr')])
        with patch.dict(compile_compare.VMX, {'d' * 40: lambda w: 'stvlx128 v32, r0, r0' if w == 0x10001507 else None}):
            model_calls.CALLER.pin = 'd' * 40
            try:
                cov = compile_compare.coverage(out)
            finally:
                model_calls.CALLER.pin = None
        self.assertEqual(cov['unknown_words'], 0)
        self.assertEqual(cov['store_groups_total'], 1)

    def test_both_loops_opt_in_and_compatibility(self):
        game_pairs = [
            ('mr r31, r3', 'mr r31, r3'),
            ('li r3, 0', 'bl 0x82100000'),
            ('blr', 'stw r3, 8(r31)'),
            ('', 'bl 0x82100100'),
            ('', 'blr'),
        ] + [('', 'nop')] * 5

        def compiler(wt, src, addr, sym, flags):
            if 'FULL' in src:
                return stock([(g, g) for _, g in game_pairs], accepted=range(len(game_pairs)), exact=True)
            return stock(game_pairs, accepted=[0])

        for loop in ('', 'search'):
            for cov_flag in (False, True):
                with self.subTest(loop=loop, cov_flag=cov_flag), tempfile.TemporaryDirectory() as d:
                    Path(d, 'w/harness').mkdir(parents=True)
                    prompts = []
                    answers = [
                        _resp('82000004', 'int stub() { return 0; }'),
                        _resp('82000004', 'int FULL() { return 1; }'),
                    ]

                    def ask(worker, msgs, usage, effort=None):
                        prompts.append(msgs[-1]['content'])
                        return answers[min(len(prompts) - 1, len(answers) - 1)]

                    args = types.SimpleNamespace(
                        worker='w', issue='1', wt='', seed=False, rounds=4, passes=1,
                        coverage_feedback=cov_flag,
                    )
                    backend = {'loop': loop, 'harness_profile': 'combined-beta'}
                    with harnessparts.patch(
                        STATE_DIR=d, MAPLE=d, packet=lambda *a: 'packet',
                        ask=ask,
                        compile_text=lambda wt, src, addr, sym, flags: compiler(wt, src, addr, sym, flags),
                        BACKENDS={'w': backend},
                    ):
                        res = harness.work(args, '', {}, ['-', '82000004', 40, ''])
                    self.assertTrue(res['exact'])
                    self.assertEqual('Coverage:' in prompts[1], cov_flag)
                    if cov_flag:
                        self.assertTrue(res['coverage_feedback'])
                        self.assertEqual(res['cov_80_runs'], 2)
                        self.assertIsNotNone(res['cov_80_secs'])
                    else:
                        self.assertNotIn('coverage_feedback', res)

        # Also check Talk.comparison compacting compatibility with coverage=True.
        with compile_compare.beta_verifier.row_scope(True), coverage_feedback.row_scope(True):
            t = search.Talk('rules', 'packet')
            out = stock([('li r3, %d' % i, 'li r3, %d' % (i + 1)) for i in range(25)] + [('blr', 'blr')])
            tr1 = search.Trial(1, .5, 'void f(){}', 'f', '/O2', 'try1', out, None)
            full, anchor = t.comparison(tr1, '', True, True, coverage=True)
            t.add('r1', 'Run 1:\n' + full, search.Search({}), full_feedback=anchor)
            tr2 = search.Trial(2, .5, 'void f(){}', 'f', '/O2', 'try2', out, None)
            short, _ = t.comparison(tr2, '', True, True, coverage=True)
            self.assertIn('Same disassembly feedback as run 1', short)
            self.assertIn('First stock mismatch', short)


class OfflineABBenchmarkTests(unittest.TestCase):
    """Paired offline A/B comparison across both loops on large 2 KiB+ and short rows."""

    @staticmethod
    def _large_target(idx):
        # 520-560 instructions (> 2 KiB) with anchored calls, repeated calls, store groups, and exits.
        insns = [
            'stwu r1, -0x80(r1)',
            'stw r31, -4(r1)',
            'mr r31, r3',
            'lwz r28, 0(r31)',
            'addi r28, r28, 4',
            'stw r28, 0(r31)',
            'cmpwi cr6, r28, 0',
            'beqlr cr6',
        ]
        callees = [0x82100100 + 0x100 * idx, 0x82100200 + 0x100 * idx, 0x82100100 + 0x100 * idx, 0x82100300 + 0x100 * idx]
        for b, callee in enumerate(callees):
            insns.extend(['mr r28, r31', 'lwz r3, %d(r28)' % (4 * (b + 1)), 'bl 0x%08X' % callee])
            insns.extend(['stw r3, %d(r31)' % (0x20 + 8 * b), 'stw r4, %d(r31)' % (0x24 + 8 * b)])
            insns.extend(['addi r%d, r%d, 1' % (5 + (k % 5), 5 + (k % 5)) for k in range(120)])
        insns.extend(['addi r1, r1, 0x80', 'blr'])
        return insns

    @staticmethod
    def _short_targets():
        return [
            ('S01', 'reg_swap', ['mr r28, r3', 'lwz r4, 4(r28)', 'stw r4, 8(r28)', 'addi r3, r4, 1', 'blr']),
            ('S02', 'const_val', ['lis r11, 0x820c', 'lfs f1, 0x2520(r11)', 'blr']),
            ('S03', 'short_call', ['mr r31, r3', 'bl 0x82100900', 'stw r3, 4(r31)', 'blr']),
            ('S04', 'leaf_arith', ['slwi r3, r3, 2', 'addi r3, r3, 12', 'blr']),
            ('S05', 'short_guard', ['cmpwi cr6, r3, 0', 'beqlr cr6', 'lwz r3, 8(r3)', 'blr']),
            ('S06', 'short_store', ['stw r4, 0(r3)', 'stw r5, 4(r3)', 'blr']),
        ]

    def _run_suite(self, loop, cov_enabled):
        clock = [0.0]

        def fake_time():
            return clock[0]

        large_specs = [('L%02d' % i, '8230%04X' % (i * 0x1000), self._large_target(i)) for i in range(6)]
        short_specs = [(name, '8200%04X' % (i * 0x100), tgt) for i, (name, _, tgt) in enumerate(self._short_targets())]

        results = {'large': [], 'short': []}
        for kind, specs in (('large', large_specs), ('short', short_specs)):
            for label, addr, target in specs:
                state = {'reg_tries': 0, 'stage': 0, 'cov80_secs': None, 'cov80_runs': None, 'builds': 0}
                t_start_holder = [0.0]

                def compiler(wt, src, a, sym, flags, _target=target, _kind=kind, _state=state, _t0=t_start_holder):
                    m = re.search(r'STAGE=(\d+)', src)
                    stage = int(m[1]) if m else 0
                    if _kind == 'large':
                        if stage == 0:
                            # Tiny <50% stub with prefix register swap (r27 vs r28)
                            mine = [
                                _target[0], _target[1], _target[2],
                                'lwz r27, 0(r31)', 'addi r27, r27, 4', 'stw r27, 0(r31)',
                                _target[6], _target[7], 'bl 0', 'blr',
                            ]
                        elif stage == 1:
                            # Prefix expanded slightly, still <50% stub (30 insns vs 520+) with r27 vs r28
                            mine = [
                                _target[0], _target[1], _target[2],
                                'lwz r27, 0(r31)', 'addi r27, r27, 4', 'stw r27, 0(r31)',
                            ] + list(_target[6:30]) + ['blr']
                        elif stage == 2:
                            # Expanded to cover 80%+ anchored calls/exits, 1 minor reg diff left
                            mine = list(_target[:-10]) + ['mr r27, r31'] * 9 + [_target[-1]]
                        else:
                            # EXACT
                            mine = list(_target)
                    else:
                        if stage == 0:
                            # Short row: 1 register or missing call diff
                            mine = ['mr r27, r3'] + list(_target[1:]) if 'r28' in _target[0] else list(_target[:-2]) + ['blr']
                        else:
                            mine = list(_target)

                    exact = mine == _target
                    pairs = [(mine[i] if i < len(mine) else '', _target[i] if i < len(_target) else '')
                             for i in range(max(len(mine), len(_target)))]
                    accepted = [i for i, (u, v) in enumerate(pairs) if u == v or (u == 'bl 0' and v.startswith('bl '))]
                    out = stock(pairs, address=int(addr, 16), symbol='Sub_' + addr, accepted=accepted, exact=exact)
                    _state['builds'] += 1
                    if _state['cov80_secs'] is None and compile_compare.coverage(out)['covers_80_anchors']:
                        _state['cov80_secs'] = round(clock[0] - _t0[0], 2)
                        _state['cov80_runs'] = _state['builds']
                    return out

                def ask(worker, msgs, usage, effort=None, _state=state, _kind=kind, _addr=addr):
                    clock[0] += 1.5  # simulated Flash response latency per turn
                    last_user = msgs[-1]['content']
                    if _kind == 'large':
                        # Simulate Flash behavior: if Register advice appears without completion gate, tune prefix regs first.
                        if 'Complete missing behavior' in last_user or 'Missing anchored calls' in last_user:
                            _state['stage'] = min(3, _state['stage'] + 1)
                        elif 'Register:' in last_user and _state['reg_tries'] < 3:
                            _state['reg_tries'] += 1
                            _state['stage'] = 1  # stays stuck in stub prefix tuning
                        else:
                            _state['stage'] = min(3, _state['stage'] + 1)
                        return _resp(_addr, 'int f() { return %d; } // STAGE=%d reg=%d' % (
                            _state['stage'], _state['stage'], _state['reg_tries']))
                    else:
                        if msgs and len(msgs) > 2:
                            _state['stage'] = 1
                        return _resp(_addr, 'int s() { return %d; } // STAGE=%d' % (_state['stage'], _state['stage']))

                with tempfile.TemporaryDirectory() as d:
                    Path(d, 'w/harness').mkdir(parents=True)
                    args = types.SimpleNamespace(
                        worker='w', issue='1', wt='', seed=False, rounds=5, passes=1,
                        coverage_feedback=cov_enabled,
                    )
                    backend = {'loop': loop, 'coverage_feedback': cov_enabled}
                    fake_t = types.SimpleNamespace(
                        time=fake_time, sleep=lambda s: None, strftime=model_calls.time.strftime,
                        monotonic=fake_time,
                    )
                    with (
                        harnessparts.patch(
                            STATE_DIR=d, MAPLE=d, packet=lambda *a: 'packet',
                            ask=ask, compile_text=compiler, BACKENDS={'w': backend},
                        ),
                        patch.object(harness, 'time', fake_t),
                        patch.object(search, 'time', fake_t),
                        patch.object(model_calls, 'time', fake_t),
                    ):
                        t_start_holder[0] = clock[0]
                        row_res = harness.work(args, '', {}, ['-', addr, 4 * len(target), ''])
                        elapsed = round(clock[0] - t_start_holder[0], 2)
                        results[kind].append({
                            'label': label,
                            'exact': row_res['exact'],
                            'runs': row_res['runs'],
                            'replies': row_res['replies'],
                            'elapsed_secs': elapsed,
                            'cov_80_secs': state['cov80_secs'],
                            'cov_80_runs': state['cov80_runs'],
                        })
        return results

    def test_offline_ab_measure_both_loops(self):
        summary = {}
        for loop in ('harness', 'search'):
            loop_arg = '' if loop == 'harness' else 'search'
            base = self._run_suite(loop_arg, False)
            treat = self._run_suite(loop_arg, True)

            base_cov80 = [r['cov_80_secs'] for r in base['large'] if r['cov_80_secs'] is not None]
            treat_cov80 = [r['cov_80_secs'] for r in treat['large'] if r['cov_80_secs'] is not None]
            base_large_exact = sum(r['exact'] for r in base['large'])
            treat_large_exact = sum(r['exact'] for r in treat['large'])
            base_short_exact = sum(r['exact'] for r in base['short'])
            treat_short_exact = sum(r['exact'] for r in treat['short'])
            base_short_runs = sum(r['runs'] for r in base['short'])
            treat_short_runs = sum(r['runs'] for r in treat['short'])

            summary[loop] = {
                'large_n': len(base['large']),
                'base_mean_80_secs': round(sum(base_cov80) / len(base_cov80), 2),
                'treat_mean_80_secs': round(sum(treat_cov80) / len(treat_cov80), 2),
                'base_large_exact': base_large_exact,
                'treat_large_exact': treat_large_exact,
                'short_n': len(base['short']),
                'base_short_exact': base_short_exact,
                'treat_short_exact': treat_short_exact,
                'base_short_runs': base_short_runs,
                'treat_short_runs': treat_short_runs,
            }

            self.assertLess(summary[loop]['treat_mean_80_secs'], summary[loop]['base_mean_80_secs'])
            self.assertGreaterEqual(treat_large_exact, base_large_exact)
            self.assertEqual(treat_short_exact, base_short_exact)
            self.assertLessEqual(treat_short_runs, base_short_runs)
        # Emit measurement summary for test logs
        print('\nM02 Offline A/B Summary:', summary)


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
