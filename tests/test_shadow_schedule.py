"""Offline tests for M06's shadow scheduler: cause tracing, chronological replay, exploration, delayed wins, stop,
claims and recovery. Events are written by hand; no model, compiler, claim, settings file or worker is involved."""
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from lsc4fleet.fleet import shadow_schedule as ss

ADDR = '82000000'


def event(t, what, addr=ADDR, worker='a', issue='1', **more):
    return json.dumps(dict(t=t, worker=worker, issue=issue, addr=addr, what=what, **more))


class Row:
    """Hand-written visits of one row, a minute apart by default: `visit` adds a start and a done."""
    def __init__(self, addr=ADDR, worker='a', issue='1', t=1000.0, gap=600.0, dur=60.0):
        self.addr, self.worker, self.issue, self.t, self.gap, self.dur = addr, worker, issue, t, gap, dur
        self.lines, self.best, self.profile = [], None, 'standard'

    def visit(self, best, seed='same', exact=False, worker=None, issue=None, profile=None, sig=None, end='done',
              wait=None):
        worker, issue = worker or self.worker, issue or self.issue
        start = self.best if seed == 'same' else seed
        self.t += self.gap if wait is None else wait
        self.lines.append(event(self.t, 'start', self.addr, worker, issue, best=-1.0 if start is None else start))
        if end == 'done':
            more = dict(signature=sig) if sig else {}
            self.lines.append(event(self.t + self.dur, 'done', self.addr, worker, issue, best=best, exact=exact, runs=10,
                                    replies=2, loop='search', harness_profile=profile or self.profile, **more))
            self.best = best
        elif end == 'error':
            self.lines.append(event(self.t + self.dur, 'error', self.addr, worker, issue))
        return self

    def flat(self, n, best=0.5):
        for _ in range(n):
            self.visit(best)
        return self


def decisions(lines, evidence=None, **policy):
    evidence = evidence or ss.Evidence()
    visits = ss.trace(ss.parse(lines, evidence), evidence)
    sched = ss.Scheduler(evidence, **policy)
    out = []
    for v in sorted(visits, key=lambda v: (v.t0, v.seq)):
        out.append(sched.step(v)[0].reason if v.end != 'open' else 'open')
    return out


def run(lines, evidence=None, **policy):
    evidence = evidence or ss.Evidence()
    return ss.replay(ss.parse(lines, evidence), evidence, **policy)


class Causes(unittest.TestCase):
    def causes(self, lines, evidence=None):
        evidence = evidence or ss.Evidence()
        return [v.cause for v in ss.trace(ss.parse(lines, evidence), evidence)]

    def test_first_and_revisit(self):
        self.assertEqual(self.causes(Row().visit(.5).visit(.5).lines), ['first', 'revisit'])

    def test_restart_is_a_cut_off_visit_not_a_stall(self):
        row = Row().visit(.5).visit(None, end='open').visit(.5)
        self.assertEqual(self.causes(row.lines), ['first', 'revisit', 'restart'])

    def test_retry_after_error(self):
        row = Row().visit(.5).visit(None, end='error').visit(.5)
        self.assertEqual(self.causes(row.lines), ['first', 'revisit', 'retry'])

    def test_helper_route_claim(self):
        row = Row().visit(.5).visit(.6, worker='h').visit(.6, worker='f').visit(.6, worker='a')
        agents = ss.Evidence(agent_of={'f': 'first'}, helpers=frozenset({'h'}), routes={ADDR: frozenset({'first', 'a'})})
        self.assertEqual(self.causes(row.lines, agents), ['first', 'helper', 'revisit', 'route'])
        self.assertEqual(self.causes(Row().visit(.5).visit(.5, issue='2').lines), ['first', 'claim'])
        gave_up = ss.Evidence(releases={ADDR: [(1700.0, 2100.0)]})   # released, then claimed again on the same issue
        self.assertEqual(self.causes(Row().visit(.5).visit(.5).lines, gave_up), ['first', 'claim'])
        self.assertEqual(self.causes(Row().visit(.5).visit(.5).lines, ss.Evidence(releases={ADDR: [(5.0, 6.0)]})),
                         ['first', 'revisit'])

    def test_seed_shift_only_when_start_is_not_where_the_last_visit_left_off(self):
        row = Row().visit(.5).visit(.5).visit(.5, seed=.7)
        self.assertEqual([v.seed_shift for v in ss.trace(ss.parse(row.lines))], [False, False, True])

    def test_every_cause_has_a_name(self):
        row = Row().visit(.5).visit(.5, issue='2').visit(None, end='open').visit(.5).visit(None, end='error').visit(.5)
        self.assertTrue(set(self.causes(row.lines)) <= set(ss.CAUSES))


