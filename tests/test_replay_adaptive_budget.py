"""Offline tests of scripts/replay_adaptive_budget.py (M12). Run python -I tests/test_replay_adaptive_budget.py.
Scripted events only: nothing here is a measurement of yield."""
import contextlib, io, json, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts import replay_adaptive_budget as rp


def events(addr, replies, size=3000, carried=None, closed=True, worker='w', key='fresh'):
    """A visit's events: replies are (builds, best, fresh, exact)."""
    out = [dict(t=100.0, worker=worker, addr=addr, what='start', best=-1.0, size=size, **({'carried': carried} if carried else {}))]
    for i, (b, best, fresh, exact) in enumerate(replies, 1):
        out.append(dict(t=100.0 + 60 * i, worker=worker, addr=addr, what='compile', builds=b, best=best, exact=exact,
                        listing_id='%012x' % i, **({key: fresh} if key else {})))
    if closed:
        out.append(dict(t=100.0 + 60 * len(replies) + 1, worker=worker, addr=addr, what='done', exact=bool(replies and replies[-1][3])))
    return out


def sim(replies, **kw):
    sizes = kw.pop('sizes', None)
    (v,) = rp.visits(events('82100000', replies, **kw), sizes)
    return rp.simulate(v)


rising = lambda n, start=0.3, step=0.01, win=None: [(1, start + step * i, 1, win == i + 1) for i in range(win or n)]


class Parsing(unittest.TestCase):
    def test_read_skips_what_is_not_an_event(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, 'w/harness/events.jsonl')
            f.parent.mkdir(parents=True)
            f.write_text('\n'.join([json.dumps(dict(t=1, addr='82100000', what='start')), '{"cut', '[1]',
                                    json.dumps(dict(t='x', addr='82100000', what='done')),
                                    json.dumps(dict(elapsed=5.5, addr='8210000a', what='done', worker='ex'))]) + '\n')
            got, bad = rp.read([f])
        self.assertEqual((len(got), bad), (2, 3))
        self.assertEqual([(e['worker'], e['addr'], e['t']) for e in got], [('w', '82100000', 1), ('ex', '8210000A', 5.5)])

    def test_visits_split_on_start_and_keep_carried_and_size(self):
        second = events('82100000', rising(2), size=None)
        for e in second:
            e['t'] += 10 ** 4
        ev = events('82100000', rising(3), carried=[12, 4]) + second
        a, b = rp.visits(ev, {'82100000': 2222})
        self.assertEqual((a['carried'], len(a['replies']), a['closed'], a['size']), ([12, 4], 3, True, 3000))
        self.assertEqual((b['carried'], len(b['replies']), b['size']), ([0, 0], 2, 2222))   # the sizes file fills a gap

    def test_a_visit_without_done_is_open_and_one_without_start_still_counts(self):
        (v,) = rp.visits(events('82100000', rising(3), closed=False))
        self.assertFalse(v['closed'])
        (v,) = rp.visits(events('82100000', rising(3))[1:])
        self.assertEqual((v['had_start'], len(v['replies'])), (False, 3))

    def test_fresh_is_derived_from_listing_ids_when_exports_dropped_it(self):
        (v,) = rp.visits(events('82100000', [(2, .3, 0, False), (1, .4, 0, False)], key=None))
        self.assertTrue(v['derived_fresh'])
        self.assertEqual([r['fresh'] for r in v['replies']], [1, 1])   # a lower bound: one fresh listing per reply with a new id


