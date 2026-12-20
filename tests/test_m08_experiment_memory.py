"""Offline tests for M08 bounded cross-visit experiment memory and failed-source deduplication."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests import harnessparts
from tests import test_search as stock
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.matching import compile_compare, experiment_memory as em, harness, harness_feedback, model_calls, moonshot, search


ADDR = '82000004'
SIZE = 20
SYM = 'Sub_82000004'
FLAGS = '/O2'
GAME_WORDS = [
    '82000004  38600001  li r3, 1',
    '82000008  38800002  li r4, 2',
    '8200000c  38a00003  li r5, 3',
    '82000010  38c00004  li r6, 4',
    '82000014  4e800020  blr',
]
PACKET_WITH_WORDS = (
    'Function 0x82000004, 20 bytes (5 instructions).\n'
    "The game's words (address, word, instruction, note):\n"
    + '\n'.join(GAME_WORDS)
    + '\n\nMatched examples:\nName the function Sub_82000004 unless you know its real name.'
)


def _listing_out(mine, game=None, addr=ADDR, sym=SYM, flags=FLAGS, verdict=None):
    game = game or stock.GAME
    rows = [(mine[i] if i < len(mine) else '', game[i] if i < len(game) else '')
            for i in range(max(len(mine), len(game)))]
    lines = ['%s %08x  %-36s | %s' % ('  ' if a == b else '**', int(addr, 16) + 4 * i, a, b)
             for i, (a, b) in enumerate(rows)]
    eq = sum(a == b for a, b in rows)
    exact = (mine == game) if verdict is None else (verdict == 'EXACT')
    tag = 'EXACT' if exact else 'NOT EXACT'
    lines.append('%s %s %s: %d/%d equal, mine %d, theirs %d, same order %d%% -> %s' % (
        addr.upper(), sym, flags, eq, len(rows), len(mine), len(game),
        int(100 * eq / max(1, len(rows))), tag))
    text = '\n'.join(lines)
    out = compile_compare.Run(text)
    out.verdict = compile_compare.verdict(addr, 0 if exact else 1, out)
    return out


class PinnedEnv:
    """Self-contained temporary repo + image + compiler/policy pins for offline M08 tests."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.state = self.tmp / 'state'
        self.wt = self.tmp / 'cpp'
        self.image = self.tmp / 'image.bin'
        (self.state / 'w' / 'harness').mkdir(parents=True)
        (self.wt / 'tools').mkdir(parents=True)
        (self.wt / 'src' / 'structs').mkdir(parents=True)
        (self.wt / 'tools' / 'match.py').write_text('# stub match.py\n', encoding='utf-8')
        (self.wt / 'src' / 'common.h').write_text('typedef int s32;\n', encoding='utf-8')
        (self.wt / 'src' / 'structs' / 'foo.h').write_text('#include "../common.h"\nstruct Foo { s32 x; };\n', encoding='utf-8')
        (self.wt / 'matches.csv').write_text('address,symbol,flags\n', encoding='utf-8')
        (self.wt / 'HOW-TO-MATCH.md').write_text('# guide\n', encoding='utf-8')

        buf = bytearray(0x100)
        buf[4:4 + SIZE] = b'\x38\x60\x00\x01' * 5
        self.image.write_bytes(buf)

        self.pins_data = {
            'exe': {}, 'src': {}, 'sha': {},
            'set': {'cl': 'cl_sha_v1'},
            'usn': {}, 'xdk': 'C:/xdk', 'cl': 'C:/state/run/cl', 'ok': True,
        }
        self.compiler_err = ''
        self.tools_seen_data = {'cpp': {'commit': 'c' * 40, 'tree': 'tree_v1', 'at': 1}}
        self.boxed_val = ''
        self.image_val = str(self.image)

    def patches(self):
        return [
            patch.dict(os.environ, {'LSC4_EXPERIMENT_MEMORY': '1'}),
            patch.object(harness, 'STATE_DIR', str(self.state)),
            patch.object(runner, 'image', lambda s=None: self.image_val),
            patch.object(runner, 'boxed', lambda s=None: self.boxed_val),
            patch.object(pinning, 'pins', lambda: dict(self.pins_data, set=dict(self.pins_data['set']))),
            patch.object(pinning, 'compiler_changed', lambda s=None: self.compiler_err),
            patch.object(tools_hold, 'tools_seen', lambda: dict(self.tools_seen_data)),
            patch.object(tools_hold, 'flags_held', lambda wt: ''),
        ]


class ExperimentMemoryUnitTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('LSC4_EXPERIMENT_MEMORY', None)

    def test_opt_in_defaults_and_overrides(self):
        self.assertFalse(em.enabled())
        with em.row_scope(True):
            self.assertTrue(em.enabled())
            with patch.dict(os.environ, {'LSC4_EXPERIMENT_MEMORY': '0'}):
                self.assertFalse(em.enabled())
        with patch.dict(os.environ, {'LSC4_EXPERIMENT_MEMORY': '1'}):
            self.assertTrue(em.enabled({'experiment_memory': False}))
        self.assertTrue(em.enabled({'experiment_memory': True}))
        self.assertFalse(em.enabled({'experiment_memory': False}))
        self.assertTrue(em.enabled(None, types.SimpleNamespace(experiment_memory=True)))

        with patch('lsc4fleet.matching.moonshot.os.path.exists', return_value=True), \
                patch.object(config, 'git', side_effect=['moonshot\n', 'main\n']):
            with moonshot.row({'moonshot': True}):
                self.assertTrue(em.enabled())
            with moonshot.row({'moonshot': True}):
                self.assertFalse(em.enabled())

    def test_opt_out_search_work_row_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            calls = []
            bad_src = '// 0x82000004: bad\n#include "common.h"\nvoid Sub_82000004() { oops; }\n'
            ans = '```cpp\n%s```\nsymbol: %s\nflags: /O2\ntry: test\n' % (bad_src, SYM)

            def compile_fn(wt, src, addr, sym, flags):
                calls.append((src, sym, flags))
                return 'x.cpp(1) : error C2065: oops'

            with patch.dict(os.environ, {'LSC4_EXPERIMENT_MEMORY': '0'}), \
                    patch.object(harness, 'STATE_DIR', str(env.state)), \
                    patch.object(harness, 'MAPLE', str(env.state)), \
                    patch.object(harness, 'BACKENDS', {'w': {'loop': 'search'}}), \
                    patch.object(harness, 'profile_packet', return_value=(PACKET_WITH_WORDS, '', 0)), \
                    patch.object(compile_compare, 'compile_text', side_effect=compile_fn), \
                    patch.object(model_calls, 'ask', return_value=ans):
                args = types.SimpleNamespace(worker='w', issue='1', wt=str(env.wt), seed=False, rounds=1, passes=1)
                r1 = search.work_row(args, '', {}, (1, ADDR, SIZE, ''))
                r2 = search.work_row(args, '', {}, (1, ADDR, SIZE, ''))
            self.assertEqual(len(calls), 2)
            self.assertNotIn('experiment_memory', r1)
            self.assertNotIn('avoided_builds', r2)
            self.assertFalse((env.state / 'experiment_memory').exists())

    def test_all_seven_pin_invalidations_and_dedup_hit(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            src = '// 0x82000004: test\n#include "structs/foo.h"\nvoid Sub_82000004() { Foo f; f.x = 1; }\n'
            fail_out = _listing_out(['li r3, 9', 'li r4, 2', 'li r5, 3', 'li r6, 4', 'blr'])

            with env.patches()[0], env.patches()[1], env.patches()[2], env.patches()[3], \
                    env.patches()[4], env.patches()[5], env.patches()[6], env.patches()[7]:
                m1 = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertTrue(m1.pin_ctx.certain)
                m1.record(src=src, sym=SYM, flags=FLAGS, why='set f.x', out=fail_out,
                          rank=0.8, score_delta=0.8, best_delta=0.8, listing_fp='abc123def456')

                # 1. Exact agreement hits cache and avoids compile
                m2 = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                hit = m2.lookup_failed(src, SYM, FLAGS)
                self.assertIsNotNone(hit)
                self.assertFalse(compile_compare.score(hit)[2])
                self.assertEqual(m2.avoided_builds, 1)

                # 2. Source bytes changed (even trailing space) -> invalidated
                self.assertIsNone(m2.lookup_failed(src + ' ', SYM, FLAGS))

                # 3. Flags changed -> invalidated
                self.assertIsNone(m2.lookup_failed(src, SYM, '/O1'))

                # 4. Symbol changed -> invalidated
                self.assertIsNone(m2.lookup_failed(src, 'Other_82000004', FLAGS))

                # 5. Headers changed (both direct common.h via transitive structs/foo.h, and structs/foo.h) -> invalidated
                (env.wt / 'src' / 'common.h').write_text('typedef long s32;\n', encoding='utf-8')
                self.assertIsNone(m2.lookup_failed(src, SYM, FLAGS))
                (env.wt / 'src' / 'common.h').write_text('typedef int s32;\n', encoding='utf-8')
                self.assertIsNotNone(m2.lookup_failed(src, SYM, FLAGS))

                # 6a. Target changed: size
                m_bad_size = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE + 4, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_bad_size.lookup_failed(src, SYM, FLAGS))
                self.assertGreater(m_bad_size.pin_invalidations, 0)

                # 6b. Target changed: row_pin
                m_bad_pin = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r2'])
                self.assertIsNone(m_bad_pin.lookup_failed(src, SYM, FLAGS))

                # 6c. Target changed: image bytes
                raw = bytearray(env.image.read_bytes())
                raw[4] ^= 0xff
                env.image.write_bytes(raw)
                m_bad_img = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_bad_img.lookup_failed(src, SYM, FLAGS))
                raw[4] ^= 0xff
                env.image.write_bytes(raw)

                # 7a. Toolchain changed: compiler cl pin
                env.pins_data['set']['cl'] = 'cl_sha_v2'
                m_bad_cl = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_bad_cl.lookup_failed(src, SYM, FLAGS))
                env.pins_data['set']['cl'] = 'cl_sha_v1'

                # 7b. Toolchain changed: tools/match.py modified
                (env.wt / 'tools' / 'match.py').write_text('# stub match.py v2\n', encoding='utf-8')
                m_bad_tool = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_bad_tool.lookup_failed(src, SYM, FLAGS))
                (env.wt / 'tools' / 'match.py').write_text('# stub match.py\n', encoding='utf-8')

                # 8a. Policy pin changed: tools_seen tree
                env.tools_seen_data['cpp']['tree'] = 'tree_v2'
                m_bad_tree = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_bad_tree.lookup_failed(src, SYM, FLAGS))
                env.tools_seen_data['cpp']['tree'] = 'tree_v1'

                # 8b. Policy pin changed: matches.csv
                (env.wt / 'matches.csv').write_text('address,symbol,flags\n82000000,Sub_82000000,/O2\n', encoding='utf-8')
                m_bad_csv = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_bad_csv.lookup_failed(src, SYM, FLAGS))
                (env.wt / 'matches.csv').write_text('address,symbol,flags\n', encoding='utf-8')

                # 9. Sandbox tags and volume names cannot pin their contents
                env.boxed_val = 'lsc4-sandbox:v1'
                m_sb1 = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                m_sb1.record(src=src, sym=SYM, flags=FLAGS, why='sandbox fail', out=fail_out,
                             rank=0.8, score_delta=0.0, best_delta=0.0, listing_fp='abc123def456')
                self.assertIsNone(m_sb1.lookup_failed(src, SYM, FLAGS))
                env.boxed_val = 'lsc4-sandbox:v2'
                m_sb2 = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS, row_pin=['r1'])
                self.assertIsNone(m_sb2.lookup_failed(src, SYM, FLAGS))

    def test_fail_open_when_pins_or_storage_uncertain(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            src = '// 0x82000004: test\n#include "common.h"\nvoid Sub_82000004() {}\n'
            fail_out = 'x.cpp(1) : error C2065: oops'

            with env.patches()[0], env.patches()[1], env.patches()[2], env.patches()[3], \
                    env.patches()[4], env.patches()[5], env.patches()[6], env.patches()[7]:
                m = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                m.record(src=src, sym=SYM, flags=FLAGS, why='oops', out=fail_out,
                         rank=0.0, score_delta=0.0, best_delta=0.0, listing_fp='')
                self.assertIsNotNone(m.lookup_failed(src, SYM, FLAGS))

                # Missing compiler approval -> uncertain -> fail open
                env.pins_data['ok'] = False
                m_unapproved = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                self.assertFalse(m_unapproved.pin_ctx.certain)
                self.assertIsNone(m_unapproved.lookup_failed(src, SYM, FLAGS))
                self.assertEqual(m_unapproved.pin_uncertain_skips, 1)
                env.pins_data['ok'] = True

                # compiler_changed reports error -> fail open
                env.compiler_err = 'compiler modified'
                m_chg = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                self.assertIsNone(m_chg.lookup_failed(src, SYM, FLAGS))
                env.compiler_err = ''

                # Unreadable image -> fail open
                env.image_val = str(env.tmp / 'missing_image.bin')
                m_noimg = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                self.assertIsNone(m_noimg.lookup_failed(src, SYM, FLAGS))
                env.image_val = str(env.image)

                # No target anchor at all -> fail open
                env.image_val = ''
                m_noanchor = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text='stub packet')
                self.assertIsNone(m_noanchor.lookup_failed(src, SYM, FLAGS))
                env.image_val = str(env.image)

                # flags_held non-empty -> fail open
                with patch.object(tools_hold, 'flags_held', return_value='odd flags unapproved'):
                    m_held = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                    self.assertIsNone(m_held.lookup_failed(src, SYM, FLAGS))

                # Corrupt JSON on disk -> fail open cleanly
                Path(m.path).write_text('{corrupt json', encoding='utf-8')
                m_corrupt = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                self.assertIsNone(m_corrupt.lookup_failed(src, SYM, FLAGS))

                # LockBusy -> fail open cleanly
                with patch.object(em, '_locked', side_effect=em.LockBusy('busy')):
                    m_busy = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                    self.assertIsNone(m_busy.lookup_failed(src, SYM, FLAGS))
                    self.assertEqual(m_busy.pin_uncertain_skips, 1)

    def test_never_cache_transient_errors_or_accept_cached_wins(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            src = '// 0x82000004: test\n#include "common.h"\nvoid Sub_82000004() {}\n'
            transients = [
                '',
                'fatal error C1083: Cannot open compiler intermediate file: _CL_1234: Permission denied',
                'error: stopped after 120 s: it ran too long',
                'No space left on device',
                'Traceback (most recent call last):\n  File "match.py"',
                'error: not compiled: flags held',
                'error: REFUSED by the C++ repo',
            ]
            with env.patches()[0], env.patches()[1], env.patches()[2], env.patches()[3], \
                    env.patches()[4], env.patches()[5], env.patches()[6], env.patches()[7]:
                m = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                for err in transients:
                    m.record(src=src, sym=SYM, flags=FLAGS, why='retry', out=err,
                             rank=0.0, score_delta=0.0, best_delta=0.0, listing_fp='')
                self.assertEqual(m.transient_skips, len(transients))
                self.assertEqual(m.failed_entries, 0)
                self.assertIsNone(m.lookup_failed(src, SYM, FLAGS))

                # Real EXACT win must never be cached as a failure
                win_out = _listing_out(stock.GAME, stock.GAME)
                self.assertTrue(compile_compare.score(win_out)[2])
                m.record(src=src, sym=SYM, flags=FLAGS, why='matched', out=win_out,
                         rank=1.0, score_delta=1.0, best_delta=1.0, listing_fp='winfp1234567')
                self.assertEqual(m.failed_entries, 0)
                self.assertIsNone(m.lookup_failed(src, SYM, FLAGS))

                # Even if disk cache is poisoned with an EXACT entry, lookup_failed rejects it
                key, _ = em.source_dedup_key(m.pin_ctx, src, SYM, FLAGS)
                store = json.loads(Path(m.path).read_text(encoding='utf-8'))
                store['failed'][key] = {
                    'env_pin': m.pin_ctx.env_pin,
                    'sym': SYM,
                    'flags': FLAGS,
                    'eq': 5,
                    'tot': 5,
                    'exact': False,
                    'out': str(win_out),
                }
                Path(m.path).write_text(json.dumps(store), encoding='utf-8')
                self.assertIsNone(m.lookup_failed(src, SYM, FLAGS))
                self.assertEqual(m.win_cache_rejects, 1)

    def test_bounds_and_fruitless_scrubbing(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            with env.patches()[0], env.patches()[1], env.patches()[2], env.patches()[3], \
                    env.patches()[4], env.patches()[5], env.patches()[6], env.patches()[7]:
                m = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS,
                                 max_ledger=10, max_failed=5, max_bytes=4096)
                for i in range(25):
                    s = '// 0x82000004: v%d\nvoid Sub_82000004() { int x = %d; }\n' % (i, i)
                    out = _listing_out(['li r3, %d' % i, 'li r4, 9', 'li r5, 3', 'li r6, 4', 'blr'])
                    why = 'swap C:\\Users\\alice\\secret.txt sk-1234567890abcdefghijklmnop %d' % i
                    m.record(src=s, sym=SYM, flags=FLAGS, why=why, out=out,
                             rank=0.6, score_delta=0.0, best_delta=-0.1, listing_fp='fp_%02d' % i)
                self.assertLessEqual(m.ledger_entries, 10)
                self.assertLessEqual(m.failed_entries, 5)
                self.assertLessEqual(m.persisted_bytes, 4096)

                m2 = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS,
                                  max_ledger=10, max_failed=5, max_bytes=4096)
                note = m2.fruitless_note()
                self.assertIn('Prior-visit fruitless edits', note)
                self.assertNotIn('alice', note)
                self.assertNotIn('sk-1234567890', note)
                self.assertLessEqual(len(note), em.MAX_FEED_CHARS + 120)

    def test_concurrent_thread_and_process_writers(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            fail_out = 'x.cpp(1) : error C2065: err'
            with env.patches()[0], env.patches()[1], env.patches()[2], env.patches()[3], \
                    env.patches()[4], env.patches()[5], env.patches()[6], env.patches()[7]:
                def worker_thread(tid):
                    rm = em.RowMemory(str(env.state), str(env.wt), ADDR, SIZE, packet_text=PACKET_WITH_WORDS)
                    for j in range(15):
                        s = '// 0x82000004: t%d_%d\nvoid Sub_82000004() {}\n' % (tid, j)
                        rm.record(src=s, sym=SYM, flags=FLAGS, why='swap decl %d' % j, out=fail_out,
                                  rank=0.0, score_delta=-0.1, best_delta=-0.1, listing_fp='')
                        rm.lookup_failed(s, SYM, FLAGS)

                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(worker_thread, range(6)))

                store = json.loads((env.state / 'experiment_memory' / f'{ADDR}.json').read_text(encoding='utf-8'))
                self.assertEqual(len(store['ledger']), em.MAX_LEDGER_ENTRIES)
                self.assertEqual(len(store['failed']), em.MAX_FAILED_ENTRIES)

            # Multi-process concurrent writers on Windows/POSIX using real file locks
            script = "\n".join([
                "import sys",
                "sys.path.insert(0, %r)" % str(ROOT),
                "from unittest.mock import patch",
                "from lsc4fleet.matching import experiment_memory as em",
                "from lsc4fleet.core import pinning, runner",
                "from lsc4fleet.batches import tools_hold",
                "pid = int(sys.argv[1])",
                "with (patch.object(runner, 'image', lambda s=None: %r)," % str(env.image),
                "      patch.object(runner, 'boxed', lambda s=None: ''),",
                "      patch.object(pinning, 'pins', lambda: {'set': {'cl': 'cl_sha_v1'}, 'cl': 'c', 'xdk': 'x', 'ok': True}),",
                "      patch.object(pinning, 'compiler_changed', lambda s=None: ''),",
                "      patch.object(tools_hold, 'tools_seen', lambda: {'cpp': {'tree': 'tree_v1'}}),",
                "      patch.object(tools_hold, 'flags_held', lambda wt: '')):",
                "    rm = em.RowMemory(%r, %r, %r, %d, packet_text=%r)" % (str(env.state), str(env.wt), ADDR, SIZE, PACKET_WITH_WORDS),
                "    for k in range(5):",
                "        rm.record(src='void Sub_82000004(){/*' + str(pid) + '_' + str(k) + '*/}', sym=%r, flags='/O2'," % SYM,
                "                  why='swap ' + str(k), out='x.cpp(1) : error C2065: e',",
                "                  rank=0.0, score_delta=-0.1, best_delta=-0.1, listing_fp='')",
            ])

            procs = [subprocess.Popen([sys.executable, '-c', script, str(p)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for p in range(4)]
            for p in procs:
                with p:
                    out, err = p.communicate(timeout=30)
                    self.assertEqual(p.returncode, 0, err or out)

            store = json.loads((env.state / 'experiment_memory' / f'{ADDR}.json').read_text(encoding='utf-8'))
            self.assertLessEqual(len(store['ledger']), em.MAX_LEDGER_ENTRIES)
            self.assertLessEqual(len(store['failed']), em.MAX_FAILED_ENTRIES)
            self.assertGreaterEqual(len(store['failed']), 20)

    def test_restart_and_search_work_row_cross_visit(self):
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)
            bad1 = '// 0x82000004: v1\n#include "common.h"\nvoid Sub_82000004() {\n    r3 = 1; r4 = 9; r5 = 3; r6 = 4;\n}'
            bad2 = '// 0x82000004: v2\n#include "common.h"\nvoid Sub_82000004() {\n    r3 = 1; r4 = 8; r5 = 3; r6 = 4;\n}'
            good = '// 0x82000004: win\n#include "common.h"\nvoid Sub_82000004() {\n    r3 = 1; r4 = 2; r5 = 3; r6 = 4;\n}'
            err_src = '// 0x82000004: err\n#include "common.h"\nvoid Sub_82000004() { oops; }'

            compiled_calls = []

            def compiler(wt, src, addr, sym, flags):
                compiled_calls.append((src.strip(), sym, flags))
                if 'oops' in src:
                    return 'x.cpp(1) : error C2065: oops'
                got = ['li r%s, %s' % m for m in harness.re.findall(r'r(\d) = (\d);', src)]
                return _listing_out(got + ['blr'], stock.GAME, addr=addr, sym=sym, flags=flags)

            def mk_reply(src, why):
                return '```cpp\n%s\n```\nsymbol: %s\nflags: /O2\ntry: %s\n' % (src, SYM, why)

            with env.patches()[0], env.patches()[1], env.patches()[2], env.patches()[3], \
                    env.patches()[4], env.patches()[5], env.patches()[6], env.patches()[7], \
                    patch.object(harness, 'MAPLE', str(env.state)), \
                    patch.object(harness, 'BACKENDS', {'w': {'loop': 'search', 'runs': 3}}), \
                    patch.object(harness, 'profile_packet', return_value=(PACKET_WITH_WORDS, '', 0)), \
                    patch.object(compile_compare, 'compile_text', side_effect=compiler):

                # Visit 1: sends bad1, err_src, bad2 (different source, same score/fruitless)
                v1_answers = iter([
                    mk_reply(bad1, 'initial baseline'),
                    mk_reply(err_src, 'swap decls broken'),
                    mk_reply(bad2, 'reorder declarations'),
                ])
                with patch.object(model_calls, 'ask', side_effect=lambda w, m, u, **kw: next(v1_answers)):
                    args1 = types.SimpleNamespace(worker='w', issue='1', wt=str(env.wt), seed=False, rounds=3, passes=1)
                    r1 = search.work_row(args1, '', {}, (1, ADDR, SIZE, ''))
                self.assertFalse(r1['exact'])
                self.assertEqual(len(compiled_calls), 3)

                # Visit 2 (simulated restart with carry): sees fruitless list in prompt,
                # sends identical err_src (avoided build!), identical bad1 (avoided build!), then good (wins!)
                prompts_v2 = []
                v2_answers = iter([
                    mk_reply(err_src, 'swap decls broken'),
                    mk_reply(bad1, 'initial baseline'),
                    mk_reply(good, 'widen r4 constant to 2'),
                ])

                def ask_v2(w, msgs, u, **kw):
                    prompts_v2.append([dict(m) for m in msgs])
                    return next(v2_answers)

                compiled_calls.clear()
                with patch.object(model_calls, 'ask', side_effect=ask_v2):
                    args2 = types.SimpleNamespace(
                        worker='w', issue='1', wt=str(env.wt), seed=False, rounds=4, passes=1,
                        used=1, carry={'replies': 1, 'flat': 1, 'secs': 2},
                    )
                    r2 = search.work_row(args2, '', {}, (1, ADDR, SIZE, ''))

                self.assertTrue(r2['exact'])
                # err_src and bad1 were both avoided! Only `good` compiled!
                self.assertEqual(len(compiled_calls), 1)
                self.assertEqual(r2['avoided_builds'], 2)
                self.assertEqual(r2['failed_cache_hits'], 2)
                self.assertEqual(r2['new_source_builds'], 1)
                self.assertEqual(r2['runs'], 2)  # 1 carried + 1 real compile (avoided builds are not charged)
                # Prompt on Visit 2 included the prior-visit fruitless edits list
                self.assertIn('Prior-visit fruitless edits', prompts_v2[0][1]['content'])
                self.assertIn('statement or declaration order', prompts_v2[0][1]['content'])

    def test_m08_offline_measure_evaluation(self):
        """Measure avoided builds vs reduced output duplication, missed improvements, and memory overhead."""
        with tempfile.TemporaryDirectory() as d:
            env = PinnedEnv(d)

            def make_src(tag, r4_val):
                return '// 0x%s: %s\n#include "common.h"\nvoid %s() {\n    r3 = 1; r4 = %d; r5 = 3; r6 = 4;\n}' % (
                    ADDR, tag, SYM, r4_val)

            def oracle(wt, src, addr, sym, flags):
                got = ['li r%s, %s' % m for m in harness.re.findall(r'r(\d) = (\d);', src)]
                return _listing_out(got + ['blr'], stock.GAME, addr=addr, sym=sym, flags=flags)

            def evaluate(use_memory):
                builds = 0
                avoided = 0
                dup_outputs = 0
                missed_improvements = 0
                seen_fps_all_visits = set()
                max_overhead = 0
                total_overhead = 0

                sub = env.state / ('eval_on' if use_memory else 'eval_off')
                (sub / 'w' / 'harness').mkdir(parents=True, exist_ok=True)
                with patch.dict(os.environ, {'LSC4_EXPERIMENT_MEMORY': '1' if use_memory else '0'}), \
                        patch.object(harness, 'STATE_DIR', str(sub)), \
                        patch.object(harness, 'MAPLE', str(sub)), \
                        patch.object(harness, 'BACKENDS', {'w': {'loop': 'search', 'runs': 2}}), \
                        patch.object(harness, 'profile_packet', return_value=(PACKET_WITH_WORDS, '', 0)), \
                        patch.object(runner, 'image', lambda s=None: str(env.image)), \
                        patch.object(runner, 'boxed', lambda s=None: ''), \
                        patch.object(pinning, 'pins', lambda: dict(env.pins_data, set=dict(env.pins_data['set']))), \
                        patch.object(pinning, 'compiler_changed', lambda s=None: ''), \
                        patch.object(tools_hold, 'tools_seen', lambda: dict(env.tools_seen_data)), \
                        patch.object(tools_hold, 'flags_held', lambda wt: ''):

                    for row_idx in range(6):
                        addr = '82000%03X' % (4 + 4 * row_idx)
                        sym = 'Sub_' + addr
                        # Grow image if needed
                        need = int(addr, 16) - 0x82000000 + SIZE
                        if env.image.stat().st_size < need:
                            env.image.write_bytes(env.image.read_bytes() + b'\x00' * (need - env.image.stat().st_size))

                        def eval_compile(wt, src, a, s, fl):
                            nonlocal builds, dup_outputs
                            builds += 1
                            out = oracle(wt, src, a, s, fl)
                            fp = harness_feedback.fingerprint([l for l in out.splitlines() if compile_compare.ROW.match(l)])
                            if fp in seen_fps_all_visits:
                                dup_outputs += 1
                            elif fp:
                                seen_fps_all_visits.add(fp)
                            return out

                        # Visit 1: initial + fruitless swap
                        s0 = make_src('base_%d' % row_idx, 9).replace(SYM, sym).replace(ADDR, addr)
                        s1 = make_src('swap_v1_%d' % row_idx, 9).replace(SYM, sym).replace(ADDR, addr)
                        v1_ans = iter([
                            '```cpp\n%s\n```\nsymbol: %s\nflags: /O2\ntry: initial\n' % (s0, sym),
                            '```cpp\n%s\n```\nsymbol: %s\nflags: /O2\ntry: swap declarations\n' % (s1, sym),
                        ])
                        with patch.object(compile_compare, 'compile_text', side_effect=eval_compile), \
                                patch.object(model_calls, 'ask', side_effect=lambda w, m, u, **kw: next(v1_ans)):
                            search.work_row(types.SimpleNamespace(worker='w', issue='1', wt=str(env.wt), seed=False, rounds=2, passes=1),
                                            '', {}, (row_idx + 1, addr, SIZE, ''))

                        # Visit 2: model sees Prior-visit fruitless edits; without it, model repeats failed s0 and fruitless swap s2!
                        s2_dup = make_src('swap_v2_dup_%d' % row_idx, 9).replace(SYM, sym).replace(ADDR, addr)
                        s3_new = make_src('widen_const_%d' % row_idx, 2).replace(SYM, sym).replace(ADDR, addr)

                        def ask_v2(w, msgs, u, **kw):
                            prompt = msgs[0]['content'] + msgs[1]['content']
                            if len(msgs) == 2:
                                # Re-sends identical s0 first (tests avoided build vs baseline recompile)
                                return '```cpp\n%s\n```\nsymbol: %s\nflags: /O2\ntry: initial\n' % (s0, sym)
                            if 'Prior-visit fruitless edits' in prompt and 'statement or declaration order' in prompt:
                                # Heeds fruitless memory: tries new edit family -> wins without duplicate listing!
                                return '```cpp\n%s\n```\nsymbol: %s\nflags: /O2\ntry: widen constant\n' % (s3_new, sym)
                            # Baseline without memory: tries another source with same fruitless swap -> duplicate listing!
                            return '```cpp\n%s\n```\nsymbol: %s\nflags: /O2\ntry: swap declarations again\n' % (s2_dup, sym)

                        seen_fps_all_visits.clear()
                        # Re-seed seen_fps with Visit 1's listing fp for this row
                        out_s0 = oracle(str(env.wt), s0, addr, sym, FLAGS)
                        fp0 = harness_feedback.fingerprint([l for l in out_s0.splitlines() if compile_compare.ROW.match(l)])
                        seen_fps_all_visits.add(fp0)

                        with patch.object(compile_compare, 'compile_text', side_effect=eval_compile), \
                                patch.object(model_calls, 'ask', side_effect=ask_v2):
                            r2 = search.work_row(types.SimpleNamespace(worker='w', issue='1', wt=str(env.wt), seed=False, rounds=2, passes=1),
                                                 '', {}, (row_idx + 1, addr, SIZE, ''))
                        avoided += r2.get('avoided_builds', 0)
                        max_overhead = max(max_overhead, r2.get('memory_overhead_bytes', 0))
                        total_overhead += r2.get('memory_overhead_bytes', 0)

                        # Check if any avoided source would actually have beaten s0 via oracle
                        if r2.get('avoided_builds', 0):
                            oracle_check = oracle(str(env.wt), s0, addr, sym, FLAGS)
                            if compile_compare.score(oracle_check)[2]:
                                missed_improvements += 1

                return {
                    'builds': builds,
                    'avoided_builds': avoided,
                    'duplicate_listings': dup_outputs,
                    'missed_improvements': missed_improvements,
                    'max_overhead_bytes': max_overhead,
                    'total_overhead_bytes': total_overhead,
                }

            base_stats = evaluate(False)
            m08_stats = evaluate(True)
            print('M08_OFFLINE_EVAL baseline:', base_stats)
            print('M08_OFFLINE_EVAL m08:', m08_stats)

            self.assertEqual(base_stats['avoided_builds'], 0)
            self.assertGreater(m08_stats['avoided_builds'], 0)
            self.assertLess(m08_stats['duplicate_listings'], base_stats['duplicate_listings'])
            self.assertLess(m08_stats['builds'], base_stats['builds'])
            self.assertEqual(m08_stats['missed_improvements'], 0)
            self.assertGreater(m08_stats['total_overhead_bytes'], 0)
            self.assertLessEqual(m08_stats['max_overhead_bytes'], em.MAX_PERSISTED_BYTES)


if __name__ == '__main__':
    unittest.main()
