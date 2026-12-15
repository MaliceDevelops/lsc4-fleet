"""Shared near misses (near_share.share, seeds.near_shared) in a real git repo of its own.   python -I tests/test_near.py"""
import os, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.matching import compile_compare, harness, seeds
from lsc4fleet.core import pinning
from lsc4fleet.core import common
from lsc4fleet.batches import commits, near_share


def row(a, score, exact=False, **k):
    return dict(addr=a, exact=exact, score=score, src='// 0x%s: adds\nint Sub_%s() { return 1; }' % (a, a), sym='Sub_' + a, flags='/O1',
                runs=200, size=64, tokens=[1, 1], key='muse', diff=[], issue='100', **k)


class Near(unittest.TestCase):
    def setUp(t):
        t.d = tempfile.mkdtemp()
        t.wt = t.d + '/wt'
        t.g = lambda *a, at=None: subprocess.run([pinning.exe('git'), '-C', at or t.wt, '-c', 'user.name=t', '-c', 'user.email=t@t', *a],
                                                 capture_output=True, text=True, encoding='utf-8', check=True).stdout
        os.makedirs(t.wt + '/near-misses'); os.makedirs(t.d + '/o.git')
        t.g('init', '-q', '--bare', at=t.d + '/o.git'); t.g('init', '-q'); t.g('remote', 'add', 'origin', t.d + '/o.git')
        for f, text in (('matches.csv', 'address,symbol,flags\n82000010,a,/O2\n'), ('README.md', '| Address | What | Flags |\n|---|---|---|\n| 82000010 | x | /O2 |\n'),
                        ('near-misses/82000020.cpp', '// near miss: 30/40 equal (75%), batch 19, not EXACT: keep out of src/\n// 0x82000020: gets it\nint get_it(int a) {\n    return a;\n}\n'),
                        ('near-misses/82000030.cpp', '// near miss: 39/40 equal (97%), batch 19, not EXACT: keep out of src/\nint Sub_82000030() { return 2; }\n')):
            with open(t.wt + '/' + f, 'w', newline='\n') as h:
                h.write(text)
        t.g('add', '.'); t.g('commit', '-qm', 'a'); t.g('push', '-q', 'origin', 'HEAD:refs/heads/main'); t.g('fetch', '-q', 'origin')
        t.main = t.g('rev-parse', 'HEAD').strip()
        t.ag = types.SimpleNamespace(name='muse', keys=['muse'], model='m', line='tester/muse (m)', batches=[])
        t.b = dict(num=3, issue='100', pr=9, branch='work', tip=t.main, results={}, released=[], pushed=[])
        t.ag.batches = [t.b]
        out = compile_compare.Run('x'); out.verdict = (1, 1, True)
        env = {k: 't' for k in ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL')}
        t.on = [patch.object(common, 'CPP_CLONE', t.wt), patch.object(common, 'STATE_DIR', t.d),   # state/, where the git index is
                patch.object(common, 'save', lambda: None), patch.object(common, 'log', lambda *a: None),
                patch.dict(harness.BACKENDS, {'muse': dict(share_near=True, runs=200)}, clear=True), patch.object(compile_compare, 'compile_text', lambda *a: out),
                patch.dict(os.environ, env)]
        [p.start() for p in t.on]

    def tearDown(t):
        [p.stop() for p in t.on]
        shutil.rmtree(t.d, ignore_errors=True)

    def miss(t, *rows):
        t.b['results'].update({r['addr']: r for r in rows}); t.b['released'] += [r['addr'] for r in rows]

    def files(t, rev):
        return t.g('ls-tree', '-r', '--name-only', rev).split()

    def test_shared_and_read_back(t):
        t.miss(row('82000040', '39/40', tried=['/O2 swap a and b \\: 39 of 40 lined up', 'C:\\Users\\jane\\x.cpp(3): no']), row('82000050', '31/40'), dict(row('82000080', '39/40'), runs=199),
               row('82000020', '38/40'), row('82000030', '38/40'), row('82000010', '39/40'), row('82000060', '0/0'))
        t.b['results']['82000070'] = row('82000070', '39/40')   # not released: not for others yet
        near_share.share(t.ag, t.b)
        t.assertEqual(t.g('diff', '--name-status', t.main, t.b['tip']).split(), ['M', 'near-misses/82000020.cpp', 'A', 'near-misses/82000040.cpp'])
        t.assertEqual((t.b['near'], t.g('rev-parse', 'work', at=t.d + '/o.git').strip()), (2, t.b['tip']))
        t.g('update-ref', 'refs/remotes/origin/main', t.b['tip'])   # merged
        src, sym, flags, tried = seeds.near_shared(t.wt, '82000040')
        t.assertEqual((sym, flags, len(tried)), ('Sub_82000040', '/O1', 2))
        t.assertTrue(src.startswith('// 0x82000040: adds\nint Sub_82000040()'), src)
        t.assertFalse([x for x in tried if '\\' in x or 'jane' in x], tried)
        tip = t.b['tip']
        near_share.share(t.ag, t.b)   # once a PR
        t.b.pop('near'); near_share.share(t.ag, t.b)   # and nothing twice
        t.assertEqual(t.b['tip'], tip)

    def test_index_is_this_checkouts_own(t):   # in the system temp folder it was shared with every other checkout's 'muse':
        # a test run there broke the live fleet's PR commits (12-15, 13:09 and 14:00: write-tree saw the test's near misses)
        t.miss(row('82000040', '39/40')); near_share.share(t.ag, t.b)
        t.assertTrue(os.path.exists(t.d + '/fleet-muse.idx'))

    def test_own_percent(t):   # the agent's near_pct (Share near misses at or above): a 55% miss is shared at 50, not at 80
        t.miss(row('82000040', '22/40'))
        harness.BACKENDS['muse']['near_pct'] = 80; near_share.share(t.ag, t.b)
        t.assertEqual(t.b['tip'], t.main)
        harness.BACKENDS['muse']['near_pct'] = 50; near_share.share(t.ag, t.b)
        t.assertEqual(t.g('diff', '--name-only', t.main, t.b['tip']).split(), ['near-misses/82000040.cpp'])

    def test_off(t):
        harness.BACKENDS['muse']['share_near'] = False
        t.miss(row('82000040', '39/40')); near_share.share(t.ag, t.b)
        t.assertEqual(t.b['tip'], t.main)

    def test_at_most_fifty(t):   # from 80% on; the rest go with the next PR
        t.miss(*[row('8200%02d00' % i, '32/40') for i in range(1, 55)]); near_share.share(t.ag, t.b)
        t.assertEqual((t.b['near'], len(t.files(t.b['tip'])) - len(t.files(t.main))), (50, 50))

    def test_match_removes_it(t):
        tip, kept = commits.build(t.ag, t.main, [row('82000020', '40/40', exact=True)])
        t.assertEqual(len(kept), 1)
        t.assertNotIn('near-misses/82000020.cpp', t.files(tip)); t.assertIn('near-misses/82000030.cpp', t.files(tip)); t.assertIn('src/82000020.cpp', t.files(tip))

    def test_seed_reads_it(t):
        seen = []
        with patch.object(compile_compare, 'compile_text', lambda wt, src, a, sym, f: seen.append((sym, f)) or compile_compare.Run('x')):
            seeds.seed(types.SimpleNamespace(worker='muse', wt=t.wt), '82000020')   # (an old file: its own function name)
            seeds.seed(types.SimpleNamespace(worker='muse', wt=t.wt), '82000099')
        t.assertEqual(seen, [('get_it', '/O2'), ('get_it', '/O1')])
        t.assertEqual(seeds.near_shared(t.wt, '82000099'), ('', '', '', []))


if __name__ == '__main__':
    unittest.main(warnings='ignore')
