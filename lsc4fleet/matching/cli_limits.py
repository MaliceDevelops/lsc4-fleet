"""One active model request per CLI sign-in in this fleet, across workers and processes. Every CLI has one sign-in, but
Claude has one more for each extra account (claude_accounts), with a lock, pause and usage of its own.

Also stops a subscription CLI before a model call when its remaining usage is exhausted or at a configured cutoff
(settings.json `usage_cutoffs`). The worker requeues the row without counting a failed call until the window resets."""
import contextlib, hashlib, json, os, re, subprocess, threading, time
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import claude_accounts, cli_process


# Remaining-percent cutoff windows each subscription CLI has (settings.json usage_cutoffs[connect][window]).
WINDOWS = {'claude-cli': ('five', 'week'), 'codex-cli': ('five', 'week'),
           'agy-cli': ('five', 'week'), 'opencode-cli': ('five', 'week', 'month')}
WINDOW_NAMES = {'five': '5-hour', 'week': 'weekly', 'month': 'monthly'}
HELD = threading.local()
RECHECK = 300   # seconds between looks at the usage behind a hold (recheck)
CHECKED, CHECK = {}, threading.Lock()   # pause file -> when this process last looked


def clean_cutoffs(raw):
    """Validated {connect: {window: remaining %}}; 0 or empty entries are omitted. Raises ValueError on bad input."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError('usage_cutoffs must map a subscription CLI to its cutoff percentages')
    out = {}
    for connect, vals in raw.items():
        if connect not in WINDOWS:
            raise ValueError('unknown subscription CLI %r' % (connect,))
        if vals is None:
            continue
        if not isinstance(vals, dict):
            raise ValueError('%s cutoffs must map a window to a percentage' % connect)
        got = {}
        for window, value in vals.items():
            if window not in WINDOWS[connect]:
                raise ValueError('%s has no %s usage window' % (connect, window))
            if value in (None, ''):
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise ValueError('%s %s cutoff must be a whole percent' % (connect, window))
            try:
                number = int(str(value).strip()) if isinstance(value, str) else value
            except ValueError:
                raise ValueError('%s %s cutoff must be a whole percent' % (connect, window)) from None
            if isinstance(number, bool) or number != int(number) or not 0 <= number <= 99:
                raise ValueError('%s %s cutoff must be a whole percent from 0 to 99' % (connect, window))
            if number:
                got[window] = int(number)
        if got:
            out[connect] = got
    return out


def cutoffs(settings=None):
    """Saved cutoffs for every subscription CLI, with 0 for windows the user left at the default."""
    s = settings if settings is not None else config.load()
    try:
        raw = clean_cutoffs(s.get('usage_cutoffs'))
    except ValueError:
        raw = {}
    return {connect: {w: raw.get(connect, {}).get(w, 0) for w in wins} for connect, wins in WINDOWS.items()}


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
    """No automatic probe on account errors or a quota without a known reset.
    A refusal can name several reset times, such as one per usage window. Wait for the earliest: if it was the wrong
    window, the next call is refused within seconds without using quota and pauses again, where waiting for the latest
    could idle the CLI for days after only its 5-hour window ran out. `resets` keeps the others, for the record."""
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
    resets = sorted(set(resets))
    state = dict(reason='usage limit', until=resets[0] if resets else 0)
    if len(resets) > 1:
        state['resets'] = resets
    return state


def path(connect, folder=''):
    """The pause file of a CLI's sign-in, which its lock is named after. folder: an extra Claude account's config folder."""
    if connect not in ('codex-cli', 'claude-cli', 'agy-cli', 'opencode-cli'):
        raise ValueError('Unknown CLI')
    if folder and connect == 'claude-cli':
        connect += '-' + hashlib.sha256(os.path.normcase(os.path.abspath(folder)).encode()).hexdigest()[:12]
    return os.path.join(config.STATE, connect + '-pause.json')


def paused(info, test=False):
    connect = info.get('connect') or ''
    if not connect.endswith('-cli'):
        return ''
    try:
        with open(path(connect, info.get('claude_dir')), encoding='utf8') as f:
            state = json.load(f)
    except FileNotFoundError:
        return ''
    until = state['until']
    now = time.time()
    if until and until <= now or not until and test:
        return ''
    if triggers := state.get('cutoff_hold'):
        try:
            now_cut = cutoffs()[connect]
        except Exception:
            now_cut = None
        if now_cut is not None:
            active = []
            for t in triggers:
                if t.get('until') and t['until'] <= now:
                    continue   # this window has reset since the hold was recorded
                left, threshold = t.get('left'), now_cut.get(t.get('window'), 0)
                low = isinstance(left, (int, float)) and (left <= 0 or threshold and left <= threshold)
                if t.get('limited') or low:
                    active.append(t)
            if not active:
                return ''   # expired, or the cutoff was lowered or disabled: the gate re-reads quota now
            until = max((t.get('until') or 0 for t in active), default=until) or until
    action = ('until ' + time.strftime('%Y-%m-%d %H:%M', time.localtime(until)) + ' [reset %d]' % until
              if until else 'until you resolve it in the CLI and press Test in Settings')
    folder = info.get('claude_dir')
    name = '%s (%s)' % (connect, claude_accounts.label(info.get('claude_alias'), folder)) if folder else connect
    return '%s paused for all models after a %s, %s' % (name, state['reason'], action)


def usage_hold(info, now=None):
    """State to hold the CLI before a model call when a window is exhausted or at/below its cutoff, else None.
    Reads the CLI's quota (cli_agents.quota); an unreadable quota never blocks work."""
    connect = info.get('connect') or ''
    if connect not in WINDOWS:
        return None
    from lsc4fleet.matching import cli_agents
    try:
        q = cli_agents.quota(info)
    except Paused:
        raise
    except Exception:
        return None
    return hold_for(connect, q, now) if q else None