class Policy(unittest.TestCase):
    def test_defer_after_two_visits_without_progress(self):
        self.assertEqual(decisions(Row().visit(.5).flat(5).lines),
                         ['first', 'active', 'active', 'stalled', 'stalled', 'stalled'])

    def test_new_best_restarts_the_count(self):
        row = Row().visit(.5).visit(.5).visit(.6).visit(.6).visit(.6).visit(.6)
        self.assertEqual(decisions(row.lines), ['first', 'active', 'active', 'active', 'active', 'stalled'])

    def test_float_noise_is_not_a_new_best(self):
        row = Row().visit(.5).visit(.5000001).visit(.5).visit(.5)
        self.assertEqual(decisions(row.lines)[-1], 'stalled')

    def test_new_structural_signature_is_progress(self):
        row = Row().visit(.5, sig='a').visit(.5, sig='b').visit(.5, sig='b').visit(.5, sig='b').visit(.5, sig='b')
        self.assertEqual(decisions(row.lines), ['first', 'active', 'active', 'active', 'stalled'])
        again = Row().visit(.5, sig='a').visit(.5, sig='b').visit(.5, sig='a').visit(.5, sig='b').visit(.5, sig='a')
        self.assertEqual(decisions(again.lines), ['first', 'active', 'active', 'active', 'stalled'])

    def test_what_it_would_not_have_run_it_does_not_learn_from(self):
        row = Row().visit(.5).flat(3).visit(.9).visit(.9)   # the .9 arrives on a visit it would have deferred
        self.assertEqual(decisions(row.lines), ['first', 'active', 'active', 'stalled', 'stalled', 'stalled'])
        report = run(row.lines)
        self.assertEqual(report['displaced']['would_improve'], 1)

    def test_reopen_on_each_changed_input(self):
        base = Row().visit(.5).flat(2)
        cases = {'seed': (lambda r: r.visit(.5, seed=.55), ss.Evidence()),   # (the others change before the visit)
                 'strategy': (lambda r: (setattr(r, 'profile', 'extended'), r.visit(.5)), ss.Evidence()),
                 'guide': (lambda r: r.visit(.5), ss.Evidence(guides=[(0, 'g1'), (base.t + 1, 'g2')])),
                 'tools': (lambda r: r.visit(.5), ss.Evidence(tools=[(0, 't1'), (base.t + 1, 't2')]))}
        for name, (change, evidence) in cases.items():
            with self.subTest(name):
                row = Row().visit(.5).flat(2)
                change(row)
                row.flat(3)
                self.assertEqual(decisions(row.lines, evidence),   # the reopened visit is the first of the two
                                 ['first', 'active', 'active', 'reopen', 'active', 'stalled', 'stalled'])
        steady = ss.Evidence(guides=[(0, 'g1')], tools=[(0, 't1')])
        self.assertEqual(decisions(Row().visit(.5).flat(3).lines, steady)[-1], 'stalled')

    def test_unknown_values_never_reopen(self):
        row = Row().visit(.5).flat(2).visit(.5, end='open')
        evidence = ss.Evidence(guides=[(0, 'g1')])
        self.assertEqual(decisions(row.lines, evidence), ['first', 'active', 'active', 'open'])

    def test_only_revisits_defer(self):
        row = Row().visit(.5).flat(2).visit(.5, worker='h').visit(.5, worker='h')
        evidence = ss.Evidence(helpers=frozenset({'h'}))
        out = decisions(row.lines, evidence)
        self.assertEqual(out[3:], ['helper', 'helper'])

    def test_a_helper_does_not_count_as_a_second_stall_but_can_reset_one(self):
        evidence = ss.Evidence(helpers=frozenset({'h'}))
        row = Row().visit(.5).visit(.5).visit(.5, worker='h').visit(.5)   # owner miss + helper miss are one stall
        self.assertEqual(decisions(row.lines, evidence), ['first', 'active', 'helper', 'active'])
        better = Row().visit(.5).visit(.5).visit(.5).visit(.7, worker='h').visit(.7).visit(.7)
        self.assertEqual(decisions(better.lines, evidence)[3:], ['helper', 'active', 'active'])

    def test_a_new_claim_starts_afresh_and_keeps_its_best(self):
        row = Row().visit(.5).flat(3).visit(.5, issue='2').visit(.5, issue='2').visit(.5, issue='2')
        self.assertEqual(decisions(row.lines), ['first', 'active', 'active', 'stalled', 'claim', 'active', 'stalled'])
        self.assertEqual(decisions(row.visit(.5, issue='2').lines)[-1], 'stalled')

    def test_policy_can_be_tightened_or_loosened(self):
        row = Row().visit(.5).flat(4)
        self.assertEqual(decisions(row.lines, defer_after=1), ['first', 'active', 'stalled', 'stalled', 'stalled'])
        self.assertEqual(decisions(row.lines, defer_after=4), ['first', 'active', 'active', 'active', 'active'])


