"""What some providers need beyond one plain request (an agent's settings): `stream`, replies read as they are written,
for a provider whose gateway drops a request that stays silent too long; `usd_per_hour`, a spending limit for one that
reports its account's total; `adaptive`, as many calls at once as the provider turns into more output, instead of a fixed
number of rows. model_calls.ask() uses all three. Tests: python -I tests/test_search.py"""
import collections, contextlib, json, os, statistics, sys, threading, time, urllib.error, urllib.request
from lsc4fleet.core import config


def read_stream(lines):
    """The whole reply from a chat completion's server-sent events, in the shape a plain one has. Raises when it breaks
    off: half a file must never be compiled. A provider that ignores `stream` sends plain JSON, which is read as such."""
    text, usage, finish, done, plain, events, model = [], {}, None, False, [], 0, None
    for raw in lines:
        line = raw.decode('utf-8', 'replace').rstrip('\r\n')
        if not line.startswith('data:'):
            plain.append(line)
            continue
        events += 1
        data = line[5:].strip()
        if data == '[DONE]':
            done = True
            break
        e = json.loads(data)
        if e.get('error'):
            raise RuntimeError('the reply broke off: %s' % str(e['error'])[:200])
        if isinstance(e.get('model'), str):
            model = e['model']
        for k, v in (e.get('usage') or {}).items():
            usage[k] = v if v is not None else usage.get(k)
        for c in e.get('choices') or []:
            if not c.get('index'):
                text.append((c.get('delta') or {}).get('content') or '')   # its reasoning comes apart, and isn't needed
                finish = c.get('finish_reason') or finish
    if not events:
        return json.loads('\n'.join(plain))
    if not done or not finish:
        raise RuntimeError('the reply broke off after %d events' % events)
    out = {'choices': [{'message': {'content': ''.join(text)}, 'finish_reason': finish}], 'usage': usage}
    if model is not None:
        out['model'] = model
    return out


class Meter:
    """An account's spending over the last hour, from the running total its provider reports. The whole account counts,
    whoever else uses it. What was read is kept in state/, so a restart doesn't start a new hour."""
    EVERY, HOUR = 30, 3600

    def __init__(m, path, total, clock=time.time):
        m.path, m.total, m.clock, m.lock, m.failed = path, total, clock, threading.Lock(), float('-inf')
        try:
            with open(path, encoding='utf-8') as f:
                m.read = [tuple(x) for x in json.load(f)]
        except (OSError, ValueError, TypeError):
            m.read = []   # (when, total)

    def spent(m):
        """Dollars in the last hour, or None when the provider doesn't say."""
        with m.lock:
            now = m.clock()
            if not m.read or now - m.read[-1][0] >= m.EVERY:
                if now - m.failed < m.EVERY:
                    return None
                try:
                    usd = float(m.total())
                except urllib.error.HTTPError as e:
                    if e.code in (401, 403):   # waiting won't help
                        raise RuntimeError('model call failed: %d, the provider refused the key' % e.code) from None
                    m.failed = now
                    return None
                except Exception:   # offline, another format
                    m.failed = now
                    return None
                if m.read and usd < m.read[-1][1]:   # the total was reset
                    m.read = []
                m.read.append((now, usd))
                while len(m.read) > 1 and m.read[1][0] <= now - m.HOUR:   # the last one before the hour stays, to count from
                    m.read.pop(0)
                config.write(m.path, m.read)
            return m.read[-1][1] - m.read[0][1]


METERS, METERS_LOCK = {}, threading.Lock()


def wait_for_budget(b, say=print, sleep=time.sleep):
    """Hold a call while its account's last hour cost `usd_per_hour` or more, or the provider won't say what it cost.
    Calls already running finish, so an hour can end a little above the limit."""
    limit, url = float(b.get('usd_per_hour') or 0), b.get('usage_url')
    if not limit or not url:
        return

    def total():
        req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + b['key']})
        return json.load(urllib.request.urlopen(req, timeout=15))['usd']
    with METERS_LOCK:
        m = METERS.setdefault((url, b['key']), Meter('%s/%s/spending%s.json' % (config.STATE, b['agent'], b.get('n', 1)), total))
        os.makedirs(os.path.dirname(m.path), exist_ok=True)
    said = False
    while (usd := m.spent()) is None or usd >= limit:
        if not said:
            said = True
            say('%s %s: waiting, %s' % (time.strftime('%H:%M:%S'), b['agent'], 'the provider does not say what was spent' if usd is None
                                        else 'the account spent $%.2f in the last hour (limit $%g)' % (usd, limit)), flush=True)
        sleep(m.EVERY)


