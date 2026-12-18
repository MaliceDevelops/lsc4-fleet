"""Offline sign-in tests using a scripted CLI over real stdio, with all state in a temporary folder."""
import http.client, http.server, json, os, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import cli_limits, cli_process
from lsc4fleet.portal import agy_auth, server, settings_api


FAKE = r"""
import json, os, pathlib, sys, time
root = pathlib.Path(__file__).parent
args = sys.argv[1:]
with (root / 'commands').open('a') as log:
    print(args[0], *args[1:2], file=log)
signed = root / 'signed'
if args == ['login', '--status']:
    print('private-account-info')
    sys.exit(0 if signed.exists() else 1)
if args == ['login', '--no-browser']:
    print('https://accounts.google.com.example.org/o/oauth2/auth?bad')
    print('  https://accounts.google.com/o/oauth2/auth?example=123', flush=True)
    code = input()
    if code != '4/test-code':
        print('rejected secret ' + code, file=sys.stderr)
        sys.exit(2)
if args[0] == 'login':
    signed.touch()
    sys.exit(0)
assert args[0] == 'acp' and '--sandbox' in args
assert pathlib.Path(os.environ['HOME'], '.gemini', 'signed').samefile(signed)
assert not pathlib.Path(os.environ['HOME'], '.gemini', 'fake.py').exists()
assert pathlib.Path(os.environ['HOME'], '.gemini', 'antigravity-cli', 'settings.json').exists()
for method in ('initialize', 'session/new'):
    message = json.loads(input())
    assert message['method'] == method
    if method == 'initialize':
        result = dict(result=dict(protocolVersion=1))
    elif (root / 'deny').exists():
        result = dict(error=dict(code=-32000,message='Authentication required'))
    else:
        result = dict(result=dict(sessionId='test'))
    print(json.dumps(dict(id=message['id'],jsonrpc='2.0',**result)),flush=True)
if sys.stdin.readline():
    (root / 'unexpected-prompt').touch()
"""


class Auth(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        exe = self.root / 'fake.py'
        exe.write_text(FAKE)
        self.enterContext(patch.object(config, 'STATE', str(self.root)))
        self.enterContext(patch.object(agy_auth.cli_agents, 'agy_session_file', return_value=self.root / 'signed'))
        self.enterContext(patch.object(pinning, 'copies', return_value=('agy',)))
        self.enterContext(patch.object(settings_api, 'programs_held'))
        self.enterContext(patch.object(pinning, 'exe', return_value=str(exe)))
        real = cli_process.channel

        def channel(cmd, cwd, env, options):
            self.assertEqual(cmd[0], str(exe))
            self.assertEqual(env['AGY_CLI_DISABLE_AUTO_UPDATE'], 'true')
            return real([sys.executable, '-I', *cmd], cwd, env, options)

        self.enterContext(patch.object(cli_process, 'channel', channel))
        self.auth = agy_auth.SignIn()
        self.pause = Path(cli_limits.path('agy-cli'))
        self.addCleanup(self.stop)

    def stop(self):
        if self.auth.cancel:
            self.auth.cancel.set()
            self.wait()
        self.assertFalse((self.root / 'unexpected-prompt').exists())

    def wait(self, until=None):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            view = self.auth.handle(dict(action='poll'))
            if not view.get('id') or view['state'] == until:
                return view
            time.sleep(.02)
        self.fail('Login did not settle')

    def start(self, action, until=None):
        self.auth.handle(dict(action=action))
        return self.wait(until)

    def test_browser_and_isolated_verification(self):
        self.assertEqual(self.start('inspect'), {'state': 'disconnected'})
        self.pause.write_text(json.dumps(dict(reason='account or sign-in error', until=0)))
        self.assertEqual(self.start('browser'), {'state': 'connected'})
        self.assertFalse(self.pause.exists())
        self.assertEqual((self.root / 'commands').read_text().splitlines(),
                         ['login --status', 'login', 'login --status', 'acp --sandbox'])

    def test_manual_and_quota(self):
        original = json.dumps(dict(reason='usage limit', until=time.time() + 300))
        self.pause.write_text(original)
        view = self.start('manual', 'manual')
        self.assertEqual(view['url'], 'https://accounts.google.com/o/oauth2/auth?example=123')
        self.assertEqual(self.auth.handle(dict(action='browser')), view)
        for ident, value in [('expired', 'code'), (view['id'], 'multi\nline'), (view['id'], '')]:
            with self.assertRaises(ValueError):
                self.auth.handle(dict(action='code', id=ident, code=value))
        body = dict(action='code', id=view['id'], code='4/test-code')
        self.assertEqual(self.auth.handle(body), dict(state='verifying', id=view['id']))
        with self.assertRaises(ValueError):
            self.auth.handle(body)
        self.assertEqual(self.wait(), {'state': 'paused'})
        self.assertEqual(self.pause.read_text(), original)
        self.assertNotIn('test-code', (self.root / 'commands').read_text())

    def test_login_without_acp_and_external_recheck(self):
        deny = self.root / 'deny'
        deny.touch()
        self.pause.write_text(json.dumps(dict(reason='account or sign-in error', until=0)))
        self.assertEqual(self.start('browser'), {'state': 'unverified'})
        self.assertTrue(self.pause.exists())
        deny.unlink()
        self.assertEqual(self.start('inspect'), {'state': 'paused'})
        self.assertTrue(self.pause.exists())
        self.assertEqual(self.start('check'), {'state': 'connected'})
        self.assertFalse(self.pause.exists())

    def test_cancel_timeout_and_failed_code(self):
        view = self.start('manual', 'manual')
        self.auth.handle(dict(action='cancel', id=view['id']))
        self.assertEqual(self.wait(), dict(state='cancelled'))
        with patch.object(agy_auth, 'LOGIN_SECONDS', .2):
            self.assertEqual(self.start('manual'), dict(state='timeout'))
        view = self.start('manual', 'manual')
        self.auth.handle(dict(action='code', id=view['id'], code='bad-secret'))
        self.assertEqual(self.wait(), dict(state='failed'))

    def test_busy_and_unapproved(self):
        with pinning.locked(str(self.pause)):
            self.assertEqual(self.start('browser'), {'state': 'busy'})
        with patch.object(settings_api, 'programs_held', side_effect=ValueError):
            self.assertEqual(self.start('browser'), {'state': 'approval'})
        self.assertFalse((self.root / 'commands').exists())

    def test_protected_endpoint(self):
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler) as srv, \
                patch.object(server, 'TOKEN', ['local-pass']), patch.object(agy_auth, 'sign_in', self.auth):
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                for token, portal, expected in [('', '1', 403), ('local-pass', '', 403), ('local-pass', '1', 200)]:
                    conn = http.client.HTTPConnection('127.0.0.1', srv.server_port, timeout=5)
                    conn.request('POST', '/api/agy-auth', '{"action":"poll"}',
                                 {'X-Portal': portal, 'X-Portal-Token': token})
                    response = conn.getresponse()
                    body = response.read()
                    conn.close()
                    self.assertEqual(response.status, expected)
                    if expected == 200:
                        self.assertEqual(json.loads(body), dict(state='idle'))
                        self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            finally:
                srv.shutdown()
                thread.join()


if __name__ == '__main__':
    unittest.main()