class Exploration(unittest.TestCase):
    def test_every_tenth_stalled_revisit_runs_anyway(self):
        out = decisions(Row().visit(.5).flat(24).lines)
        self.assertEqual([i + 1 for i, d in enumerate(out) if d == 'explore'], [13, 23])
        self.assertEqual(out[3:12], ['stalled'] * 9)

    def test_reserve_is_at_most_a_tenth_of_visits_and_no_row_starves(self):
        lines = []
        for k in range(5):
            row = Row('8200000%d' % k, t=1000.0 + k)
            lines += row.visit(.5).flat(40).lines
        report = run(lines)
        self.assertLessEqual(report['exploration']['share_of_visits'], 0.1)
        self.assertEqual(report['exploration']['visits'], 15)   # 13th, 23rd and 33rd stalled visit of each row
        self.assertEqual(report['exploration']['share_of_stalled'], round(15 / 190, 4))
        for info in report['rows'].values():
            self.assertGreaterEqual(info['run'], 3 + 3)   # three before it stalls, then its own explorations

    def test_exploring_a_row_that_then_improves_ends_the_stall(self):
        row = Row().visit(.5).flat(11).visit(.7).flat(2, best=.7)
        out = decisions(row.lines)
        self.assertEqual(out[12:], ['explore', 'active', 'active'])

    def test_exploration_is_per_row_so_other_rows_do_not_spend_it(self):
        a, b = Row('82000001'), Row('82000002', t=1001.0)
        a.visit(.5).flat(6)
        b.visit(.5).flat(6)
        lines = sorted(a.lines + b.lines, key=lambda l: json.loads(l)['t'])
        self.assertEqual(run(lines)['exploration']['visits'], 0)


