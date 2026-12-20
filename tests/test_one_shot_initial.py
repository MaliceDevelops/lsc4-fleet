"""Offline tests and paired M02-alone measures for M13 one-shot cold-row prompts in Search."""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lsc4fleet.core import config
from lsc4fleet.matching import compile_compare, coverage_feedback, harness, model_calls, one_shot_initial, search
from tests import harnessparts
from tests.test_structural_feedback import stock


START = 0x82000000
BLR = 0x4e800020
BCTR = 0x4e800420
BCTRL = 0x4e800421


def _bl(pc, target):
    return (18 << 26) | ((target - pc) & 0x03fffffc) | 1


def _b(pc, target):
    return (18 << 26) | ((target - pc) & 0x03fffffc)


def _bc(pc, target):
    return (16 << 26) | (12 << 21) | (2 << 16) | ((target - pc) & 0xfffc)


def large_target(start=START, count=520, switch=False, unknown=False):
    rows = []

    def pc():
        return start + 4 * len(rows)

    def add(word, text, note=''):
        rows.append((word, text, note))

    add(0x9421ff60, 'stwu r1, -0xa0(r1)')
    add(0x7c3f1b78, 'mr r31, r3')
    add(_bl(pc(), 0x82100000), 'bl 0x82100000', 'Sub_82100000')
    add(0x907f0020, 'stw r3, 0x20(r31)')
    add(0x909f0024, 'stw r4, 0x24(r31)')
    add(_bc(pc(), start + 4 * 20), 'beq 0x%08X' % (start + 4 * 20))
    add(_bl(pc(), 0x82100200), 'bl 0x82100200', 'Sub_82100200')
    add(_b(pc(), start + 4 * 40), 'b 0x%08X' % (start + 4 * 40))
    add(0x4d820020, 'beqlr cr6')
    if switch:
        add(0x7d4b502e, 'lwzx r10, r11, r10')
        add(0x7d4903a6, 'mtctr r10')
        add(BCTR, 'bctr')
        add(start + 4 * 44, '.long 0x%08X' % (start + 4 * 44))
        add(start + 4 * 48, '.long 0x%08X' % (start + 4 * 48))
    if unknown:
        add(BCTRL, 'bctrl')
        add(0x48000003, 'bla 0')
        add(0x01010088, '.long 0x01010088')
        add(BCTR, 'bctr')
    add(BLR, 'blr')
    while len(rows) < count:
        add(0x60000000, 'nop')
    return rows


def packet_for(start, rows, header=True):
    if header:
        lines = ['Function 0x%08X, %d bytes (%d instructions).' % (start, 4 * len(rows), len(rows)),
                 one_shot_initial.TITLE]
    else:
        lines = []
    for i, (word, text, note) in enumerate(rows):
        lines.append('%08X  %08x  %-34s %s' % (start + 4 * i, word, text, note))
    return '\n'.join(lines + ['', 'Matched examples:', '', 'none']) + '\n'


