"""Offline tests of M12 (adaptive_budget.py and its hooks in search.py). Run python -I tests/test_adaptive_budget.py.
No settings, model, compiler or Docker: a scripted model and a stub compiler, as tests/test_search.py has."""
import json, os, re, sys, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from lsc4fleet.core import config
real_workers = config.workers
STUBS = dict(workers=lambda s=None: {}, keys=lambda: {'example_1': 'a-saved-key'})
with patch.multiple(config, **STUBS):
    from lsc4fleet.matching import compile_compare, model_calls, harness, moonshot
    from tests import harnessparts
    from lsc4fleet.matching import adaptive_budget as ab
    from lsc4fleet.matching import search


def setUpModule():
    p = patch.multiple(config, **STUBS)
    p.start()
    unittest.addModuleCleanup(p.stop)


def listing(mine, game):
    rows = [(mine[i] if i < len(mine) else '', game[i] if i < len(game) else '') for i in range(max(len(mine), len(game)))]
    out = ['%s %08x  %-36s | %s' % ('  ' if a == b else '**', 0x82000004 + 4 * i, a, b) for i, (a, b) in enumerate(rows)]
    eq = sum(a == b for a, b in rows)
    return '\n'.join(out + ['ADDR f /O2: %d/%d equal, mine %d, theirs %d, same order 90%% -> %s' % (
        eq, len(rows), len(mine), len(game), 'EXACT' if mine == game else 'NOT EXACT')])


def compiled(text, addr='82000004'):
    out = compile_compare.Run(text.replace('ADDR', addr))
    out.verdict = compile_compare.verdict(addr, 0 if text.endswith('-> EXACT') and 'NOT EXACT' not in text.splitlines()[-1] else 1, out)
    return out


WORDS = 400
GAME = ['li r3, %d' % i for i in range(WORDS)]


def scripted(correct, exact_at=None):
    """A stub compiler: the source's `k<N>` (the reply's number; `j<M>` counts a variant's edits) says how many of the target's
    400 words come out right, correct(N); every compile has its own wrong tail, so each is a fresh listing unless it says
    `same<S>` (then the tail is S's). exact_at: the N that is EXACT."""
    def build(wt, src, addr, sym, flags):
        n, v = int(re.search(r'k(\d+)', src)[1]), len(re.findall(r'\bj\d+', src))
        if exact_at is not None and n == exact_at:
            return listing(GAME, GAME)
        same = re.search(r'same(\d+)', src)
        m = correct(n) + v
        return listing(GAME[:m] + ['ori r0, r0, %d' % (int(same[1]) if same else 1000 * n + v)] * (WORDS - m), GAME)
    return build


def code(n, *pairs):
    return 'void f() { int k%d; %s }' % (n, ' '.join('int j%d;' % i for i in pairs))


def reply(src, *variants):
    return '```cpp\n%s\n```\nsymbol: f\nflags: /O2\ntry: first\n%s' % (src, ''.join('```variant\n%s\n```\n' % json.dumps(v) for v in variants))


def reply_n(n, same=None, variants=0):
    """The model's reply number n: one file, and `variants` edits of it."""
    src = code(n) + (' // same%d' % same if same is not None else '')
    return reply(src, *[{'why': 'v%d' % i, 'replace': [['void f() {', 'void f() { int j%d;' % i]]} for i in range(variants)])


