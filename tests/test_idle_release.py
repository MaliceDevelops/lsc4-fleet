"""Claims left 48 hours are released when the app is next opened (batches/idle_release.py). Offline: a temporary state
folder, and every gh call answered by a stub, so nothing is posted.   python -I tests/test_idle_release.py"""
import contextlib, io, json, os, sys, tempfile, time, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import common, config
from lsc4fleet.batches import checks, idle_release, releases
from lsc4fleet.fleet import fleet, lifecycle

A, B, C, D = '82000010', '82000020', '82000030', '82000040'
HOUR = 3600


def batch(**kw):
    b = dict(num=1, issue='7', claim='url', rows=[['-', a, 16, ''] for a in (A, B, C, D)], queue=[A, B], running={},
             results={C: dict(addr=C, exact=True), D: dict(addr=D, exact=False, score='3/4')}, final=False,
             settled=False, pr=None, pushed=[], released=[])
    return dict(b, **kw)


class Idle(unittest.TestCase):
    def setUp(t):
        t.dir, t.start = tempfile.mkdtemp(), time.time()
        t.posts, t.running, t.down, t.claims = [], [], False, [('me', 'claim: me/muse (m) %s %s %s %s' % (A, B, C, D))]
        t.age = 3   # days since the first comment; each later one is an hour after the one before
        t.body = ''
        def sh(cmd, **k):
            if t.down:
                raise RuntimeError('gh: could not reach GitHub')
            if cmd[1:3] == ['pr', 'view']:
                return t.body
            assert cmd[1] == 'api', cmd
            path, out = cmd[3].split('/', 3)[3], []
            since = path.partition('since=')[2].partition('&')[0]
            for i, (who, body, *issue) in enumerate(t.claims):
                at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t.start - t.age * 86400 + i * HOUR))
                n = issue[0] if issue else 7
                if path.startswith(('issues/comments', 'issues/%d/' % n)) and at >= since:
                    out.append(json.dumps([at, i, 'https://api.github.com/repos/x/y/issues/%d' % n, who, body]))
            return '\n'.join(out)
        def post(args, text):
            if t.down:
                raise RuntimeError('gh: could not reach GitHub')
            t.posts.append((args, text))
            return 'https://example.invalid/%d' % len(t.posts)
        for target, name, value in ((common, 'STATE_DIR', t.dir), (common, 'STATE_FILE', None), (common, 'sh', sh),
                                    (common, 'gh_body', post), (config, 'me', lambda: 'me'),
                                    (config, 'load', lambda: {'agents': []}), (config, 'CPP_CLONE', t.dir),
                                    (lifecycle, 'running', lambda name=None, strict=False: t.running)):
            p = patch.object(target, name, value)
            p.start()
            t.addCleanup(p.stop)
        for d in (common.ACTIVE, common.IDLE, common.ACTIVITY, common.CHECKED):
            p = patch.dict(d, clear=True)
            p.start()
            t.addCleanup(p.stop)
        p = patch.object(common, 'AGENTS', [])
        p.start()
        t.addCleanup(p.stop)
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        t.addCleanup(quiet.__exit__, None, None, None)
        t.file = t.dir + '/fleet-state-muse.json'

    def state(t, b, age=49, **top):
        """A state file last worked on `age` hours ago; age None: one from before that was recorded."""
        data = dict({'muse': [b]}, _checked={}, _activity={}, **top)
        if age is not None:
            data['_active'] = {'muse': time.time() - age * HOUR}
        with open(t.file, 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def read(t):
        with open(t.file, encoding='utf-8') as f:
            return json.load(f)

    def released(t):
        return [text.split('\n')[0].split()[1:] for _, text in t.posts]

    def test_after_48_hours_unfinished_rows_go_back_and_the_match_stays(t):
        t.state(batch())
        idle_release.sweep()
        b = t.read()['muse'][0]
        t.assertEqual(t.released(), [[A, B, D]])
        t.assertEqual((b['queue'], sorted(b['released']), b['results'][C]['exact']), ([], [A, B, D], True))
        text = t.posts[0][1]
        t.assertIn('48 hours without activity', text)
        t.assertIn('\ngave up: other: ', text)
        t.assertIn('Agent: me/muse', text)
        t.assertNotIn(C, text)
        t.assertEqual(t.read()['_idle'], {})
        idle_release.sweep()
        t.assertEqual(len(t.posts), 1)   # never twice

    def test_under_48_hours_nothing_happens(t):
        t.state(batch(), age=47)
        idle_release.sweep()
        t.assertEqual((t.posts, t.read()['muse'][0]['queue']), ([], [A, B]))

    def test_old_state_counts_from_when_the_file_was_written(t):
        t.state(batch(), age=None)
        idle_release.sweep()
        t.assertEqual(t.posts, [])
        os.utime(t.file, (time.time() - 49 * HOUR,) * 2)
        idle_release.sweep()
        t.assertEqual(t.released(), [[A, B, D]])

    def test_a_time_in_the_future_releases_nothing(t):
        t.state(batch(), age=-1000)
        idle_release.sweep()
        t.assertEqual(t.posts, [])
        t.assertLessEqual(t.read()['_active']['muse'], time.time())

    def test_rows_in_a_pr_stay_and_its_text_stops_naming_the_released(t):
        t.body = '**Still running**: %s %s. Matched: `%s`' % (A, B, C)
        t.state(batch(pr=5, pushed=[C], final=True))
        idle_release.sweep()
        t.assertEqual(t.released()[0], [A, B, D])
        args, body = t.posts[-1]
        t.assertEqual((args[:3], C in body, A in body, '8200_0010' in body), (['pr', 'edit', '5'], True, False, True))

    def test_a_failed_post_keeps_the_claims_and_holds_them(t):
        t.state(batch())
        t.down = True
        idle_release.sweep()
        saved = t.read()
        t.assertEqual((saved['muse'][0]['queue'], saved['muse'][0]['released'], list(saved['_idle'])),
                      ([A, B], [], ['muse']))
        t.down = False
        data = t.read()
        data['_active']['muse'] = time.time()   # whatever else stamps it, a release once marked is carried through
        with open(t.file, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        idle_release.sweep(retry=True)
        t.assertEqual(t.released(), [[A, B, D]])
        t.assertEqual(t.read()['_idle'], {})

    def test_claims_no_longer_ours_are_not_released(t):
        t.claims += [('me', 'release %s' % A), ('other', 'claim: other/x (m) %s' % B),
                     ('me', 'claim: me/ergo (m) %s' % D)]
        t.state(batch())
        idle_release.sweep()
        b = t.read()['muse'][0]
        t.assertEqual((t.posts, b['queue'], sorted(b['released'])), ([], [], [A, B, D]))

    def test_a_claim_ten_days_old_is_still_found(t):
        t.age = 10
        t.state(batch(), age=240)
        idle_release.sweep()
        t.assertEqual(t.released(), [[A, B, D]])

    def test_a_row_someone_else_claimed_from_their_own_issue_is_dropped_unnamed(t):
        t.claims += [('other', '\n  claim: other/x (m) %s' % A, 9), ('me', '  release %s' % B),
                     ('late', 'claim: late/y (m) %s' % D, 11), ('late', 'release %s: claimed in error' % D, 11)]
        t.state(batch())
        idle_release.sweep()
        b = t.read()['muse'][0]
        t.assertEqual(t.released(), [[D]])   # (the one who claimed it after us let go of it: still ours)
        t.assertNotIn(A, t.posts[0][1])
        t.assertEqual((b['queue'], sorted(b['released'])), ([], [A, B, D]))

    def test_a_running_fleet_is_left_alone(t):
        t.state(batch())
        t.running = [123]
        idle_release.sweep()
        t.running = []
        held = idle_release.lock('muse')   # (a fleet the process list does not show)
        idle_release.sweep()
        held.close()
        t.assertEqual((t.posts, t.read()['muse'][0]['queue']), ([], [A, B]))

    def test_many_rows_go_in_several_comments(t):
        rows = ['%08X' % (0x82000000 + 4 * i) for i in range(230)]
        t.claims = [('me', 'claim: me/muse (m) ' + ' '.join(rows))]
        t.state(batch(queue=rows, results={}))
        idle_release.sweep()
        t.assertEqual([len(x) for x in t.released()], [100, 100, 30])

    def test_the_fleet_releases_before_it_resumes_and_waits_when_it_cannot(t):
        """fleet.load then decide, as main does them; tick goes no further while the release is undecided."""
        t.state(batch(queue=[B], running={A: 'muse'}), age=None)
        os.utime(t.file, (time.time() - 49 * HOUR,) * 2)
        common.STATE_FILE = t.file
        ag = types.SimpleNamespace(name='muse', keys=['muse'], line='me/muse (m)', matched={})
        common.AGENTS.append(ag)
        last = idle_release.last_active('muse')
        with patch.object(checks, 'shared_checks'), patch.object(fleet, 'history', return_value={}):
            fleet.load()
        idle_release.decide(ag, last)
        t.assertIn('muse', common.IDLE)
        t.down = True
        with patch.object(releases, 'release_notes', side_effect=AssertionError('went on')):
            ag.batches[0]['pending_notes'] = [1]
            fleet.tick(ag)
        t.assertEqual(sorted(ag.batches[0]['queue']), [A, B])
        t.down = False
        t.assertTrue(idle_release.attempt(ag))
        t.assertEqual((ag.batches[0]['queue'], 'muse' in common.IDLE), ([], False))


if __name__ == '__main__':
    unittest.main()