def reply(src, addr='82000000', sym=None, flags='/O2'):
    return '```cpp\n%s\n```\nsymbol: %s\nflags: %s' % (src, sym or 'Sub_' + addr, flags)


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.rows = large_target(switch=True, unknown=True)
        self.packet = packet_for(START, self.rows)
        self.target = one_shot_initial.target_from_packet(self.packet, '82000000', 4 * len(self.rows))

    def test_checked_target_anchors_order_and_switches(self):
        self.assertIsNotNone(self.target)
        a = self.target.anchors
        self.assertEqual(a.calls, ((8, '82100000'), (24, '82100200')))
        self.assertEqual(a.exits, ((32, 'beqlr cr6'), (72, 'blr')))
        self.assertIn((20, 0x50), a.branches)
        self.assertIn((28, 0xA0), a.branches)
        self.assertEqual(len(a.switches), 1)
        sw = a.switches[0]
        self.assertEqual((sw.offset, sw.table), (44, 48))
        self.assertEqual(sw.entries, ((0, 0xB0), (1, 0xC0)))
        self.assertEqual(a.stores, ((12, 16, 2),))
        self.assertIn('Sub_82100000', self.packet)
        rendered = one_shot_initial._switch_text(a.switches)
        self.assertIn('inline table +0x30: 0->+0xB0, 1->+0xC0', rendered)

    def test_uncertain_targets_never_fabricate_known_callees(self):
        a = self.target.anchors
        joined = '; '.join(a.unknown)
        self.assertIn('+0x%X indirect call (target unknown)' % (4 * 14), joined)
        self.assertIn('+0x%X direct call target unknown' % (4 * 15), joined)
        self.assertIn('+0x%X bctr target unknown' % (4 * 17), joined)
        self.assertIn('1 undecoded target word(s)', joined)
        self.assertNotIn('Sub_00000000', joined)
        prompt = one_shot_initial.first_prompt(self.target)
        self.assertNotIn('Sub_00000000', prompt.user)
        self.assertIn('Unknown or indirect:', prompt.user)

    def test_switch_without_inline_table_keeps_mapping_unknown(self):
        rows = large_target(count=520, switch=True)
        # Turn the two table words into instructions, leaving mtctr+lwzx dispatch.
        rows[12] = (0x60000000, 'nop', '')
        rows[13] = (0x60000000, 'nop', '')
        t = one_shot_initial.target_from_packet(packet_for(START, rows), '82000000', 4 * len(rows))
        sw = t.anchors.switches[0]
        self.assertEqual((sw.table, sw.entries), (None, ()))
        self.assertIn('table targets not inline or unverified', one_shot_initial._switch_text(t.anchors.switches))

    def test_truncated_or_inconsistent_packets_fall_back(self):
        rows = large_target(count=520)
        good = packet_for(START, rows)
        lines = good.splitlines()
        cases = [
            '\n'.join(lines[:-5]),                                  # truncated rows
            good.replace('2080 bytes (520 instructions)', '2076 bytes (519 instructions)'),
            good.replace(lines[2 + 5], lines[2 + 4]),               # duplicate/gapped pc
            good.replace('Function 0x82000000', 'Function 0x82000004'),
            good.replace('\n\nMatched examples:', '\n82000820  60000000  nop\n\nMatched examples:'),
            'the packet Base budget per pass: 10 compiles.',
            '',
            None,
        ]
        for text in cases:
            with self.subTest(text=str(text)[:60]):
                self.assertIsNone(one_shot_initial.target_from_packet(text))
        self.assertIsNotNone(one_shot_initial.target_from_packet(good, '82000000', 4 * len(rows)))
        self.assertIsNone(one_shot_initial.target_from_packet(good, '82001000', 4 * len(rows)))
        self.assertIsNone(one_shot_initial.target_from_packet(good, '82000000', 4 * len(rows) - 4))

    def test_small_or_bad_target_never_builds_first_prompt(self):
        rows = large_target(count=16)
        t = one_shot_initial.target_from_packet(packet_for(START, rows), '82000000', 4 * len(rows))
        self.assertIsNotNone(t)
        self.assertIsNone(one_shot_initial.first_prompt(t))
        self.assertIsNone(one_shot_initial.first_prompt(None))
        self.assertIsNone(one_shot_initial.retry_prompt(t))
        self.assertFalse(one_shot_initial.eligible(2047))
        self.assertTrue(one_shot_initial.eligible(2048))

    def test_first_prompt_is_compact_and_requests_one_complete_source(self):
        prompt = one_shot_initial.first_prompt(self.target)
        self.assertNotIn('HOW-TO-MATCH', prompt.system)
        self.assertNotIn('Matched examples', prompt.user)
        self.assertIn('Proven target anchors', prompt.user)
        self.assertIn('Calls in order: +0x8 Sub_82100000, +0x18 Sub_82100200.', prompt.user)
        self.assertIn('Branch regions:', prompt.user)
        self.assertIn('Switch regions:', prompt.user)
        self.assertIn('Stores: +0xC..+0x10 (2 stores).', prompt.user)
        self.assertIn('Checked target (original checked listing):', prompt.user)
        self.assertIn('82000000  9421ff60  stwu r1, -0xa0(r1)', prompt.user)
        self.assertIn('one complete source', prompt.user)
        self.assertIn('No placeholder code', prompt.user)
        self.assertIn('do not send a plan', prompt.user)
        self.assertNotIn('sectional', prompt.user.lower())
        full = harness.RULES + '## Guide\n' + 'x' * 3000 + search.FORMAT + self.packet
        self.assertLess(len(prompt.system) + len(prompt.user), len(full))

    def test_opt_in_precedence_and_worker_setting(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('LSC4_ONE_SHOT_INITIAL', None)
            self.assertFalse(one_shot_initial.enabled())
            self.assertTrue(one_shot_initial.enabled(info={'one_shot_initial': True}))
            self.assertTrue(one_shot_initial.enabled(args=types.SimpleNamespace(one_shot_initial=True)))
            with patch.dict(os.environ, {'LSC4_ONE_SHOT_INITIAL': '1'}):
                self.assertTrue(one_shot_initial.enabled())
            with patch.dict(os.environ, {'LSC4_ONE_SHOT_INITIAL': '0'}):
                self.assertFalse(one_shot_initial.enabled(info={'one_shot_initial': True}))
        settings = {'agents': [{'name': 'a', 'connect': 'direct', 'base_url': 'http://x', 'model': 'm',
                                'one_shot_initial': True}]}
        with patch.object(config, 'keys', return_value={}):
            self.assertTrue(config.workers(settings)['a']['one_shot_initial'])

    def test_declaration_extraction_and_missing_fallback(self):
        src = ('#include "common.h"\nstruct S { int a; };\nextern "C" void Sub_82100000();\n'
               'void helper() { int local = 1; }\nvoid Sub_82000000() { }\n')
        decl = one_shot_initial._declarations(src)
        self.assertIn('#include "common.h"', decl)
        self.assertIn('struct S { int a; };', decl)
        self.assertIn('extern "C" void Sub_82100000();', decl)
        self.assertNotIn('local = 1', decl)
        retry = one_shot_initial.retry_prompt(self.target, None)
        self.assertIn('Essential declarations:', retry.user)
        self.assertIn('Target callees: Sub_82100000, Sub_82100200.', retry.user)
        self.assertIn('Missing behavior:', retry.user)
        self.assertIn('No compiling source yet.', retry.user)
        self.assertNotIn('Lined up:', retry.user)
        self.assertNotIn('Differences:', retry.user)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ)
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop('LSC4_ONE_SHOT_INITIAL', None)
        self.guide = '## Guide\n- special guide line'

    def run_row(self, answers, *, rows=None, packet=None, addr='82000000', start=START, size=None, rounds=6,
                enabled=None, info=None, seed_file=None, clock=None, guide=None, cov=True):
        rows = rows or large_target(start)
        game = [text for _, text, _ in rows]
        packet = packet if packet is not None else packet_for(start, rows)
        size = size if size is not None else 4 * len(rows)
        sent, efforts, modes, seen = [], [], [], {'builds': 0, 'first_compile': None, 'first_prompt_chars': None}
        clock = clock or [0.0]
        t_start = [clock[0]]

        def fake_time():
            return clock[0]

        meta = {'clock': clock, 'seen': seen, 'sent': sent, 'modes': modes, 'efforts': efforts,
                't_start': t_start, 'fake_t': None}

        fake_t = types.SimpleNamespace(time=fake_time, sleep=lambda s: None,
                                       strftime=model_calls.time.strftime, monotonic=fake_time)
        meta['fake_t'] = fake_t

        def ask(worker, msgs, usage, effort=None, **kwargs):
            clock[0] += 1.5
            efforts.append(effort)
            modes.append(getattr(model_calls.CALLER, 'variants', None))
            sent.append([dict(m) for m in msgs])
            if seen['first_prompt_chars'] is None:
                seen['first_prompt_chars'] = sum(len(m['content']) for m in msgs)
            usage[0] += 10
            k = len(sent) - 1
            return answers(k, msgs) if callable(answers) else answers[min(k, len(answers) - 1)]

        def compiler(wt, src, a, sym, flags):
            seen['builds'] += 1
            if 'FAILBUILD' in src:
                return 'x.cpp(1) : error C2065: bad'
            if 'EXACT' in src:
                mine, exact = list(game), True
            elif 'ANCHOR80' in src:
                mine = list(game)
                for i, text in enumerate(mine):
                    if text == 'nop':
                        mine[i] = 'addi r3, r3, 1'
                        break
                exact = False
            else:
                mine, exact = game[:3] + ['blr'], False
            pairs = [(mine[i] if i < len(mine) else '', game[i] if i < len(game) else '')
                     for i in range(max(len(mine), len(game)))]
            accepted = [i for i, (u, v) in enumerate(pairs) if u == v and u]
            out = stock(pairs, address=int(a, 16), symbol='Sub_' + a, accepted=accepted, exact=exact)
            if seen['first_compile'] is None and compile_compare.score(out)[1]:
                seen['first_compile'] = (seen['builds'], round(clock[0] - t_start[0], 4))
            return out

        with tempfile.TemporaryDirectory() as d:
            Path(d, 'w/harness').mkdir(parents=True)
            if seed_file:
                Path(d, addr + '-codex.cpp').write_text(seed_file)
            args = types.SimpleNamespace(worker='w', issue='1', wt='', seed=bool(seed_file), rounds=rounds,
                                         passes=1, coverage_feedback=cov)
            backend = {'loop': 'search', 'coverage_feedback': cov}
            if info:
                backend.update(info)
            env = {} if enabled is None else {'LSC4_ONE_SHOT_INITIAL': '1' if enabled else '0'}
            with (patch.dict(os.environ, env),
                  harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a: packet, ask=ask,
                                     compile_text=compiler, BACKENDS={'w': backend}),
                  patch.object(harness, 'time', fake_t), patch.object(search, 'time', fake_t),
                  patch.object(model_calls, 'time', fake_t)):
                t_start[0] = clock[0]
                res = harness.work(args, self.guide if guide is None else guide, {}, ['-', addr, size, ''])
            ev = [json.loads(line) for line in Path(d, 'w/harness/events.jsonl').read_text(encoding='utf-8').splitlines()]
            meta['log'] = json.loads(Path(d, 'w/harness/%s.json' % addr).read_text(encoding='utf-8')) if sent else []
        meta['errors'] = sum(1 for e in ev if e['what'] in ('empty', 'format'))
        meta['ev'] = ev
        return res, sent, ev, meta

    def test_first_prompt_routing_and_blank_retry(self):
        os.environ['LSC4_ONE_SHOT_INITIAL'] = '1'
        res, sent, ev, meta = self.run_row(['', reply('// 0x82000000: EXACT', 'EXACT')])
        self.assertTrue(res['exact'])
        self.assertTrue(res['one_shot_initial'])
        self.assertEqual(res['one_shot_retries'], 1)
        self.assertEqual(res['runs'], 1)
        self.assertEqual(meta['modes'][:2], [0, 0])
        first = sent[0]
        self.assertEqual(len(first), 2)                       # no planning turn before the source
        self.assertIn('Proven target anchors', first[1]['content'])
        self.assertIn('one complete source', first[1]['content'])
        self.assertNotIn('special guide line', first[0]['content'])
        self.assertNotIn('Proven target anchors', sent[1][1]['content'])
        self.assertLess(sum(len(m['content']) for m in sent[1]),
                        sum(len(m['content']) for m in sent[0]))
        self.assertIn('Reply with exactly one ```cpp block', sent[1][0]['content'])
        self.assertLess(len(sent[1][0]['content']), len(first[0]['content']))
        self.assertEqual(len(sent[1]), 2)                     # stale turns dropped on retry
        self.assertIn('Essential declarations:', sent[1][1]['content'])
        self.assertIn('Checked target (original checked listing):', sent[1][1]['content'])
        self.assertIn('Best source so far: none yet.', sent[1][1]['content'])
        self.assertIn('Missing behavior:', sent[1][1]['content'])
        self.assertNotIn('Lined up:', sent[1][1]['content'])
        self.assertNotIn('Differences:', sent[1][1]['content'])
        self.assertIn('Send one complete file, no variants.', sent[1][1]['content'])
        self.assertEqual([e['what'] for e in ev], ['start', 'empty', 'compile', 'done'])
        self.assertIsNotNone(res['one_shot_first_compile_secs'])
        self.assertEqual(res['one_shot_first_compile_runs'], 1)

    def test_failed_compiles_restore_full_context_with_diagnostics(self):
        answers = [reply('// 0x82000000: FAILBUILD first'), reply('// 0x82000000: FAILBUILD second'),
                   reply('// 0x82000000: EXACT')]
        res, sent, _, _ = self.run_row(answers, enabled=True)
        self.assertTrue(res['exact'])
        self.assertTrue(res['one_shot_compile_fallback'])
        self.assertEqual(res['one_shot_first_compile_runs'], 3)
        self.assertNotIn('special guide line', sent[1][0]['content'])
        self.assertIn('special guide line', sent[2][0]['content'])
        self.assertIn('Matched examples:', sent[2][1]['content'])
        self.assertIn('error C2065', sent[2][-1]['content'])

    def test_retry_is_one_turn_and_keeps_checked_literals(self):
        packet = packet_for(START, large_target()).replace(
            'Matched examples:', 'Image reads (verify literals):\nconstant 12345\nMatched examples: OMIT_ME')
        answers = ['', reply('// 0x82000000: STUB'), reply('// 0x82000000: EXACT')]
        res, sent, _, meta = self.run_row(answers, packet=packet, enabled=True)
        self.assertEqual(res['one_shot_retries'], 1)
        self.assertEqual(meta['modes'], [0, 0, 3])
        for messages in sent[:2]:
            self.assertIn('constant 12345', messages[1]['content'])
            self.assertNotIn('OMIT_ME', messages[1]['content'])
        self.assertIn('Lined up:', sent[2][-1]['content'])
        self.assertIn('variant blocks', sent[2][0]['content'])
        self.assertFalse(one_shot_initial._is_mtctr(0x7c0803a6, 'mtlr'))

    def test_retry_after_format_failure_keeps_best_and_missing_behavior(self):
        env_rows = large_target()
        os.environ['LSC4_ONE_SHOT_INITIAL'] = '1'
        answers = [
            reply('// 0x82000000: STUB'),
            'I will only describe the function.',             # format failure after a compiled best
            reply('// 0x82000000: EXACT', 'EXACT'),
        ]
        res, sent, ev, meta = self.run_row(answers, rows=env_rows)
        self.assertTrue(res['exact'])
        self.assertEqual(res['one_shot_retries'], 1)
        self.assertEqual(res['runs'], 2)
        self.assertEqual(len(sent), 3)
        self.assertIn('Lined up:', sent[1][-1]['content'])    # normal feedback after the first compile
        retry = sent[2]
        self.assertEqual(len(retry), 2)
        self.assertIn('Best source so far (', retry[1]['content'])
        self.assertIn('STUB', retry[1]['content'])
        self.assertIn('Missing behavior:', retry[1]['content'])
        self.assertIn('Coverage:', retry[1]['content'])
        self.assertIn('Essential declarations:', retry[1]['content'])
        self.assertNotIn('Lined up:', retry[1]['content'])
        self.assertNotIn('Differences:', retry[1]['content'])
        self.assertNotIn('Run 1,', retry[1]['content'])
        self.assertNotIn('special guide line', retry[0]['content'])
        self.assertEqual(meta['modes'][:3], [0, 3, 0])
        self.assertIn('Send one complete file, no variants.', retry[1]['content'])
        self.assertEqual([e['what'] for e in ev], ['start', 'compile', 'format', 'compile', 'done'])

    def test_disabled_and_short_and_seeded_paths_are_unchanged(self):
        rows = large_target(count=520)
        answers = [reply('// 0x82000000: EXACT', 'EXACT')]
        off, off_sent, _, _ = self.run_row(answers, rows=rows, enabled=False)
        unset, unset_sent, _, _ = self.run_row(answers, rows=rows, enabled=None)
        self.assertEqual(off_sent, unset_sent)
        self.assertNotIn('one_shot_initial', off)
        self.assertIn(harness.RULES, off_sent[0][0]['content'])
        self.assertIn('special guide line', off_sent[0][0]['content'])

        small_rows = large_target(count=16)
        small_on, small_on_sent, _, _ = self.run_row(answers, rows=small_rows, enabled=True, size=64)
        small_off, small_off_sent, _, _ = self.run_row(answers, rows=small_rows, enabled=False, size=64)
        self.assertEqual(small_on_sent, small_off_sent)
        self.assertNotIn('one_shot_initial', small_on)
        self.assertTrue(small_on['exact'])

        seed_src = '// 0x82000000: SEED\nvoid Sub_82000000() { }'
        seeded_on, seeded_on_sent, _, _ = self.run_row(answers, rows=rows, enabled=True, seed_file=seed_src)
        seeded_off, seeded_off_sent, _, _ = self.run_row(answers, rows=rows, enabled=False, seed_file=seed_src)
        self.assertEqual(seeded_on_sent, seeded_off_sent)
        self.assertNotIn('one_shot_initial', seeded_on)
        self.assertTrue(seeded_on['exact'])
        self.assertIn('SEED', seeded_on_sent[0][1]['content'])

    def test_invalid_or_truncated_packet_falls_back_to_existing_prompt(self):
        rows = large_target()
        truncated = packet_for(START, rows).rsplit('\n', 6)[0]    # remove target rows from the end
        answers = [reply('// 0x82000000: EXACT', 'EXACT')]
        on, on_sent, _, _ = self.run_row(answers, rows=rows, packet=truncated, enabled=True)
        off, off_sent, _, _ = self.run_row(answers, rows=rows, packet=truncated, enabled=False)
        self.assertEqual(on_sent, off_sent)
        self.assertNotIn('one_shot_initial', on)
        self.assertTrue(on['exact'])
        self.assertIn('special guide line', on_sent[0][0]['content'])

    def test_source_checks_budget_and_token_cap_survive_compacted_prompt(self):
        os.environ['LSC4_ONE_SHOT_INITIAL'] = '1'
        cap = model_calls.MAX_TOKENS
        answers = [reply('// 0x82000000: EXACT\n__asm { nop }', 'EXACT'),
                   reply('// 0x82000000: EXACT', 'EXACT')]
        res, sent, ev, meta = self.run_row(answers, rounds=3)
        self.assertTrue(res['exact'])
        self.assertEqual(meta['modes'][:2], [0, 0])
        self.assertEqual(ev[1]['what'], 'banned')               # not compiled, source checks preserved
        self.assertEqual(meta['seen']['builds'], 1)
        self.assertEqual(model_calls.MAX_TOKENS, cap)
        self.assertLessEqual(res['runs'], search.budget(4 * len(large_target()), {}))
        self.assertTrue(res['one_shot_initial'])
        self.assertIsNotNone(res['one_shot_prompt_chars'])


