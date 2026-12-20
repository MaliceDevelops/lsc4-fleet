"""Offline tests for M11's alignment benchmark and differential behavior.

Run python -I tests/test_alignment_benchmark.py. No settings, keys, compiler or network.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lsc4fleet.core import config

STUBS = dict(workers=lambda s=None: {}, keys=lambda: {'example_1': 'a-saved-key'})
with patch.multiple(config, **STUBS):
    from lsc4fleet.matching import compile_compare, model_calls
    from scripts import benchmark_alignment as bench


def setUpModule():
    p = patch.multiple(config, **STUBS)
    p.start()
    unittest.addModuleCleanup(p.stop)


def listing(rows, address=0x82000000, symbol='Sub_82000000', flags='/O2', exact=False):
    """match.py's row format with an optional reason after the game's word."""
    lines = []
    for i, (mark, mine, game, why) in enumerate(rows):
        lines.append('%s %08x  %-36s | %s%s' % ('**' if mark else '  ', address + 4 * i, mine, game,
                                                '   <- ' + why if why else ''))
    eq = sum(not r[0] for r in rows)
    lines.append('%08X %s %s: %d/%d equal, mine %d, theirs %d, same order 100%% -> %s'
                 % (address, symbol, flags, eq, len(rows), len(rows), len(rows), 'EXACT' if exact else 'NOT EXACT'))
    out = compile_compare.Run('\n'.join(lines))
    out.verdict = compile_compare.verdict('%08X' % address, 0 if exact else 1, out)
    return out


class BenchmarkTests(unittest.TestCase):
    def test_fixtures_span_64_bytes_to_8_kib_with_repeated_opcodes(self):
        for size in bench.SIZES:
            with self.subTest(size=size):
                out = bench.fixture(size, 1)
                n = size // 4
                self.assertEqual(out.verdict[1:], (n + 1, False))
                rows = [l for l in out.splitlines() if compile_compare.ROW.match(l)]
                self.assertEqual(len(rows), n + 1)
                self.assertTrue(rows[n // 2].startswith('**'))
                self.assertIn('li r4, 1', rows[n // 2])
                self.assertGreaterEqual(sum('nop' in l for l in rows), n // 2)
                compile_compare.aligned.cache_clear()
                got = compile_compare.aligned(out)
                self.assertEqual(got[:2], (n, n + 1))
                self.assertEqual(len(got[2]), 1)
                self.assertEqual(got, compile_compare.aligned.__wrapped__(out))

    def test_variants_are_distinct(self):
        self.assertNotEqual(bench.fixture(256, 1), bench.fixture(256, 2))
        with self.assertRaises(ValueError):
            bench.fixture(66)

    def test_worker_path_reuses_aligned_through_existing_cache(self):
        counts = bench._worker_cache_counts(bench.fixture(1024, 5))
        self.assertGreater(counts['aligned_calls'], 1)
        self.assertEqual(counts['misses'], 1)
        self.assertEqual(counts['hits'] + counts['misses'], counts['aligned_calls'])
        self.assertGreaterEqual(counts['hits'], 1)

    def test_benchmark_schema_decision_and_reuse_accounting(self):
        result = bench.run_benchmark(sizes=(64, 256), iterations=2, sample_seconds=.005,
                                     reuse_size=256, reuse_listings=40, reuse_iterations=1)
        self.assertEqual(result['task'], 'M11')
        self.assertEqual(result['sizes_bytes'], [64, 256])
        for row in result['sizes']:
            for key in ('aligned', 'worker'):
                for field in ('cpu_median_ms', 'cpu_p95_ms', 'wall_median_ms', 'wall_p95_ms'):
                    self.assertGreaterEqual(row[key][field], 0.0)
                self.assertGreaterEqual(row[key]['cpu_p95_ms'], row[key]['cpu_median_ms'])
                self.assertGreaterEqual(row[key]['wall_p95_ms'], row[key]['wall_median_ms'])
            self.assertIn('alignment_share_cpu', row)
            self.assertIn('alignment_share_wall', row)
            self.assertEqual(row['worker_aligned_cache']['misses'], 1)
        reuse = result['reuse_trial']
        self.assertEqual(reuse['lru']['misses'], reuse['lru']['unique_keys'])
        self.assertEqual(reuse['duplicate_misses'], 0)
        self.assertFalse(result['cache_warranted'])
        self.assertIn('skip caching', result['decision'])
        table = bench.format_table(result)
        self.assertIn('reuse trial:', table)
        self.assertIn('skip caching', table)

    def test_cli_json(self):
        import contextlib
        import io
        import json
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bench.main(['--sizes', '64', '--iterations', '1', '--sample-seconds', '.002',
                        '--reuse-size', '64', '--reuse-listings', '8', '--reuse-iterations', '1', '--json'])
        data = json.loads(buf.getvalue())
        self.assertEqual(data['task'], 'M11')
        self.assertEqual(data['sizes'][0]['bytes'], 64)


class DifferentialTests(unittest.TestCase):
    def assert_cached_matches_uncached(self, out):
        compile_compare.aligned.cache_clear()
        cached = compile_compare.aligned(out)
        uncached = compile_compare.aligned.__wrapped__(out)
        self.assertEqual(cached, uncached)
        self.assertEqual(compile_compare.aligned(out), cached)   # an lru cache hit
        return cached

    def test_relocation_notes_are_out_of_the_key_and_preserved(self):
        why = 'loads 0.01 where the original loads 0.010000001'
        out = listing([(False, 'lis r11, 0', 'lis r11, 0x820c', ''),
                       (True, 'lfs f1, 0(r11)', 'lfs f1, 0x2520(r11)', why),
                       (False, 'blr', 'blr', '')])
        got = self.assert_cached_matches_uncached(out)
        self.assertEqual(got, (2, 3, ["+0x4: yours `lfs f1, 0(r11)` | the game's `lfs f1, 0x2520(r11)`: "
                                      "yours loads 0.01, the game's 0.010000001"]))
        call = 'calls Sub_82100000; the original goes to 82123450'
        out = listing([(True, 'bl 0', 'bl 0x82123450', call), (False, 'blr', 'blr', '')])
        got = self.assert_cached_matches_uncached(out)
        self.assertEqual(got, (1, 2, ["+0x0: yours `bl 0` | the game's `bl 0x82123450` (match.py: %s)" % call]))

    def test_malformed_output_is_stable_cached_and_uncached(self):
        cases = ['', 'x: 0/0 equal', 'error C2065: x',
                 '** 82000004  li r3, 1 | li r3, 2\nnot a row\ngarbage\n',
                 '** 82000004  li r3, 1\n 82000008  blr                 | blr\n',
                 '** 82000004  li r3, 1 | \n']
        for text in cases:
            with self.subTest(text=text):
                out = compile_compare.Run(text)
                out.verdict = (0, 0, False)
                got = self.assert_cached_matches_uncached(out)
                self.assertIsInstance(got, tuple)
                self.assertEqual(len(got), 3)
        self.assertTrue(compile_compare.feedback('error C2065: x').startswith('It did not compile:'))

    def test_branches_targets_are_relocated_and_local_mismatches_kept(self):
        out = listing([(False, 'bne cr6, 0x10', 'bne cr6, 0x82000010', '')])
        self.assertEqual(self.assert_cached_matches_uncached(out)[:2], (1, 1))

        lines = ['li r3, 1', 'mr r4, r3', 'li r4, 1', 'blr']
        rows = [(False, a, b, '') for a, b in zip(lines, lines)]
        rows[0] = (True, 'bne cr6, 0xc', 'bne cr6, 0x82000008', '')
        got = self.assert_cached_matches_uncached(listing(rows))
        self.assertEqual(got[:2], (3, 4))
        self.assertIn('local branch', compile_compare.feedback(listing(rows)))
        self.assertLess(compile_compare.rank(listing(rows)), 1)

        shifted = listing([(True, 'bne cr6, 0xc', 'bne cr6, 0x82000008', ''),
                           (True, 'li r5, 1', 'li r3, 1', ''),
                           (True, 'li r3, 1', 'blr', ''),
                           (True, 'blr', '', '')])
        got = self.assert_cached_matches_uncached(shifted)
        self.assertEqual(got[:2], (3, 4))
        self.assertNotIn('local branch', compile_compare.feedback(shifted))

        malformed = listing([(True, 'b *r3', 'b *r4', ''), (False, 'blr', 'blr', '')])
        got = self.assert_cached_matches_uncached(malformed)
        self.assertEqual(got[:2], (1, 2))
        self.assertIn('`b *r3`', got[2][0])

    def test_decoder_context_is_part_of_the_alignment_key_and_result(self):
        out = listing([(True, '.long 0x100058c3', 'vor v0, v13, v13', ''), (False, 'blr', 'blr', '')])
        raw = self.assert_cached_matches_uncached(out)
        self.assertIn('.long 0x100058c3', raw[2][0])
        pin = 'a' * 40
        with patch.dict(compile_compare.VMX, {pin: lambda w: 'lvx128 v0, r0, r11' if w == 0x100058c3 else None}):
            old = getattr(model_calls.CALLER, 'pin', None)
            model_calls.CALLER.pin = pin
            try:
                decoded = compile_compare.decoded(out)
                self.assertIsNot(decoded, out)
                got_decoded = self.assert_cached_matches_uncached(decoded)
                self.assertIn('lvx128 v0, r0, r11', got_decoded[2][0])
                self.assertEqual(compile_compare.aligned(out), raw)   # raw context stays distinct
                self.assertEqual(compile_compare.aligned(decoded), got_decoded)
            finally:
                model_calls.CALLER.pin = old


if __name__ == '__main__':
    unittest.main()