class Rows(unittest.TestCase):
    def run_row(self, answers, compiler, size=4096, used=0, carry=None, rounds=200, **info):
        """work() on one row: (result, the prompts sent, the events)."""
        sent, n = [], iter(range(10 ** 6))
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'w/harness').mkdir(parents=True)

            def ask(worker, msgs, usage, effort=None):
                sent.append([dict(m) for m in msgs])
                usage[0] += 100
                return answers(next(n))
            args = types.SimpleNamespace(worker='w', issue='1', wt='', seed=True, rounds=rounds, passes=2, used=used, carry=carry)
            with harnessparts.patch(STATE_DIR=d, MAPLE=d, packet=lambda *a: 'the packet Base budget per pass: 10 compiles.', ask=ask,
                                    compile_text=lambda wt, src, addr, sym, flags: compiled(compiler(wt, src, addr, sym, flags), addr),
                                    BACKENDS={'w': dict(info, loop='search', local_tries=0)}):
                r = harness.work(args, '## Register choice\n- **Wrong li** -> write the li constant (82000000)\n', {}, ('-', '82000004', size, ''))
            ev = [json.loads(l) for l in Path(d, 'w/harness/events.jsonl').read_text().splitlines()]
        return r, sent, ev

    @staticmethod
    def builds(ev, carried=0):
        return carried + sum(e.get('builds') or 0 for e in ev if e['what'] in ('compile', 'repeat'))

    @staticmethod
    def same(a, b):
        """Two runs of one row alike but for the clock."""
        strip = lambda ev: [{k: v for k, v in e.items() if k != 't'} for e in ev]
        ra, rb = ({k: v for k, v in x[0].items() if k != 'secs'} for x in (a, b))
        return ra == rb and a[1] == b[1] and strip(a[2]) == strip(b[2])

    # --- disabled parity ---------------------------------------------------------------------------------------------

    def test_off_is_what_it_was(self):
        """No setting, a false one, a 0, a row under 2 KiB, a Moonshot row, and an env 0 over a setting: search.py's own stretch."""
        rising = scripted(lambda n: n + 1)
        base = self.run_row(reply_n, rising)
        self.assertEqual(base[0]['runs'], 30 + search.STRETCH)   # the stretch it always had
        self.assertNotIn('adaptive_budget', base[0])
        self.assertFalse(any('adaptive_extra' in e for e in base[2]))
        for name, kw, env in (('false', dict(adaptive_budget=False), {}), ('zero', dict(adaptive_budget=0), {}),
                              ('small row', dict(adaptive_budget=True, size=2047), {}),
                              ('env off', dict(adaptive_budget=True), {'LSC4_ADAPTIVE_BUDGET': '0'})):
            with self.subTest(name), patch.dict(os.environ, env):
                got = self.run_row(reply_n, rising, **{'size': 4096, **kw})
                if kw.get('size') == 2047:   # (another row: compared with the same size and no setting)
                    got, want = got, self.run_row(reply_n, rising, size=2047)
                else:
                    want = base
                self.assertTrue(self.same(got, want))
        with patch.dict(os.environ), patch.object(moonshot, 'on_branch', return_value=True), moonshot.row({'moonshot': True}):
            os.environ.pop('LSC4_ADAPTIVE_BUDGET', None)   # not a Moonshot default, unlike the others: it spends compiles
            self.assertTrue(moonshot.enabled('LSC4_FOCUSED_VARIANTS'))
            self.assertEqual(ab.setting({'moonshot': True}), 0)
            self.assertIsNone(ab.plan_for({'moonshot': True}, None, 4096, 30, 4))

    def test_off_with_repeats_and_flat(self):
        for compiler in (scripted(lambda n: 100), scripted(lambda n: 100 + (n >= 28))):
            plain = self.run_row(reply_n, compiler)
            self.assertTrue(self.same(plain, self.run_row(reply_n, compiler, adaptive_budget=False)))

    # --- rising, flat, duplicates --------------------------------------------------------------------------------------

    def test_rising_gets_grants_up_to_the_cap(self):
        r, _, ev = self.run_row(reply_n, scripted(lambda n: 5 * n), adaptive_budget=True)
        a = r['adaptive_budget']
        self.assertEqual((r['runs'], a['granted'], a['extra'], a['refused']), (45, 15, 15, 'cap'))   # 30 + min(40, half of 30)
        self.assertEqual(a['grants'], [(30, 12), (42, 3)])   # two gains in the window: a strong first grant, then what the cap leaves
        self.assertEqual(ev[-1]['adaptive_extra'], 15)
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 5 * n), adaptive_budget=6)   # the agent's own number is a cap
        self.assertEqual((r['runs'], r['adaptive_budget']['granted']), (36, 6))
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 3 * n // 2), runs=200, adaptive_budget=True)
        self.assertEqual((r['runs'], r['adaptive_budget']['granted']), (240, 40))   # EXTRA_MAX, with a big budget

    def test_flat_creeping_row_gets_nothing_where_the_stretch_gave_ten(self):
        """One word in 400 is 0.25%: under MATERIAL. The stretch counts it as rising; M12 does not."""
        compiler = scripted(lambda n: 100 + (n >= 28))
        legacy = self.run_row(reply_n, compiler)
        self.assertEqual(legacy[0]['runs'], 35)   # its best rose on run 29, and the stretch goes on for 6 more
        r, _, _ = self.run_row(reply_n, compiler, adaptive_budget=True)
        self.assertEqual((r['runs'], r['adaptive_budget']['refused'], r['adaptive_budget']['granted']), (30, 'no_progress', 0))

    def test_creeping_adds_up(self):
        """Gains are measured from the last gain, so three words at a time are a gain of 0.75%."""
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 100 + n // 2), adaptive_budget=True)   # 0.25% every 2 compiles
        self.assertGreater(r['adaptive_budget']['granted'], 0)

    def test_repeated_listings_earn_nothing(self):
        """The score rises every fourth reply but three of four are a listing it had: legacy stretches, M12 stops."""
        compiler = scripted(lambda n: 20 + 8 * (n // 4))
        answers = lambda n: reply_n(n, same=n // 4)   # replies 0-3 are one listing, and so on
        legacy = self.run_row(answers, compiler)
        self.assertEqual(legacy[0]['runs'], 30 + search.STRETCH)
        r, _, _ = self.run_row(answers, compiler, adaptive_budget=True)
        self.assertEqual((r['runs'], r['adaptive_budget']['refused']), (30, 'repeats'))

    # --- ceilings: tiny budgets, restarts, variants, side work ---------------------------------------------------------

    def test_tiny_budgets(self):
        rising = scripted(lambda n: 5 * n)
        r, _, _ = self.run_row(reply_n, rising, runs=3, adaptive_budget=True)
        self.assertEqual(r['runs'], 3 + 2)   # a cap of ceil(3 / 2), however the agent asks
        r, _, _ = self.run_row(reply_n, rising, runs=3, adaptive_budget=1)
        self.assertEqual(r['runs'], 3 + 1)
        r, _, _ = self.run_row(reply_n, rising, runs=1, adaptive_budget=True)   # the restart floor (4) is already past base 1 + cap 1
        self.assertEqual((r['runs'], r['adaptive_budget']['refused']), (4, 'ceiling'))

    def test_restarts_count_what_was_carried(self):
        """A restart forgets the plan, not the builds: the total stays under the budget and the cap."""
        rising = scripted(lambda n: 5 * n)
        for used, extra in ((0, 15), (35, 6), (40, 1), (45, 0), (300, 0)):
            with self.subTest(used=used):
                r, _, ev = self.run_row(reply_n, rising, used=used, adaptive_budget=True, carry={'flat': 0, 'replies': 1, 'secs': 5})
                self.assertLessEqual(self.builds(ev, used), max(45, used + 4), (r['runs'], used))   # the floor of 4 is the stretch's too
                self.assertEqual(r['adaptive_budget']['extra'], extra)
        r, _, ev = self.run_row(reply_n, rising, used=300, adaptive_budget=True)
        self.assertEqual(self.builds(ev), 4)   # a row long past it keeps what a restart always gave: the floor, nothing more

    def test_variants_stay_inside_the_grant(self):
        r, _, ev = self.run_row(lambda n: reply_n(n, variants=3), scripted(lambda n: 5 * n), adaptive_budget=True)
        self.assertEqual(sum(e.get('builds') or 0 for e in ev if e['what'] == 'compile'), r['runs'])   # every variant counted
        self.assertEqual(r['runs'], 45)
        self.assertEqual(r['adaptive_budget']['granted'], 15)
        for e in ev:
            self.assertLessEqual(e.get('builds') or 0, search.VARIANTS)

    def test_late_wins(self):
        """A win in a grant is kept; one the stretch would have found, and M12 does not allow, is a displaced win."""
        win = lambda at: scripted(lambda n: 5 * n, exact_at=at)
        for at, runs_ in ((43, 44), (44, 45)):   # compile 44 and 45: past the 30, inside 30 + 15
            r, _, _ = self.run_row(reply_n, win(at), adaptive_budget=True)
            self.assertEqual((r['exact'], r['runs']), (True, runs_), at)
        r, _, _ = self.run_row(reply_n, win(45), adaptive_budget=True)   # compile 46: past the cap
        self.assertFalse(r['exact'])
        self.assertTrue(self.run_row(reply_n, win(32))[0]['exact'])   # the stretch finds a win in 33...
        crawl = scripted(lambda n: 100 + (n >= 28), exact_at=32)
        self.assertTrue(self.run_row(reply_n, crawl)[0]['exact'])   # ...that M12 gives up before, on a crawl under MATERIAL
        got, _, _ = self.run_row(reply_n, crawl, adaptive_budget=True)
        self.assertEqual((got['exact'], got['runs']), (False, 30))

    def test_reply_ceiling(self):
        """The row's reply limit is M12's too: grants are cut to the replies left."""
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 5 * n), rounds=17, adaptive_budget=True)
        self.assertEqual((r['replies'], r['runs']), (34, 34))   # 2 passes of 17 rounds, one compile each: the grant is cut short
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 5 * n), rounds=15, adaptive_budget=True)
        self.assertEqual((r['replies'], r['runs'], r['adaptive_budget']['grants']), (30, 30, []))   # no reply left to spend a grant on

    def test_early_stop_and_giveup_come_first(self):
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 2 * n), runs=200, early_stop=30, adaptive_budget=True)
        self.assertTrue(r['early'])
        self.assertLess(r['runs'], 200)

    def test_result_shape(self):
        r, _, _ = self.run_row(reply_n, scripted(lambda n: 5 * n), adaptive_budget=True)
        self.assertEqual(set(r['adaptive_budget']), {'cap', 'granted', 'extra', 'refused', 'grants'})
        json.dumps(r)   # it goes to <ADDR>.exact.json and the miss list


