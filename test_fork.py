"""Batch branches go to your own fork when you can't push to the C++ repo (fleet.fork, open_pr); no network.   python -I test_fork.py"""
import contextlib, os, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleet

BRANCH = 'work-100-rolling-batch-3-tester-muse'


class Fork(unittest.TestCase):
    def open_pr(t, can_push, have_fork=True, ag=None, tip='tip', b=None):
        """fleet.fork at start, then one PR opened: (gh calls, git calls, the gh pr create args)."""
        gh, gits, made = [], [], []
        mine = fleet.CPP if have_fork else '{"message":"Not Found"}'
        b = b if b is not None else dict(num=3, issue='100', running={}, queue=[])
        with patch.object(fleet.config, 'can_push', lambda repo: can_push), patch.object(fleet.config, 'ME', ['tester']), \
                patch.object(fleet, 'FORK', ''), patch.object(fleet, 'sh', lambda cmd, **k: gh.append(cmd) or ('[]' if cmd[:3] == ['gh', 'pr', 'list'] else mine + '\n')), \
                patch.object(fleet, 'git', lambda *a, **k: gits.append(a) or ''), patch.object(fleet, 'base', lambda: 'b' * 40), \
                patch.dict(fleet.CHECKED, {'b' * 40: (5, 5)}), patch.object(fleet, 'build', lambda ag, parent, rows: (tip, rows)), \
                patch.object(fleet, 'flock', lambda *a: contextlib.nullcontext()), patch.object(fleet, 'open_prs', lambda: 0), \
                patch.object(fleet, 'gh_body', lambda args, text: made.append(args) or 'https://x/pull/7'), \
                patch.object(fleet, 'pr_title', lambda ag, b: 'title'), patch.object(fleet, 'pr_body', lambda ag, b: 'body'), \
                patch.object(fleet, 'save', lambda: None), patch.object(fleet, 'log', lambda *a: None):
            fleet.FORK = fleet.fork()
            t.assertTrue(fleet.open_pr(ag or types.SimpleNamespace(name='muse'), b, [dict(addr='82000010')]))
            t.assertFalse(fleet.moved(b))   # this run pushes where its branch is
        t.assertEqual(b['pr'], 7)
        t.assertEqual(fleet.moved(b), not can_push)   # FORK back to '' (push rights again): a branch on your fork has moved
        return gh, gits, made[0]

    def test_can_push_is_unchanged(t):
        gh, gits, made = t.open_pr(True)
        t.assertEqual(gh, [])   # no fork looked up or made
        t.assertEqual(gits, [(*fleet.CRED, 'ls-remote', '--heads', 'origin'), (*fleet.CRED, 'push', '-q', 'origin', 'tip:refs/heads/' + BRANCH)])
        t.assertEqual(made, ['pr', 'create', '-R', fleet.CPP, '--head', BRANCH, '--base', 'main', '--title', 'title'])

    def test_cannot_push_uses_your_fork(t):
        url = 'https://github.com/tester/' + fleet.CPP.split('/')[1]
        gh, gits, made = t.open_pr(False)
        t.assertEqual(gh, [['gh', 'api', 'repos/tester/' + fleet.CPP.split('/')[1], '--jq', '.parent.full_name']])   # it's there: not made again
        t.assertEqual(gits, [(*fleet.CRED, 'ls-remote', '--heads', url), (*fleet.CRED, 'push', '-q', url, 'tip:refs/heads/' + BRANCH)])
        t.assertEqual(made, ['pr', 'create', '-R', fleet.CPP, '--head', 'tester:' + BRANCH, '--base', 'main', '--title', 'title'])

    def test_overnight_pr_uses_your_fork(t):   # an overnight agent's PR (publish_intent) goes where every other push goes
        url, b = 'https://github.com/tester/' + fleet.CPP.split('/')[1], dict(num=3, issue='100', running={}, queue=[], rows=[])
        with patch.object(fleet.night, 'event', lambda *a, **k: None):
            gh, gits, made = t.open_pr(False, ag=types.SimpleNamespace(name='muse', night=True), tip='c' * 40, b=b)
        t.assertEqual(gits, [(*fleet.CRED, 'ls-remote', '--heads', url), (*fleet.CRED, 'ls-remote', '--heads', url, 'refs/heads/' + BRANCH),
                             (*fleet.CRED, 'push', '-q', url, 'c' * 40 + ':refs/heads/' + BRANCH)])
        t.assertEqual(made[:6], ['pr', 'create', '-R', fleet.CPP, '--head', 'tester:' + BRANCH])
        t.assertEqual((b['fork'], 'publish_intent' in b), ('tester/' + fleet.CPP.split('/')[1], False))

    def test_fork_is_made_once_when_missing(t):
        gh, _, made = t.open_pr(False, have_fork=False)
        t.assertEqual(gh[1:], [['gh', 'repo', 'fork', fleet.CPP, '--clone=false', '--default-branch-only']])
        t.assertIn('tester:' + BRANCH, made)


