"""The local Astra/Codex feed and portal routes. Run: python -I tests/test_astra.py"""
import http.client
import http.server
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lsc4fleet.portal import astra_feed as feed, astra_sizes, page_state, server
from scripts.astra_portal import Monitor
from scripts.astra import summary


def sample(**overrides):
    row = dict(worker='alpha', at=500, status='running', target='820000a0',
               words=5, mine=5, equal=5, exact=True, relocs=True, audit='checked.log')
    row.update(overrides)
    return row


def structure(**overrides):
    stages = dict(map='checked', input='checked', rebuild='working', compare='working', verify='unchecked')
    note = dict(v=1, target='82001000', at=500, label='Example parser', status='parked',
                steps=stages, next='Check the shared reader.', evidence='Call destinations verified.',
                score=dict(equal=2190, words=2740, kind='rebound'))
    note.update(overrides)
    return note


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.path = feed.folder(self.state, create=True)

    def save(self, *rows, name='alpha'):
        path = self.state / 'astra-project.jsonl' if name is None else self.path / (name + '.jsonl')
        path.write_bytes(b''.join(json.dumps(r).encode() + b'\n' for r in rows))
        return path

    def test_target_survives_reassignment_and_is_counted_only_once(self):
        self.save(sample(), sample(at=900, target='82100000', equal=1, exact=False, relocs=False))
        self.save(sample(worker='beta', at=700), sample(worker='beta', at=701, exact=False), name='beta')
        view = feed.snapshot(self.state, now=1001)
        self.assertEqual([r['worker'] for r in view['workers']], ['alpha', 'beta'])
        self.assertEqual([r['stale'] for r in view['workers']], [False, True])
        self.assertEqual((view['exact'], view['count'], view['verifiedBytes']), (1, 2, 20))
        self.assertEqual(view['targets'][0]['target'], '820000A0')
        self.assertEqual(view['targets'][0]['worker'], 'alpha')
        self.assertTrue(view['targets'][0]['exact'])
        self.assertEqual([r['at'] for r in view['activity']], [900, 701, 500])

    def test_exact_badge_keeps_audited_time_and_survives_worker_tail_rotation(self):
        first = sample(target='820000A0', verifiedAt=480)
        first.pop('at')
        with mock.patch.object(feed.time, 'time', return_value=500):
            feed.append(self.state, first)
        with mock.patch.object(feed.time, 'time', return_value=900):
            feed.append(self.state, dict(first, worker='beta', verifiedAt=890))
            feed.append(self.state, dict(worker='alpha', status='running', target='820000B0'))
        for when in (901, 1201):
            view = feed.snapshot(self.state, now=when)
            self.assertEqual(view['exacts'][0]['verifiedAt'], 480)
            self.assertEqual(view['exacts'][0]['at'], 500)
            self.assertEqual(len(view['exacts']), 1)
            self.assertEqual(next(r for r in view['activity'] if r.get('exact'))['at'], 480)
        # A worker file can age out; the independent first proof need not.
        self.save(sample(at=999, target='820000B0', exact=False))
        self.assertEqual(feed.snapshot(self.state, now=1001)['exacts'][0]['verifiedAt'], 480)

    def test_future_and_unverified_timestamps_do_not_earn_a_verified_clock(self):
        self.assertNotIn('verifiedAt', feed.event(sample(verifiedAt=550), 'alpha', 560))
        self.assertNotIn('verifiedAt', feed.event(sample(verifiedAt=True), 'alpha', 560))
        self.assertNotIn('verifiedAt', feed.event(sample(verifiedAt=490, exact=False), 'alpha', 560))

    def test_size_rows_use_fleet_bands_and_isolate_unknown_without_changing_totals(self):
        index = 'address,size,status\n82000000,32,checked\n82000020,512,noted\n82000040,,ported\n82000060,5012,noted\n82000080,40,part of another function\n'
        sizes = astra_sizes.bands(index, {'82000000'}, {'82000020'})
        p = dict(kind='project', at=400, count=1, total=4, bytes=32, totalBytes=5556, head='a' * 40, index='b' * 40)
        self.save(dict(p, bands=sizes), name=None)
        view = feed.snapshot(self.state, now=500)
        shown = view['project']['bands']
        self.assertEqual(shown[0]['label'], 'up to 32 B')
        self.assertEqual(shown[0]['total'], 1)
        self.assertEqual(shown[-2]['label'], 'over 4 KB')
        self.assertEqual(shown[-1]['label'], 'Unknown size')
        self.assertEqual(shown[-1]['bytes'], 0)
        self.assertEqual(sum(r['total'] - r['matched'] - r['sdk'] for r in shown), 2)
        # An otherwise valid project snapshot never accepts unreconciled bars.
        changed = dict(p, total=5, at=401, bands=sizes)
        self.save(dict(p, bands=sizes), changed, name=None)
        self.assertNotIn('bands', feed.snapshot(self.state, now=500)['project'])

    def test_explicit_audit_and_full_match_required(self):
        for change in (dict(exact=1), dict(relocs='true'), dict(equal=4), dict(mine=6), dict(mine=True),
                       dict(audit='none'), dict(audit='../private.log'), dict(audit=None),
                       dict(words=0), dict(words=float('nan')), dict(words=10**9), dict(equal=6)):
            with self.subTest(change=change):
                self.assertFalse(feed.event(sample(**change), 'alpha', now=510)['exact'])
        self.assertTrue(feed.event(sample(), 'alpha', now=510)['exact'])

    def test_phase_is_optional_finite_and_does_not_infer_from_activity(self):
        for phase in ('<script>', '../command', 'running', ['reading'], False, None):
            row = feed.event(sample(phase=phase, activity='Compiling candidate'), 'alpha', 550)
            self.assertNotIn('phase', row)
        for phase in ('reading', 'writing', 'compiling', 'comparing', 'verifying', 'paused'):
            row = feed.event(sample(phase=phase), 'alpha', 550)
            self.assertEqual(row['phase'], phase)
        self.assertNotIn('phase', feed.event(sample(activity='Comparing blocks'), 'alpha', 550))

    def test_exact_phase_needs_existing_independent_audit_gate(self):
        for change in (dict(exact=False), dict(relocs=False), dict(audit='pending'),
                       dict(words=10), dict(target=None)):
            row = feed.event(sample(**dict(change, phase='exact')), 'alpha', 550)
            self.assertNotIn('phase', row)
            self.assertFalse(row.get('exact'))
        row = feed.event(sample(phase='exact'), 'alpha', 550)
        self.assertTrue(row['exact'])
        self.assertEqual(row['phase'], 'exact')
        self.assertEqual(feed.event(sample(), 'alpha', 550)['exact'], row['exact'])
        with self.assertRaises(ValueError):
            feed.append(self.state, dict(worker='alpha', status='running', phase='exact'))

    def test_distinct_phase_milestones_are_retained_and_staleness_is_separate(self):
        self.save(sample(at=500, phase='compiling', exact=False),
                  sample(at=510, phase='comparing', exact=False), sample(at=520, phase='comparing', exact=False))
        view = feed.snapshot(self.state, now=819)
        self.assertFalse(view['workers'][0]['stale'])
        self.assertEqual(view['workers'][0]['status'], 'running')
        self.assertEqual(view['workers'][0]['phase'], 'comparing')
        self.assertEqual([r['at'] for r in view['activity']], [520, 500])
        view = feed.snapshot(self.state, now=820)
        self.assertTrue(view['workers'][0]['stale'])
        self.assertEqual(view['workers'][0]['status'], 'running')
        self.assertEqual(view['workers'][0]['phase'], 'comparing')
        self.assertIn('Phase: comparing', '\n'.join(summary(view)))

    def test_untrusted_input_is_bounded_and_never_copied_verbatim(self):
        path = self.save(sample(extra='ignored', activity='<b>html</b>', variant='../../x'),
                         sample(target='82fffffe'), sample(target='82000000/other'), sample(worker='different'),
                         sample(at=float('inf')), sample(at=9000), sample(status='exec'))
        with path.open('ab') as f:
            f.write(b'[\xff\n' + b'x' * 5000 + b'\n' + b'[' * 3000 + b'\n{"unfinished":')
        view = feed.snapshot(self.state, now=510)
        self.assertEqual(len(view['activity']), 1)
        self.assertFalse({'extra', 'activity', 'variant'} & view['workers'][0].keys())
        self.assertEqual(view['verifiedBytes'], 20)

    def test_writers_do_not_follow_links_or_accept_unsafe_paths(self):
        for name in ('../other', 'a/b', 'NUL', 'LPT4', 'foo.php', 'x' * 49, 'a:*'):
            with self.subTest(worker=name), self.assertRaises(ValueError):
                feed.append(self.state, dict(worker=name, status='idle'))
        source = self.save(sample(), name='other')
        try:
            os.link(source, self.path / 'alpha.jsonl')
        except OSError:
            self.skipTest('Filesystem without hard links')
        self.assertFalse(feed.snapshot(self.state)['workers'])
        with self.assertRaises(OSError):
            feed.append(self.state, dict(worker='alpha', status='idle'))

    def test_writes_are_validated_before_appending(self):
        report = sample(target='820000A0')
        report.pop('at')
        with self.assertRaises(ValueError):
            feed.append(self.state, dict(report, relocs=False))
        feed.append(self.state, report)
        feed.append(self.state, dict(worker='alpha', status='done', activity='Review 1/2'))
        view = feed.snapshot(self.state)
        self.assertEqual(view['exact'], 1)
        self.assertEqual(view['workers'][0]['activity'], 'Review 1/2')
        self.assertNotIn('target', view['workers'][0])
        self.assertIn('Review 1/2', '\n'.join(summary(view)))

    def test_bounded_tails_and_newest_first(self):
        self.save(*(sample(at=100 + i, target='%08X' % (0x82100000 + 4 * i)) for i in range(570)))
        view = feed.snapshot(self.state, now=700)
        self.assertTrue(view['clipped'])
        self.assertEqual(len(view['activity']), 64)
        self.assertEqual(len(view['targets']), 256)
        self.assertEqual(view['workers'][0]['at'], 669)
        self.assertLessEqual(view['count'], feed.MAX_LINES)
        with mock.patch.object(feed, 'MAX_BYTES', 800):
            view = feed.snapshot(self.state, now=700)
        self.assertTrue(view['clipped'])
        self.assertLess(view['count'], 6)
        self.assertEqual(view['workers'][0]['at'], 669)

    def test_structure_is_bounded_timestamped_and_separate_from_exact_counts(self):
        self.save(sample(exact=False))
        self.assertEqual(feed.snapshot(self.state, 530)['notes'], [])
        feed.append_structure(self.state, structure(), 510)
        feed.append_structure(self.state, structure(at=508, next='Follow the restore path.', status='active'), 510)
        feed.append_structure(self.state, structure(at=500, next='Old and out of order.'), 510)
        with (self.state / feed.NOTE_FILE).open('ab') as dst:
            dst.write(b'{invalid}\\n' + b'x' * 4500 + b'\\n{"truncated":')
        view = feed.snapshot(self.state, 530)
        self.assertEqual(view['notes'], [structure(at=508, next='Follow the restore path.', status='active')])
        self.assertEqual(view['exact'], 0)
        self.assertEqual(view['count'], 1)
        for i in range(35):
            feed.append_structure(self.state, structure(target='%08X' % (0x82200000 + 4 * i)), 510)
        self.assertEqual(len(feed.snapshot(self.state, 530)['notes']), feed.NOTE_LIMIT)
        self.assertTrue(feed.snapshot(self.state, 530)['notesClipped'])

    def test_structure_rejects_paths_markup_unsupported_results_and_excess_text(self):
        for change in (dict(v=True), dict(at=2000), dict(label='<img>'), dict(next='C:/Users/Kyle'),
                       dict(target='821E7A41'), dict(target='../private'), dict(status='verified'),
                       dict(steps=dict(structure()['steps'], verify='checked')), dict(next='x' * 161),
                       dict(score=dict(equal=99, words=99, kind='rebound'))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                feed.append_structure(self.state, structure(**change), 510)
        row = feed.append_structure(self.state, structure(file='ignore', raw='discard'), 510)
        self.assertEqual(row, structure())
        path = self.state / feed.NOTE_FILE
        dest = self.state / 'linked'
        try:
            os.link(path, dest)
        except OSError:
            self.skipTest('Filesystem without hard links')
        self.assertEqual(feed.snapshot(self.state, 530)['notes'], [])
        with self.assertRaises(OSError):
            feed.append_structure(self.state, structure(), 510)

    def test_unavailable_project_and_last_verified_snapshot(self):
        self.assertNotIn('project', feed.snapshot(self.state))
        pr = dict(kind='pr', number=3, at=400, count=10, bytes=1000, state='opened')
        project = dict(kind='project', at=401, count=80, total=90, bytes=4000, totalBytes=6000,
                       head='a' * 40, index='b' * 40)
        queue = dict(kind='queue', at=402, count=1, goal=20, bytes=100)
        self.save(pr, project, queue, dict(pr, at=410, state='merged', url='ignored'),
                  dict(pr, state='unknown', at=411), dict(pr, state='draft', at=409),
                  dict(project, at=412, head='bogus'), dict(queue, count=21, at=413),
                  dict(queue, at=415, bytes=2), dict(queue, at=414, count=True), name=None)
        view = feed.snapshot(self.state, now=440)
        self.assertEqual(view['project'], project)
        self.assertEqual(view['queue'], queue)
        self.assertEqual(view['prs'], [dict(pr, at=410, state='merged')])
        self.assertEqual(view['exact'], 0)
        self.assertEqual(view['verifiedBytes'], 0)


class Routes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.cached = {'rows': [], 'agents': []}
        for obj, attr, replacement in (
                (server.config, 'STATE', self.state), (server, 'TOKEN', ['test-only']),
                (page_state, 'STATE_DIR', self.state), (server.settings_api, 'fleet_running', lambda: []),
                (server.worker_view, 'view', lambda agents: self.cached)):
            patch = mock.patch.object(obj, attr, replacement)
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, handler):
        httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.port = httpd.server_port
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, daemon=True, kwargs=dict(poll_interval=0.02)).start()

    def request(self, path, expected=200, method='GET', guest=False, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        self.addCleanup(conn.close)
        headers = {} if guest else {'X-Portal-Token': 'test-only'}
        if host:
            headers['Host'] = host
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        body = response.read()
        self.assertEqual(response.status, expected, path)
        if expected == 200 and path.startswith('/api/'):
            self.assertIn('no-store', response.getheader('Cache-Control'))
            return json.loads(body)
        return body

    def test_existing_fleet_uses_same_view_without_mutating_map_cache(self):
        self.start(server.Handler)
        self.assertEqual(self.request('/api/workers'), self.cached)
        feed.append(self.state, dict(worker='alpha', status='running'))
        self.request('/api/astra', 403, guest=True)
        self.request('/api/workers', 403, guest=True)
        self.request('/api/astra', 403, host='invalid.example')
        self.assertEqual(self.request('/api/workers')['astra']['workers'], self.request('/api/astra')['workers'])
        self.assertNotIn('astra', self.cached)
        self.assertIn(b'id="astra"', self.request('/agents.html'))

    def test_structure_shared_through_authenticated_routes_and_available_without_workers(self):
        self.start(server.Handler)
        feed.append_structure(self.state, structure(), 510)
        http_view = self.request('/api/astra')
        self.assertEqual(http_view['notes'], [structure()])
        self.assertEqual(self.request('/api/workers')['astra']['notes'], http_view['notes'])
        self.assertNotIn('astra', self.cached)
        self.request('/api/astra', 403, guest=True)

    def test_preview_is_read_only_authenticated_and_limited_to_its_assets(self):
        self.start(Monitor)
        feed.append(self.state, dict(worker='alpha', status='blocked'))
        self.assertIn(b'id="astra"', self.request('/astra.html'))
        self.request('/api/astra', 403, guest=True)
        self.request('/api/astra', 403, host='invalid.example')
        self.assertEqual(self.request('/api/astra')['workers'][0]['status'], 'blocked')
        feed.append_structure(self.state, structure(), 510)
        self.assertEqual(self.request('/api/astra')['notes'], [structure()])
        for path in ('/api/settings', '/api/workers', '/agents.html', '/demo.json', '/js/../agents.html'):
            self.request(path, 404)
        self.request('/api/astra', 405, method='POST')


if __name__ == '__main__':
    unittest.main()
