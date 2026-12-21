"""Close-miss helpers (helper.py): the rows they take, one conversation, and rolling_claims.advance's whole pretend GitHub again with
helpers on.   python -I tests/test_helper.py"""
import json, os, random, sys, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.matching import cli_agents, compile_compare, harness, helper, model_calls
from lsc4fleet.fleet import fleet
from lsc4fleet.core import common
from lsc4fleet.batches import holds
from lsc4fleet.fleet import lifecycle
import test_rolling as R
from tests import fleetparts

ROW = '%s 82000010  %-36s | %s'


def listing(eq, tot):
    """A match.py run with eq of tot words right."""
    out = compile_compare.Run('\n'.join(ROW % ('  ' if i < eq else '**', 'addi r3, r3, %d' % i, 'addi r3, r3, %d' % (i if i < eq else 99)) for i in range(tot)))
    out.verdict = eq, tot, eq == tot
    return out


def miss(a, score='7/9', **k):
    return dict(dict(addr=a, exact=False, score=score, runs=200, src='int f();', sym='f', flags='/O2', tokens=[1, 1], key='muse', size=8, diff=[]), **k)


class World(R.World):
    """Half the misses are close ones, and two helpers take them: a conversation ends each minute, some on an error."""
    def work(w, share=.1):
        before = {id(b): set(b['results']) for b in w.ag.batches}
        line = {a: k for b in w.ag.batches for a, k in b['running'].items() if a in (b.get('line') or {})}
        for b in w.ag.batches:
            for a in line:
                b['running'].pop(a, None)   # (the agent's own keys don't work on them)
        super().work(share)
        for b in w.ag.batches:
            for a in (b.get('line') or {}):
                b['running'][a] = line[a]
            for a in set(b['results']) - before[id(b)]:
                r = b['results'][a]
                if not r['exact'] and w.rng.random() < .5:
                    r['score'] = '7/9'
                    del b['results'][a]
                    if not helper.wait_for(w.ag, b, r):
                        b['results'][a] = r
        for h in helper.helpers('muse'):
            w.seen += helper.look(w.ag, h) == 1

    def talk(w, h, wt, picked, guide, matched, won):
        w.t.assertLessEqual(len(picked), harness.BACKENDS[h]['group'])
        rows = []
        for a, row, x, issue in picked:
            w.t.assertEqual((row[1], issue), (a, '100'))
            w.t.assertNotIn(harness.BACKENDS[h]['agent'], x['tried'])
            ok = w.rng.random() < .4
            r = dict(x['r'], exact=ok, score='9/9' if ok else '8/9', helped=harness.BACKENDS[h]['model'], helper_tokens=[1, 1], **(dict(helper=h, line='u/%s (m)' % h) if ok else {}))
            rows.append(types.SimpleNamespace(a=a, x=x, exact=ok, usage=[1, 1], s=types.SimpleNamespace(runs=3), result=lambda h, u, r=r: r))
            if ok:
                won(rows[-1], [1, 1])
        what = w.rng.random()
        if what < .05:
            raise OSError('the disk went away')
        return rows, 'timed out' if what < .1 else None


