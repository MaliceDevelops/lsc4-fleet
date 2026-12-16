"""Offline access checks for changes to live agent routing."""
import http.server, json, os, sys, threading, unittest, urllib.error, urllib.request
from unittest.mock import patch
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo root (this file is in tests/)
sys.path.insert(0, HERE)
from lsc4fleet.core import config
from lsc4fleet.portal import server, settings_api

PASS = 't' * 40


class TestRoutingAccess(unittest.TestCase):
    def setUp(self):
        token = patch.object(server, 'TOKEN', [PASS])
        token.start()
        self.addCleanup(token.stop)
        routing = patch.object(settings_api, 'save_routing', return_value={'size_bands': []})
        self.routing = routing.start()
        self.addCleanup(routing.stop)
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_port

    def post(self, token=None):
        hdr = {'X-Portal': '1', 'Content-Type': 'application/json', **({} if token is None else {'X-Portal-Token': token})}
        req = urllib.request.Request('http://127.0.0.1:%d/api/agents/routing' % self.port, data=b'{"agent":"test"}', headers=hdr)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_refused_without_the_pass(self):
        for token in (None, '', PASS[:-1], PASS + 'x'):
            self.assertEqual(self.post(token)[0], 403)
        self.routing.assert_not_called()

    def test_writes_once_with_the_pass(self):
        self.assertEqual(self.post(PASS), (200, {'size_bands': []}))
        self.routing.assert_called_once_with({'agent': 'test'})

    def test_rejects_stale_edits(self):
        self.routing.side_effect = ValueError('Changed in another window')
        code, body = self.post(PASS)
        self.assertEqual(code, 400)
        self.assertIn('Changed in another window', body['error'])


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
