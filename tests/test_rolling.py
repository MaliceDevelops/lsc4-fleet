"""Rolling claims (rolling_claims.advance) against a pretend GitHub that keeps nextbatch's rules.   python -I tests/test_rolling.py"""
import contextlib, json, os, random, re, sys, tempfile, types, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.matching import harness
from lsc4fleet.fleet import fleet
from lsc4fleet.core import common
from lsc4fleet.batches import claiming, commits, pull_requests, rolling_claims
from tests import fleetparts
import unittest.mock


TIP = 'a' * 40   # every branch's commit here


class World:
    """PRs, claims and releases as GitHub has them. A claim is refused as nextbatch.py does (cpp_holding, MAX_OPEN_PRS)."""
    def __init__(w, test, keys=2, jobs=16, p_exact=.4, seed=1, others=0):
        w.t, w.rng, w.p = test, random.Random(seed), p_exact
        w.prs, w.held, w.next, w.released, w.refused = {}, set(), 0x82000000, [], []
        w.others, w.comments, w.fail, w.peak, w.claims = others, [], set(), 0, []   # others: ready PRs of another fleet of yours
        w.ag = types.SimpleNamespace(name='muse', keys=['muse', 'muse2'][:keys], count=200, jobs=jobs, model='m', line='u/muse (m)',
                                     busy={k: 0 for k in ['muse', 'muse2'][:keys]}, batches=[], wait_until=0, matched={},
                                     by=lambda k: k)
        w.ag.cur = lambda: next((b for b in w.ag.batches if not b['final']), None)

    def counted(w):
        d = [p['draft'] for p in w.prs.values() if p['state'] == 'OPEN']
        return d.count(False) + max(0, d.count(True) - 1) + w.others

    def named(w):
        return '\n'.join(p['title'] + p['body'] for p in w.prs.values() if p['state'] == 'OPEN') + ' '.join(
            a for p in w.prs.values() if p['state'] == 'OPEN' for a in p['rows'])

    # ---- what fleet.py calls -------------------------------------------------------------------------------------
    def sh(w, cmd, **k):
        what = ' '.join(cmd[1:3])
        if what in w.fail:
            w.fail.discard(what)
            raise RuntimeError('HTTP 502')
        if what == 'pr view':
            return w.prs[int(cmd[3])]['state'] + '\n'
        if what == 'pr list':
            if '--head' in cmd:   # a publication that didn't finish looks its PR up by branch
                return json.dumps([dict(number=n, headRefOid=TIP, author=dict(login='tester')) for n, p in w.prs.items()
                                   if p['branch'] == cmd[cmd.index('--head') + 1]])
            return json.dumps([dict(number=n, isDraft=p['draft'], mergeable='MERGEABLE', headRefOid=TIP) for n, p in w.prs.items() if p['state'] == 'OPEN'])
        if what == 'pr ready':
            p = w.prs[int(cmd[3])]
            w.t.assertFalse([a for a in w.running() if a in p['body']], 'a PR out for review names running rows')
            p['draft'] = False
            return ''
        raise AssertionError(cmd)

    def gh_body(w, args, text):
        what = ' '.join(args[:2])
        if what in w.fail:
            w.fail.discard(what)
            raise RuntimeError('HTTP 502')
        if what == 'pr create':
            n = 900 + len(w.prs)
            w.prs[n] = dict(state='OPEN', branch=args[args.index('--head') + 1], draft='--draft' in args, body=text, rows=[], title=args[args.index('--title') + 1])
            w.t.assertLessEqual(w.counted(), common.MAX_PRS)
            return 'https://x/pull/%d' % n
        if what == 'pr edit':
            w.prs[int(args[2])].update(body=text, title=args[args.index('--title') + 1] if '--title' in args else w.prs[int(args[2])]['title'])
        elif text.startswith('release'):
            for a in re.findall(r'\b82[0-9A-F]{6}\b', text.splitlines()[0]):
                w.t.assertIn(a, w.held, 'released twice, or never held')
                w.held.discard(a)
                w.released.append(a)
        w.comments.append(text)
        return 'https://x/c'

    def build(w, ag, parent, rows):
        return TIP, list(rows)

    def claim_rows(w, ag):
        own = w.named()
        loose = [a for a in w.held if a not in own]
        if loose or w.counted() >= common.MAX_PRS:
            w.refused.append(loose)
            ag.wait_until = fleet.time.time() + 600
            return
        n = claiming.claim_size(ag) if not rolling_claims.rolling(ag) and rolling_claims.one_batch(ag) else claiming.claim_budget(ag)[1]
        w.claims.append((n, sum(ag.busy.values())))
        rows = ['%08X' % (w.next + 16 * i) for i in range(n)]
        w.next += 16 * n
        w.held |= set(rows)
        claiming.new_batch(ag, '100', rows, 'https://x/claim%d' % w.next)

    # ---- the workers ---------------------------------------------------------------------------------------------
    def running(w):
        return {a for b in w.ag.batches for a in b['running']}

    def work(w, share=.1):
        """Some running rows end, then every free slot takes a queued one: as fleet.worker does."""
        for b in w.ag.batches:
            for a, k in list(b['running'].items()):
                if w.rng.random() < (share if int(a, 16) % 7 or share == 1 else share / 20):   # one in seven is slow
                    row = next(r for r in b['rows'] if r[1] == a)
                    ok = w.rng.random() < w.p
                    del b['running'][a]
                    w.ag.busy[k] -= 1
                    b['results'][a] = dict(addr=a, exact=ok, score='9/9' if ok else '3/9', runs=5, tokens=[1, 1], key=k, size=row[2],
                                           src='int f();', diff=[], sym='f', flags='/O2', loop='search')
        for k in w.ag.keys:
            while w.ag.busy[k] < w.ag.jobs and (b := next((b for b in w.ag.batches if b['queue']), None)):
                b['running'][b['queue'].pop(0)] = k
                w.ag.busy[k] += 1


