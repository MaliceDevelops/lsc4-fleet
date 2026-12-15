"""A PR that conflicts with main (commits.merge_main, pull_requests.unblock) in a real git repo of its own.   python -I tests/test_merge.py"""
import json, os, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.matching import harness
from lsc4fleet.core import pinning
from lsc4fleet.core import common
from lsc4fleet.batches import commits, pull_requests

HEAD = {'matches.csv': 'address,symbol,flags\n', 'README.md': '# Matches\n\n| Address | What | Flags |\n|---|---|---|\n'}
ROW = {'matches.csv': '%s,Sub_%s,/O2\n', 'README.md': '| %s | does %s | /O2 |\n'}


class Merge(unittest.TestCase):
    def setUp(t):
        t.d = tempfile.mkdtemp()
        t.wt, t.logged = t.d + '/wt', []
        os.makedirs(t.wt); os.makedirs(t.d + '/o.git')
        t.g('init', '-q', '--bare', at=t.d + '/o.git'); t.g('init', '-q'); t.g('remote', 'add', 'origin', t.d + '/o.git')
        t.rows = ['82000010', '82000050', '82000090']
        t.old = t.commit(None, t.rows, {'near-misses/82000030.cpp': 'a\nb\nc\n', 'near-misses/82000060.cpp': 'a\nb\nc\n', 'near-misses/82000070.cpp': 'a\n'})
        t.ag = types.SimpleNamespace(name='muse', keys=['muse'], model='m', line='tester/muse (m)', batches=[])
        env = {k: 't' for k in ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL')}
        import contextlib
        t.on = [patch.object(common, 'CPP_CLONE', t.wt), patch.object(common, 'save', lambda: None), patch.object(common, 'log', lambda *a: t.logged.append(' '.join(map(str, a)))),
                patch.object(common, 'flock', lambda *a: contextlib.nullcontext()), patch.dict(pull_requests.LOOKED, {}, clear=True), patch.dict(os.environ, env)]
        [p.start() for p in t.on]

    def tearDown(t):
        [p.stop() for p in t.on]
        shutil.rmtree(t.d, ignore_errors=True)

    def g(t, *a, at=None):
        return subprocess.run([pinning.exe('git'), '-C', at or t.wt, '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.autocrlf=false', *a],
                              capture_output=True, text=True, encoding='utf-8', check=True).stdout

    def commit(t, parent, rows, files, foot=''):
        """A commit on parent with these rows in both lists and these files (None: deleted); its sha."""
        if parent:
            t.g('checkout', '-q', '-f', '--detach', parent)
        files = dict(files, **{f: HEAD[f] + ''.join(ROW[f] % (a, a) for a in sorted(rows)) + (foot if f == 'README.md' else '') for f in HEAD})
        for f, text in files.items():
            os.makedirs(os.path.dirname(t.wt + '/' + f), exist_ok=True)
            if text is None:
                os.remove(t.wt + '/' + f); continue
            with open(t.wt + '/' + f, 'w', newline='\n') as h:
                h.write(text)
        t.g('add', '-A'); t.g('commit', '-qm', 'x')
        return t.g('rev-parse', 'HEAD').strip()

    def pr(t, main, tip, **k):
        t.g('push', '-q', 'origin', main + ':refs/heads/main', tip + ':refs/heads/work')
        b = dict(dict(num=3, issue='100', pr=9, branch='work', tip=tip), **k)
        t.ag.batches = [b]
        return b

    def at(t, rev='work'):
        return t.g('rev-parse', rev, at=t.d + '/o.git').strip()

    def show(t, rev, f):
        return t.g('show', '%s:%s' % (rev, f))

    def test_both_sides_rows_are_kept(t):
        main = t.commit(t.old, t.rows + ['82000020', '82000054', '820000A0'], {'src/82000054.cpp': 'm', 'near-misses/82000060.cpp': 'a\nb\nmain\n', 'near-misses/82000030.cpp': 'a\nmain\nc\n'}, '\nmain adds a note\n')
        tip = t.commit(t.old, t.rows + ['82000052', '82000030', '82000058', '820000B0'], {'src/82000030.cpp': 'a\nb\nc\n', 'near-misses/82000030.cpp': None, 'near-misses/82000060.cpp': 'a\nb\nours\n'})
        b = t.pr(main, tip)
        t.assertTrue(commits.merge_main(t.ag, b))
        new = b['tip']
        t.assertEqual((t.at(), t.g('rev-parse', new + '^1', new + '^2').split()), (new, [tip, main]))
        want = sorted(t.rows + ['82000020', '82000054', '820000A0', '82000052', '82000030', '82000058', '820000B0'])
        t.assertEqual(t.show(new, 'matches.csv'), HEAD['matches.csv'] + ''.join(ROW['matches.csv'] % (a, a) for a in want))
        t.assertEqual(t.show(new, 'README.md'), HEAD['README.md'] + ''.join(ROW['README.md'] % (a, a) for a in want) + '\nmain adds a note\n')
        t.assertEqual(t.g('ls-tree', '-r', '--name-only', new).split(), ['README.md', 'matches.csv', 'near-misses/82000060.cpp', 'near-misses/82000070.cpp', 'src/82000030.cpp', 'src/82000054.cpp'])
        t.assertEqual(t.show(new, 'near-misses/82000060.cpp'), 'a\nb\nmain\n')
        t.assertEqual(t.show(new, 'src/82000030.cpp'), 'a\nb\nc\n')
        t.assertFalse(commits.merge_main(t.ag, b))   # no conflict now: nothing more is pushed
        t.assertEqual(t.at(), new)
        # main moves on again, and it merges again from there
        main = t.commit(main, t.rows + ['82000020', '82000054', '820000A0', '82000053'], {})
        t.g('push', '-q', 'origin', main + ':refs/heads/main')
        t.assertTrue(commits.merge_main(t.ag, b))
        t.assertEqual(t.show(b['tip'], 'matches.csv').split('\n')[1:-1], [(ROW['matches.csv'] % (a, a)).strip() for a in sorted(want + ['82000053'])])

    def test_no_conflict_no_push(t):
        b = t.pr(t.commit(t.old, t.rows, {'docs.md': 'x'}), tip := t.commit(t.old, t.rows + ['82000052'], {}))
        t.assertFalse(commits.merge_main(t.ag, b))
        t.assertEqual((b['tip'], t.at()), (tip, tip))

    def test_a_person_decides(t):
        """The same function matched twice, a row someone rewrote, a file only people change: the branch stays as it is."""
        ours = t.commit(t.old, t.rows + ['82000052'], {'src/82000052.cpp': 'ours', 'HOW.md': 'ours'})
        dropped = t.commit(t.old, t.rows[1:] + ['82000012'], {})
        for main, tip, why in ((t.commit(t.old, t.rows + ['82000052'], {'src/82000052.cpp': 'main'}), ours, 'src/82000052.cpp'),
                               (t.commit(t.old, t.rows + ['82000054'], {'HOW.md': 'main'}), ours, 'HOW.md'),
                               (t.commit(t.old, t.rows + ['82000014'], {}), dropped, 'same rows')):
            b = t.pr('+' + main, '+' + tip)
            b['tip'] = tip
            with t.assertRaisesRegex(RuntimeError, why):
                commits.merge_main(t.ag, b)
            t.assertEqual((b['tip'], t.at()), (tip, tip))

    def test_no_source_changes(t):
        """A git that takes a matched near miss for a renamed file would put main's edit of it in the source: refused."""
        main = t.commit(t.old, t.rows + ['82000032'], {'near-misses/82000030.cpp': 'a\nmain\nc\n'})
        tip = t.commit(t.old, t.rows + ['82000030'], {'src/82000030.cpp': 'a\nb\nc\n', 'near-misses/82000030.cpp': None})
        b, git = t.pr(main, tip), common.git
        with patch.object(common, 'git', lambda *a, **k: git(*(x for x in a if x not in ('-c', 'merge.renames=false')), **k) if 'merge-tree' in a else git(*a, **k)):
            with t.assertRaisesRegex(RuntimeError, 'also change src/82000030.cpp'):
                commits.merge_main(t.ag, b)
        t.assertEqual((b['tip'], t.at()), (tip, tip))
        t.assertTrue(commits.merge_main(t.ag, b))

    def test_someone_else_pushed(t):
        main, tip = t.commit(t.old, t.rows + ['82000054'], {}), t.commit(t.old, t.rows + ['82000052'], {})
        b = t.pr(main, tip)
        theirs = t.commit(tip, t.rows + ['82000052'], {'fix.md': 'x'})
        t.g('push', '-q', 'origin', theirs + ':refs/heads/work')
        pull_requests.unblock_one(t.ag, b); pull_requests.unblock_one(t.ag, b)
        t.assertEqual((b['tip'], t.at(), len(t.logged)), (tip, theirs, 1))   # said once, nothing overwritten

    def test_which_prs(t):
        """Only its own PRs, out for review, in conflict and as it left them; at most every 10 minutes."""
        seen, pr = [], lambda n, **k: dict(dict(number=n, isDraft=False, mergeable='CONFLICTING', headRefOid='t%d' % n), **k)
        t.ag.batches = [dict(num=n, pr=n, tip='t%d' % n, issue='100', branch='w') for n in range(1, 6)] + [dict(num=6, pr=6, tip='t6', draft=True), dict(num=7, pr=None)]
        said = json.dumps([pr(1), pr(2, isDraft=True), pr(3, mergeable='UNKNOWN'), pr(4, headRefOid='x'), pr(6), pr(8)])
        with patch.object(common, 'sh', lambda cmd, **k: said), patch.object(commits, 'merge_main', lambda ag, b: seen.append(b['pr'])):
            pull_requests.unblock(t.ag); pull_requests.unblock(t.ag)
            t.assertEqual(seen, [1])
            pull_requests.LOOKED['muse'] -= pull_requests.LOOK_SECS
            pull_requests.unblock(t.ag)
            t.assertEqual(seen, [1, 1])


if __name__ == '__main__':
    unittest.main()
