"""The portal's Agents page data and its page routes.   python -I tests/test_portal.py"""
import http.client, http.server, json, os, shutil, sys, tempfile, threading, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.portal import batch_views, page_state, portal_build, pr_alerts, server, worker_view


def result(addr, score, exact=False):
    return dict(addr=addr, score=score, exact=exact)


def batch(num, rows, results, settled=True, pr=None, released=(), started=None):
    """A fleet batch as fleet.py saves it: rows are [n, address, bytes, symbol]."""
    return dict(num=num, rows=[['-', a, n, ''] for a, n in rows], results={r['addr']: r for r in results},
                settled=settled, final=settled, pr=pr, released=list(released), started=started, running={}, queue=[])


class BatchHistory(unittest.TestCase):
    def history(self, batches):
        with tempfile.TemporaryDirectory() as d:
            path = d + '/fleet-state-muse.json'
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'muse': batches}, f)
            return batch_views.batch_history(path)

    def test_completed_batches_newest_first_with_their_pr_and_stats(self):
        got = self.history([
            batch(1, [('82000010', 40), ('82000020', 60)], [result('82000010', '10/10', True), result('82000020', '3/9')],
                  pr=11, released=['82000020'], started=100.0),
            batch(2, [('82000030', 8)], [result('82000030', '2/2', True)], pr=12, started=200.0),
            batch(3, [('82000040', 16)], [], settled=False),
        ])['muse']['done']
        self.assertEqual([b['num'] for b in got], [2, 1])
        self.assertEqual(got[1], dict(num=1, pr=11, rows=2, exact=1, bytes=100, exact_bytes=40, released=1, started=100.0))

    def test_closest_misses_are_this_batchs_misses_that_beat_their_earlier_best(self):
        got = self.history([
            batch(1, [('82000010', 40), ('82000020', 40)], [result('82000010', '5/10'), result('82000020', '9/10')]),
            batch(2, [('82000010', 40), ('82000020', 40), ('82000030', 20), ('82000040', 8), ('82000050', 8)],
                  [result('82000010', '8/10'),         # up from 5/10: shown, with what it was
                   result('82000020', '7/10'),         # below its 9/10 from batch 1: no progress, left out
                   result('82000030', '6/12'),         # first try: shown, nothing before
                   result('82000040', '4/4', True),    # exact: not a miss
                   result('82000050', '-')],           # no score: left out
                  settled=False),
        ])['muse']['near']
        self.assertEqual(got, [dict(addr='82000010', bytes=40, score='8/10', before='5/10'),
                               dict(addr='82000030', bytes=20, score='6/12', before=None)])

    def test_no_batch_running_means_no_closest_misses(self):
        got = self.history([batch(1, [('82000010', 40)], [result('82000010', '5/10')], pr=3)])['muse']
        self.assertEqual(got['near'], [])
        self.assertEqual(len(got['done']), 1)

    def test_a_missing_state_file_is_no_history(self):
        self.assertEqual(batch_views.batch_history(tempfile.gettempdir() + '/no-such-fleet-state-*.json'), {})


