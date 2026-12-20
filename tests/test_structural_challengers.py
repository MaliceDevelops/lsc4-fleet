"""Offline tests for M10 opt-in structural challenger selection.

Run: python -m unittest tests/test_structural_challengers.py
No live settings, model calls, compiler, or Docker required.
"""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lsc4fleet.core import config
from lsc4fleet.matching import compile_compare, moonshot

STUBS = dict(workers=lambda s=None: {}, keys=lambda: {'example_1': 'a-saved-key'})
with patch.multiple(config, **STUBS):
    from lsc4fleet.matching import harness, model_calls, search, structural_challengers


def setUpModule():
    p = patch.multiple(config, **STUBS)
    p.start()
    unittest.addModuleCleanup(p.stop)


def listing(mine, game, addr='82000004', sym='f', flags='/O2', notes=None):
    notes = notes or {}
    rows = [(mine[i] if i < len(mine) else '', game[i] if i < len(game) else '')
            for i in range(max(len(mine), len(game)))]
    out = []
    for i, (a, b) in enumerate(rows):
        mark = '  ' if a == b and i not in notes else '**'
        note = ('   <- ' + notes[i]) if i in notes else ''
        out.append('%s %08x  %-36s | %s%s' % (mark, 0x82000004 + 4 * i, a, b, note))
    eq = sum(a == b and i not in notes for i, (a, b) in enumerate(rows))
    verdict = 'EXACT' if mine == game and not notes else 'NOT EXACT'
    out.append('%s %s %s: %d/%d equal, mine %d, theirs %d, same order 90%% -> %s' % (
        addr, sym, flags, eq, len(rows), len(mine), len(game), verdict))
    return '\n'.join(out)


def compiled(text, addr='82000004'):
    out = compile_compare.Run(text)
    last = out.splitlines()[-1] if out.splitlines() else ''
    rc = 0 if last.endswith('-> EXACT') and 'NOT EXACT' not in last else 1
    out.verdict = compile_compare.verdict(addr, rc, out)
    return out


def mk_trial(n, rank, mine, game, why='cand', src=None, sym='f', flags='/O2', notes=None):
    out = compiled(listing(mine, game, sym=sym, flags=flags, notes=notes))
    return search.Trial(n, rank, src or ('void f() { /* %d */ }' % n), sym, flags, why, out, None)


def reply(src, *variants, why='idea'):
    var_text = ''.join('```variant\n%s\n```\n' % (v if isinstance(v, str) else json.dumps(v))
                       for v in variants)
    return '```cpp\n%s\n```\nsymbol: f\nflags: /O2\ntry: %s\n%s' % (src, why, var_text)


