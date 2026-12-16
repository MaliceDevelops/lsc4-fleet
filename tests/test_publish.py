"""A batch's matches end up in exactly one PR, wherever publishing is cut off (pull_requests.open_pr, publish_intent):
fleet.tick against a pretend GitHub, with the real state file and PR text; no network.   python -I tests/test_publish.py"""
import contextlib, hashlib, json, os, sys, tempfile, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.matching import harness, helper
from lsc4fleet.fleet import fleet
from lsc4fleet.core import common
from lsc4fleet.batches import checks, claiming, commits, holds, idle_release, near_share, pull_requests, rolling_claims

BASE = 'b' * 40
A, B, C, D = '82000010', '82000020', '82000030', '82000040'


class Dies(BaseException):
    """The process ends here: nothing after it runs, and only what was saved is left."""


class GitHub:
    """Branches and PRs. fail[step] = (exception, whether the step happened first), once."""
    def __init__(g):
        g.branches, g.commits, g.prs, g.fail, g.released, g.lag, g.others, g.builds = {}, {BASE: []}, {}, {}, [], 0, 0, 0
        g.left_out = set()

    def step(g, name, act):
        how, happens = g.fail.pop(name, (None, True))
        out = act() if happens else None
        if how:
            raise how('%s cut off' % name)
        return out

    def build(g, ag, parent, rows):
        g.builds += 1
        kept = [r for r in sorted(rows, key=lambda r: r['addr']) if r['addr'] not in g.left_out]
        tip = hashlib.sha1(('%s %d %s' % (parent, g.builds, [r['addr'] for r in kept])).encode()).hexdigest()
        g.commits[tip] = g.commits[parent] + [r['addr'] for r in kept]
        return tip, kept

    def git(g, *a, **k):
        a = a[len(common.CRED):]
        if a[0] == 'ls-remote':
            want = a[3] if len(a) > 3 else None
            return ''.join('%s\trefs/heads/%s\n' % (t, n) for n, t in g.branches.items()
                           if want in (None, 'refs/heads/' + n))
        assert a[0] == 'push', a
        tip, branch = a[-1].split(':refs/heads/')   # (no tip: delete the branch)
        lease = next((x.split(':')[1] for x in a if x.startswith('--force-with-lease=')), None)
        old = g.branches.get(branch)
        if lease:
            assert old == lease, 'stale lease'
        elif old:
            assert tip, 'a delete needs a lease'
            assert g.commits[old] == g.commits[tip][:len(g.commits[old])], 'non-fast-forward'
        g.step('push', lambda: g.branches.__setitem__(branch, tip) if tip else g.branches.pop(branch))
        return ''

    def open(g):
        return {n: p for n, p in g.prs.items() if p['state'] == 'OPEN'}

    def rows(g, n):
        return g.commits[g.branches[g.prs[n]['branch']]]

    def sh(g, cmd, **k):
        what = cmd[1:3]
        if what == ['pr', 'view']:
            if 'body' in cmd:
                return g.prs[int(cmd[3])]['body']
            return g.prs[int(cmd[3])]['state'] + '\n'
        if what == ['pr', 'ready']:
            g.prs[int(cmd[3])]['draft'] = False
            return ''
        assert what == ['pr', 'list'], cmd
        if '--head' not in cmd:
            return json.dumps([dict(isDraft=p['draft']) for p in g.open().values()] + [dict(isDraft=False)] * g.others)
        if g.lag:
            g.lag -= 1
            return '[]'
        head = cmd[cmd.index('--head') + 1]
        return json.dumps([dict(number=n, headRefOid=g.branches[p['branch']], author=dict(login=p['author']))
                           for n, p in g.prs.items() if p['branch'] == head])

    def gh_body(g, args, text):
        if args[:2] == ['issue', 'comment']:
            if text.startswith('release'):
                g.released += text.splitlines()[0].split()[1:]
            return 'https://x/c'
        title = args[args.index('--title') + 1] if '--title' in args else None
        if args[:2] == ['pr', 'edit']:
            g.prs[int(args[2])].update(body=text, **({'title': title} if title else {}))
            return ''
        branch = args[args.index('--head') + 1]

        def create():
            had = [n for n, p in g.open().items() if p['branch'] == branch]
            if had:
                raise RuntimeError('gh pr create failed: a pull request for branch "%s" into branch "main" already '
                                   'exists:\nhttps://github.com/o/r/pull/%d' % (branch, had[0]))
            assert branch in g.branches, 'no such branch'
            n = 900 + len(g.prs)
            g.prs[n] = dict(state='OPEN', branch=branch, author='tester', draft='--draft' in args, title=title, body=text)
            return 'https://x/pull/%d' % n
        return g.step('create', create)