class Helped(R.Rolling):
    """Every test of test_rolling.py again, with helpers on: no row is lost, doubled or left behind."""
    def setUp(t):
        super().setUp()
        t.kept = {k: getattr(helper, k) for k in ('time', 'talk', 'too_little')}, harness.config.line, common.helper_note, holds.on_hold, holds.current_guide
        helper.REST.clear(); helper.FAILS.clear()
        for w, close in (('astra', 5), ('neon', 2)):
            os.makedirs('%s/%s/harness' % (t.d, w))
            open('%s/%s/harness/events.jsonl' % (t.d, w), 'w').close()
            harness.BACKENDS[w] = dict(agent=w, model='gpt', helps='muse', close=close, group=5, turns=10, keep=20, keep_week=10, connect='codex-cli')
        common.helper_note, holds.on_hold, holds.current_guide = (lambda *a: None), (lambda: []), (lambda: '')
        t.low = None

    def tearDown(t):
        for k, v in t.kept[0].items():
            setattr(helper, k, v)
        _, harness.config.line, common.helper_note, holds.on_hold, holds.current_guide = t.kept
        helper.REST.clear(); helper.FAILS.clear(); common.ACTIVITY.clear()
        super().tearDown()

    def world(t, **k):
        keep, R.World = R.World, World
        try:
            w = super().world(**k)
        finally:
            R.World = keep
        w.seen = 0
        helper.REST.clear(); helper.FAILS.clear()
        helper.time = types.SimpleNamespace(time=lambda: t.now[0], sleep=lambda s: None, strftime=lambda *a: '', localtime=lambda *a: None)
        helper.talk, helper.too_little = w.talk, lambda h: t.low
        return w

    def finish(t, w):
        open(t.d + '/stop', 'w').close()
        for _ in range(helper.WAIT // 60 + 30):   # (a row may wait that long for a helper that rests)
            t.run_minutes(w, 1, share=1)
        super().finish(w)
        t.assertFalse([b for b in w.ag.batches if b.get('line')], 'a row still waits for a helper')
        t.assertTrue(w.seen, 'no helper ever ran')

    def pr_rows(t, n=30):
        for i in harness.BACKENDS.values():
            if not i.get('helps'):
                i.update(rolling=False, pr_rows=n)

    def test_no_quota(t):
        """A helper whose quota is used up, for long or until soon, never holds the agent up."""
        for secs in (600, 1800, 9 * 3600):
            t.low = None
            w = t.rows(t.world())
            t.low = t.now[0] + secs, 'nothing is left'
            t.run_minutes(w, 120, merge=5, each=lambda i: setattr(t, 'low', (t.now[0] + secs, 'nothing is left')))
            t.assertEqual((w.refused, w.seen), ([], 0))
            t.low = None
            t.run_minutes(w, 60 + secs // 60, merge=5)
            t.finish(w)

    test_restart = test_push_rights_lost = None   # (they stand in for fleet.load: the next one does that with rows in line)

    def test_restart_in_mid_conversation(t):
        w = t.rows(t.world())
        t.run_minutes(w, 40, merge=5)
        for gone in (False, True):   # (then a start without any helper)
            b = w.ag.cur()
            for n in range(3):
                a = '%08X' % w.next
                w.next += 16
                w.held.add(a)
                b['rows'].append(['-', a, 64, ''])
                b.setdefault('line', {})[a] = dict(r=miss(a), since=t.now[0], tried=[], **({'by': 'astra', 'at': t.now[0]} if n else {}))
                b['running'][a] = 'astra'
            w.ag.batches = json.loads(json.dumps(w.ag.batches))
            if gone:
                for k in ('astra', 'neon'):
                    del harness.BACKENDS[k]
            for b in w.ag.batches:   # as fleet.load
                line = helper.restore(w.ag, b)
                t.assertEqual(set(line), set(b.get('line') or {}))
                t.assertFalse([x for x in (b.get('line') or {}).values() if 'by' in x])
                b['running'] = {x: k for x, k in b['running'].items() if x not in line}
                b['queue'] = [x for x in b['queue'] + list(b['running']) if x not in b['results'] and x not in b['released']]
                b['running'] = line
            t.assertEqual(any(b.get('line') for b in w.ag.batches), not gone)
            w.ag.busy = {k: 0 for k in w.ag.keys}
            t.run_minutes(w, 40, merge=5)
        t.assertEqual(w.refused, [])
        t.finish(w)

    def test_one_batch_per_claim(t):
        """Neither rolling nor pr_rows: the plain batch, whose PR opens with the rows in line named as running."""
        t.pr_rows(0)
        for seed in range(4):
            w = t.rows(t.world(seed=seed, jobs=32))
            w.ag.count = 32
            t.run_minutes(w, 300, merge=3)
            t.assertGreater(w.next - 0x82000000, 16 * 100)
            t.finish(w)


class Line(unittest.TestCase):
    """Which rows wait, for whom, and for how long."""
    def setUp(t):
        t.b, t.fl = dict(harness.BACKENDS), (helper.talk, cli_agents.quota, helper.time)
        harness.BACKENDS.clear()
        harness.BACKENDS.update(muse=dict(agent='muse', litellm=None), big=dict(agent='big', model='m1', helps='muse', close=5, group=2, turns=3, keep=20, keep_week=10, connect='codex-cli'),
                                other=dict(agent='other', model='m2', helps='ergo', close=5), old=dict(agent='old', model='m3', helps='muse'))
        t.keep = fleetparts.swap(save=lambda: None, log=lambda *a: None, on_hold=lambda: [], current_guide=lambda: '',
                                 helper_note=lambda w, s: common.ACTIVITY.__setitem__(harness.BACKENDS[w]['agent'], [s, 0]))
        cli_agents.quota = lambda i: dict(five=50, week=50, resets=0, week_resets=0)
        helper.REST.clear(); helper.FAILS.clear()
        t.now = 1e9
        helper.time = types.SimpleNamespace(time=lambda: t.now, sleep=lambda s: None, strftime=lambda *a: 'T', localtime=lambda *a: None)
        t.ag = types.SimpleNamespace(name='muse', batches=[t.batch('ABC')], matched={})

    def tearDown(t):
        harness.BACKENDS.clear(); harness.BACKENDS.update(t.b)
        fleetparts.put_back(t.keep)
        helper.talk, cli_agents.quota, helper.time = t.fl
        helper.REST.clear(); helper.FAILS.clear(); common.ACTIVITY.clear()

    def batch(t, rows):
        return dict(num=1, rows=[['-', a, 8, ''] for a in rows], queue=[], running={}, results={}, released=[], issue='100', pr=5, final=False)

    def test_which(t):
        b = t.ag.batches[0]
        for r, want in ((miss('A'), True), (miss('A', '3/9'), False), (miss('A', '4/9'), True), (miss('A', early=True), False), (miss('A', '0/0'), False),
                        (miss('A', '9/9', exact=True), False), (miss('A', src=None), False), (miss('A', error=True), False),
                        (miss('A', skipped='its code at 82000010 reads r30, which only the function around it sets'), False)):
            b.update(line={}, running={})
            t.assertEqual(helper.wait_for(t.ag, b, r), want, r)
            t.assertEqual((set(b['line']), b['running']), ({'A'}, {'A': 'big'}) if want else (set(), {}))
        b.update(line={}, running={}, released=['A'])   # handed back while it ran
        t.assertFalse(helper.wait_for(t.ag, b, miss('A')))
        b['released'] = []
        for score, pct, want in (('566/584', None, True), ('555/584', None, True), ('554/584', None, False), ('566/584', 0, False),
                                 ('566/584', 97, False), ('566/584', 96, True), ('4/9', 0, True), ('3/9', 0, False)):   # 95% or more matched, however far
            b.update(line={}, running={})
            harness.BACKENDS['big'].pop('close_pct', None) if pct is None else harness.BACKENDS['big'].update(close_pct=pct)
            t.assertEqual(helper.wait_for(t.ag, b, miss('A', score)), want, (score, pct))
        harness.BACKENDS['big'].pop('close_pct')
        b.update(line={}, running={})
        harness.BACKENDS['big']['close'] = 0   # no close-miss helper: as if this file weren't there
        t.assertFalse(helper.wait_for(t.ag, b, miss('A')) or 'A' in b['running'])
        t.assertEqual(helper.helpers('muse'), [])

    def test_group(t):
        b = t.ag.batches[0]
        b['running']['Z'] = 'muse'
        helper.wait_for(t.ag, b, miss('A', '5/9'))
        t.assertEqual(helper.pick(t.ag, 'big'), [])   # a fuller group may come
        helper.wait_for(t.ag, b, miss('B', '8/9')); helper.wait_for(t.ag, b, miss('C', '7/9'))
        t.assertEqual([a for a, *_ in helper.pick(t.ag, 'big', take=False)], ['B', 'C'])   # the closest first
        t.assertEqual([a for a, *_ in helper.pick(t.ag, 'big')], ['B', 'C'])
        t.now += helper.GATHER + 1
        t.assertEqual([a for a, *_ in helper.pick(t.ag, 'big')], ['A'])
        t.assertEqual(helper.pick(t.ag, 'big'), [])

    def test_big_close(t):
        """A big function 95% matched waits, and is picked, though it's more than `close` short; it ends when that's off."""
        b = t.ag.batches[0]
        b['running']['Z'] = 'muse'
        for a, score in (('A', '566/584'), ('B', '8/9')):
            t.assertTrue(helper.wait_for(t.ag, b, miss(a, score)))
        t.assertEqual([a for a, *_ in helper.pick(t.ag, 'big', take=False)], ['B', 'A'])   # the fewest instructions short first
        harness.BACKENDS['big']['close_pct'] = 0
        t.assertEqual([a for a, *_ in helper.pick(t.ag, 'big', take=False)], [])   # (a group of 2 may still fill)
        t.now += helper.GATHER + 1
        t.assertEqual([a for a, *_ in helper.pick(t.ag, 'big', take=False)], ['B'])
        t.assertEqual(helper.sweep(t.ag), 1)
        t.assertEqual((set(b['line']), b['results']['A']['score']), ({'B'}, '566/584'))   # no helper is for it now: it ends as its miss

    def test_waits_no_longer(t):
        b = t.ag.batches[0]
        for pr, after in ((5, helper.WAIT), (None, helper.ALONE)):
            b.update(pr=pr, results={})
            b.pop('alone', None)
            helper.wait_for(t.ag, b, miss('A'))
            helper.sweep(t.ag)
            t.now += after - 5
            t.assertEqual(helper.sweep(t.ag), 0)
            t.now += 10
            t.assertEqual((helper.sweep(t.ag), b['line'], b['running'], b['results']['A']['score']), (1, {}, {}, '7/9'))

    def test_alone(t):
        """A batch with no match and no PR left with only rows in line: counted from then, they go first, and no
        conversation holds the agent longer."""
        b = t.ag.batches[0]
        b.update(pr=None, running={'B': 'muse'})
        t.ag.batches.append(dict(t.batch('Z'), running={'Z': 'muse'}, line={}))   # another batch still runs
        helper.wait_for(t.ag, b, miss('A'))
        t.now += 840
        t.assertEqual((helper.sweep(t.ag), helper.pick(t.ag, 'big')), (0, []))
        b['running'].pop('B')   # B missed too, by far
        t.assertEqual(helper.sweep(t.ag), 0)
        (_, _, x, _), = helper.pick(t.ag, 'big')
        t.now += helper.ALONE - 5
        t.assertEqual(helper.sweep(t.ag), 0)
        t.now += 10
        t.assertEqual((helper.sweep(t.ag), b['running'], b['line'], list(b['results'])), (1, {}, {}, ['A']))
        helper.deliver(t.ag, x, miss('A', '9/9', exact=True))   # too late: the row is out
        t.assertFalse(b['results']['A']['exact'])

    def test_quota_never_read(t):
        def broken(i):
            raise OSError('not signed in')
        b, cli_agents.quota = t.ag.batches[0], broken
        b['running']['Z'] = 'muse'
        helper.wait_for(t.ag, b, miss('A'))
        t0 = t.now
        while b['line']:
            helper.look(t.ag, 'big')
            t.now += 60
        t.assertLess(t.now - t0, 5400)
        t.assertFalse(helper.wait_for(t.ag, b, miss('B')))   # nor does a new one wait for it

    def test_hung_conversation(t):
        b = t.ag.batches[0]
        helper.wait_for(t.ag, b, miss('A'))
        (_, _, x, _), = helper.pick(t.ag, 'big')
        t.now += helper.HUNG - 5
        t.assertEqual(helper.sweep(t.ag), 0)
        t.now += 10
        t.assertEqual((helper.sweep(t.ag), b['running'], b['results']['A']['score']), (1, {}, '7/9'))
        b['released'].append('A')   # handed back; its match, if it still comes, is not used
        helper.deliver(t.ag, x, miss('A', '9/9', exact=True))
        t.assertFalse(b['results']['A']['exact'])

    def test_real_start(t):
        """fleet.load itself, with a row in line and one that ran; then without a helper."""
        d, keep = R.tempfile.mkdtemp(), (common.STATE_FILE, common.STATE_DIR, list(common.AGENTS))
        os.makedirs(d + '/muse/harness')
        b = dict(t.batch('ABC'), running={'A': 'big', 'B': 'muse'}, queue=['C'], line={'A': dict(r=miss('A'), since=t.now, tried=[], by='big', at=t.now)})
        ag = types.SimpleNamespace(name='muse', keys=['muse'], batches=[])
        try:
            common.STATE_DIR, common.STATE_FILE, common.AGENTS[:] = d, d + '/fleet-state-muse.json', [ag]
            for here in (True, False):
                json.dump({'muse': [b]}, open(common.STATE_FILE, 'w'))
                if not here:
                    del harness.BACKENDS['big']
                fleet.load()
                got = ag.batches[0]
                t.assertEqual((got['queue'], got['used']), (['C', 'B'], {}))
                t.assertEqual((got['running'], set(got['line']), set(got['results'])), ({'A': 'big'}, {'A'}, set()) if here else ({}, set(), {'A'}))
        finally:
            common.STATE_FILE, common.STATE_DIR, common.AGENTS[:] = keep

    def test_real_worker(t):
        """fleet.worker itself: a close miss goes in line and frees its slot, another is a result."""
        class Stop(Exception):
            pass
        b = dict(t.batch('AB'), queue=['A', 'B'])
        ag = types.SimpleNamespace(name='muse', keys=['muse'], busy={'muse': 0}, jobs=1, batches=[b], matched={})
        left = [miss('A'), miss('B', '1/9')]

        def work(*a):
            if not left:
                raise Stop
            return left.pop(0)
        keep, up = harness.work, lifecycle.proxy_up
        harness.work = work
        lifecycle.proxy_up = lambda k: bool(b['queue']) or (_ for _ in ()).throw(Stop())
        try:
            with t.assertRaises(Stop):
                fleet.worker(ag, 'muse')
        finally:
            harness.work, lifecycle.proxy_up = keep, up
        t.assertEqual((ag.busy['muse'], b['running'], set(b['line']), set(b['results'])), (0, {'A': 'big'}, {'A'}, {'B'}))

    def test_quota(t):
        b = t.ag.batches[0]
        called = []
        helper.talk = lambda *a: called.append(1) or ([], None)
        for q, gone in ((dict(five=20, week=50, resets=t.now + 600, week_resets=0), False), (dict(five=20, week=50, resets=t.now + 9999, week_resets=0), True),
                        (dict(five=90, week=10, resets=0, week_resets=t.now + 99999), True)):
            helper.REST.clear(); helper.FAILS.clear(); b.update(line={}, running={}, results={})
            cli_agents.quota = lambda i, q=q: q
            helper.wait_for(t.ag, b, miss('A'))
            helper.step(t.ag, 'big'); helper.step(t.ag, 'big')
            t.assertEqual((called, 'A' in b['results']), ([], gone), q)
            t.assertIn('is kept', common.ACTIVITY['big'][0])
        helper.REST.clear(); helper.FAILS.clear(); b.update(line={}, running={}, results={})

        def broken(i):
            raise OSError('gone')
        cli_agents.quota = broken   # unknown is never taken for enough
        helper.wait_for(t.ag, b, miss('A')); helper.step(t.ag, 'big')
        t.assertEqual(called, [])
        cli_agents.quota = lambda i: None   # a connection that can't say
        helper.REST.clear(); helper.FAILS.clear(); helper.step(t.ag, 'big')
        t.assertEqual(called, [1])

    def test_two_helpers_and_a_failure(t):
        b = t.ag.batches[0]
        harness.BACKENDS['two'] = dict(harness.BACKENDS['big'], agent='two', model='m9')
        rows = lambda picked, w: [types.SimpleNamespace(a=a, x=x, exact=None, usage=[4, 2], s=types.SimpleNamespace(runs=3),
                                                        result=lambda h, u, x=x: dict(x['r'], runs=x['r']['runs'] + 3, score='8/9')) for a, _, x, _ in picked]
        helper.talk = lambda w, wt, picked, *a: (rows(picked, w), None)
        helper.wait_for(t.ag, b, miss('A'))
        t.assertEqual(helper.step(t.ag, 'big'), 1)
        t.assertEqual((b['line']['A']['tried'], b['results']), (['big'], {}))   # the other one's turn, from the better source
        t.assertEqual(helper.pick(t.ag, 'big'), [])
        helper.talk = lambda w, wt, picked, *a: (rows(picked, w), 'codex: usage limit reached')   # it stops part-way
        cli_agents.quota = lambda i: dict(five=50, week=50, resets=t.now + 9000, week_resets=0)
        helper.step(t.ag, 'two')
        t.assertEqual((b['line'], b['results']['A']['runs'], b['results']['A']['score']), ({}, 206, '8/9'))
        t.assertEqual(helper.REST['two'], t.now + 9060)


class Talk(unittest.TestCase):
    """One conversation, with a pretend model and compiler."""
    def test_cannot_match(t):   # a miss in line from before the harness skipped such rows: no compile, no model call
        keep = compile_compare.compile_text, harness.packet
        compile_compare.compile_text = lambda *a: t.fail('compiled')
        harness.packet = lambda *a: "PACKET\n82000010  01010104  .long 0x01010104 \n82000014  02010104  .long 0x02010104 "
        try:
            with t.assertRaisesRegex(RuntimeError, '82000010: not tried: .*no PowerPC instruction'):
                helper.Row('big', '', ('-', '82000010', 16, ''), dict(r=miss('82000010', '2/4')), '100', {})
        finally:
            compile_compare.compile_text, harness.packet = keep

    def test_rust_helper_keeps_base_profile_and_miss(t):
        addr = '82000010'
        for profile, frontier in [('standard-rust', False), ('frontier-rust', True)]:
            with t.subTest(profile=profile), patch.dict(harness.BACKENDS, big=dict(harness_profile=profile)), \
                 patch.object(harness, 'packet', return_value='Listing') as packet, \
                 patch.object(harness.rust_context, 'note', return_value='Rust hint'), \
                 patch.object(helper.seeds, 'near_shared', return_value=('', '', '', ['shared idea'])), \
                 patch.object(compile_compare, 'compile_text', return_value=listing(7, 9)), \
                 patch.object(model_calls, 'log_event'):
                row = helper.Row('big', '', ('-', addr, 36, ''), dict(r=miss(addr)), '100', {})
                t.assertEqual(packet.call_args.args[-1], frontier)
                t.assertEqual(row.s.frontier, frontier)
                t.assertIn('Rust hint', row.text)
                t.assertIn('shared idea', row.text)
                t.assertEqual(row.rust_chars, len('Rust hint'))

    def test_beta_scope_follows_each_helper_profile(t):
        addr = '82000010'
        seen = []
        def compiler(*args):
            seen.append(helper.beta_verifier.enabled())
            return listing(7, 9)
        with (patch.dict(os.environ, LSC4_COMBINED_BETA='0'),
              patch.dict(harness.BACKENDS, beta=dict(harness_profile='combined-beta'),
                         plain=dict(harness_profile='frontier')),
              patch.object(harness, 'profile_packet', return_value=('Listing', '', 0)),
              patch.object(helper.seeds, 'near_shared', return_value=('', '', '', [])),
              patch.object(compile_compare, 'compile_text', side_effect=compiler),
              patch.object(model_calls, 'log_event')):
            mixed = [helper.Row(w, '', ('-', addr, 36, ''), dict(r=miss(addr)), '100', {})
                     for w in ('beta', 'plain')]
            for row in mixed[::-1]:
                row.trial('', 'try: test\n```cpp\nint f() { return 1; }\n```\nsymbol: f\nflags: /O2')
            t.assertFalse(helper.beta_verifier.enabled())
        t.assertEqual(seen, [True, False, False, True])

    def test_talk(t):
        a, b, c = '82000010', '82000020', '82000030'
        keep = {m: {k: getattr(m, k) for k in ks} for m, ks in ((harness, ('packet', 'STATE_DIR', 'RULES')), (compile_compare, ('compile_text',)),
                                                               (model_calls, ('ask', 'log_event')), (common, ('log', 'helper_note')),
                                                               (harness.config, ('line',)))}
        ws, sent, won, d = dict(harness.BACKENDS), [], [], R.tempfile.mkdtemp()
        os.makedirs(d + '/big/harness')
        harness.BACKENDS['big'] = dict(agent='big', model='m1', turns=9, connect='codex-cli')
        src = lambda x: '### %s\ntry: an idea\n```cpp\nint f() { return %d; }\n```\nsymbol: f\nflags: /O2\n' % (x[0], x[1])
        replies = [src((a, 9)) + src((b, 8)), src((b, 8)) + '### %s\nI have no idea\n' % a, src((b, 3)), src((b, 4)), RuntimeError('HTTP 500'), src((b, 5))]

        def ask(w, msgs, usage):
            sent.append(json.loads(json.dumps(msgs)))
            usage[0] += 30; usage[1] += 3
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        def compile_text(wt, s, addr, sym, flags):
            if addr == c:
                return compile_compare.Run('error C2065: x')   # its source doesn't compile today
            n = [int(x) for x in R.re.findall(r'return (\d)', s)]
            return listing(n[0] if n else 7, 9)
        compile_compare.compile_text, harness.packet, model_calls.ask, harness.STATE_DIR = compile_text, (lambda *x: 'PACKET'), ask, d
        model_calls.log_event, common.log, common.helper_note, harness.config.line = (lambda *x, **k: None), (lambda *x: None), (lambda *x: None), (lambda w, i: 'u/big (m1)')
        sleep, helper.time.sleep = helper.time.sleep, lambda s: None
        try:
            picked = [(x, ('-', x, 36, ''), dict(r=miss(x, tried=['1. x: 7 of 9']), since=0, tried=[]), '100') for x in (a, b, c)]
            rows, why = helper.talk('big', d, picked, 'GUIDE', {}, lambda row, u: won.append((row.a, row.result('big', u))))
        finally:
            for m, ks in keep.items():
                for k, v in ks.items():
                    setattr(m, k, v)
            harness.BACKENDS.clear(); harness.BACKENDS.update(ws)
            helper.time.sleep = sleep
        t.assertEqual(([x.a for x in rows], why, replies), ([a, b], None, []))   # one failed call was tried again; four flat replies end it
        (addr, r), = won
        t.assertEqual((addr, r['exact'], r['score'], r['helper'], r['helped'], r['line'], r['runs'], r['before']), (a, True, '9/9', 'big', 'm1', 'u/big (m1)', 201, 'int f();'))
        t.assertEqual(r['helper_tokens'], [15, 1])
        harness.BACKENDS['big'] = dict(agent='big', model='m1')
        try:
            r = rows[1].result('big', [5, 5])
        finally:
            del harness.BACKENDS['big']
        t.assertEqual((r['exact'], r['score'], r['src'], 'helper' in r), (False, '8/9', 'int f() { return 8; }\n', False))
        t.assertIn('GUIDE', sent[0][0]['content'])
        t.assertNotIn(c, sent[0][1]['content'])
        t.assertIn('Matched, drop them: %s' % a, sent[1][-1]['content'])
        t.assertIn('is a file you sent before', sent[2][-1]['content'])
        t.assertEqual([m['role'] for m in sent[-1]], ['system'] + ['user', 'assistant'] * 4 + ['user'])
        t.assertEqual([open(d + '/big/harness/%s.cpp' % x).read() for x in (a, b)], ['int f() { return 9; }\n', 'int f() { return 8; }\n'])   # for seeds.seed
        t.assertEqual(len(json.load(open(d + '/big/harness/%s.json' % b, encoding='utf-8'))), 10)


if __name__ == '__main__':
    unittest.main(warnings='ignore')