class DelayedWins(unittest.TestCase):
    def kinds(self, row):
        return [(w['visit'], w['kind']) for w in run(row.lines)['wins']]

    def test_first_visit_and_kept_late_wins(self):
        self.assertEqual(self.kinds(Row().visit(.9, exact=True)), [(1, 'first_visit')])
        self.assertEqual(self.kinds(Row().visit(.5).visit(.9, exact=True)), [(2, 'kept_late')])

    def test_a_win_on_visit_14_is_displaced_and_says_how_long_it_waits(self):
        row = Row().visit(.5).flat(12)
        row.visit(.99, exact=True)   # the 14th visit: the 13th was the exploration, so this one is deferred
        report = run(row.lines)
        win, = report['wins']
        self.assertEqual((win['visit'], win['kind'], win['late']), (14, 'displaced', True))
        self.assertEqual((win['delay_visits'], win['delay_secs'], win['until_explore']), (1, 60.0, 9))
        self.assertEqual(report['delayed_wins']['displaced'], 1)
        self.assertIn('delayed %s visit 14' % ADDR, ss.render(report))

    def test_wins_rescued_by_exploration_or_reopening(self):
        explored = Row().visit(.5).flat(11).visit(.99, exact=True)   # the 13th visit
        self.assertEqual(self.kinds(explored), [(13, 'rescued_explore')])
        reopened = Row().visit(.5).flat(2).visit(.99, seed=.6, exact=True)
        self.assertEqual(self.kinds(reopened), [(4, 'rescued_reopen')])
        report = run(explored.lines)
        self.assertEqual((report['delayed_wins']['late'], report['delayed_wins']['rescued']), (1, 1))

    def test_a_win_nobody_deferred_is_not_counted_as_at_risk(self):
        late = run(Row().visit(.5).visit(.5).visit(.9, exact=True).lines)['delayed_wins']
        self.assertEqual((late['late'], late['displaced'], late['rescued']), (1, 0, 0))

    def test_revisits_after_a_win_are_not_new_visits_or_new_wins(self):
        report = run(Row().visit(.5).visit(.9, exact=True).visit(.9, exact=True).visit(.9, exact=True).lines)
        self.assertEqual((len(report['wins']), report['counts']['post_exact'], report['counts']['visits']), (1, 2, 2))
        displaced_first = Row().visit(.5).flat(3).visit(.9, exact=True).visit(.9, exact=True)
        again = run(displaced_first.lines)
        self.assertEqual((len(again['wins']), again['counts']['post_exact']), (1, 1))

    def test_displaced_cost_is_charged_to_the_attempts_it_would_have_saved(self):
        report = run(Row().visit(.5).flat(5).lines)
        self.assertEqual(report['displaced'], dict(attempts=3, unfinished=0, runs=30, secs=180.0, would_improve=0))


class Stop(unittest.TestCase):
    def test_nothing_starts_after_stop_and_deferred_rows_are_handed_back(self):
        a, b = Row('82000001'), Row('82000002', t=1001.0)
        a.visit(.5).flat(5)
        b.visit(.5).flat(2)
        lines = a.lines + b.lines
        stop = a.t - 2 * a.gap + 1   # between a's 4th and 5th visit
        report = run(lines, ss.Evidence(stop=stop))
        self.assertGreater(report['counts']['after_stop'], 0)
        self.assertEqual(report['handed_back_at_stop'], ['82000001'])
        self.assertEqual(report['rows']['82000001']['visits'], 4)

    def test_exploration_does_not_start_a_visit_after_stop(self):
        row = Row().visit(.5).flat(11)   # the 13th would explore
        report = run(row.lines, ss.Evidence(stop=row.t - 1))
        self.assertEqual((report['counts']['explore'], report['counts']['after_stop']), (0, 1))

    def test_no_stop_means_nothing_is_handed_back(self):
        self.assertEqual(run(Row().visit(.5).flat(5).lines)['handed_back_at_stop'], [])


