"""One active model request per installed CLI in this fleet, across workers and processes."""
import contextlib, json, os, re, time
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import cli_process


class Refused(RuntimeError):
    def __init__(self, state):
        super().__init__(state['reason'])
        self.state = state


class Paused(RuntimeError):
    """The CLI refused a call or another worker already reported the refusal."""


ACCOUNT = re.compile(r'(?i)\b(401|403|unauthorized|forbidden|suspended|deactivated|banned|disabled account|'
                     r'access denied|authentication[ _-](failed|required|error)|invalid[ _-](api[ _-]key|token|grant)|'
                     r'not authenticated|requires login|account (?:has been |is )?(?:disabled|locked|blocked)|'
                     r'(?:token|session|credentials?) (?:has )?expired|not (?:logged|signed) in|'
                     r'please (?:log|sign) in|(?:run |/)(?:\w+ )?login|refresh_token_reused)\b')
LIMIT = re.compile(r'(?i)\b429\b|rate[ _-]?limit|usage[ _-]?limit|quota|too many requests|resource.exhausted|'
                   r'limit (?:reached|exceeded)|reached (?:your |the )?(?:\w+ )?limit|out of credits|'
                   r'insufficient (?:credits|balance)|credit balance|spending cap|hit your .*limit')


def pause_for(error):
    """No automatic probe on account errors or a quota without a known reset."""
    text = str(error)
    if ACCOUNT.search(text):
        return dict(reason='account or sign-in error', until=0)
    if not LIMIT.search(text):
        return None
    now = time.time()
    resets = []
    for stamp in re.findall(r'(?i)reset(?:s)?(?:_?at)?[^\d\n]{0,12}(\d{13}|\d{10})\b', text):
        when = int(stamp) / (1000 if len(stamp) == 13 else 1)
        if now < when < 4102444800:
            resets.append(when + 60)
    for seconds in re.findall(r'(?i)retry[-_ ]after["\s:=]+(\d{1,8})\b', text):
        resets.append(now + int(seconds) + 60)
    return dict(reason='usage limit', until=max(resets, default=0))


def path(connect):
    if connect not in ('codex-cli', 'claude-cli', 'agy-cli', 'opencode-cli'):
        raise ValueError('Unknown CLI')
    return os.path.join(config.STATE, connect + '-pause.json')


def paused(info, test=False):
    connect = info.get('connect') or ''
    if not connect.endswith('-cli'):
        return ''
    try:
        with open(path(connect), encoding='utf8') as f:
            state = json.load(f)
    except FileNotFoundError:
        return ''
    until = state['until']
    if until and until <= time.time() or not until and test:
        return ''
    action = ('until ' + time.strftime('%Y-%m-%d %H:%M', time.localtime(until)) + ' [reset %d]' % until
              if until else 'until you resolve it in the CLI and press Test in Settings')
    return '%s paused for all models after a %s, %s' % (connect, state['reason'], action)


@contextlib.contextmanager
def request(info, test=False):
    """Check inside the lock so queued calls see a refusal before starting a new process."""
    file = path(info['connect'])
    with pinning.locked(file, secs=2000, check=lambda: cli_process.check(info)):
        if reason := paused(info, test):
            raise Paused(reason)
        try:
            yield
        except RuntimeError as error:
            state = error.state if isinstance(error, Refused) else pause_for(error)
            if state is None:
                raise
            config.write(file, state)
            raise Paused(paused(info)) from None
        else:
            if os.path.exists(file):
                os.remove(file)