class PlanTests(unittest.TestCase):
    def plan(self, base=30, cap=15, per=4, rank0=0.2, **k):
        return ab.Plan(base, cap, per, rank0, **k)

    def run_to_base(self, p, ranks, fresh=True, base=30):
        """Notes of one compile each up to the budget, ranks[i] the rank of compile i + 1."""
        for i, rank in enumerate(ranks, 1):
            p.note(i, rank, fresh(i) if callable(fresh) else fresh)
        return p.left(len(ranks), base)

    def test_setting(self):
        for value, want in ((True, 40), (7, 7), (400, 40), (0, 0), (-3, 0), (False, 0), (None, 0), ('yes', 0), (1.5, 0)):
            with self.subTest(value=value), patch.dict(os.environ):
                os.environ.pop('LSC4_ADAPTIVE_BUDGET', None)
                self.assertEqual(ab.setting({'adaptive_budget': value}), want)
        with patch.dict(os.environ, LSC4_ADAPTIVE_BUDGET='1'):
            self.assertEqual((ab.setting({}), ab.setting({'adaptive_budget': 9}), ab.setting({'adaptive_budget': False})), (40, 9, 0))
            self.assertEqual(ab.setting({}, types.SimpleNamespace(adaptive_budget=5)), 5)
        with patch.dict(os.environ, LSC4_ADAPTIVE_BUDGET='0'):
            self.assertEqual(ab.setting({'adaptive_budget': True}, types.SimpleNamespace(adaptive_budget=5)), 0)

    def test_plan_for(self):
        on = {'adaptive_budget': True}
        with patch.dict(os.environ):
            os.environ.pop('LSC4_ADAPTIVE_BUDGET', None)
            self.assertIsNone(ab.plan_for({}, None, 4096, 30, 4))
            self.assertIsNone(ab.plan_for(on, None, 2047, 30, 4))
            self.assertIsNotNone(ab.plan_for(on, None, 2048, 30, 4))
            self.assertIsNone(ab.plan_for(on, None, 4096, 0, 4))
            self.assertEqual(ab.plan_for(on, None, 4096, 30, 4).cap, 15)
            self.assertEqual(ab.plan_for(on, None, 4096, 100, 4).cap, 40)
            self.assertEqual(ab.plan_for({'adaptive_budget': 3}, None, 4096, 100, 4).cap, 3)
            self.assertEqual(ab.plan_for(on, None, 4096, 1, 4).cap, 1)

    def test_base_budget_is_never_reduced(self):
        p = self.plan()
        self.assertEqual(p.left(0, 30, carried=900, side=900, replies=99, most=10, secs=10 ** 9), 30)   # whatever the ceilings say
        self.assertEqual(p.left(29, 30, secs=10 ** 9), 1)

    def test_grants_are_earned_after_the_last_one(self):
        p = self.plan(rank0=0.1)
        self.assertEqual(self.run_to_base(p, [0.1 + 0.02 * i for i in range(1, 31)]), 12)   # two gains in the window: strong
        self.assertEqual(p.left(31, 30), 11)   # the open grant, idempotent
        self.assertEqual(p.left(31, 30), 11)
        for i in range(31, 43):   # then flat
            p.note(i, 0.7, True)
        self.assertEqual(p.left(42, 30), 0)
        self.assertEqual(p.refused, 'no_progress')
        self.assertEqual(p.left(42, 30), 0)   # and it stays refused
        # a gain after the first grant earns the next, a single gain a normal-size one
        q = self.plan(rank0=0.1)
        self.run_to_base(q, [0.1 + 0.02 * i for i in range(1, 31)])
        for i in range(31, 43):
            q.note(i, 0.7 + (0.1 if i == 40 else 0), True)
        self.assertEqual(q.left(42, 30), 3)   # (the cap leaves 3)
        self.assertEqual(q.grants, [(30, 12), (42, 3)])

    def test_gain_sizes_and_the_window(self):
        one = self.plan(rank0=0.5)
        ranks = [0.5] * 29 + [0.6]
        self.assertEqual(self.run_to_base(one, ranks), ab.GRANT)   # one gain: a normal grant
        old = self.plan(rank0=0.5)
        self.assertEqual(self.run_to_base(old, [0.6] + [0.6] * 29), 0)   # the gain was 30 compiles ago
        self.assertEqual(old.refused, 'no_progress')

    def test_material_is_measured_from_the_last_gain(self):
        p = self.plan(rank0=0.5)
        for i in range(1, 31):   # 0.003 a compile: a gain every other one
            p.note(i, 0.5 + 0.003 * i, True)
        self.assertEqual(len(p.gains), 15)
        q = self.plan(rank0=0.5)
        for i in range(1, 31):   # 0.004 in all
            q.note(i, 0.5 + 0.004 * (i == 30), True)
        self.assertEqual(q.gains, [])

    def test_anchor_progress_counts_unknown_does_not(self):
        reports = iter([3, 3, 4, None, 4, 6])
        with patch.object(ab, 'anchors', side_effect=lambda out: next(reports)):
            p = self.plan(rank0=0.5)
            for i in range(1, 7):
                p.note(i, 0.5, True, out='listing')
        self.assertEqual(p.gains, [3, 6])   # the first sighting is a baseline; None says nothing; a repeat of 4 is no gain
        with patch.object(ab, 'anchors', side_effect=AssertionError):   # a known listing is not analysed again
            self.plan().note(1, 0.5, False, out='listing')
            self.plan().note(1, 0.5, True)   # nor a note without a listing

    def test_anchors_reads_the_report(self):
        report = dict(known_target=True, calls_total=3, exits_total=1, calls_covered=2, exits_covered=1)
        with patch.object(ab.coverage_feedback, 'analyze', return_value=report):
            self.assertEqual(ab.anchors('x'), 3)
        with patch.object(ab.coverage_feedback, 'analyze', return_value=dict(report, known_target=False)):
            self.assertIsNone(ab.anchors('x'))
        with patch.object(ab.coverage_feedback, 'analyze', return_value=dict(report, calls_total=0, exits_total=0)):
            self.assertIsNone(ab.anchors('x'))   # no anchors: unknown, not zero progress
        with patch.object(ab.coverage_feedback, 'analyze', side_effect=ValueError):
            self.assertIsNone(ab.anchors('x'))
        self.assertIsNone(ab.anchors('not a listing'))

    def test_repeats_and_failed_builds_earn_nothing(self):
        gains = [0.2 + 0.05 * i for i in range(30)]
        for name, fresh in (('mostly repeats', lambda i: i % 4 == 0), ('a tail of repeats', lambda i: i < 28), ('all repeats', False)):
            with self.subTest(name):
                p = self.plan()
                self.assertEqual(self.run_to_base(p, gains, fresh), 0)
                self.assertEqual(p.refused, 'repeats')
        p = self.plan()
        self.assertGreater(self.run_to_base(p, gains, lambda i: i % 2 == 0), 0)   # half fresh is enough

    def test_ceilings(self):
        gains = [0.2 + 0.05 * i for i in range(30)]
        cases = (('carried', dict(carried=20), 'ceiling'), ('seeds and cpu probes', dict(side=16), 'ceiling'),
                 ('replies', dict(replies=10, most=10), 'replies'), ('time', dict(secs=ab.LONGEST), 'time'))
        for name, kw, why in cases:
            with self.subTest(name):
                p = self.plan()
                for i, r in enumerate(gains, 1):
                    p.note(i, r, True)
                self.assertEqual(p.left(30, 30, **kw), 0)
                self.assertEqual(p.refused, why)
        p = self.plan()
        for i, r in enumerate(gains, 1):
            p.note(i, r, True)
        self.assertEqual(p.left(30, 30, carried=10, side=4), 1)   # 45 - (10 + 30 + 4): the ceiling leaves one
        # the ceiling also closes a grant already open (side work grew)
        p = self.plan()
        for i, r in enumerate(gains, 1):
            p.note(i, r, True)
        self.assertEqual(p.left(30, 30), 12)
        self.assertEqual(p.left(32, 30, side=14), 0)   # 45 - 46
        self.assertEqual(p.left(32, 30, side=12), 1)
        # a grant never goes past the replies left
        p = self.plan(per=2)
        for i, r in enumerate(gains, 1):
            p.note(i, r, True)
        self.assertEqual(p.left(30, 30, replies=9, most=10), 2)

    def test_extra_time_and_replies(self):
        gains = [0.2 + 0.05 * i for i in range(30)]
        p = self.plan(extra_secs=600)
        for i, r in enumerate(gains, 1):
            p.note(i, r, True)
        self.assertEqual(p.left(30, 30, secs=100, replies=30), 12)
        for i in range(31, 43):
            p.note(i, 0.9 + 0.01 * i, True)
        self.assertEqual(p.left(42, 30, secs=700, replies=42), 0)   # 600 s after the first grant
        self.assertEqual(p.refused, 'time')
        q = self.plan()
        for i, r in enumerate(gains, 1):
            q.note(i, r, True)
        self.assertEqual(q.left(30, 30, replies=30), 12)
        for i in range(31, 43):
            q.note(i, 0.9 + 0.01 * i, True)
        self.assertEqual(q.left(42, 30, replies=30 + 15 + ab.EXTRA_REPLY_SLACK), 0)
        self.assertEqual(q.refused, 'extra_replies')

    def test_duplicates_in_the_window_do_not_double_count(self):
        """Noting the same compile's listing twice is two compiles, but only a rank above the mark is a gain."""
        p = self.plan(rank0=0.5)
        for i in range(1, 6):
            p.note(i, 0.6, i == 1)
        self.assertEqual(p.gains, [1])


class Wiring(unittest.TestCase):
    def test_describe_budget(self):
        off = search.describe_budget({})
        self.assertNotIn('M12', off)
        self.assertEqual(search.describe_budget({'adaptive_budget': False}), off)
        on = search.describe_budget({'adaptive_budget': True})
        self.assertTrue(on.startswith(off))
        self.assertIn('M12 replaces that stretch with grants of 8 compiles, at most 40 more', on)
        self.assertIn('at most 9 more', search.describe_budget({'adaptive_budget': 9}))

    def test_agent_setting(self):
        agent = dict(name='mk', preset='custom', connect='direct', base_url='https://x/v1')
        mk = lambda **k: real_workers(dict(config.DEFAULTS, agents=[dict(agent, **k)]))['mk']['adaptive_budget']
        self.assertIs(mk(), False)
        self.assertIs(mk(adaptive_budget=True), True)
        self.assertEqual(mk(adaptive_budget=12), 12)
        for bad in (0, -1, False, None, 'yes', 1.5):
            self.assertIs(mk(adaptive_budget=bad), False, bad)


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
