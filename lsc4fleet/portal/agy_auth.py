"""Local Antigravity login. Only the CLI handles the browser callback and saves credentials."""
import json, os, re, secrets, subprocess, tempfile, threading
from pathlib import Path
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import agy_acp, cli_agents, cli_limits, cli_process
from lsc4fleet.portal import settings_api


# Only the OAuth authorization page may leave the process. Never forward arbitrary CLI diagnostics.
GOOGLE_URL = re.compile(r'https://accounts\.google\.com/o/oauth2/(?:v2/)?auth\?[^\s\\<>"\x00-\x1f]+')
LOGIN_SECONDS = 300


def verify(exe, cancel):
    """Check the real login, then open a fresh isolated session. No prompts or interactive auth."""
    with tempfile.TemporaryDirectory(prefix='lsc4-status-') as work:
        with cli_process.channel([exe, 'login', '--status'], work, login_env(), dict(cancel=cancel, timeout=15)) as io:
            io.writes.put(None)
            for _ in io.output():
                pass
            if io.p.returncode == 1:
                return 'disconnected'
            if io.p.returncode:
                raise RuntimeError('Status check failed')
    with tempfile.TemporaryDirectory(prefix='lsc4-acp-') as work, cli_agents.cli_home('agy-cli') as home:
        try:
            agy_acp.run(exe, work, cli_agents.agy_env(home), cli_agents.AGY_SETTINGS, None,
                        dict(cancel=cancel, timeout=30), None, None, cli_agents.cli_failure, verify_only=True)
        except InterruptedError:
            raise
        except (RuntimeError, OSError, ValueError, KeyError):
            return 'unverified'
    return 'connected'


def login_env():
    return dict(os.environ, AGY_CLI_DISABLE_AUTO_UPDATE='true')


def resume_account():
    """Caller holds the CLI lock. A successful sign-in must never lift a quota pause."""
    path = Path(cli_limits.path('agy-cli'))
    if path.exists():
        state = json.loads(path.read_text(encoding='utf8'))
        if state.get('reason') == 'account or sign-in error' and state.get('until') == 0:
            path.unlink()


class SignIn:
    """One short-lived flow across portal tabs. Poll responses contain neither code nor CLI output."""
    def __init__(self):
        self.lock = threading.Lock()
        self.view = dict(state='idle')
        self.cancel = self.channel = None

    def handle(self, body):
        if not isinstance(body, dict):
            raise ValueError('Invalid sign-in request.')
        action = body.get('action')
        with self.lock:
            if action == 'poll':
                return self.view.copy()
            if action in ('code', 'cancel'):
                if not self.cancel or body.get('id') != self.view.get('id'):
                    raise ValueError('This sign-in has expired. Check the connection again.')
                if action == 'cancel':
                    self.cancel.set()
                    self.view = dict(state='cancelling', id=self.view['id'])
                else:
                    code = body.get('code')
                    if self.view['state'] != 'manual' or not self.channel:
                        raise ValueError('No sign-in is waiting for a code.')
                    if not isinstance(code, str) or not re.fullmatch(r'[!-~]{1,2048}', code):
                        raise ValueError('Enter the single-use authorization code on one line.')
                    self.channel.writes.put(((code + '\n').encode(), None))
                    self.channel.writes.put(None)
                    self.view = dict(state='verifying', id=self.view['id'])
                return self.view.copy()
            if action not in ('inspect', 'check', 'browser', 'manual'):
                raise ValueError('Unknown sign-in action.')
            if self.cancel:
                return self.view.copy()
            self.cancel = threading.Event()
            self.view = dict(state='checking', id=secrets.token_urlsafe(16))
            threading.Thread(target=self.run, args=(action, self.cancel), daemon=True).start()
            return self.view.copy()

    def update(self, state, **extra):
        with self.lock:
            if self.cancel.is_set():
                raise InterruptedError()
            self.view = dict(state=state, id=self.view['id'], **extra)

    def login(self, exe, manual, cancel):
        cmd = [exe, 'login'] + (['--no-browser'] if manual else [])
        with tempfile.TemporaryDirectory(prefix='lsc4-login-') as work:
            with cli_process.channel(cmd, work, login_env(), dict(cancel=cancel, timeout=LOGIN_SECONDS)) as io:
                self.update('starting' if manual else 'browser')
                for line in io.output():
                    if manual and (match := GOOGLE_URL.fullmatch(line.strip())):
                        with self.lock:
                            if not cancel.is_set() and self.view['state'] == 'starting':
                                self.channel = io
                                self.view = dict(state='manual', id=self.view['id'], url=match.group())
                if io.p.returncode:
                    raise RuntimeError('Login failed')
        self.update('verifying')

    def run(self, action, cancel):
        state = 'failed'
        try:
            if 'agy' not in pinning.copies():
                state = 'disabled'
                return
            try:
                settings_api.programs_held('Antigravity')
                exe = pinning.exe('agy')
            except (ValueError, RuntimeError):
                state = 'approval'
                return
            # Never queue a browser launch behind a potentially long-running model call.
            with pinning.locked(cli_limits.path('agy-cli'), secs=0):
                if cancel.is_set():
                    return
                if action in ('browser', 'manual'):
                    self.login(exe, action == 'manual', cancel)
                if pinning.exe('agy') != exe:
                    state = 'approval'
                    return
                result = verify(exe, cancel)
                if result == 'connected' and not cancel.is_set():
                    if action != 'inspect':
                        resume_account()
                    if cli_limits.paused({'connect': 'agy-cli'}):
                        result = 'paused'
                state = result
        except InterruptedError:
            state = 'cancelled'
        except TimeoutError:
            state = 'timeout'
        except pinning.LockBusy:
            state = 'busy'
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            pass
        finally:
            with self.lock:
                self.view = dict(state='cancelled' if cancel.is_set() else state)
                self.cancel = self.channel = None


sign_in = SignIn()
