"""Batch branches go to your own fork when you can't push to the C++ repo (common.fork, pull_requests.open_pr); no network.   python -I tests/test_fork.py"""
import contextlib, os, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.fleet import fleet
from lsc4fleet.core import pinning
from lsc4fleet.core import common
from lsc4fleet.batches import checks, commits, pr_text, pull_requests

BRANCH = 'work-100-rolling-batch-3-tester-muse'


class Fork(unittest.TestCase):
    def open_pr(t, can_push, have_fork=True, ag=None, tip='tip', b=None):
        """common.fork at start, then one PR opened: (gh calls, git calls, the gh pr create args)."""
        gh, gits, made = [], [], []
        mine = common.CPP if have_fork else '{"message":"Not Found"}'
        b = b if b is not None else dict(num=3, issue='100', running={}, queue=[])
        with patch.object(fleet.config, 'can_push', lambda repo: can_push), patch.object(fleet.config, 'ME', ['tester']), \
                patch.object(common, 'FORK', ''), patch.object(common, 'sh', lambda cmd, **k: gh.append(cmd) or ('[]' if cmd[:3] == ['gh', 'pr', 'list'] else mine + '\n')), \
                patch.object(common, 'git', lambda *a, **k: gits.append(a) or ''), patch.object(checks, 'base', lambda: 'b' * 40), \
                patch.dict(common.CHECKED, {'b' * 40: (5, 5)}), patch.object(commits, 'build', lambda ag, parent, rows: (tip, rows)), \
                patch.object(common, 'flock', lambda *a: contextlib.nullcontext()), patch.object(pull_requests, 'open_prs', lambda: 0), \
                patch.object(common, 'gh_body', lambda args, text: made.append(args) or 'https://x/pull/7'), \
                patch.object(pr_text, 'pr_title', lambda ag, b: 'title'), patch.object(pr_text, 'pr_body', lambda ag, b: 'body'), \
                patch.object(common, 'save', lambda: None), patch.object(common, 'log', lambda *a: None):
            common.FORK = common.fork()
            t.assertTrue(pull_requests.open_pr(ag or types.SimpleNamespace(name='muse'), b, [dict(addr='82000010')]))
            t.assertFalse(common.moved(b))   # this run pushes where its branch is
        t.assertEqual(b['pr'], 7)
        t.assertEqual(common.moved(b), not can_push)   # FORK back to '' (push rights again): a branch on your fork has moved
        return gh, gits, made[0]

    def test_can_push_is_unchanged(t):
        gh, gits, made = t.open_pr(True)
        t.assertEqual(gh, [])   # no fork looked up or made
        t.assertEqual(gits, [(*common.CRED, 'ls-remote', '--heads', 'origin'), (*common.CRED, 'push', '-q', 'origin', 'tip:refs/heads/' + BRANCH)])
        t.assertEqual(made, ['pr', 'create', '-R', common.CPP, '--head', BRANCH, '--base', 'main', '--title', 'title'])

    def test_cannot_push_uses_your_fork(t):
        url = 'https://github.com/tester/' + common.CPP.split('/')[1]
        gh, gits, made = t.open_pr(False)
        t.assertEqual(gh, [['gh', 'api', 'repos/tester/' + common.CPP.split('/')[1], '--jq', '.parent.full_name']])   # it's there: not made again
        t.assertEqual(gits, [(*common.CRED, 'ls-remote', '--heads', url), (*common.CRED, 'push', '-q', url, 'tip:refs/heads/' + BRANCH)])
        t.assertEqual(made, ['pr', 'create', '-R', common.CPP, '--head', 'tester:' + BRANCH, '--base', 'main', '--title', 'title'])

    def test_overnight_pr_uses_your_fork(t):   # an overnight agent's PR (publish_intent) goes where every other push goes
        url, b = 'https://github.com/tester/' + common.CPP.split('/')[1], dict(num=3, issue='100', running={}, queue=[], rows=[])
        with patch.object(fleet.overnight, 'event', lambda *a, **k: None):
            gh, gits, made = t.open_pr(False, ag=types.SimpleNamespace(name='muse', overnight=True), tip='c' * 40, b=b)
        t.assertEqual(gits, [(*common.CRED, 'ls-remote', '--heads', url), (*common.CRED, 'ls-remote', '--heads', url, 'refs/heads/' + BRANCH),
                             (*common.CRED, 'push', '-q', url, 'c' * 40 + ':refs/heads/' + BRANCH)])
        t.assertEqual(made[:6], ['pr', 'create', '-R', common.CPP, '--head', 'tester:' + BRANCH])
        t.assertEqual((b['fork'], 'publish_intent' in b), ('tester/' + common.CPP.split('/')[1], False))

    def test_fork_is_made_once_when_missing(t):
        gh, _, made = t.open_pr(False, have_fork=False)
        t.assertEqual(gh[1:], [['gh', 'repo', 'fork', common.CPP, '--clone=false', '--default-branch-only']])
        t.assertIn('tester:' + BRANCH, made)