class Publish(unittest.TestCase):
    def setUp(t):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        t.addCleanup(tmp.cleanup)
        t.d, t.g, t.rolling, t.log = tmp.name, GitHub(), False, []
        backends = dict(muse=dict(agent='muse', model='m', loop='search', runs=200))
        for target, name, value in (
                (common, 'STATE_DIR', t.d), (common, 'STATE_FILE', t.d + '/fleet-state-muse.json'),
                (common, 'CHECKED', {BASE: (5, 5)}), (common, 'ACTIVITY', {}), (common, 'AGENTS', []),
                (common, 'ACTIVE', {}), (common, 'IDLE', {}), (common, 'FORK', ''), (common, 'MAX_PRS', 3), (common, 'git', t.g.git), (common, 'sh', t.g.sh),
                (common, 'gh_body', t.g.gh_body), (common, 'flock', lambda *a: contextlib.nullcontext()),
                (common, 'log', lambda *a: t.log.append(a)), (checks, 'base', lambda: BASE),
                (commits, 'build', t.g.build), (fleet.config, 'ME', ['tester']), (holds, 'on_hold', lambda **k: []),
                (helper, 'sweep', lambda ag: None), (claiming, 'claim_next', lambda ag: None),
                (claiming, 'past_stop', lambda ag: False), (rolling_claims, 'may_claim', lambda ag: False),
                (rolling_claims, 'one_batch', lambda ag: t.rolling), (pull_requests, 'unblock', lambda ag: None),
                (pull_requests, 'unblock_one', lambda ag, b: None), (near_share, 'share', lambda ag, b: None)):
            p = patch.object(target, name, value)
            p.start()
            t.addCleanup(p.stop)
        p = patch.dict(harness.BACKENDS, backends, clear=True)
        p.start()
        t.addCleanup(p.stop)
        t.start()

    def start(t):
        """A fleet process: its agents, with the batches the state file holds."""
        common.AGENTS[:] = [common.Agent('muse=muse:200:4')]
        t.ag = common.AGENTS[0]
        fleet.load()

    def row(t, addr, exact=True):
        return dict(addr=addr, exact=exact, score='9/9' if exact else '3/9', runs=5, tokens=[1, 1], key='muse',
                    size=64, src='int f();', diff=[], sym='f', flags='/O2', loop='search')

    def batch(t, exact=(A,), running=(), rows=(A, B, C, D), **more):
        b = dict(num=1, issue='100', claim='https://x/claim', rows=[['-', a, 64, ''] for a in rows], queue=[],
                 running={a: 'muse' for a in running}, results={a: t.row(a) for a in exact}, final=False,
                 settled=False, pr=None, branch=None, tip=None, base=None, pushed=[], released=[])
        b.update(more)
        t.ag.batches.append(b)
        common.save()
        return b

    def match(t, addr, exact=True):
        """A worker finishes a running row."""
        b = next(b for b in t.ag.batches if addr in b['running'])
        del b['running'][addr]
        b['results'][addr] = t.row(addr, exact)
        common.save()

    def tick(t, restart=False):
        """One minute; True when it failed, and with restart the process is new afterwards."""
        try:
            fleet.tick(t.ag)
            failed = False
        except (RuntimeError, Dies) as e:
            failed, restart = True, restart or isinstance(e, Dies)
        if restart:
            running = {b['num']: dict(b['running']) for b in t.ag.batches}   # load queues them; the workers take them again
            t.start()
            for b in t.ag.batches:
                for a, k in running.get(b['num'], {}).items():
                    if a in b['queue']:
                        b['queue'].remove(a)
                        b['running'][a] = k
        return failed

    def publication(t, fail=None, lag=0, restart=False):
        """A batch with A matched and B running, published through one failure: what came out."""
        t.batch(running=(B,), rows=(A, B))
        t.g.fail, t.g.lag = dict(fail or {}), 0
        if fail:
            t.assertTrue(t.tick())
            t.assertIsNone(t.ag.batches[0]['pr'])
            t.g.lag = lag
            if restart:
                t.start()
                b = t.ag.batches[0]
                b['running'], b['queue'] = {x: 'muse' for x in b['queue']}, []
        t.assertFalse(t.tick())
        b = t.ag.batches[0]
        t.assertNotIn('publish_intent', b)
        t.assertEqual(list(t.g.branches), [b['branch']])
        pr = t.g.prs[b['pr']]
        return ([b[k] for k in ('pr', 'base', 'pushed', 'draft', 'fork', 'branch')], list(b['check']),
                t.g.commits[b['tip']], b['tip'] == t.g.branches[b['branch']], pr['title'], pr['body'], len(t.g.prs),
                t.g.released)

    def test_every_failure_point_ends_like_an_uninterrupted_run(t):
        whole = t.publication()
        t.assertEqual(whole[-2:], (1, []))
        for name, kw in {
                'before the push': dict(fail={'push': (RuntimeError, False)}),
                'push reply lost': dict(fail={'push': (RuntimeError, True)}),
                'create fails': dict(fail={'create': (RuntimeError, False)}),
                'create reply lost': dict(fail={'create': (RuntimeError, True)}),
                'reply lost, list lags': dict(fail={'create': (RuntimeError, True)}, lag=1),
                'dies before the push': dict(fail={'push': (Dies, False)}),
                'dies after the push': dict(fail={'push': (Dies, True)}),
                'dies after the create': dict(fail={'create': (Dies, True)}),
                'restart from saved state': dict(fail={'create': (RuntimeError, False)}, restart=True)}.items():
            with t.subTest(name):
                t.g.__init__()
                if os.path.exists(common.STATE_FILE):
                    os.remove(common.STATE_FILE)
                t.start()
                t.assertEqual(t.publication(**kw), whole)

    def test_record_is_saved_before_the_push(t):
        t.batch()
        t.g.fail = {'push': (Dies, False)}
        t.tick()
        work = t.ag.batches[0]['publish_intent']   # (read back from the file)
        t.assertEqual((work['addresses'], work['branch'], t.g.branches), ([A], 'work-100-rolling-batch-1-tester-muse', {}))

    def test_match_between_failure_and_retry_is_pushed_not_released(t):
        for rolling in (False, True):
            with t.subTest(rolling=rolling):
                t.g.__init__()
                t.ag.batches.clear()
                t.rolling = rolling
                t.batch(running=(B,), rows=(A, B), swept=0)
                t.g.fail = {'create': (RuntimeError, True)}
                t.assertTrue(t.tick())
                t.match(B)
                for _ in range(3):
                    t.assertFalse(t.tick())
                t.assertEqual((len(t.g.prs), t.g.rows(900), t.g.released), (1, [A, B], []))

    def split_batch(t):
        """A rolling batch whose PR 900 is full, with B matched since and C running."""
        t.rolling = True
        harness.BACKENDS['muse']['pr_rows'] = 1
        t.g.branches['old'] = tip = t.g.build(None, BASE, [t.row(A)])[0]
        t.g.prs[900] = dict(state='OPEN', branch='old', author='tester', draft=False, title='t', body='b')
        return t.batch(exact=(A, B), running=(C,), rows=(A, B, C), pr=900, branch='old', tip=tip, base=BASE,
                       check=(5, 5), pushed=[A], fork='', rolling=True, swept=0)

    def test_split_cut_off_and_retried_with_a_match_in_between(t):
        for name, fail, lag in (('push', (RuntimeError, False), 0), ('push', (Dies, True), 0),
                                ('create', (RuntimeError, True), 0), ('create', (Dies, True), 1)):
            with t.subTest(name=name, fail=fail, lag=lag):
                t.g.__init__()
                t.ag.batches.clear()
                t.split_batch()
                t.g.fail = {name: fail}
                t.assertTrue(t.tick())
                t.match(C)
                t.g.lag = lag
                for _ in range(3):
                    t.assertFalse(t.tick())
                t.assertEqual((len(t.g.prs), t.g.rows(900), t.g.rows(901), t.g.released), (2, [A], [B, C], []))
                done, b = t.ag.batches
                t.assertEqual((done['pr'], done['pushed'], b['pr'], b['num'], sorted(b['pushed'])), (900, [A], 901, 2, [B, C]))
                t.assertNotIn('publish_intent', done)
                t.assertNotIn('publish_intent', b)

    def test_split_is_finished_after_the_rolling_setting_is_turned_off(t):
        t.split_batch()
        t.g.fail = {'create': (RuntimeError, True)}
        t.assertTrue(t.tick())
        t.rolling = False
        t.assertFalse(t.tick())
        t.assertEqual((len(t.g.prs), t.g.rows(900), t.g.rows(901)), (2, [A], [B]))

    def test_opened_pr_that_fills_the_limit_is_still_taken(t):
        t.g.others = 2
        t.batch()
        t.g.fail = {'create': (RuntimeError, True)}
        t.assertTrue(t.tick())
        t.assertFalse(t.tick())
        t.assertEqual((t.ag.batches[0]['pr'], len(t.g.prs)), (900, 1))

    def test_full_before_anything_is_pushed_leaves_no_record(t):
        t.batch()
        with patch.object(pull_requests, 'open_prs', side_effect=[0, 3]):
            t.tick()
        t.assertEqual((t.g.branches, 'publish_intent' in t.ag.batches[0]), ({}, False))

    def test_full_on_retry_with_nothing_pushed_drops_the_record(t):
        t.batch()
        t.g.fail = {'push': (RuntimeError, False)}
        t.tick()
        t.g.others = 3
        t.tick()
        t.assertEqual((t.g.branches, 'publish_intent' in t.ag.batches[0]), ({}, False))

    def test_full_with_the_branch_up_later_publishes_current_work_on_it(t):
        for cut in (None, {'push': (Dies, False)}, {'push': (Dies, True)}, {'create': (Dies, True)}):
            with t.subTest(cut=cut):
                t.g.__init__()
                t.ag.batches.clear()
                t.batch(running=(B,), rows=(A, B))
                t.g.fail = {'create': (RuntimeError, False)}
                t.assertTrue(t.tick())
                t.g.others = 3
                t.assertFalse(t.tick())
                t.assertEqual((t.g.prs, len(t.g.branches)), ({}, 1))
                t.match(B)
                t.g.others, t.g.fail = 0, dict(cut or {})
                if cut:
                    t.assertTrue(t.tick())
                t.assertFalse(t.tick())
                pr = t.ag.batches[0]['pr']
                t.assertEqual((len(t.g.prs), len(t.g.branches), t.g.released), (1, 1, []))
                t.assertIn(B, t.g.rows(pr))
                t.assertEqual(t.ag.batches[0]['pushed'], t.g.rows(pr))

    def test_full_then_nothing_left_to_publish_removes_the_branch(t):
        t.batch()
        t.g.fail = {'create': (RuntimeError, False)}
        t.tick()
        t.g.others = 3
        t.tick()
        t.g.others, t.g.left_out = 0, {A}   # merged by someone else's PR meanwhile: the rebuild keeps none
        t.assertFalse(t.tick())
        t.assertEqual((t.g.branches, t.g.prs, 'publish_intent' in t.ag.batches[0]), ({}, {}, False))

    def test_row_left_out_of_the_commit_is_released_later(t):
        t.g.left_out = {B}
        t.batch(exact=(A, B), rows=(A, B))
        t.g.fail = {'create': (RuntimeError, True)}
        t.tick()
        t.tick()
        t.assertEqual((t.g.rows(900), t.g.released), ([A], [B]))

    def test_someone_elses_change_stops_it_and_says_so(t):
        t.batch()
        t.g.fail = {'create': (RuntimeError, False)}
        t.tick()
        branch = t.ag.batches[0]['branch']
        t.g.branches[branch] = 'e' * 40
        with t.assertRaisesRegex(RuntimeError, 'Unexpected remote tip'):
            fleet.tick(t.ag)
        t.g.prs[900] = dict(state='OPEN', branch=branch, author='someone', draft=False, title='t', body='b')
        with t.assertRaisesRegex(RuntimeError, 'Publication branch changed'):
            fleet.tick(t.ag)

    def test_idle_release_never_takes_a_match_waiting_to_be_published(t):
        """Publishing was cut off and then the claim sat idle: only the unfinished row goes back, and the PR, also one
        that was open already with that row in its text, ends without naming it."""
        def owners(issues, claimer, rows):
            return {a: (*claimer, '100') for a in rows}
        for split, step, happens in ((False, 'push', False), (False, 'create', True), (True, 'create', True)):
            with t.subTest(split=split, step=step):
                t.g.__init__()
                t.ag.batches.clear()
                t.rolling, row = False, C if split else B
                if split:
                    t.split_batch()
                else:
                    t.batch(running=(B,), rows=(A, B))
                t.g.fail = {step: (RuntimeError, happens)}
                t.assertTrue(t.tick())
                common.IDLE['muse'] = 1
                with patch.object(idle_release, 'owners', side_effect=RuntimeError('GitHub is down')):
                    prs = len(t.g.prs)
                    t.assertFalse(t.tick())
                    t.assertEqual((len(t.g.prs), t.g.released, 'muse' in common.IDLE), (prs, [], True))
                with patch.object(idle_release, 'owners', owners):
                    for _ in range(3):
                        t.assertFalse(t.tick())
                number, match = (901, B) if split else (900, A)
                t.assertEqual((t.g.released, len(t.g.prs), t.g.rows(number)), ([row], number - 899, [match]))
                t.assertNotIn(row, t.g.prs[number]['body'])

    def test_old_state_without_a_record(t):
        t.batch()
        t.assertNotIn('publish_intent', t.ag.batches[0])
        t.start()
        t.assertFalse(t.tick())
        t.assertEqual((t.ag.batches[0]['pr'], t.g.rows(900)), (900, [A]))


if __name__ == '__main__':
    unittest.main()