class Claims(unittest.TestCase):
    def test_a_pending_claim_is_never_deferred(self):
        row = Row().visit(.5).flat(4)
        pending = ss.Evidence(pending={ADDR: [(row.t - row.gap - 1, row.t + 1)]})   # the 4th and 5th visit
        out = decisions(row.lines, pending)
        self.assertEqual(out, ['first', 'active', 'active', 'claim_pending', 'claim_pending'])
        self.assertEqual(run(row.lines, pending)['displaced']['attempts'], 0)
        self.assertEqual(decisions(row.visit(.5).lines, pending)[-1], 'stalled')   # once confirmed, it is stalled again

    def test_a_released_row_is_left_out_until_claimed_again(self):
        row = Row().visit(.5).flat(3)
        released = ss.Evidence(releases={ADDR: [(row.t + 1, row.t + 2 * row.gap + 1)]})
        row.flat(2)   # two visits inside the release, then a claim that gets it again
        for _ in range(3):
            row.visit(.5, issue='2')
        counts = run(row.lines, released)['counts']
        self.assertEqual((counts['released'], counts['visits']), (2, 7))
        self.assertEqual(counts['defer'], 2)   # the 4th visit of the first claim, and the 3rd after the new one

    def test_deferring_never_touches_the_claim(self):
        report = run(Row().visit(.5).flat(30).lines)
        self.assertEqual(report['mode'], 'shadow')
        self.assertTrue(all(r['visits'] == r['run'] + r['deferred'] for r in report['rows'].values()))


class Recovery(unittest.TestCase):
    def test_restarts_are_not_stall_evidence(self):
        row = Row().visit(.5)
        for _ in range(4):
            row.visit(None, end='open')   # the fleet is stopped again and again mid-visit
        row.visit(.5).visit(.5).visit(.5)
        out = decisions(row.lines)
        self.assertEqual(out[-3:], ['restart', 'active', 'stalled'])
        self.assertEqual(run(row.lines)['causes']['restart'], 4)   # each start that found the one before it unfinished

    def test_state_survives_a_restart_through_its_snapshot(self):
        row = Row().visit(.5).flat(5).visit(.7).flat(15, best=.7)
        evidence = ss.Evidence()
        visits = ss.trace(ss.parse(row.lines, evidence), evidence)
        ordered = sorted(visits, key=lambda v: (v.t0, v.seq))
        whole = ss.Scheduler(evidence)
        expected = [whole.step(v)[0].reason for v in ordered]
        for cut in (1, 4, 5, 12, 20):
            first = ss.Scheduler(evidence)
            head = [first.step(v)[0].reason for v in ordered[:cut]]
            saved = json.loads(json.dumps(first.snapshot()))   # what a process would write down and read back
            second = ss.Scheduler(evidence).restore(saved)
            self.assertEqual(head + [second.step(v)[0].reason for v in ordered[cut:]], expected, cut)
            self.assertEqual(second.snapshot(), whole.snapshot())

    def test_replaying_from_the_log_alone_gives_the_same_state_as_a_live_scheduler(self):
        lines = Row().visit(.5).flat(9).lines
        live = ss.Scheduler()
        for v in ss.trace(ss.parse(lines)):
            live.step(v)
        again = ss.Scheduler()
        for v in ss.trace(ss.parse(lines)):
            again.step(v)
        self.assertEqual(live.snapshot(), again.snapshot())

    def test_a_log_cut_off_by_the_stop_is_read(self):
        lines = Row().visit(.5).flat(2).lines + ['{"t": 99999, "what": "start", "addr": "8200']
        self.assertEqual(len(ss.parse(lines)), 3)
        self.assertEqual(ss.parse(['not json', '[]', '{"what": "start"}', '{"t": "x", "what": "start", "addr": "1"}']), [])