class HeldPRs(unittest.TestCase):
    def test_a_held_pr_raises_no_alert(self):
        lists = [[{'number': 5, 'title': 't', 'state': 'OPEN', 'isDraft': False, 'createdAt': 'x', 'mergedAt': None,
                   'closedAt': None, 'url': 'u', 'body': '', 'headRefName': 'b'}], [],
                 [{'number': 5, 'url': 'u', 'commits': [], 'comments': [
                     {'author': {'login': 'team'}, 'createdAt': '2026-12-15T06:30:00Z', 'body': 'held',
                      'url': 'c'}]}], []]
        with mock.patch.object(page_state, 'REPOS', {'cpp': 'o/r'}), \
                mock.patch.object(pr_alerts.config, 'me', lambda: 'me'), \
                mock.patch.object(page_state, 'run', lambda cmd: json.dumps(lists.pop(0))), \
                mock.patch.object(pr_alerts, 'alert') as alert:
            out = pr_alerts.prs()
        self.assertEqual(out['cpp']['prs'][0]['held'], {'text': 'held', 'url': 'c'})
        alert.assert_not_called()

    def test_held_popups_on_alerts_once(self):
        def lists():
            return [[{'number': 6, 'title': 't', 'state': 'OPEN', 'isDraft': False, 'createdAt': 'x', 'mergedAt': None,
                      'closedAt': None, 'url': 'u', 'body': '', 'headRefName': 'b'}], [],
                    [{'number': 6, 'url': 'u', 'commits': [], 'comments': [
                        {'author': {'login': 'team'}, 'createdAt': '2026-12-15T06:30:00Z', 'body': 'HOLD: fix x\nmore',
                         'url': 'c6'}]}], []]
        for _ in range(2):
            out = lists()
            with mock.patch.object(page_state, 'REPOS', {'cpp': 'o/r'}), \
                    mock.patch.object(pr_alerts.config, 'me', lambda: 'me'), \
                    mock.patch.object(pr_alerts.config, 'load', lambda: {'held_popups': True}), \
                    mock.patch.object(page_state, 'run', lambda cmd: json.dumps(out.pop(0))), \
                    mock.patch.object(pr_alerts, 'alert') as alert:
                pr_alerts.prs()
            calls = alert.call_args_list
            if _ == 0:
                self.assertEqual([c.args for c in calls], [('held', 'cpp', 'HOLD: fix x', 6, 'c6')])
            else:
                alert.assert_not_called()   # once per comment


class JsonResponses(unittest.TestCase):
    def handler(self, writes):
        handler = server.Handler.__new__(server.Handler)
        handler.command, handler.path = 'GET', '/api/workers'
        handler.request_version = 'HTTP/1.1'
        handler.requestline = 'GET /api/workers HTTP/1.1'
        handler.close_connection = False
        handler.wfile = mock.Mock()
        handler.wfile.write.side_effect = writes
        return handler

    def test_refresh_can_disconnect_during_headers_or_body(self):
        for error in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            for writes in ([error()], [None, error()]):
                with self.subTest(error=error, write=len(writes)):
                    handler = self.handler(writes)
                    handler.send_json({'rows': []})
                    self.assertTrue(handler.close_connection)
                    self.assertEqual(handler.wfile.write.call_count, len(writes))

    def test_other_write_errors_still_surface(self):
        with self.assertRaisesRegex(OSError, 'unexpected'):
            self.handler([None, OSError('unexpected')]).send_json({'rows': []})


class Pages(unittest.TestCase):
    """The Agents page is the portal's home; the old Overview and Workers addresses lead there."""
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path):
        c = http.client.HTTPConnection('127.0.0.1', self.srv.server_port, timeout=10)
        c.request('GET', path, headers={'Host': '127.0.0.1:%d' % self.srv.server_port})
        r = c.getresponse()
        r.read()
        c.close()
        return r.status, r.getheader('Location')

    def test_old_pages_and_the_root_lead_to_the_agents_page(self):
        for path in ('/', '/index.html', '/workers.html', '/index.html?x=1'):
            self.assertEqual(self.get(path), (302, '/agents.html'), path)

    def test_the_agents_page_itself_is_served(self):
        self.assertEqual(self.get('/agents.html')[0], 200)

    def test_the_pages_scripts_are_refused_while_their_build_is_older_than_portal_src(self):
        stale = portal_build.stale
        try:
            portal_build.stale = lambda: True
            self.assertEqual(self.get('/js/agents/main.js')[0], 503)
            self.assertEqual(self.get('/agents.html')[0], 200)   # the page itself still loads, to show how to build
            portal_build.stale = lambda: False
            self.assertNotEqual(self.get('/js/agents/main.js')[0], 503)
        finally:
            portal_build.stale = stale

    def test_the_portals_own_code_is_never_served(self):
        # it lived in portal/, so any program on this PC could read it there without the pass
        for path in ('/server.py', '/workers.py', '/worker_view.py', '/../server.py', '/../lsc4fleet/server.py',
                     '/../lsc4fleet/portal/server.py'):
            self.assertEqual(self.get(path)[0], 404, path)



