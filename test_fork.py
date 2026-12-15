"""Batch branches go to your own fork when you can't push to the C++ repo (fleet.fork, open_pr); no network.   python -I test_fork.py"""
import contextlib, os, sys, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleet

BRANCH = 'work-100-rolling-batch-3-tester-muse'


class Fork(unittest.TestCase):
    def open_pr(t, can_push, have_fork=True):
        """fleet.fork at start, then one PR opened: (gh calls, git calls, the gh pr create args)."""
        gh, gits, made = [], [], []
        mine = fleet.CPP if have_fork else '{"message":"Not Found"}'
        b = dict(num=3, issue='100', running={}, queue=[])
        with patch.object(fleet.config, 'can_push', lambda repo: can_push), patch.object(fleet.config, 'ME', ['tester']), \
                patch.object(fleet, 'FORK', ''), patch.object(fleet, 'sh', lambda cmd, **k: gh.append(cmd) or mine + '\n'), \
                patch.object(fleet, 'git', lambda *a, **k: gits.append(a) or ''), patch.object(fleet, 'base', lambda: 'b' * 40), \
                patch.dict(fleet.CHECKED, {'b' * 40: (5, 5)}), patch.object(fleet, 'build', lambda ag, parent, rows: ('tip', rows)), \
                patch.object(fleet, 'flock', lambda *a: contextlib.nullcontext()), patch.object(fleet, 'open_prs', lambda: 0), \
                patch.object(fleet, 'gh_body', lambda args, text: made.append(args) or 'https://x/pull/7'), \
                patch.object(fleet, 'pr_title', lambda ag, b: 'title'), patch.object(fleet, 'pr_body', lambda ag, b: 'body'), \
                patch.object(fleet, 'save', lambda: None), patch.object(fleet, 'log', lambda *a: None):
            fleet.FORK = fleet.fork()
            t.assertTrue(fleet.open_pr(types.SimpleNamespace(name='muse'), b, [dict(addr='82000010')]))
        t.assertEqual(b['pr'], 7)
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

    def test_fork_is_made_once_when_missing(t):
        gh, _, made = t.open_pr(False, have_fork=False)
        t.assertEqual(gh[1:], [['gh', 'repo', 'fork', fleet.CPP, '--clone=false', '--default-branch-only']])
        t.assertIn('tester:' + BRANCH, made)


if __name__ == '__main__':
    unittest.main()