class StructuralSignatureTests(unittest.TestCase):
    def test_opt_in_disabled_by_default_even_on_moonshot_branch(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(structural_challengers.ENV_VAR, None)
            with (patch('lsc4fleet.matching.moonshot.os.path.exists', return_value=True),
                  patch.object(config, 'git', return_value='moonshot\n'),
                  moonshot.row({'moonshot': True})):
                self.assertFalse(structural_challengers.enabled())
                self.assertIsNone(search.Search({}).challengers)
            with patch.dict(os.environ, {structural_challengers.ENV_VAR: '1'}):
                self.assertTrue(structural_challengers.enabled())
                self.assertIsNotNone(search.Search({}).challengers)

    def test_grouping_by_frame_calls_and_branches(self):
        game = ['stwu r1, -0x60(r1)', 'mflr r12', 'bl 0x82001000', 'beq cr6, 0x8', 'li r3, 1', 'blr']
        base = ['stwu r1, -0x60(r1)', 'mflr r12', 'stw r3, 0x20(r1)', 'bl 0', 'beq cr6, 0x8', 'li r3, 0', 'blr']
        reg_tweak = ['stwu r1, -0x60(r1)', 'mflr r12', 'stw r4, 0x24(r1)', 'bl 0', 'beq cr6, 0x8', 'li r3, 2', 'blr']
        diff_frame = ['stwu r1, -0x80(r1)', 'mflr r12', 'stw r3, 0x20(r1)', 'bl 0', 'beq cr6, 0x8', 'li r3, 0', 'blr']
        diff_calls = ['stwu r1, -0x60(r1)', 'mflr r12', 'stw r3, 0x20(r1)', 'bl 0', 'bl 0', 'beq cr6, 0x8', 'blr']
        diff_call_order = [
            'stwu r1, -0x60(r1)', 'mflr r12', 'bl 0', 'bl 0', 'blr'
        ]
        diff_call_order_rev = [
            'stwu r1, -0x60(r1)', 'mflr r12', 'bl 0', 'bl 0', 'blr'
        ]
        loop_branch = ['stwu r1, -0x60(r1)', 'mflr r12', 'stw r3, 0x20(r1)', 'bl 0', 'bne cr6, -0x8', 'li r3, 0', 'blr']

        s_base = structural_challengers.structural_signature(compiled(listing(base, game)))
        s_tweak = structural_challengers.structural_signature(compiled(listing(reg_tweak, game)))
        s_frame = structural_challengers.structural_signature(compiled(listing(diff_frame, game)))
        s_calls = structural_challengers.structural_signature(compiled(listing(diff_calls, game)))
        s_loop = structural_challengers.structural_signature(compiled(listing(loop_branch, game)))
        s_ord_a = structural_challengers.structural_signature(compiled(listing(
            diff_call_order, game, notes={2: 'calls Sub_A; the original goes to 82001000',
                                          3: 'calls Sub_B; the original goes to 82002000'})))
        s_ord_b = structural_challengers.structural_signature(compiled(listing(
            diff_call_order_rev, game, notes={2: 'calls Sub_B; the original goes to 82001000',
                                              3: 'calls Sub_A; the original goes to 82002000'})))

        self.assertEqual(s_base, s_tweak)
        self.assertEqual(len({s_base, s_frame, s_calls, s_loop}), 4)
        self.assertNotEqual(s_ord_a, s_ord_b)
        self.assertIsNone(structural_challengers.structural_signature('error C2065: bad'))

    def test_pool_cap_champion_and_ties(self):
        game = ['li r3, 1', 'blr']
        s = search.Search({}, challengers=True)
        # Champion S0 (leaf) plus a same-group clone.
        s.add('void f(){/*c0*/}', 'f', '/O2', 'champ', compiled(listing(['li r3, 0', 'blr'], game)))
        s.add('void f(){/*c1*/}', 'f', '/O2', 'champ-clone', compiled(listing(['li r4, 0', 'blr'], game)))
        self.assertEqual(len(s.challengers.alternatives()), 0)

        # Add 3 tied distinct structural groups (ranks equal via explicit ChallengerPool test).
        pool = structural_challengers.ChallengerPool()
        champ = mk_trial(1, 0.90, ['li r3, 0', 'blr'], game, 'champ')
        pool.observe(champ, champ)
        a = mk_trial(2, 0.75, ['stwu r1, -0x20(r1)', 'blr'], game, 'altA')
        b = mk_trial(3, 0.75, ['stwu r1, -0x30(r1)', 'blr'], game, 'altB')
        c = mk_trial(4, 0.75, ['stwu r1, -0x40(r1)', 'blr'], game, 'altC')
        d_tie = mk_trial(5, 0.75, ['stwu r1, -0x50(r1)', 'blr'], game, 'altD-tie')
        for tr in (a, b, c, d_tie):
            pool.observe(tr, champ)
        self.assertEqual([t.n for t in pool.kept()], [1, 2, 3, 4])

        # Same-group tie preserves earlier representative.
        a_tie = mk_trial(6, 0.75, ['stwu r1, -0x20(r1)', 'li r3, 9', 'blr'], game, 'altA-tie')
        pool.observe(a_tie, champ)
        self.assertEqual(pool.alternatives()[0].n, 2)

        # After 1 stagnant turn on altA (run 2), routing picks altB (run 3) before altA.
        self.assertEqual(pool.select(4).trial.n, 2)
        self.assertFalse(pool.record_turn(pool.select(4).sig, [], 0.90, 0.75))
        self.assertEqual(pool.select(8).trial.n, 3)

        # Strictly higher 4th alternative evicts the stagnant tied incumbent (altA) first.
        d_win = mk_trial(7, 0.80, ['stwu r1, -0x50(r1)', 'blr'], game, 'altD-win')
        pool.observe(d_win, champ)
        self.assertEqual([t.n for t in pool.alternatives()], [7, 3, 4])

        # Champion tie does not replace champion.
        champ_tie = mk_trial(8, 0.90, ['stwu r1, -0x60(r1)', 'blr'], game, 'champ-tie')
        pool.observe(champ_tie, champ)
        self.assertEqual(pool.champion.n, 1)

        # Promoting an alternative moves the displaced champion into the alternative pool.
        promoted = mk_trial(9, 0.95, ['stwu r1, -0x50(r1)', 'blr'], game, 'altD-promoted')
        pool.observe(promoted, promoted)
        self.assertEqual(pool.champion.n, 9)
        self.assertIn(1, [t.n for t in pool.alternatives()])


class SearchChallengerIntegrationTests(unittest.TestCase):
    GAME = [
        'stwu r1, -0x60(r1)', 'mflr r12', 'bl 0x82001000',
        'bne cr6, -0x8', 'li r4, 4', 'li r3, 1', 'blr',
    ]

    @staticmethod
    def _compiler(wt, src, addr, sym, flags):
        if 'oops' in src:
            return compiled('x.cpp(1) : error C2065: oops', addr)
        insns = []
        if 'FRAME60' in src:
            insns.extend(['stwu r1, -0x60(r1)', 'mflr r12'])
        elif 'FRAME80' in src:
            insns.extend(['stwu r1, -0x80(r1)', 'mflr r12'])
        if 'CALL_A' in src:
            insns.append('bl 0x82001000')
        elif 'CALL_B' in src:
            insns.append('bl 0x82002000')
        if 'LOOP' in src:
            insns.append('bne cr6, -0x8')
        elif 'IF_FWD' in src:
            insns.append('beq cr6, 0x8')
        if 'MID_OK' in src:
            insns.append('li r4, 4')
        elif 'MID_BAD' in src:
            insns.append('li r4, 9')
        m = re.search(r'RET=(\d+)', src)
        insns.append('li r3, %s' % (m.group(1) if m else '0'))
        insns.append('blr')
        return compiled(listing(insns, SearchChallengerIntegrationTests.GAME, addr=addr, sym=sym, flags=flags), addr)

    def _run_row(self, answers, env=None, row=('-', '82000004', 256, ''), rounds=12, runs=30):
        sent, idx = [], iter(range(10 ** 6))
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'w/harness').mkdir(parents=True)

            def ask(worker, msgs, usage, effort=None):
                sent.append([dict(m) for m in msgs])
                usage[0] += 50
                return answers(next(idx), msgs)

            args = types.SimpleNamespace(worker='w', issue='1', wt='', seed=False, rounds=rounds, passes=2)
            patch_env = patch.dict(os.environ, env or {})
            with (patch_env,
                  patch.object(harness, 'STATE_DIR', d),
                  patch.object(harness, 'profile_packet', return_value=('packet', '', 0)),
                  patch.object(model_calls, 'ask', ask),
                  patch.object(model_calls, 'log_event', lambda *a, **k: None),
                  patch.object(compile_compare, 'compile_text', self._compiler),
                  patch.dict(harness.BACKENDS, {'w': {'loop': 'search', 'runs': runs}})):
                res = harness.work(args, '## Guide\n- keep structure\n', {}, row)
        return res, sent

    def test_disabled_parity(self):
        def scripted(k, msgs):
            if k == 0:
                return reply('/* FRAME80 CALL_A IF_FWD MID_OK RET=1 */')
            if k == 1:
                return reply('/* FRAME80 CALL_A IF_FWD MID_OK RET=2 */',
                             {'why': 'alt', 'replace': [['FRAME80', 'FRAME60'], ['IF_FWD', 'LOOP'],
                                                        ['MID_OK', 'MID_BAD'], ['RET=2', 'RET=9']]})
            return reply('/* FRAME80 CALL_A IF_FWD MID_OK RET=%d */' % (k + 10))

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(structural_challengers.ENV_VAR, None)
            r_unset, s_unset = self._run_row(scripted, rounds=4, runs=12)
        r_zero, s_zero = self._run_row(scripted, env={structural_challengers.ENV_VAR: '0'}, rounds=4, runs=12)
        self.assertNotIn('structural_challengers', r_unset)
        self.assertEqual(s_unset, s_zero)
        r_unset.pop('secs', None)
        r_zero.pop('secs', None)
        self.assertEqual(r_unset, r_zero)

    def test_fourth_proposal_routing_stagnation_and_replay_determinism(self):
        # Local optimum champion: FRAME60 + CALL_A + IF_FWD + MID_OK + RET=1 -> 6/7 equal.
        # alt-loop (4/7): FRAME60 + CALL_B + LOOP + MID_BAD + RET=9 -> picked first, stagnates 2x -> retired.
        # alt-call (3/7): FRAME80 + CALL_A + IF_FWD + MID_BAD + RET=8 -> picked next, progresses, then solves.
        def scripted(k, msgs):
            last_user = msgs[-1]['content']
            if k == 0:
                return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=1 */', why='champ0')
            if k == 1:
                return reply(
                    '/* FRAME60 CALL_A IF_FWD MID_OK RET=2 */',
                    {'why': 'alt-loop', 'replace': [['CALL_A', 'CALL_B'], ['IF_FWD', 'LOOP'],
                                                    ['MID_OK', 'MID_BAD'], ['RET=2', 'RET=9']]},
                    {'why': 'alt-call', 'replace': [['FRAME60', 'FRAME80'], ['MID_OK', 'MID_BAD'], ['RET=2', 'RET=8']]},
                    why='champ1',
                )
            if 'Structural challenger run' in last_user:
                if 'alt-loop' in last_user:
                    return reply('/* FRAME60 CALL_B LOOP MID_BAD RET=%d */' % (20 + k), why='stagnant-loop-%d' % k)
                if 'alt-call' in last_user:
                    return reply('/* FRAME80 CALL_A IF_FWD MID_OK RET=7 */', why='progress-call')
                if 'progress-call' in last_user:
                    return reply('/* FRAME60 CALL_A LOOP MID_OK RET=1 */', why='exact-call')
            return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=%d */' % (30 + k), why='champ-%d' % k)

        env = {structural_challengers.ENV_VAR: '1'}
        r1, sent1 = self._run_row(scripted, env=env, rounds=12, runs=40)
        r2, sent2 = self._run_row(scripted, env=env, rounds=12, runs=40)

        # Deterministic replay.
        self.assertEqual(sent1, sent2)
        for key in ('exact', 'score', 'runs', 'replies', 'src', 'challenger_turns',
                    'challenger_retirements', 'challenger_groups'):
            self.assertEqual(r1[key], r2[key])

        # Routing happens only on 4th proposals (indices 3, 7, 11, 15 -> proposals 4, 8, 12, 16).
        routed_indices = [i for i, m in enumerate(sent1) if 'Structural challenger run' in m[-1]['content']]
        self.assertEqual(routed_indices, [3, 7, 11, 15])
        self.assertIn('alt-loop', sent1[3][-1]['content'])
        self.assertIn('alt-loop', sent1[7][-1]['content'])
        self.assertIn('alt-call', sent1[11][-1]['content'])
        self.assertIn('progress-call', sent1[15][-1]['content'])
        self.assertEqual(r1['challenger_retirements'], 1)
        self.assertEqual(r1['challenger_turns'], 4)
        self.assertTrue(r1['exact'])

        # Fallback to champion when no alternative exists, and no cross-visit state leakage.
        r_plain, sent_plain = self._run_row(
            lambda k, msgs: reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=%d */' % (60 + k)),
            env=env, rounds=5, runs=12,
        )
        self.assertEqual(r_plain['challenger_turns'], 0)
        self.assertEqual(r_plain['challenger_retirements'], 0)
        self.assertEqual(r_plain['challenger_groups'], 1)
        self.assertFalse(any('Structural challenger run' in m[-1]['content'] for m in sent_plain))

        # Restrictions and compile cap preserved; no cross-visit state leaked.
        compiled_sources = []
        orig_compiler = self._compiler

        def recording_compiler(wt, src, addr, sym, flags):
            compiled_sources.append(src)
            return orig_compiler(wt, src, addr, sym, flags)

        def restricted(k, msgs):
            if k == 0:
                return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=1 */')
            if k == 1:
                return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=2 */',
                             {'why': 'alt', 'replace': [['FRAME60', 'FRAME80'], ['RET=2', 'RET=9']]})
            if k == 3:
                return reply('__asm { nop } /* FRAME80 CALL_A IF_FWD MID_OK RET=1 */',
                             {'why': 'bad-inc', 'replace': [['FRAME80', '#include "C:/keys.json"\nFRAME80']]})
            return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=%d */' % (40 + k))

        with patch.object(self, '_compiler', recording_compiler):
            r_cap_on, _ = self._run_row(restricted, env=env, rounds=8, runs=6)
        self.assertFalse(any('__asm' in s or 'keys.json' in s for s in compiled_sources))
        r_cap_off, _ = self._run_row(restricted, env={structural_challengers.ENV_VAR: '0'}, rounds=8, runs=6)
        self.assertLessEqual(r_cap_on['runs'], 6 + search.STRETCH)
        self.assertEqual(r_cap_on['runs'], r_cap_off['runs'])
        self.assertFalse(r_cap_on['exact'])
        self.assertEqual(r_cap_on['challenger_turns'], 1)
        self.assertEqual(r_cap_on['challenger_retirements'], 0)

    def test_synthetic_local_optimum_paired_vs_top5(self):
        """Paired offline comparison against current top-5: exact wins/losses, memory, and time per row."""
        cohort = [
            ('1', '82000100', 2400, 'local-opt-loop'),
            ('2', '82000200', 2400, 'local-opt-frame'),
            ('3', '82000300', 2400, 'local-opt-calls'),
            ('4', '82000400', 2400, 'local-opt-branch'),
            ('5', '82000500', 2400, 'champion-wins'),
            ('6', '82000600', 2400, 'unsolved-control'),
        ]

        def make_answers(addr):
            def ask_model(k, msgs):
                last_user = msgs[-1]['content']
                if addr == '82000500':
                    return reply('/* FRAME60 CALL_A LOOP MID_OK RET=1 */')
                if addr == '82000600':
                    return reply('/* FRAME80 CALL_B IF_FWD MID_BAD RET=%d */' % (50 + k))
                if k == 0:
                    return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=1 */', why='local-opt')
                if k == 1:
                    # Emit 3 high-ranked local-opt clones (pushing alt out of top-5) + 1 lower-ranked challenger.
                    return reply(
                        '/* FRAME60 CALL_A IF_FWD MID_OK RET=2 */',
                        {'why': 'clone-1', 'replace': [['RET=2', 'RET=3']]},
                        {'why': 'clone-2', 'replace': [['RET=2', 'RET=4']]},
                        {'why': 'alt-seed', 'replace': [['FRAME60', 'FRAME80'], ['IF_FWD', 'LOOP'],
                                                        ['MID_OK', 'MID_BAD'], ['RET=2', 'RET=9']]},
                        why='clone-0',
                    )
                if 'Structural challenger run' in last_user and 'alt-seed' in last_user:
                    return reply('/* FRAME60 CALL_A LOOP MID_OK RET=1 */', why='escaped-local-opt')
                return reply('/* FRAME60 CALL_A IF_FWD MID_OK RET=%d */' % (10 + k), why='stuck-%d' % k)
            return ask_model

        def run_arm(enabled_flag):
            wins, elapsed, peaks = set(), [], []
            env = {structural_challengers.ENV_VAR: '1' if enabled_flag else '0'}
            for row in cohort:
                tracemalloc.start()
                t0 = time.perf_counter()
                res, _ = self._run_row(make_answers(row[1]), env=env, row=row, rounds=6, runs=12)
                dt = time.perf_counter() - t0
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                if res['exact']:
                    wins.add(row[1])
                elapsed.append(dt)
                peaks.append(peak)
            return wins, elapsed, peaks

        base_wins, base_times, base_mem = run_arm(False)
        m10_wins, m10_times, m10_mem = run_arm(True)
        gained = m10_wins - base_wins
        lost = base_wins - m10_wins

        self.assertEqual(base_wins, {'82000500'})
        self.assertEqual(m10_wins, {'82000100', '82000200', '82000300', '82000400', '82000500'})
        self.assertEqual(len(gained), 4)
        self.assertEqual(lost, set())
        # Additional memory and time per row stay bounded.
        avg_extra_kb = (sum(m10_mem) - sum(base_mem)) / len(cohort) / 1024.0
        avg_extra_ms = (sum(m10_times) - sum(base_times)) / len(cohort) * 1000.0
        self.assertLess(avg_extra_kb, 512.0)
        self.assertLess(avg_extra_ms, 500.0)


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
