"""Offline test of the Agents page's "Confirm subscription-only use" button: python -I tests/test_confirm.py.
overnight.confirm_account is mocked: nothing reads this PC's Claude sign-in or writes the fleet's database."""
import http.server, json, os, sys, threading, unittest, urllib.error, urllib.request
from unittest.mock import patch
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo root (this file is in tests/)
sys.path.insert(0, HERE)
from lsc4fleet.core import config
from lsc4fleet.portal import server
from lsc4fleet.fleet import overnight

PASS = 't' * 40


class TestConfirm(unittest.TestCase):
    def setUp(self):
        token = patch.object(server, 'TOKEN', [PASS])
        token.start()
        self.addCleanup(token.stop)
        confirm = patch.object(overnight, 'confirm_account', return_value='max')
        self.confirm = confirm.start()
        self.addCleanup(confirm.stop)
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_port

    def post(self, token=None):
        hdr = {'X-Portal': '1', 'Content-Type': 'application/json', **({} if token is None else {'X-Portal-Token': token})}
        req = urllib.request.Request('http://127.0.0.1:%d/api/agents/confirm' % self.port, data=b'{}', headers=hdr)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            e.close()
            return e.code, None

    def test_refused_without_the_pass(self):
        for token in (None, '', PASS[:-1], PASS + 'x'):
            self.assertEqual(self.post(token)[0], 403)
        self.confirm.assert_not_called()

    def test_confirms_with_the_pass(self):
        self.assertEqual(self.post(PASS), (200, {'plan': 'max'}))
        self.confirm.assert_called_once_with()

    def test_errors_in_plain_words(self):
        for err, said in ((ValueError('Unknown Claude account'), "isn't signed in"),
                          (json.JSONDecodeError('x', '', 0), "Couldn't ask Claude Code"),
                          (RuntimeError('claude: not found on PATH'), 'claude: not found on PATH')):
            self.confirm.side_effect = err
            code, body = self.post(PASS)
            self.assertEqual(code, 200)
            self.assertIn(said, body['error'])


if __name__ == '__main__':
    with config.scratch():
        unittest.main()
