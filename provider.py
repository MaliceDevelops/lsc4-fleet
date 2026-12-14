"""What some providers need beyond one plain request (an agent's settings): `stream`, replies read as they are written,
for a provider whose gateway drops a request that stays silent too long; `usd_per_hour`, a spending limit for one that
reports its account's total. harness.ask() uses both. Tests: python -I test_search.py"""
import json, os, sys, threading, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config


def read_stream(lines):
    """The whole reply from a chat completion's server-sent events, in the shape a plain one has. Raises when it breaks
    off: half a file must never be compiled. A provider that ignores `stream` sends plain JSON, which is read as such."""
    text, usage, finish, done, plain, events = [], {}, None, False, [], 0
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
    return {'choices': [{'message': {'content': ''.join(text)}, 'finish_reason': finish}], 'usage': usage}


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