class Replay(unittest.TestCase):
    def lines(self):
        out = []
        for k in range(6):
            row = Row('8200000%d' % k, t=1000.0 + k * 7, gap=600.0 + k)
            out += row.visit(.4).flat(14).visit(.9, exact=k % 2 == 0).lines
        return out

    def test_chronological_and_deterministic(self):
        lines = self.lines()
        shuffled = lines[:]
        random.Random(7).shuffle(shuffled)
        first, second, third = run(lines), run(lines), run(shuffled)
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(third, sort_keys=True))

    def test_report_names_what_it_did_not_measure(self):
        report = run(self.lines())
        self.assertTrue(any('prospective trial' in x for x in report['unmeasured']))
        self.assertNotIn('net_exact_per_hour', report)
        self.assertEqual(report['exact']['unique'], 3)
        self.assertEqual(report['delayed_wins']['late'], 3)

    def test_open_visits_are_counted_not_judged(self):
        report = run(Row().visit(.5).visit(None, end='open').lines)
        self.assertEqual((report['counts']['open'], report['counts']['visits']), (1, 1))

    def test_same_timestamp_ties_follow_the_log(self):
        lines = [event(5, 'start', worker='a'), event(5, 'done', worker='a', best=.5, exact=False),
                 event(5, 'start', worker='a'), event(5, 'done', worker='a', best=.5, exact=False)]
        self.assertEqual([v.end for v in ss.parse(lines)], ['done', 'done'])


class Standalone(unittest.TestCase):
    def test_imports_no_live_module(self):
        code = ('import sys; sys.path.insert(0, %r); import lsc4fleet.fleet.shadow_schedule; '
                'bad = [m for m in sys.modules if m.startswith("lsc4fleet.") and m != "lsc4fleet.fleet.shadow_schedule" '
                'and m not in ("lsc4fleet.fleet", "lsc4fleet")]; print(bad)' % ROOT)
        out = subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), '[]')

    def test_command_line_reads_state_and_prints(self):
        with tempfile.TemporaryDirectory() as state:
            os.makedirs(os.path.join(state, 'a', 'harness'))
            with open(os.path.join(state, 'a', 'harness', 'events.jsonl'), 'w', encoding='utf-8') as f:
                f.write('\n'.join(Row().visit(.5).flat(5).lines) + '\n')
            with open(os.path.join(state, 'fleet-state-a.json'), 'w', encoding='utf-8') as f:
                json.dump({'a': [dict(routes={ADDR: dict(first='b')})], '_active': {}}, f)
            before = sorted(os.listdir(state))
            for flags in ([], ['--json']):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    ss.main(['--state', state] + flags)
                text = buf.getvalue()
                self.assertIn('would defer 3' if not flags else '"defer": 3', text)
            self.assertEqual(sorted(os.listdir(state)), before)   # it only reads

    def test_state_file_gives_routes_and_agents(self):
        with tempfile.TemporaryDirectory() as state:
            path = os.path.join(state, 'fleet-state-a.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'a': [dict(routes={ADDR: dict(first='b', miss='c')})], '_idle': {}}, f)
            evidence = ss.evidence_from_state(path, ['a', 'a2', 'z'])
            self.assertEqual(evidence.routes[ADDR], frozenset({'a', 'b', 'c'}))
            self.assertEqual(evidence.agent_of, {'a': 'a', 'a2': 'a', 'z': 'z'})

    def test_evidence_file_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'e.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(dict(helpers=['h'], routes={ADDR: ['a', 'b']}, releases={ADDR: [[1, None]]},
                               pending={ADDR: [[2, 3]]}, guides=[[0, 'g']], tools=[[0, 't']], stop=9), f)
            e = ss.load_evidence(path)
            self.assertEqual((e.stop, e.helpers, e.routes[ADDR], e.releases[ADDR], e.pending[ADDR]),
                             (9, frozenset({'h'}), frozenset({'a', 'b'}), [(1, None)], [(2, 3)]))
            self.assertTrue(e.released(ADDR, 50) and not e.released(ADDR, 0.5) and e.unconfirmed(ADDR, 2.5))


if __name__ == '__main__':
    unittest.main()