class LatePush(unittest.TestCase):
    """push_late with your fork as the remote (real git, a bare repo as the fork): a run stopped mid-push is settled from
    the branch there, and a branch ahead of the saved tip (a stopped run's push) takes the new rows on top."""
    def setUp(t):
        t.d = tempfile.mkdtemp(); t.addCleanup(shutil.rmtree, t.d, True)
        t.wt, t.fork = t.d + '/wt', t.d + '/fork.git'
        t.g = lambda *a: subprocess.run([pinning.exe('git'), '-C', t.wt, '-c', 'user.name=t', '-c', 'user.email=t@t', *a],
                                        capture_output=True, text=True, check=True).stdout.strip()
        os.makedirs(t.wt); t.g('init', '-q'); t.g('init', '-q', '--bare', t.fork)
        t.g('config', 'user.name', 't'); t.g('config', 'user.email', 't@t')   # (the fleet's own git calls: its identity)
        t.t0 = t.commit('HEAD', [])[0]

    def commit(t, parent, rows, wt=None, who='t@t'):   # as build(): one commit with these rows in matches.csv
        wt = wt or t.wt
        g = lambda *a: subprocess.run([pinning.exe('git'), '-C', wt, '-c', 'user.name=t', '-c', 'user.email=' + who, *a],
                                      capture_output=True, text=True, check=True).stdout.strip()
        text = (g('show', parent + ':matches.csv') + '\n' if rows else 'address,symbol,flags\n') + ''.join('%s,Sub,/O2\n' % r['addr'] for r in rows)
        if rows:
            g('checkout', '-q', '--detach', parent)
        with open(wt + '/matches.csv', 'w', newline='\n') as f:
            f.write(text.replace('\n\n', '\n'))
        g('add', '.'); g('commit', '-qm', 'rows\n\nAgent: tester muse')
        return g('rev-parse', 'HEAD'), list(rows)

    def elsewhere(t, rows, who='t@t'):   # a commit pushed to the fork from another clone: this one hasn't fetched it
        o = t.d + '/other'
        t.g('push', '-q', t.fork, t.t0 + ':refs/heads/work')
        subprocess.run([pinning.exe('git'), 'clone', '-q', '-b', 'work', t.fork, o], capture_output=True, check=True)
        tip = t.commit(t.t0, rows, wt=o, who=who)[0]
        subprocess.run([pinning.exe('git'), '-C', o, 'push', '-q', 'origin', tip + ':refs/heads/work'], capture_output=True, check=True)
        return tip

    def run_late(t, b, state='OPEN', head='', build=None, git=None):
        sh = common.sh
        gh = lambda cmd: head if 'headRefOid' in cmd else state
        with patch.object(common, 'CPP_CLONE', t.wt), patch.object(common, 'remote', lambda: t.fork), patch.object(common, 'CRED', []), \
                patch.object(common, 'sh', lambda cmd, **k: gh(cmd) if cmd[0] == 'gh' else sh(cmd, **k)), \
                patch.object(commits, 'build', build or (lambda ag, parent, rows: t.commit(parent, rows))), patch.object(common, 'gh_body', lambda *a: ''), \
                patch.object(pr_text, 'pr_body', lambda *a: ''), patch.object(common, 'doing', lambda *a: None), \
                patch.object(common, 'save', lambda: None), patch.object(common, 'log', lambda *a: None), \
                patch.object(common, 'git', git or common.git):
            return pull_requests.push_late(types.SimpleNamespace(name='muse'), b)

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

    def test_fetch_first_is_retried(t):
        """The fork has a commit of this fleet's this clone never fetched: git says "fetch first", not "non-fast-forward".
        The retry takes it, and a row that matched between the tries (no 'issue' yet) goes up too."""
        t1 = t.elsewhere([dict(addr='82000010')])
        b = t.batch('82000010', '82000020')
        def build(ag, parent, rows):
            t.assertTrue(all(r.get('issue') == '100' for r in rows), rows)   # (build names the issue in each commit)
            b['results'].setdefault('82000030', dict(addr='82000030', exact=True))   # a worker finished one meanwhile
            return t.commit(parent, rows)
        t.assertEqual(t.run_late(b, build=build), 'OPEN')
        t.assertEqual((sorted(b['pushed']), 'pushing' in b), (['82000010', '82000020', '82000030'], False))
        t.assertEqual(t.g('--git-dir', t.fork, 'rev-parse', 'work'), b['tip'])
        t.assertEqual(t.g('rev-parse', b['tip'] + '~1'), t1)

    def test_someone_elses_commit_stands(t):
        """A maintainer's fixup, or GitHub's "Update branch", on the PR: the fleet doesn't push on top of it."""
        theirs = t.elsewhere([dict(addr='82000010')], who='maintainer@x')
        b = t.batch('82000020')
        with t.assertRaises(RuntimeError):
            t.run_late(b)
        t.assertEqual((b['tip'], b['pushed'], 'pushing' in b), (t.t0, [], False))
        t.assertEqual(t.g('--git-dir', t.fork, 'rev-parse', 'work'), theirs)

    def test_stopped_mid_push_then_merged(t):
        """The PR merged (or closed) after a run stopped mid-push: what landed counts as in it, and the record goes."""
        t1 = t.commit(t.t0, [dict(addr='82000010')])[0]; t.g('push', '-q', t.fork, t1 + ':refs/heads/work')
        b = t.batch('82000010', pushing={'tip': t1, 'rows': ['82000010']})
        t.assertEqual(t.run_late(b, state='MERGED', head=t1), 'MERGED')
        t.assertEqual((b['tip'], b['pushed'], 'pushing' in b), (t1, ['82000010'], False))
        b = t.batch('82000010', pushing={'tip': t1, 'rows': ['82000010']})   # it didn't land: the row stays late
        t.assertEqual(t.run_late(b, state='CLOSED', head=t.t0), 'CLOSED')
        t.assertEqual((b['tip'], b['pushed'], 'pushing' in b), (t.t0, [], False))

    def test_stopped_after_merging_main(t):
        """A run stopped right after merge_main pushed: the branch is ahead by this fleet's merge commit, which brings main's
        commits (other people's). It is taken; the next rows go on top."""
        t.g('checkout', '-q', '--detach', t.t0)
        with open(t.wt + '/other.txt', 'w') as f:
            f.write('main\n')
        t.g('add', '.'); t.g('-c', 'user.email=someone@x', 'commit', '-qm', 'main moved on')
        main = t.g('rev-parse', 'HEAD')
        t1 = t.commit(t.t0, [dict(addr='82000010')])[0]
        merge = t.g('commit-tree', t.g('rev-parse', main + '^{tree}'), '-p', t1, '-p', main, '-m', "100: merge main\n\nAgent: tester muse")
        t.g('push', '-q', t.fork, merge + ':refs/heads/work')
        b = t.batch('82000010', '82000020')
        b['tip'], b['pushed'] = t1, ['82000010']
        t.run_late(b)
        t.assertEqual((sorted(b['pushed']), t.g('rev-parse', b['tip'] + '~1')), (['82000010', '82000020'], merge))

    def test_fetch_head_of_another_fetch(t):
        """Another fetch in the clone (fetch_main, the other fleet) right after adopt_remote's own doesn't change what it reads."""
        t.g('push', '-q', t.fork, t.t0 + ':refs/heads/other')
        t1 = t.commit(t.t0, [dict(addr='82000010')])[0]; t.g('push', '-q', t.fork, t1 + ':refs/heads/work')
        real = common.git
        def git(*a, **k):
            out = real(*a, **k)
            if 'fetch' in a and any('refs/heads/work' in x for x in a):
                real('fetch', '-q', t.fork, 'refs/heads/other')
            return out
        b = t.batch('82000010', pushing={'tip': t1, 'rows': ['82000010']})
        t.run_late(b, git=git)
        t.assertEqual((b['tip'], b['pushed']), (t1, ['82000010']))

if __name__ == '__main__':
    unittest.main()