class Rolling(unittest.TestCase):
    def setUp(t):
        t.d = tempfile.mkdtemp()
        settings = unittest.mock.patch.object(fleet.config, 'load', return_value={'agents': [dict(name='muse')]})
        settings.start()
        t.addCleanup(settings.stop)
        t.keep = fleetparts.keep('sh', 'gh_body', 'build', 'claim_rows', 'base', 'git', 'save', 'log', 'doing', 'CPP_CLONE', 'RUST_CLONE', 'STATE_DIR',
                                 'STOP', 'MAX_PRS', 'open_prs', 'flock', 'past_stop', 'time', 'on_hold')   # what world() swaps
        t.backends, t.me = dict(harness.BACKENDS), list(fleet.config.ME)
        fleet.config.ME[:] = ['tester']
        harness.BACKENDS.clear()
        harness.BACKENDS.update({k: dict(agent='muse', model='m', rolling=True, loop='search', runs=200) for k in ('muse', 'muse2')})
        t.now = [1e9]
        os.makedirs(t.d + '/rust/docs/function-index')
        for f, text in (('/rust/docs/function-index/functions.csv', 'address,size\n'), ('/matches.csv', 'address,symbol,flags\n')):
            with open(t.d + f, 'w') as h:
                h.write(text)

    def tearDown(t):
        fleetparts.put_back(t.keep)
        common.FORK = ''
        pull_requests.LOOKED.clear()
        harness.BACKENDS.clear(); harness.BACKENDS.update(t.backends)
        fleet.config.ME[:] = t.me

    def test_miss_while_pushing(t):
        """A row misses while its batch's matches are pushed (that takes a minute or two): the claim after it is not refused."""
        w = t.rows(t.world(seed=3, jobs=40))
        build = w.build

        def slow(ag, parent, rows):
            b = w.ag.cur()
            if b and b['pr'] and (mine := [(a, k) for a, k in b['running'].items() if a not in (b.get('line') or {})]):
                a, k = mine[0]   # (not one that waits for a helper: test_helper.py runs this too)
                del b['running'][a]
                w.ag.busy[k] -= 1
                b['results'][a] = dict(addr=a, exact=False, score='3/9', runs=5, tokens=[1, 1], key=k, size=64, src='int f();', diff=[], sym='f', flags='/O2', loop='search')
            return build(ag, parent, rows)
        commits.build = w.build = slow
        t.run_minutes(w, 200, merge=5)
        t.assertEqual(w.refused, [])
        t.finish(w)

    def test_match_while_pushing(t):
        """A row matches while its batch's matches are pushed, after the push took what was late: the PR's text, written as
        the push ends, still names it, so the claim after it is not refused (12-14: 11 such rows held up a claim)."""
        w = t.rows(t.world(seed=3, jobs=40))
        build = w.build

        def slow(ag, parent, rows):
            b = w.ag.cur()
            if b and b['pr'] and (mine := [(a, k) for a, k in b['running'].items() if a not in (b.get('line') or {})]):
                a, k = mine[0]
                del b['running'][a]
                w.ag.busy[k] -= 1
                b['results'][a] = dict(addr=a, exact=True, score='9/9', runs=5, tokens=[1, 1], key=k, size=64, src='int f();', diff=[], sym='f', flags='/O2', loop='search')
            return build(ag, parent, rows)
        commits.build = w.build = slow
        t.run_minutes(w, 200, merge=5)
        t.assertEqual(w.refused, [])
        t.finish(w)

    def test_drop_tail_rolling(t):
        """nextbatch refuses a claim over a rolling batch's late match anyway: it goes up to its open PR and the claim is tried
        again once."""
        w = t.rows(t.world())
        t.run_minutes(w, 30)
        b = w.ag.cur()
        t.assertTrue(b and b['pr'] and not b['final'])
        a, k = next(iter(b['running'].items()))
        del b['running'][a]
        w.ag.busy[k] -= 1
        b['results'][a] = dict(addr=a, exact=True, score='9/9', runs=5, tokens=[1, 1], key=k, size=64, src='int f();', diff=[], sym='f', flags='/O2', loop='search')
        t.assertTrue(rolling_claims.drop_tail(w.ag, [a]))
        t.assertIn(a, b['pushed'])
        t.assertFalse(rolling_claims.drop_tail(w.ag, [a]))   # nothing more to do: the second refusal waits as before
        t.finish(w)

    def test_tries_are_kept_over_a_restart(t):
        for k, ev in (('muse', [('A', 'compile', 9), ('A', 'done', 0), ('A', 'start', 0), ('A', 'compile', 3), ('B', 'compile', 7)]), ('muse2', [('A', 'compile', 4)])):
            os.makedirs('%s/%s/harness' % (t.d, k))
            with open('%s/%s/harness/events.jsonl' % (t.d, k), 'w') as h:
                h.write(''.join(json.dumps(dict(t=i + (9 if k == 'muse2' else 0), addr=a, what=w, builds=n)) + '\n' for i, (a, w, n) in enumerate(ev)) + '{"cut')
        common.STATE_DIR = t.d
        t.assertEqual(fleet.compiled(types.SimpleNamespace(keys=['muse', 'muse2', 'none']), dict(running={'A': 'muse2'})), {'A': 7})

    def test_streak_replies_and_time_are_kept_over_a_restart(t):
        """history(): since the row's last end, across its restarts and keys: compiles, those since its best last rose,
        replies, and the time it ran, the gap while the fleet was stopped left out (alliebyte's #28)."""
        ev = {'muse': [(0, 'B', 'start', 0, -1), (1, 'B', 'compile', 2, .5), (2, 'B', 'done', 0, .5),   # an earlier try
                       (100, 'B', 'start', 0, .5), (110, 'B', 'compile', 4, .6), (120, 'B', 'empty', 0, .6),
                       (130, 'B', 'compile', 3, .6), (140, 'B', 'compile', 2, .6)],   # stopped; 500 s later: muse2
              'muse2': [(640, 'B', 'start', 0, .6), (650, 'B', 'compile', 4, .6), (660, 'B', 'compile', 1, .7),
                        (670, 'B', 'compile', 3, .7)]}
        for k, rows in ev.items():
            os.makedirs('%s/%s/harness' % (t.d, k))
            with open('%s/%s/harness/events.jsonl' % (t.d, k), 'w') as h:
                h.write(''.join(json.dumps(dict(t=s, addr=a, what=w, builds=n, best=b)) + '\n'
                                for s, a, w, n, b in rows))
        common.STATE_DIR = t.d
        got = fleet.history(types.SimpleNamespace(keys=['muse', 'muse2']), dict(running={'B': 'muse2'}))
        t.assertEqual(got, {'B': dict(used=17, flat=3, replies=7, secs=40 + 30)})

    def test_a_sibling_probe_is_charged_once_over_a_restart(t):
        """history(): the combined beta's sibling probe counts as a compile and is remembered, so after a restart
        search.work_row neither runs nor charges it again."""
        rows = [(0, 'B', 'start', 0, -1), (1, 'B', 'sibling_probe', 1, .4), (2, 'B', 'compile', 3, .5)]
        os.makedirs('%s/muse/harness' % t.d)
        with open('%s/muse/harness/events.jsonl' % t.d, 'w') as h:
            h.write(''.join(json.dumps(dict(t=s, addr=a, what=w, builds=n, best=b)) + '\n' for s, a, w, n, b in rows))
        common.STATE_DIR = t.d
        got = fleet.history(types.SimpleNamespace(keys=['muse']), dict(running={'B': 'muse'}))
        t.assertEqual(got, {'B': dict(used=4, flat=0, replies=1, secs=2, sibling_probes=1)})

    def test_cpu_preflight_does_not_count_as_model_on_restart(t):
        os.makedirs('%s/muse/harness' % t.d)
        ev = [('start', 0), ('cpu_preflight_start', 0), ('cpu_preflight_attempt', 0),
              ('cpu_preflight_result', 1), ('cpu_preflight_attempt', 0), ('cpu_preflight_result', 0),
              ('compile', 2)]
        with open('%s/muse/harness/events.jsonl' % t.d, 'w') as h:
            for i, (what, builds) in enumerate(ev):
                h.write(json.dumps(dict(t=i, addr='B', what=what, builds=builds, best=.9)) + '\n')
        common.STATE_DIR = t.d
        got = fleet.history(types.SimpleNamespace(keys=['muse']), dict(running={'B': 'muse'}))['B']
        t.assertEqual((got['used'], got['replies'], got['cpu_preflight_started'],
                       got['cpu_preflight_attempts'], got['cpu_preflight_builds']), (2, 1, True, 2, 1))

    def test_ramp_on_start(t):
        """Rows at once rise evenly over `ramp` minutes, each key its own share; 0, or the ramp's end, gives them all."""
        ag, t0 = types.SimpleNamespace(jobs=75, keys=['muse', 'muse2']), 1000.0
        up = fleet.UP_AT[0]
        try:
            fleet.UP_AT[0] = t0
            for k in ag.keys:   # (setUp's backends say nothing: the default, 5 minutes)
                t.assertEqual([fleet.ramp_slots(ag, k, t0 + m * 60) for m in (0, 1, 2.5, 5, 9)], [1, 15, 38, 75, 75])
            harness.BACKENDS['muse']['ramp'] = 0
            t.assertEqual(fleet.ramp_slots(ag, 'muse', t0), 75)
            harness.BACKENDS['muse']['ramp'] = 10
            t.assertEqual(fleet.ramp_slots(ag, 'muse', t0 + 300), 38)
            t.assertEqual(fleet.ramp_slots(ag, 'muse2', t0 + 300), 75)   # each key reads its own agent entry
        finally:
            fleet.UP_AT[0] = up

    def world(t, **k):
        w = World(t, **k)
        common.CHECKED['b' * 40] = (5, 5)

        fleetparts.swap(sh=w.sh, gh_body=w.gh_body, build=w.build, claim_rows=w.claim_rows, base=lambda: 'b' * 40,
                        save=lambda: None, git=lambda *a, **k: '', log=lambda *a: None, doing=lambda *a: None, CPP_CLONE=t.d, RUST_CLONE=t.d,
                        STATE_DIR=t.d, STOP=t.d + '/stop', MAX_PRS=3, open_prs=w.counted, flock=lambda *a: contextlib.nullcontext(),
                        past_stop=lambda ag: False, on_hold=lambda: [],
                        time=types.SimpleNamespace(time=lambda: t.now[0], strftime=lambda *a: '', localtime=lambda *a: None))
        return w

    def run_minutes(t, w, n, share=.1, merge=0, each=None):
        used = []
        for i in range(n):
            t.now[0] += 60
            if each:
                each(i)
            try:
                fleet.tick(w.ag)
            except RuntimeError:   # supervise logs it and looks again a minute later
                pass
            w.work(share)
            used.append(sum(w.ag.busy.values()))
            if merge and i % merge == 0:
                for p in w.prs.values():   # the team merges what is out for review
                    if p['state'] == 'OPEN' and not p['draft']:
                        p['state'] = 'MERGED'
                        w.held -= set(w.rows_of(p))
                        break
            t.check(w)
        return used

    def check(t, w):
        live = [b for b in w.ag.batches if not b['final']]
        t.assertLessEqual(len(live), 1)
        where = [a for b in w.ag.batches for a in b['pushed']]
        t.assertEqual(len(where), len(set(where)), 'a match is in two PRs')
        t.assertFalse(set(where) & set(w.released))
        for b in w.ag.batches:
            t.assertEqual(len({r[1] for r in b['rows']}), len(b['rows']))
            t.assertLessEqual(set(b['running']) | set(b['queue']) | set(b['results']), {r[1] for r in b['rows']})

    def finish(t, w):
        """fleet.stop: nothing new, and every row ends in a PR out for review or back on the issue."""
        open(t.d + '/stop', 'w').close()
        for _ in range(60):
            t.run_minutes(w, 1, share=1)
            for p in w.prs.values():
                if p['state'] == 'OPEN' and not p['draft']:
                    p['state'] = 'MERGED'
            if not w.ag.cur() and all(b['settled'] for b in w.ag.batches):
                break
        os.remove(t.d + '/stop')
        t.assertIsNone(w.ag.cur() and w.ag.cur()['num'])
        t.assertTrue(all(b['settled'] for b in w.ag.batches))
        t.assertFalse([p for p in w.prs.values() if p['draft'] and p['state'] == 'OPEN'], 'a draft is left behind')
        total = (w.next - 0x82000000) // 16
        t.assertEqual(len(w.released) + sum(len(b['pushed']) for b in w.ag.batches), total, 'a row is in neither a PR nor a release')

    def rows(t, w):
        def rows_of(p):
            n = next(k for k, v in w.prs.items() if v is p)
            return [a for b in w.ag.batches if b['pr'] == n for a in b['pushed']]
        w.rows_of = rows_of
        return w

    def test_drain_hands_back_queued_rows_when_paused(t):
        """A usage-limit pause returns running rows to the queue; draining hands them back instead of waiting."""
        w = t.rows(t.world(keys=1, jobs=2))
        t.run_minutes(w, 1)
        b = w.ag.cur()
        t.assertTrue(b and b['running'])
        for a, k in list(b['running'].items()):   # what cli_limits.Paused does in fleet.worker
            del b['running'][a]
            w.ag.busy[k] -= 1
            b['queue'].append(a)
        with open(common.STOP, 'w'):
            pass
        with unittest.mock.patch.object(fleet.cli_limits, 'paused', return_value='opencode-cli paused'):
            t.run_minutes(w, 1)
        addrs = {r[1] for r in b['rows']}
        t.assertEqual(b['queue'], [])
        t.assertEqual(set(b['released']), addrs)
        t.assertTrue(b['final'] and b['settled'])
        t.assertIsNone(w.ag.cur())
        t.assertTrue(any('model CLI' in c and 'paused' in c for c in w.comments))

    def test_pause_stops_claims_but_drain_releases_workers(t):
        w = t.world()
        with open(t.d + '/regular.pause', 'w'):
            pass
        t.assertTrue(common.regular_paused())
        t.assertFalse(rolling_claims.may_claim(w.ag))
        w.ag.overnight = True   # obsolete flags cannot bypass a pause
        t.assertFalse(rolling_claims.may_claim(w.ag))
        with open(common.STOP, 'w'):
            pass
        t.assertFalse(common.regular_paused())
        t.assertFalse(rolling_claims.may_claim(w.ag))

    def test_keeps_slots_full(t):
        w = t.rows(t.world(jobs=64))
        used = t.run_minutes(w, 400, merge=5)
        t.assertEqual(w.refused, [])
        t.assertGreater(sum(used[20:]) / len(used[20:]), 128 * .85)
        sizes = [len(b['pushed']) for b in w.ag.batches if b['settled']]
        t.assertGreater(len(sizes), 5)
        t.assertTrue(all(20 <= n <= 60 for n in sizes), sizes)
        t.assertLessEqual(len(w.held), 128 + 2 * 60)   # what runs, and what waits for the team to merge
        t.finish(w)

    def test_small_agent(t):
        w = t.rows(t.world(keys=1, jobs=12))
        t.assertEqual((rolling_claims.refill(w.ag), claiming.claim_budget(w.ag)), (6, (12 * 64, 12)))
        t.run_minutes(w, 300, merge=5)
        t.assertEqual(w.refused, [])
        claims = sum(len(b.get('claims') or [1]) for b in w.ag.batches if not b['final'])
        t.assertGreater(claims, 1)
        t.finish(w)

    def test_no_reviews(t):
        """Nobody merges: the last PR you may have open stays a draft that grows, so claims go on."""
        w = t.rows(t.world())
        used = t.run_minutes(w, 400)
        t.assertEqual((w.refused, w.counted()), ([], 2))
        t.assertGreater(sum(used[-50:]) / 50, 32 * .5)
        t.assertGreater(max(len(b['pushed']) for b in w.ag.batches), 60)
        t.finish(w)

    def test_pr_limit(t):
        """Other fleets' PRs fill the limit before the first match: nothing is opened over it, and it goes on once one merges."""
        w = t.rows(t.world())
        t.run_minutes(w, 1, share=0)
        w.others = 3
        t.run_minutes(w, 30)
        t.assertEqual((w.prs, (w.next - 0x82000000) // 16), ({}, 32))
        w.others = 0
        t.run_minutes(w, 60)
        t.assertTrue(w.prs and (w.next - 0x82000000) // 16 > 32)
        t.finish(w)

    def test_closed_by_hand(t):
        w = t.rows(t.world())
        t.run_minutes(w, 30)
        b = w.ag.cur()
        n, run = b['pr'], set(b['running'])
        w.prs[n]['state'] = 'CLOSED'
        w.held -= set(b['pushed'])   # (its matches are the team's to judge)
        t.run_minutes(w, 60)
        t.assertNotEqual(b['pr'], n)
        t.assertIs(w.ag.cur(), b)   # the workers hold this dict
        t.assertTrue(run)
        t.finish(w)

    def test_github_hiccups(t):
        """Any call fails now and then: nothing is lost, doubled or left a draft."""
        for seed in range(6):
            w = t.rows(t.world(seed=seed))
            rng = random.Random(seed)

            def each(i):
                if rng.random() < .3:
                    w.fail = {rng.choice(['pr view', 'pr ready', 'pr edit', 'pr create', 'issue comment'])}
            t.run_minutes(w, 250, merge=5, each=each)
            w.fail = set()
            t.finish(w)

    def test_restart(t):
        w = t.rows(t.world())
        t.run_minutes(w, 60, merge=5)
        w.ag.batches = json.loads(json.dumps(w.ag.batches))   # as saved and read again (fleet.load)
        for b in w.ag.batches:
            b['queue'] = [x for x in b['queue'] + list(b['running']) if x not in b['results'] and x not in b['released']]
            b['running'] = {}
        w.ag.busy = {k: 0 for k in w.ag.keys}
        t.run_minutes(w, 60, merge=5)
        t.assertEqual(w.refused, [])
        t.finish(w)

    def test_push_rights_lost(t):
        """A restart finds you can't push to the C++ repo any more (#12: branches go to your fork): the PRs opened there take
        nothing more, their new matches and running rows go on in new PRs, and every row still ends in a PR or a release."""
        for on in (True, False):
            w = t.rows(t.world(seed=4))
            for i in harness.BACKENDS.values():
                i['rolling'] = on
            pushed = []
            common.git = lambda *a, **k: pushed.append(a) or ''
            t.keep.setdefault((common, 'FORK'), common.FORK)
            t.run_minutes(w, 40, merge=7)
            before = {n for n, p in w.prs.items() if p['state'] == 'OPEN'}
            t.assertTrue(before)
            w.ag.batches = json.loads(json.dumps(w.ag.batches))   # the restart (fleet.load), now with a fork
            for b in w.ag.batches:
                b['queue'] = [x for x in b['queue'] + list(b['running']) if x not in b['results'] and x not in b['released']]
                b['running'] = {}
            w.ag.busy = {k: 0 for k in w.ag.keys}
            common.FORK = 'tester/cpp'
            pushed.clear()
            rows, made = {n: len(w.rows_of(w.prs[n])) for n in before}, len(w.prs)
            t.run_minutes(w, 5)
            if on:   # rolling: the next matches open a new draft at once, not when the old batch is done
                t.assertGreater(len(w.prs), made)
            t.run_minutes(w, 60, merge=7)
            t.finish(w)
            t.assertFalse([a for a in pushed if 'push' in a and 'origin' in a], 'pushed to the C++ repo after the restart')
            t.assertEqual({n: len(w.rows_of(w.prs[n])) for n in before}, rows, 'an old PR took more rows')
            t.assertTrue(len(w.prs) > len(before))
            t.assertFalse([x for x in w.refused if x], 'a claim refused over rows held in no open PR')
            common.FORK = ''

    def test_switched_on_and_off(t):
        """The setting changes between two starts: the batch in hand goes on under the other rules."""
        for on in (False, True):
            w = t.rows(t.world())
            for i in harness.BACKENDS.values():
                i['rolling'] = on
            t.run_minutes(w, 25, merge=5)
            for i in harness.BACKENDS.values():
                i['rolling'] = not on
            t.run_minutes(w, 60, merge=5)
            t.finish(w)

    def pr_rows(t, n=30):
        for i in harness.BACKENDS.values():
            i.update(rolling=False, pr_rows=n)

    def test_pr_rows_alone(t):
        """Claims as a plain batch makes them; PRs of 30 matches or a few more, ready while slow rows run; one draft at most."""
        t.pr_rows()
        w = t.rows(t.world(jobs=170))
        w.ag.count, drafts = 200, []
        t.run_minutes(w, 400, merge=2, each=lambda i: drafts.append(sum(p['draft'] for p in w.prs.values() if p['state'] == 'OPEN')))
        t.assertEqual((w.refused, max(drafts)), ([], 1))
        t.assertGreater(len(w.claims), 5)
        t.assertTrue(all(n == 200 and busy <= 170 for n, busy in w.claims), w.claims)
        sizes = [len(b['pushed']) for b in w.ag.batches if b['settled']]
        t.assertGreater(len(sizes), 10)
        t.assertTrue(all(30 <= n <= 90 for n in sizes), sizes)
        t.finish(w)

    def test_pr_rows_hiccups_and_switch(t):
        for seed in range(4):
            t.pr_rows(0 if seed % 2 else 30)   # switched on, or off, in mid batch
            w = t.rows(t.world(seed=seed, jobs=64))
            rng = random.Random(seed)

            def each(i):
                if rng.random() < .3:
                    w.fail = {rng.choice(['pr view', 'pr ready', 'pr edit', 'pr create', 'issue comment'])}
            t.run_minutes(w, 60, merge=5, each=each)
            t.pr_rows(30 if seed % 2 else 0)
            t.run_minutes(w, 150, merge=5, each=each)
            w.fail = set()
            t.finish(w)

    def test_rows_are_named(t):
        """Each row in hand is in an open PR's text whenever a claim is made, and a row handed back is in none."""
        w = t.rows(t.world())
        real = w.claim_rows

        def claim(ag):
            b = ag.cur()
            if b:
                text = w.prs[b['pr']]['body']
                t.assertFalse([a for a in b['running'] if a not in text])
                t.assertFalse([a for a in b['released'] if a in text])
                t.assertIn('goes for review at about 20 matches', text)
            real(ag)
        claiming.claim_rows = claim
        t.run_minutes(w, 200, merge=5)
        t.assertTrue(any('later claims: [1](' in p['body'] for p in w.prs.values()))
        t.assertTrue(all(re.search(r'matches \d+ rows$', p['title']) for p in w.prs.values()))
        t.finish(w)


if __name__ == '__main__':
    unittest.main(warnings='ignore')   # (fleet.py leaves closing its read files to Python)