def hold_for(connect, q, now=None):
    """usage_hold for a reading already taken."""
    now = time.time() if now is None else now
    cut = cutoffs()[connect]
    limited = q.get('limited') if isinstance(q.get('limited'), dict) else {}
    hits = []
    for window in WINDOWS[connect]:
        left = q.get(window)
        if left is None:
            continue
        reset = q.get('resets' if window == 'five' else window + '_resets') or 0
        if reset and reset <= now:
            continue   # reading was from before its reset: it says nothing about now
        limit_reached = bool(limited.get(window))
        try:
            left = float(left)
        except (TypeError, ValueError):
            continue
        threshold = cut.get(window, 0)
        if not limit_reached and left > 0 and not (threshold and left <= threshold):
            continue
        if limit_reached:
            why = '%s limit reached' % WINDOW_NAMES[window]
        else:
            why = '%s usage %g%% left' % (WINDOW_NAMES[window], left)
            if threshold:
                why += ' (cutoff %d%%)' % threshold
        until = reset + 60 if reset and reset > now else now + 300
        hits.append((why, until, {'window': window, 'left': left, 'limited': limit_reached,
                                  'cutoff': threshold, 'until': until}))
    if not hits:
        return None
    return dict(reason='usage limit: ' + '; '.join(why for why, _, _ in hits),
                until=max(u for _, u, _ in hits), cutoff_hold=[t for _, _, t in hits])


def usage_held(info):
    """The usage readings a pause was made from, when one of Fleet's own made it (_quota_gate); [] after a refusal."""
    try:
        with open(path(info.get('connect') or '', info.get('claude_dir')), encoding='utf8') as f:
            return json.load(f).get('cutoff_hold') or []
    except (OSError, ValueError):
        return []


def recheck(info):
    """paused(), but a hold made from a usage reading is looked at again every few minutes, and ends early when the usage
    is back: a limit can reset ahead of its time, the plan can change, or another account can sign in. The reading must be
    newer than the hold and show every window that made it. What a CLI refused by itself stays until its time."""
    reason = paused(info)
    if not reason or not usage_held(info):
        return reason
    from lsc4fleet.matching import cli_agents
    connect, file, now = info['connect'], path(info['connect'], info.get('claude_dir')), time.time()
    with CHECK:
        if now - CHECKED.get(file, 0) < RECHECK:
            return reason
        CHECKED[file] = now
    try:
        with pinning.locked(file, secs=0):
            made, held = os.path.getmtime(file), usage_held(info)
            q = cli_agents.read_quota(info)
            if (held and q and q.get('at', now) >= made and all(q.get(t.get('window')) is not None for t in held)
                    and not hold_for(connect, q)):
                os.remove(file)
    except (OSError, ValueError, RuntimeError, TypeError, subprocess.SubprocessError):
        pass   # busy or unreadable: the hold stands
    return paused(info)


def _quota_gate(info, file):
    try:
        state = usage_hold(info)
    except Paused:
        raise
    if state:
        config.write(file, state)
        raise Paused(paused(info))


def _quota_needed(info):
    # A test can skip only the manual-recovery pause (until 0), never a known reset or cutoff.
    return bool((info.get('connect') or '') in WINDOWS)


@contextlib.contextmanager
def request(info, test=False, gate=False, secs=2000):
    """Check inside the lock so queued calls see a refusal before starting a new process.
    gate=True checks subscription usage cutoffs before any model call. secs: how long to wait for the lock."""
    connect = info.get('connect') or ''
    file = path(connect, info.get('claude_dir'))
    before = getattr(HELD, 'file', None)
    if before == file:
        yield   # already holding this sign-in's lock in this thread (usage probe inside a gate)
        return
    with pinning.locked(file, secs=secs, check=lambda: cli_process.check(info)):
        HELD.file = file
        try:
            if reason := paused(info, test):
                raise Paused(reason)
            if gate and _quota_needed(info):
                try:
                    _quota_gate(info, file)
                except Paused:
                    raise
                except RuntimeError as error:
                    state = error.state if isinstance(error, Refused) else pause_for(error)
                    if state is None:
                        raise
                    config.write(file, state)
                    raise Paused(paused(info)) from None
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
        finally:
            HELD.file = before