class Simulate(unittest.TestCase):
    def test_what_the_policy_does_not_touch(self):
        r = sim(rising(40), size=2047)
        self.assertEqual((r['eligible'], r['why_not'], r['cutoff'], r['policy_builds'], r['freed']), (False, 'below_2kib', None, 40, 0))
        r = sim(rising(40), size=None)
        self.assertEqual((r['eligible'], r['why_not']), (False, 'size_unknown'))
        r = sim(rising(9, win=9))   # a win inside the base budget
        self.assertEqual((r['won'], r['late'], r['displaced'], r['cutoff'], r['policy_builds']), (True, False, False, None, 9))

    def test_late_win_inside_a_grant_is_retained(self):
        r = sim(rising(38, win=38))
        self.assertEqual((r['late'], r['late_retained'], r['displaced'], r['win_run']), (True, True, False, 38))
        self.assertEqual(r['grants'], [(30, 12)])

    def test_crawl_win_is_displaced_and_its_builds_freed(self):
        crawl = [(1, 0.40 + (0.002 if i >= 28 else 0), 1, i == 32) for i in range(33)]
        r = sim(crawl)
        self.assertEqual((r['won'], r['displaced'], r['cutoff'], r['policy_builds'], r['freed'], r['late_retained']), (True, True, 30, 30, 3, False))

    def test_repeats_cut_the_row(self):
        rep = [(1, 0.3 + 0.02 * (i // 4), int(i % 4 == 0), False) for i in range(40)]
        r = sim(rep)
        self.assertEqual((r['cutoff'], r['freed'], r['displaced']), (30, 10, False))

    def test_carried_builds_count_toward_the_ceiling(self):
        r = sim(rising(8, start=0.5), carried=[41, 9])
        self.assertEqual((r['cutoff'], r['policy_builds'], r['freed']), (4, 4, 4))   # base 30 + cap 15 = 45; 41 + 4 spent
        r = sim(rising(8, start=0.5), carried=[35, 9])
        self.assertEqual((r['cutoff'], r['policy_builds']), (None, 8))

    def test_a_row_the_baseline_ended_at_its_budget_may_want_more(self):
        r = sim(rising(30, start=0.2, step=0.012))
        self.assertEqual((r['cutoff'], r['wanted']), (None, 12))   # a strong grant is wanted at the end of the 30
        self.assertEqual(sim(rising(30, start=0.2, step=0.012), closed=False)['wanted'], 0)   # an open visit: no end to extend
        self.assertEqual(sim(rising(20, start=0.2, step=0.012))['wanted'], 0)   # it ended short of the budget: not the budget's doing
        self.assertEqual(sim(rising(30, win=30))['wanted'], 0)

    def test_a_win_in_a_reply_the_policy_would_shorten_is_at_risk(self):
        r = sim(rising(29) + [(4, 0.9, 4, True)])
        self.assertEqual((r['at_risk'], r['late_retained'], r['displaced']), (True, False, False))
        policy = rp.summarize([r])['policy']
        self.assertEqual((policy['known_wins'], policy['freed_builds']), (0, 3))
        r = sim(rising(26) + [(4, 0.9, 4, True)])   # four builds fit in the four that are left
        self.assertEqual((r['at_risk'], r['late']), (False, False))

    def test_time_and_reply_ceilings_apply(self):
        (v,) = rp.visits(events('82100000', rising(40)))
        self.assertEqual(rp.simulate(v, replies_cap=30)['cutoff'], 30)   # the row's replies run out where the budget does

    def test_anchor_progress_is_not_invented(self):
        """Replays carry no listings: a row that only gains anchors gets nothing here (live could grant)."""
        flat = [(1, 0.35, 1, False)] * 40
        self.assertEqual(sim(flat)['cutoff'], 30)


class Summary(unittest.TestCase):
    def test_equal_spend(self):
        s = rp.summarize([sim(rising(30, start=0.2, step=0.012)), sim([(1, 0.40 + (0.002 if i >= 28 else 0), 1, i == 32) for i in range(33)])])
        p = s['policy']
        self.assertEqual((p['freed_builds'], p['wanted_extension_builds'], p['funded_extension_builds'], p['unfunded_extension_builds']), (3, 12, 3, 9))
        self.assertEqual(p['builds'], s['baseline']['builds'] - 3 + 3)
        self.assertLessEqual(p['spend_vs_baseline'], 0)
        self.assertEqual((p['displaced_wins'], p['known_wins'], s['baseline']['wins']), (1, 0, 1))
        self.assertEqual(p['break_even_builds_per_extension_win'], 3.0)

    def test_never_more_than_the_baseline_spent(self):
        rows = [sim(rising(30, start=0.2, step=0.012)) for _ in range(5)]   # all want, nothing freed
        s = rp.summarize(rows)
        self.assertEqual((s['policy']['funded_extension_builds'], s['policy']['spend_vs_baseline']), (0, 0))
        self.assertEqual(s['policy']['unfunded_extension_builds'], 60)

    def test_richest_row_is_paid_first(self):
        poor = dict(sim(rising(30, start=0.2, step=0.012)), addr='AAAAAAAA', gains=1)
        rich = dict(sim(rising(30, start=0.2, step=0.012)), addr='BBBBBBBB', gains=9)
        freed = dict(sim(rising(40), size=2047), freed=12, cutoff=1, recorded_builds=40)
        s = rp.summarize([poor, rich, freed])
        self.assertEqual(s['unknown']['funded_rows'], [('w', 'BBBBBBBB', 12)])

    def test_unknowns_are_named(self):
        s = rp.summarize([sim(rising(30), size=None), sim(rising(5), closed=False), sim([(1, .3, 0, False)], key=None)])
        u = s['unknown']
        self.assertEqual((u['rows_without_size'], u['open_visits']), (1, 1))
        for key in ('extension_outcomes', 'anchor_progress', 'end_reasons', 'budget', 'time_of_extensions', 'side_builds'):
            self.assertIn(key, u)
        self.assertEqual(rp.summarize([])['baseline']['wins'], 0)   # an empty corpus reports zeros, not a crash


class Fixture(unittest.TestCase):
    def test_scripted_corpus_is_deterministic_and_covers_every_path(self):
        a = rp.summarize([rp.simulate(v) for v in rp.visits(rp.scripted_events())])
        b = rp.summarize([rp.simulate(v) for v in rp.visits(rp.scripted_events())])
        self.assertEqual(a, b)
        p = a['policy']
        self.assertEqual((a['visits'], a['eligible'], a['baseline']['wins'], a['baseline']['late_wins']), (28, 25, 8, 5))
        self.assertEqual((p['displaced_wins'], p['late_wins_retained'], p['known_wins'], p['freed_builds']), (2, 3, 6, 58))
        self.assertEqual((p['wanted_extension_builds'], p['funded_extension_builds']), (12, 12))
        self.assertLessEqual(p['builds'], a['baseline']['builds'])
        self.assertEqual((a['unknown']['rows_without_size'], a['unknown']['open_visits']), (1, 1))

    def test_command_line(self):
        for flags, check in ((['--fixture', '--json'], lambda out: json.loads(out)['visits'] == 28),
                             (['--fixture'], lambda out: 'displaced wins' in out and 'Unknown, not estimated' in out)):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rp.main(flags)
            self.assertTrue(check(buf.getvalue()), flags)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, 'w/harness/events.jsonl')
            f.parent.mkdir(parents=True)
            f.write_text(''.join(json.dumps(e) + '\n' for e in events('82100000', rising(38, win=38))))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rp.main(['--events', str(f), '--json'])
            self.assertEqual(json.loads(buf.getvalue())['policy']['late_wins_retained'], 1)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            rp.main([])


if __name__ == '__main__':
    unittest.main()