class LatePush(unittest.TestCase):
    """push_late with your fork as the remote (real git, a bare repo as the fork): a run stopped mid-push is settled from
    the branch there, and a branch ahead of the saved tip (a stopped run's push) takes the new rows on top."""
    def setUp(t):
        t.d = tempfile.mkdtemp(); t.addCleanup(shutil.rmtree, t.d, True)
        t.wt, t.fork = t.d + '/wt', t.d + '/fork.git'
        t.g = lambda *a: subprocess.run([fleet.config.exe('git'), '-C', t.wt, '-c', 'user.name=t', '-c', 'user.email=t@t', *a],
                                        capture_output=True, text=True, check=True).stdout.strip()
        os.makedirs(t.wt); t.g('init', '-q'); t.g('init', '-q', '--bare', t.fork)
        t.t0 = t.commit('HEAD', [])[0]

    def commit(t, parent, rows):   # as build(): one commit with these rows in matches.csv
        text = (t.g('show', parent + ':matches.csv') + '\n' if rows else 'address,symbol,flags\n') + ''.join('%s,Sub,/O2\n' % r['addr'] for r in rows)
        if rows:
            t.g('checkout', '-q', '--detach', parent)
        with open(t.wt + '/matches.csv', 'w', newline='\n') as f:
            f.write(text.replace('\n\n', '\n'))
        t.g('add', '.'); t.g('commit', '-qm', 'rows')
        return t.g('rev-parse', 'HEAD'), list(rows)

    def run_late(t, b):
        sh = fleet.sh
        with patch.object(fleet, 'WT', t.wt), patch.object(fleet, 'remote', lambda: t.fork), patch.object(fleet, 'CRED', []), \
                patch.object(fleet, 'sh', lambda cmd, **k: 'OPEN' if cmd[0] == 'gh' else sh(cmd, **k)), \
                patch.object(fleet, 'build', lambda ag, parent, rows: t.commit(parent, rows)), patch.object(fleet, 'gh_body', lambda *a: ''), \
                patch.object(fleet, 'pr_body', lambda *a: ''), patch.object(fleet, 'doing', lambda *a: None), \
                patch.object(fleet, 'save', lambda: None), patch.object(fleet, 'log', lambda *a: None):
            return fleet.push_late(types.SimpleNamespace(name='muse'), b)

    def batch(t, *exact, **more):
        return dict(num=3, pr=9, issue='100', branch='work', tip=t.t0, pushed=[], released=[],
                    results={a: dict(addr=a, exact=True) for a in exact}, **more)

    def test_stopped_mid_push(t):   # the push landed, the save after it didn't
        t1 = t.commit(t.t0, [dict(addr='82000010')])[0]; t.g('push', '-q', t.fork, t1 + ':refs/heads/work')
        b = t.batch('82000010', pushing={'tip': t1, 'rows': ['82000010']})
        t.assertEqual(t.run_late(b), 'OPEN')
        t.assertEqual((b['tip'], b['pushed'], 'pushing' in b), (t1, ['82000010'], False))

    def test_branch_ahead_takes_the_rest(t):
        t1 = t.commit(t.t0, [dict(addr='82000010')])[0]; t.g('push', '-q', t.fork, t1 + ':refs/heads/work')
        b = t.batch('82000010', '82000020')
        t.run_late(b)
        t.assertEqual((sorted(b['pushed']), 'pushing' in b), (['82000010', '82000020'], False))
        t.assertEqual(t.g('--git-dir', t.fork, 'rev-parse', 'work'), b['tip'])
        t.assertEqual(t.g('show', b['tip'] + ':matches.csv').split(), ['address,symbol,flags', '82000010,Sub,/O2', '82000020,Sub,/O2'])

if __name__ == '__main__':
    unittest.main()
