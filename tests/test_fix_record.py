"""What closed each match (fixes/ in the C++ repo): who makes the record, what may be in it, and that it costs no match."""
import json
import os
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from tests import test_near
from lsc4fleet.batches import commits
from lsc4fleet.core import config, pinning, runner
from lsc4fleet.matching import fix_record, harness, search

ADDR = '82000004'
MATCH = dict(addr=ADDR, sym='f', flags='/O2', src='int f() { return 2; }', exact=True)
RECORD = dict(addr=ADDR, sym='f', flags=['/O2'], status='ok', steps=[dict(change=[['1', '2']], what='new')], source='draft')


class Make(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.wt = d.name.replace('\\', '/')
        os.makedirs(self.wt + '/tools')
        open(self.wt + '/tools/learn.py', 'w').close()
        self.calls = []

    def make(self, answer, r=MATCH):
        def learn(wt, addr, src, draft, args, secs):
            self.calls.append((src, draft, args))
            if isinstance(answer, Exception):
                raise answer
            return subprocess.CompletedProcess([], 0, answer, 'boom')
        with (patch.object(runner, 'learn', learn), patch.object(config, 'local', lambda t: 'Users' in t),
              patch.object(config, 'scrub', lambda t: t.replace('sk-secret', '[hidden]')),
              patch.object(harness, 'STATE_DIR', self.wt)):
            return fix_record.make(self.wt, r, 'w')

    def test_the_record_learn_py_prints(self):
        self.assertEqual(self.make('noise\n' + json.dumps(RECORD) + '\n', dict(MATCH, before='int f() { return 1; }')), RECORD)
        self.assertEqual(self.calls[0][:2], (MATCH['src'], 'int f() { return 1; }'))

    def test_the_draft_comes_from_the_conversation(self):
        os.makedirs(self.wt + '/w/harness')
        say = lambda n: dict(role='assistant', content='symbol: f\nflags: /O2\n```cpp\nint f() { return %d; }\n```' % n)
        with open('%s/w/harness/%s.json' % (self.wt, ADDR), 'w') as f:
            json.dump([say(0), say(1), say(2)], f)
        self.make(json.dumps(RECORD))
        self.assertEqual(self.calls[0][1].strip(), 'int f() { return 1; }')

    def test_no_draft(self):
        self.make(json.dumps(RECORD))
        self.assertIsNone(self.calls[0][1])

    def test_a_match_always_gets_one(self):
        bad = (OSError('gone'), '', '{broken', json.dumps(dict(RECORD, addr='82000008')), json.dumps(dict(RECORD, steps='x')),
               json.dumps(dict(RECORD, status='the match is not EXACT here')), json.dumps(dict(RECORD, source='C:/Users/me')),
               json.dumps(dict(RECORD, source='sk-secret')), json.dumps(dict(RECORD, source='x' * fix_record.MOST)))
        for answer in bad:
            with self.subTest(answer=str(answer)[:60]):
                self.assertEqual(self.make(answer), dict(addr=ADDR, sym='f', flags=['/O2'], status='not read', steps=[]))

    def test_an_older_cpp_repo_has_none(self):
        os.remove(self.wt + '/tools/learn.py')
        self.assertEqual((self.make(''), self.calls), ({}, []))

    def test_the_owner_can_turn_it_off(self):
        with patch.object(config, 'load', lambda: dict(config.DEFAULTS, record_fixes=False)):
            self.assertEqual(self.make(json.dumps(RECORD)), {})
        self.assertEqual(self.calls, [])
        self.assertIs(config.DEFAULTS['record_fixes'], True)

    def test_both_loops_make_it_for_a_match_only(self):
        for loop in ('search', ''):
            for exact in (True, False):
                with (self.subTest(loop=loop, exact=exact), patch.dict(harness.BACKENDS, {'w': dict(loop=loop)}, clear=True),
                      patch.object(search if loop else harness, 'work_row', lambda *a: dict(MATCH, exact=exact)),
                      patch.object(fix_record, 'make', return_value=RECORD) as make):
                    r = harness.work(types.SimpleNamespace(worker='w', wt=self.wt), '', {}, ('1', ADDR, 64, ''))
                    self.assertEqual((r.get('fix'), make.call_count), (RECORD, 1) if exact else (None, 0))


class Commit(unittest.TestCase):
    """In a real git repo: its file goes in the match's own commit."""
    setUp, tearDown, files = test_near.Near.setUp, test_near.Near.tearDown, test_near.Near.files

    def test_in_the_commit(t):
        r = test_near.row('82000020', '40/40', exact=True)
        tip, _ = commits.build(t.ag, t.main, [dict(r, fix=dict(RECORD, addr='82000020'))])
        t.assertEqual(json.loads(t.g('show', tip + ':fixes/82000020.json'))['steps'], RECORD['steps'])

    def test_made_there_when_the_row_has_none(t):
        with patch.object(fix_record, 'make', return_value=RECORD) as make:
            tip, _ = commits.build(t.ag, t.main, [dict(test_near.row('82000020', '40/40', exact=True), helper='h')])
        t.assertEqual(make.call_args[0][2], 'h')
        t.assertIn('fixes/82000020.json', t.files(tip))

    def test_made_once_and_kept_with_the_row(t):   # a push that is tried again does not run learn.py again
        rows = [dict(test_near.row(a, '40/40', exact=True), helper='h') for a in ('82000020', '82000030')]
        with patch.object(fix_record, 'make', side_effect=lambda wt, r, w: dict(RECORD, addr=r['addr'])) as make:
            commits.build(t.ag, t.main, rows)
            commits.build(t.ag, t.main, rows)
        t.assertEqual((make.call_count, [r['fix']['addr'] for r in rows]), (2, ['82000020', '82000030']))

    def test_none_for_an_older_cpp_repo(t):
        tip, kept = commits.build(t.ag, t.main, [test_near.row('82000020', '40/40', exact=True)])
        t.assertEqual((len(kept), [f for f in t.files(tip) if f.startswith('fixes/')]), (1, []))

    def test_it_leaves_the_pr_with_its_match(t):
        from lsc4fleet.batches import pull_requests
        tip, _ = commits.build(t.ag, t.main, [dict(test_near.row('82000020', '40/40', exact=True), fix=RECORD)])
        out = pull_requests.drop_rows(t.ag, t.b, tip, ['82000020'])
        t.assertEqual([f for f in t.files(out) if '82000020' in f], [])


class WhereItRuns(unittest.TestCase):
    def test_in_the_sandbox_with_the_draft_beside_the_match(self):
        s, seen = dict(sandbox='box', sandbox_volume='v', image='C:/image.bin'), []

        def tree(argv, *a, **k):
            here = next(argv[i + 1] for i, x in enumerate(argv) if x == '-v' and ':/in' in argv[i + 1])
            seen.extend(sorted(os.listdir(here.split(':/in')[0])))
            return subprocess.CompletedProcess([], 0, '', '')
        with patch.object(pinning, 'exe', return_value='docker'), patch.object(runner, 'run_tree', side_effect=tree) as run:
            runner.learn('C:/wt', ADDR, 'match', 'draft', ['--sym', 'f'], 60, s)
        argv = run.call_args[0][0]
        self.assertIn('TOOL=learn.py', argv)
        self.assertEqual((argv[-6:], seen), (['--json', '--file', ADDR, '/in/%s.cpp' % ADDR, '--sym', 'f'],
                                             [ADDR + '.cpp', ADDR + '.draft.cpp']))
        with open(config.HERE + '/sandbox/sandbox.sh', encoding='utf-8') as f:
            self.assertIn('learn.py', f.read())


if __name__ == '__main__':
    unittest.main()