class StateFileReads(unittest.TestCase):
    """The fleet's state file grows past 100 MB and the views read it every few seconds: parsing it each time kept the
    portal's CPU core full, so the pages' own files came too slowly. Each file is parsed again only when it changed."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = self.dir.name + '/fleet-state-muse.json'
        self.write({'muse': [batch(1, [('82000010', 40)], [], settled=False)]})

    def tearDown(self):
        self.dir.cleanup()

    def write(self, data):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def test_the_views_parse_an_unchanged_file_once(self):
        with mock.patch('json.load', wraps=json.load) as load:
            batch_views.fleet_state(self.path)
            batch_views.batch_history(self.path)
            batch_views.fleet_timeline(self.path, setup={})
            worker_view.view({}, state=self.dir.name, settings={'agents': []}, now=1.0)
        self.assertEqual(load.call_count, 1)

    def test_a_changed_file_is_read_again_even_at_the_same_size(self):
        self.write({'muse': [1]})
        self.assertEqual(page_state.read_json(self.path), {'muse': [1]})
        self.write({'muse': [2]})
        later = os.stat(self.path).st_mtime_ns + 10 ** 9   # (two writes can share a clock tick)
        os.utime(self.path, ns=(later, later))
        self.assertEqual(page_state.read_json(self.path), {'muse': [2]})


class PortalBuild(unittest.TestCase):
    """portal/js/ counts as stale while it is missing or older than portal-src/ or the npm files."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = self.dir.name
        self.saved = portal_build.SOURCES, portal_build.OUTPUT, portal_build.NPM_FILES
        portal_build.SOURCES, portal_build.OUTPUT = root + '/portal-src', root + '/portal/js'
        portal_build.NPM_FILES = (root + '/portal-src/package.json', root + '/portal-src/package-lock.json')
        self.source = self.write(portal_build.SOURCES + '/agents/main.ts', 100)
        self.write(portal_build.NPM_FILES[0], 100)

    def tearDown(self):
        portal_build.SOURCES, portal_build.OUTPUT, portal_build.NPM_FILES = self.saved
        self.dir.cleanup()

    def write(self, path, mtime):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write('x')
        os.utime(path, (mtime, mtime))
        return path

    def test_node_alone_builds_without_npm(self):
        node = shutil.which('node', path=portal_build.config.FIND_PATH)
        if not node:
            self.skipTest('no Node.js here')
        self.write(portal_build.SOURCES + '/node_modules/typescript/lib/x.ts', 100)   # npm's installs are not built
        os.makedirs(portal_build.SOURCES + '/agents/x')
        with open(portal_build.SOURCES + '/agents/x/a.ts', 'w') as f:
            f.write("import type { T } from './t.js';\nexport const a: number = 1 as number;\nexport function f(t: T): void {}\n")
        self.assertEqual(portal_build.strip(node), '')
        with open(portal_build.OUTPUT + '/agents/x/a.js') as f:
            js = f.read()
        self.assertIn('export const a', js)
        self.assertNotIn(': number', js)
        self.assertNotIn('import type', js)
        self.assertFalse(os.path.exists(portal_build.OUTPUT + '/node_modules'))
        self.assertFalse(portal_build.stale())

    def test_no_build_yet_is_stale(self):
        self.assertTrue(portal_build.stale())

    def test_a_build_newer_than_its_sources_is_fresh(self):
        self.write(portal_build.OUTPUT + '/agents/main.js', 200)
        self.assertFalse(portal_build.stale())

    def test_a_source_changed_since_the_build_is_stale(self):
        self.write(portal_build.OUTPUT + '/agents/main.js', 200)
        os.utime(self.source, (300, 300))
        self.assertTrue(portal_build.stale())

    def test_a_new_package_lock_is_stale(self):
        self.write(portal_build.OUTPUT + '/agents/main.js', 200)
        self.write(portal_build.NPM_FILES[1], 300)
        self.assertTrue(portal_build.stale())

    def test_the_build_check_skips_node_modules(self):
        # npm ci installs TypeScript into portal-src/node_modules/: thousands of files, none of them the pages' source
        self.write(portal_build.OUTPUT + '/agents/main.js', 200)
        self.write(portal_build.SOURCES + '/node_modules/typescript/lib/lib.d.ts', 300)
        self.write(portal_build.SOURCES + '/node_modules/.package-lock.json', 300)
        self.assertFalse(portal_build.stale())


if __name__ == '__main__':
    unittest.main()
