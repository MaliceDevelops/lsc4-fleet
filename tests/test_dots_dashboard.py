"""Safety and behavior of the isolated Dots status view."""
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lsc4fleet.dots import app, state

NOW = datetime(2026, 12, 16, 23, 22, tzinfo=timezone.utc)
ACTIVE = '823B5940'
EXACT = '8224ACD8'
RETRY = '829B2320'


def row(address, status, **kwargs):
    return {'address': address, 'status': status, **kwargs}


class DotsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'status'

    def publish(self, who, targets=(), **extra):
        opts = {k: extra.pop(k) for k in ('now', 'replace') if k in extra}
        opts.setdefault('now', NOW)
        return state.publish(self.path, who, {'targets': list(targets), **extra}, **opts)

    def test_snapshot_upsert_has_independent_files(self):
        self.publish('w1', [row(ACTIVE, 'working')], current=ACTIVE, mode='matching')
        self.publish('w2', [row(RETRY, 'queued')])
        self.publish('w1', [row(ACTIVE, 'claimed'), row(EXACT, 'queued')], now=NOW + timedelta(seconds=1))
        self.publish('w1', [row(EXACT, 'working')], now=NOW + timedelta(seconds=2))
        found = list(self.path.glob('agent-*.json'))
        self.assertEqual(sorted(f.name for f in found), ['agent-w1.json', 'agent-w2.json'])
        w1 = state.read_snapshot(self.path / 'agent-w1.json', 'w1')
        self.assertEqual({r['address'] for r in w1['targets']}, {ACTIVE, EXACT})
        stamps = {r['address']: r['updated_at'] for r in w1['targets']}
        self.assertNotEqual(stamps[ACTIVE], stamps[EXACT])
        self.assertEqual(w1['current'], ACTIVE)

    def test_deduplicate_and_separate_pending_from_verified(self):
        self.publish('w1', [row(EXACT, 'exact', verified=True, after=1336, words=1336,
                                pr_state='merged', pr_number=1238)])
        self.publish('queue', [row(EXACT, 'queued'), row(ACTIVE, 'exact', after=61, words=61, pr_state='staged')],
                     now=NOW + timedelta(seconds=2), role='coordinator')
        got = state.aggregate(self.path, now=NOW + timedelta(seconds=3))
        self.assertEqual(len(got['targets']), 2)
        self.assertEqual(got['summary']['exact'], 1)
        self.assertEqual(got['summary']['merged_exact'], 1)
        self.assertEqual(got['summary']['merged_exact_bytes'], 5344)
        self.assertEqual(got['summary']['pending'], 1)
        self.assertEqual(got['summary']['queued'], 0)
        self.assertEqual(len(got['agents']), 1)
        pending, exact = sorted(got['targets'], key=lambda r: r['address'], reverse=True)
        self.assertTrue(pending['pending'])
        self.assertIsNone(pending['result'])
        self.assertEqual(pending['submission']['pr_state'], 'staged')
        self.assertEqual(exact['result']['pr_number'], 1238)

    def test_retry_and_stale_worker_keep_old_result(self):
        self.publish('ledger', [row(RETRY, 'improved_miss', verified=True, retry_candidate=True,
                                   before=925, after=959, words=960, claim='released')], role='coordinator')
        self.publish('w1', [row(RETRY, 'working')], mode='matching', current=RETRY,
                     now=NOW + timedelta(seconds=1))
        self.publish('w2', mode='idle')
        data = state.aggregate(self.path, stale_after=30, now=NOW + timedelta(seconds=31))
        one = next(x for x in data['agents'] if x['agent'] == 'w1')
        self.assertTrue(one['stale'])
        self.assertEqual(data['summary']['stale_agents'], 1)
        self.assertEqual(data['summary']['claimed'], 1)
        self.assertEqual(data['summary']['improved_miss'], 1)
        self.assertEqual(data['summary']['retry_candidates'], 1)
        target = data['targets'][0]
        self.assertEqual(target['status'], 'working')
        self.assertTrue(target['result']['verified'])
        self.assertEqual(target['result']['after'], 959)

    def test_bad_input_and_paths_are_not_published(self):
        for who, targets in [
            ('../secret', [row(ACTIVE, 'working')]),
            ('w1', [row(ACTIVE, 'exact', after=7, words=8, verified=True)]),
            ('w1', [row(ACTIVE, 'working', notes='not a supported field')]),
            ('w1', [row(ACTIVE, 'working'), row(ACTIVE.lower(), 'queued')]),
            ('w1', [row(ACTIVE, 'working', retry_candidate=True)]),
        ]:
            with self.subTest(who=who, targets=targets):
                with self.assertRaises(state.InvalidStatus):
                    self.publish(who, targets)
        dotted = self.path.parent / 'repo'
        dotted.mkdir()
        (dotted / '.git').write_text('gitdir: dummy', encoding='utf-8')
        with self.assertRaises(state.InvalidStatus):
            state.publish(dotted / 'status', 'w1', {'targets': []})
        self.path.mkdir(exist_ok=True)
        (self.path / 'agent-bad.json').write_text('{"keys":"never exposed"}', encoding='utf-8')
        got = state.aggregate(self.path)
        self.assertEqual(got['summaries_skipped'], 1)
        self.assertNotIn('never exposed', json.dumps(got))

    def test_http_is_local_read_only_and_does_not_serve_snapshot_files(self):
        self.publish('w1', [row(ACTIVE, 'queued')])
        server = app.StatusServer(self.path, 0, 900)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], '127.0.0.1')
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request('GET', '/')
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn(b'Swarm status', response.read())
        self.assertIn("frame-ancestors 'none'", response.getheader('Content-Security-Policy'))
        conn.request('GET', '/api/status')
        response = conn.getresponse()
        self.assertEqual(json.load(response)['summary']['queued'], 1)
        for method, route, headers, code in [
            ('POST', '/api/status', {}, 405),
            ('GET', '/agent-w1.json', {}, 404),
            ('GET', '/settings.json', {}, 404),
            ('GET', '/api/status', {'Host': 'untrusted.example'}, 403),
        ]:
            conn.request(method, route, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, code)
            response.read()

    def test_existing_launcher_can_write_without_legacy_settings(self):
        cmd = [sys.executable, '-I', str(ROOT / 'fleet.py'), '--dots']
        env_args = ['--state-dir', str(self.path)]
        payload = json.dumps({'mode': 'matching', 'targets': [row(ACTIVE, 'working')]})
        run = subprocess.run(cmd + ['write', '--agent', 'w1'] + env_args, input=payload,
                             capture_output=True, text=True, timeout=8)
        self.assertEqual(run.returncode, 0, run.stderr)
        run = subprocess.run(cmd + ['summary'] + env_args, capture_output=True, text=True, timeout=8)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['summary']['working'], 1)


if __name__ == '__main__':
    unittest.main()