class OfflineABMeasureTests(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ)
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop('LSC4_ONE_SHOT_INITIAL', None)
        self.guide = '## Guide\n' + ('- guidance line\n' * 400)

    def _suite(self, enabled):
        results = []
        for i in range(2):
            start = START + i * 0x1000
            addr = '%08X' % start
            rows = large_target(start)
            game = [text for _, text, _ in rows]
            packet = packet_for(start, rows)
            sent, state = [], {'stage': 0, 'builds': 0, 'clock': 0.0, 't0': 0.0, 'first': None}

            def ask(worker, msgs, usage, effort=None, _state=state, _enabled=enabled, _addr=addr):
                _state['clock'] += 1.5
                sent.append([dict(m) for m in msgs])
                _state['stage'] += 1
                if _enabled:
                    if _state['stage'] == 1:
                        return reply('// 0x%08X: ANCHOR80\nvoid Sub_%s() { }' % (start, _addr), _addr)
                    return reply('// 0x%08X: EXACT\nvoid Sub_%s() { }' % (start, _addr), _addr)
                if _state['stage'] == 1:
                    return 'Plan: I will reconstruct this function.'      # malformed first reply
                if _state['stage'] == 2:
                    return reply('// 0x%08X: STUB\nvoid Sub_%s() { }' % (start, _addr), _addr)
                if _state['stage'] == 3:
                    return reply('// 0x%08X: ANCHOR80\nvoid Sub_%s() { }' % (start, _addr), _addr)
                return reply('// 0x%08X: EXACT\nvoid Sub_%s() { }' % (start, _addr), _addr)

            def compiler(wt, src, a, sym, flags, _state=state):
                _state['builds'] += 1
                if 'EXACT' in src:
                    mine, exact = list(game), True
                elif 'ANCHOR80' in src:
                    mine = list(game)
                    for j, text in enumerate(mine):
                        if text == 'nop':
                            mine[j] = 'addi r3, r3, 1'
                            break
                    exact = False
                else:
                    mine, exact = game[:3] + ['blr'], False
                pairs = [(mine[j] if j < len(mine) else '', game[j] if j < len(game) else '')
                         for j in range(max(len(mine), len(game)))]
                accepted = [j for j, (u, v) in enumerate(pairs) if u == v and u]
                out = stock(pairs, address=int(a, 16), symbol='Sub_' + a, accepted=accepted, exact=exact)
                if _state['first'] is None and compile_compare.score(out)[1]:
                    _state['first'] = round(_state['clock'] - _state['t0'], 2)
                return out

            def fake_time(_state=state):
                return _state['clock']

            fake_t = types.SimpleNamespace(time=fake_time, sleep=lambda s: None,
                                           strftime=model_calls.time.strftime, monotonic=fake_time)
            with tempfile.TemporaryDirectory() as d:
                Path(d, 'w/harness').mkdir(parents=True)
                args = types.SimpleNamespace(worker='w', issue='1', wt='', seed=False, rounds=6, passes=1,
                                             coverage_feedback=True)
                backend = {'loop': 'search', 'coverage_feedback': True}
                with (patch.dict(os.environ, {'LSC4_ONE_SHOT_INITIAL': '1' if enabled else '0'}),
                      harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a: packet, ask=ask,
                                         compile_text=compiler, BACKENDS={'w': backend}),
                      patch.object(harness, 'time', fake_t), patch.object(search, 'time', fake_t),
                      patch.object(model_calls, 'time', fake_t)):
                    state['t0'] = state['clock']
                    res = harness.work(args, self.guide, {}, ['-', addr, 4 * len(rows), ''])
                ev = [json.loads(line) for line in
                      Path(d, 'w/harness/events.jsonl').read_text(encoding='utf-8').splitlines()]
            results.append({
                'exact': res['exact'], 'runs': res['runs'], 'replies': res['replies'],
                'first_compile_secs': state['first'],
                'cov80_secs': res.get('cov_80_secs'), 'cov80_runs': res.get('cov_80_runs'),
                'prompt_chars': sum(len(m['content']) for m in sent[0]),
                'errors': sum(1 for e in ev if e['what'] in ('empty', 'format')),
                'one_shot': res.get('one_shot_prompt_chars'),
            })
        return results

    def test_m13_measures_against_m02_alone_on_identical_cold_rows(self):
        base = self._suite(False)
        treat = self._suite(True)
        summary = {
            'rows': len(base),
            'base_prompt_chars': sum(r['prompt_chars'] for r in base),
            'treat_prompt_chars': sum(r['prompt_chars'] for r in treat),
            'base_first_compile_secs': sum(r['first_compile_secs'] for r in base),
            'treat_first_compile_secs': sum(r['first_compile_secs'] for r in treat),
            'base_cov80_secs': sum(r['cov80_secs'] for r in base),
            'treat_cov80_secs': sum(r['cov80_secs'] for r in treat),
            'base_errors': sum(r['errors'] for r in base),
            'treat_errors': sum(r['errors'] for r in treat),
            'base_exact': sum(r['exact'] for r in base),
            'treat_exact': sum(r['exact'] for r in treat),
            'base_runs': sum(r['runs'] for r in base),
            'treat_runs': sum(r['runs'] for r in treat),
        }
        print('\nM13 Offline M02-alone A/B Summary:', summary)
        self.assertLess(summary['treat_prompt_chars'], summary['base_prompt_chars'] * 0.75)
        self.assertLess(summary['treat_first_compile_secs'], summary['base_first_compile_secs'])
        self.assertLess(summary['treat_cov80_secs'], summary['base_cov80_secs'])
        self.assertLessEqual(summary['treat_errors'], summary['base_errors'])
        self.assertGreaterEqual(summary['treat_exact'], summary['base_exact'])
        self.assertLess(summary['treat_runs'], summary['base_runs'])
        self.assertTrue(all(r['one_shot'] and r['one_shot'] < r['prompt_chars'] for r in treat))


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