class Pace:
    """How many calls one key has running at once, set by what comes back. Calls wait here in line. Every WINDOW seconds (up
    to three of them while replies are few) in which the limit was used in full and nearly every call succeeded it rises by
    one; it goes back when more calls bring no more output, and at once after a 429. What it learned is kept in state/, so a
    restart goes on from there."""
    START, LOW, MOST, WINDOW = 10, 3, 40, 300
    HOLD, WALL = 900, 1800   # seconds it stays put after more calls didn't help, and under a limit a 429 showed
    OLD = 12 * 3600          # a limit learned longer ago than this says little about the provider now

    def __init__(m, path, clock=time.monotonic):
        m.path, m.clock, m.cv = path, clock, threading.Condition()
        m.limit, m.note = m.START, 'starting'
        try:
            with open(path, encoding='utf-8') as f:
                was = json.load(f)
            if 0 <= time.time() - was['at'] < m.OLD:
                m.limit, m.note = min(m.MOST, max(m.LOW, int(was['limit']))), 'as before the restart'
        except (OSError, ValueError, TypeError, KeyError):
            pass
        m.waiting, m.active, m.peak = collections.deque(), 0, 0
        m.events = []            # this window's calls: (ok, status, seconds, tokens out)
        m.since, m.next, m.spacing = clock(), 0, 3
        m.rest = m.hold = m.walled = 0   # until when: no call starts, no rise, no rise above m.wall
        m.wall, m.refused, m.burst, m.before, m.weak = m.MOST, float('-inf'), 0, None, False
        m.seen = collections.deque(maxlen=12)   # (limit, tokens out a minute) of the last full windows
        m.last, m.saved = {}, float('-inf')

    def rows(m):
        """How many rows to work on: some compile while others wait for a reply, so a few more than the calls."""
        return m.limit + max(2, m.limit // 4)

    @contextlib.contextmanager
    def call(m, wait=lambda: None):
        """Around one request. Yields a dict to fill in: ok, status, tokens, retry_after; left empty, the call doesn't count.
        wait() is called once if the request has to wait in line."""
        me, said = object(), False
        with m.cv:
            m.waiting.append(me)
            try:
                while not (m.waiting[0] is me and m.active < m.limit and m.clock() >= max(m.next, m.rest)):
                    if not said:
                        said = True
                        wait()
                    m.adjust()
                    m.cv.wait(1)
                t0 = m.clock()
                m.next, m.active = t0 + m.spacing, m.active + 1
                m.peak = max(m.peak, m.active)
            finally:
                m.waiting.remove(me)
                m.cv.notify_all()
        out = {}
        try:
            yield out
        finally:
            with m.cv:
                if out:
                    m.record(m.clock() - t0, **out)
                m.active -= 1
                m.adjust()
                m.cv.notify_all()
            m.save()

    def record(m, secs, ok=False, status=0, tokens=0, retry_after=0):
        now = m.clock()
        m.events.append((ok, status, secs, tokens))
        if ok:
            m.burst = 0
            return
        m.burst += 1
        if status == 429:
            if now >= m.refused + m.WINDOW:   # several at once are one refusal, not several cuts
                if m.limit == m.wall + 1:     # it was tried again, and is still the limit: only that one goes, for longer
                    cut, m.walled = m.wall, now + 4 * m.WALL
                else:   # all of them running: one fewer is what it takes. Few running: someone else uses the account too
                    cut = max(min(m.LOW, m.limit), int(m.limit * .8))
                    m.wall, m.walled = max(cut, min(m.limit, m.active) - 1), now + m.WALL
                    m.spacing = min(15, m.spacing * 2)
                m.limit, m.refused = cut, now
                m.forget()
                m.note = 'the provider refused more calls (429)'
            m.rest = max(m.rest, now + max(retry_after, 60))
        else:
            m.rest = max(m.rest, now + retry_after)
            if m.burst >= 4:
                m.rest = max(m.rest, now + min(180, 30 * (m.burst // 4)))
                m.note = 'several calls in a row failed'

    def forget(m):
        m.before, m.weak = None, False

    def gain(m):
        """How output followed the limit in the last hour's full windows: 1 when both grew alike, 0 when only the limit did.
        One window says little (a reply takes 1 to 15 minutes), so it's the slope through all of them."""
        n = len(m.seen)
        if n < 6 or max(m.seen)[0] - min(m.seen)[0] < 3:
            return 1.0
        x, y = (sum(v[i] for v in m.seen) / n for i in (0, 1))
        return sum((a - x) * (b - y) for a, b in m.seen) / sum((a - x) ** 2 for a, _ in m.seen) * x / max(y, 1)

    def adjust(m):
        """Once a window: the next limit. Called with the lock held."""
        now = m.clock()
        secs = now - m.since
        if secs < m.WINDOW:
            return
        good, was = [e for e in m.events if e[0]], m.limit
        bad, s = len(m.events) - len(good), dict(
            replies=len(good), failed=len(m.events) - len(good), rpm=round(len(good) * 60 / secs, 2),
            out_tpm=round(sum(e[3] for e in good) * 60 / secs), median=round(statistics.median(e[2] for e in good)) if good else None)
        full, limited = m.peak >= was and secs < 4 * m.WINDOW, any(e[1] == 429 for e in m.events)
        if full and not limited and now >= m.rest and was >= m.START and len(good) < min(8, was) and not (
                len(m.events) >= 6 and bad * 4 >= len(m.events)) and secs < 3 * m.WINDOW:
            return   # long replies: the window goes on until there are enough of them, else it would never judge
        top = min(m.MOST, m.wall if now < m.walled else m.MOST)
        if full and len(good) >= min(8, was) and bad * 10 <= len(m.events):
            m.seen.append((was, s['out_tpm']))
        why = 'not enough calls to judge by'
        if limited or now < m.rest:
            why = 'resting after a refusal' if limited else 'resting after failed calls'
        elif full and was < min(m.START, top) and good:   # a 502 is no limit: back to where it starts
            m.limit += 1
            why = 'coming back up'
            m.forget()
        elif now < m.hold:
            why = 'more calls brought no more output a while ago'
        elif len(m.events) >= 6 and bad * 4 >= len(m.events):
            m.limit = max(min(was, m.START), was - 2)
            why = 'a quarter of the calls failed'
            m.forget()
        elif full and len(good) >= min(8, was) and bad * 10 <= len(m.events):
            b = m.before
            if b and was > b['limit'] and s['out_tpm'] < b['out_tpm'] * .9 and (
                    s['rpm'] < b['rpm'] * .9 or s['median'] > b['median'] * 1.35):
                why = 'less output than with fewer calls'
                if m.weak:   # twice running
                    m.limit, m.hold = max(min(was, m.START), was - 1), now + m.HOLD
                    m.forget()
                m.weak = bool(m.before)
            else:
                if was > m.START and m.gain() < .4:
                    m.limit, m.hold = max(m.START, was - 3), now + m.HOLD
                    why = 'the last calls added brought no more output'
                    m.forget()
                else:
                    m.before, m.weak = dict(s, limit=was), False
                    m.limit = min(max(top, was), was + 1)
                    m.spacing = max(2, m.spacing - 1)
                    why = 'it kept up' if m.limit > was else 'as many as a 429 allowed' if top < m.MOST else 'as many as the fleet runs'
        m.note, m.last = why, dict(s, limit=was, secs=round(secs))
        m.since, m.peak, m.events, m.saved = now, m.active, [], float('-inf')

    def save(m, every=5):
        """For the Agents page's live view and the next start."""
        with m.cv:
            if m.clock() - m.saved < every:
                return
            m.saved = m.clock()
            o = dict(at=time.time(), limit=m.limit, rows=m.rows(), running=m.active, waiting=len(m.waiting), note=m.note, last=m.last)
        try:
            config.write(m.path, o)
        except OSError:   # the disk is full, say: the calls go on
            pass


PACES, PACES_LOCK = {}, threading.Lock()


def pace_file(b):
    return '%s/%s/pace%d.json' % (config.STATE, b['agent'], b.get('n', 1))


def pace(b):
    """The Pace of a worker's key when its agent is `adaptive`, else None: its `jobs` say how many rows run."""
    if not b or not b.get('adaptive'):
        return None
    with PACES_LOCK:
        path = pace_file(b)
        if path not in PACES:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            PACES[path] = Pace(path)
        return PACES[path]
