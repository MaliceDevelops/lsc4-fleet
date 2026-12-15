"""The Workers page (workers.html): every row of each agent's current batch, live, with what its worker is doing now,
its compiles, replies, failed calls and tokens, and how each agent's provider is answering.

It only reads what the fleet writes: state/fleet-state-*.json (which rows, who has them), each worker's harness/
events.jsonl (compiles, replies) and calls.jsonl (one line as each model call goes out, comes back or fails; it starts
with the first call after the fleet got it). server.py serves view() as /api/workers; nothing is read while no page asks.

Tests: python -I portal/workers.py"""
import collections, ctypes, glob, json, os, re, statistics, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import config  # noqa: E402

SPAN = 300      # seconds the provider line looks back
QUIET = 1200    # a running row whose worker logged nothing for this long
KEPT = 2 * 86400   # events and calls older than this are forgotten: no batch's rows take that long


class Log:
    """A .jsonl file's entries since KEPT, read on from where the last look ended; a half-written last line waits."""
    def __init__(g, path):
        g.path, g.pos, g.got = path, 0, collections.deque()

    def read(g, now):
        try:
            with open(g.path, 'rb') as f:
                if os.fstat(f.fileno()).st_size < g.pos:   # the file was replaced
                    g.pos = 0
                    g.got.clear()
                f.seek(g.pos)
                data = f.read()
        except OSError:
            return g.got
        data = data[:data.rfind(b'\n') + 1]
        g.pos += len(data)
        for l in data.splitlines():
            try:
                e = json.loads(l)
                if e['t'] >= now - KEPT:
                    g.got.append(e)
            except (ValueError, KeyError, TypeError):
                pass
        while g.got and g.got[0]['t'] < now - KEPT:
            g.got.popleft()
        return g.got


def new_row(t):
    return dict(start=t, last=t, best=None, ratio=-1, compiles=0, replies=0, empty=0, tok=[0, 0], failed=None, why='',
                restarts=0, phase='', since=t, error=False, ended=False)


def fold(events, calls):
    """addr -> its latest try on one worker. Events and calls are put in one order by time; a 'start' begins a new try."""
    rows = {}
    for e in sorted([*events, *calls], key=lambda e: e['t']):
        a, what = e.get('addr'), e.get('what')
        if what == 'start':
            rows[a] = new_row(e['t'])
            rows[a]['compiles'], rows[a]['replies'] = (e.get('carried') or [0, 0])[:2]   # (a restart goes on from its counts)
        r = rows.get(a)
        if r is None:
            continue   # its start is older than what was read
        r['last'] = e['t']
        if what in ('ask', 'reply', 'failed', 'hold', 'line'):   # calls.jsonl
            if what != r['phase']:
                r['since'] = e['t']
            r['phase'], r['failed'] = what, (r['failed'] or 0) + (what == 'failed')   # None: its worker keeps no call log yet
            if what == 'failed':
                r['why'] = str(e.get('why') or '')[:200]
            continue
        if e.get('best', -1) > r['ratio'] and e.get('tot'):
            r['ratio'], r['best'] = e['best'], [e.get('eq', 0), e['tot']]
        r['tok'] = e.get('tok') or r['tok']
        if what == 'error':
            r['error'] = True
        elif what == 'done':
            r.update(ended=True, compiles=e.get('runs') or r['compiles'], replies=e.get('replies') or r['replies'],
                     restarts=e.get('restarts', r['restarts']), listings=e.get('listings'), local=e.get('local_runs'))
        elif what != 'start':   # a reply: compile, repeat, empty, format, banned
            r['replies'] += 1
            r['compiles'] += e.get('builds', what == 'compile')
            r['empty'] += what == 'empty'
            if e.get('loop') == 'search':
                r['restarts'] = max(r['restarts'], (e.get('pass_no') or 1) - 1)
            r['phase'], r['since'] = '', e['t']
    return rows


def batch_rows(agent, b, tries, born, now):
    """The batch's rows for the page. tries: worker -> fold()'s rows; born: when the agent's fleet process started, None when
    it doesn't run. The fleet saves its state only as a row ends, so which rows run comes from the workers' own logs."""
    out, ran = [], collections.defaultdict(list)
    for w, rows in tries.items():
        for a, r in rows.items():
            ran[a].append((r['start'], w, r))
    for _, a, size, *_ in b['rows']:
        res, key = b['results'].get(a), b['running'].get(a)
        mine = [x for x in ran[a] if res and x[1] == res.get('key')] or ran[a]
        w, r = max(mine, key=lambda x: x[0])[1:] if mine else (None, None)
        row = dict({'addr': a, 'bytes': size, 'agent': agent, 'worker': (res or {}).get('key') or w,
                    'issue': b.get('issue'), 'batch': b['num']}, **(r or {}))
        if res:
            eq, tot = (res.get('score') or '0/0').split('/')
            row.update(state='exact' if res['exact'] else 'missed', compiles=res.get('runs', 0), tok=res.get('tokens') or row.get('tok'),
                       replies=res.get('replies') or row.get('replies'), best=[int(eq), int(tot)], secs=res.get('secs'), phase='')
        elif born is None and key:
            row.update(state='stopped', worker=key)
        elif born is not None and r and r['ended']:
            row = dict({k: row[k] for k in ('addr', 'bytes', 'agent', 'issue', 'batch')}, worker=None,   # its try in an earlier batch is over
                       state='released' if a in b.get('released', []) else 'queued')
        elif born is not None and r and r['start'] >= born and not r['error']:
            row['state'] = 'running'
            if now - r['last'] > QUIET:
                row['phase'] = 'quiet'
        else:
            row['state'] = 'error' if r and r['error'] else 'released' if a in b.get('released', []) else 'queued'
        out.append(row)
    return out


def provider(calls, events, now):
    """How one agent's model answered in the last SPAN seconds. Calls are only known since calls.jsonl began."""
    calls = [c for c in calls if c['t'] >= now - SPAN]
    back = [c for c in calls if c['what'] == 'reply']
    codes = collections.Counter(c.get('code') or 'no answer' for c in calls if c['what'] == 'failed')
    said = [e for e in events if e['t'] >= now - SPAN and e['what'] in ('compile', 'repeat', 'empty', 'format', 'banned')]
    return dict(replies=len(said), rpm=round(len(said) * 60 / SPAN, 1), empty=sum(e['what'] == 'empty' for e in said), codes=dict(codes),
                compiles=sum(e.get('builds', e['what'] == 'compile') for e in said),
                out_tpm=round(sum(c.get('tok', [0, 0])[1] for c in back) * 60 / SPAN) if back else None,
                median=round(statistics.median(c['secs'] for c in back)) if back else None, known=bool(calls))


def spending(agent, keys, limit, state, now):
    """What its account spent in the last hour, from what provider.Meter last read; None when the agent has no limit."""
    if not limit:
        return None
    usd, at = 0, None
    for n in range(1, keys + 1):
        try:
            with open('%s/%s/spending%d.json' % (state, agent, n), encoding='utf-8') as f:
                read = json.load(f)
            before = [u for t, u in read if t <= now - 3600][-1:] or [read[0][1]]
            usd, at = usd + read[-1][1] - before[0], max(at or 0, read[-1][0])
        except (OSError, ValueError, IndexError, TypeError):
            pass
    return {'usd': round(usd, 2), 'limit': limit * max(keys, 1), 'at': at}


def paces(a, state=None):
    """What provider.Pace last wrote for each key of an adaptive agent; None for one with a fixed number of rows."""
    if a.get('adaptive') is not True:
        return None
    out = []
    for n in range(1, max(len(a.get('keys') or []), 1) + 1):
        try:
            with open('%s/%s/pace%d.json' % (state or config.STATE, a['name'], n), encoding='utf-8') as f:
                out.append({k: v for k, v in json.load(f).items() if k in ('limit', 'rows', 'running', 'waiting', 'note')})
        except (OSError, ValueError, AttributeError):   # nothing yet, or being replaced
            pass
    return out


def per_key(a, state=None):
    """Rows each key works on at once, as far as settings.json and Pace say."""
    p = paces(a, state)
    return round(sum(x.get('rows', 0) for x in p) / len(p)) if p else a.get('jobs')


LAST_CPU = []


def machine():
    """This PC's CPU in percent since the last call, and its free memory in GB; None where Windows can't say."""
    try:
        t = [ctypes.c_ulonglong() for _ in range(3)]   # idle, kernel (idle included), user
        ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(x) for x in t))
        now, was = [x.value for x in t], LAST_CPU[:]
        LAST_CPU[:] = now
        busy = None
        if was and (total := now[1] - was[1] + now[2] - was[2]) > 0:
            busy = round(100 * (1 - (now[0] - was[0]) / total))

        class Memory(ctypes.Structure):
            _fields_ = [('size', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [(k, ctypes.c_ulonglong) for k in (
                'total', 'free', 'page', 'page_free', 'virtual', 'virtual_free', 'extended')]
        m = Memory(size=ctypes.sizeof(Memory))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return {'cpu': busy, 'free': round(m.free / 2**30, 1), 'total': round(m.total / 2**30)}
    except (AttributeError, OSError):
        return None


LOGS, LOCK, SEEN = {}, threading.Lock(), [0, None]


def view(running, state=None, settings=None, now=None):
    """The page's data. running: agent -> when its fleet process started, for those that run."""
    with LOCK:   # several open pages share one read
        if now is None and time.time() - SEEN[0] < 2:
            return SEEN[1]
        t, state, s = now or time.time(), state or config.STATE, settings or config.load()
        whole = {}
        for f in glob.glob(state + '/fleet-state-*.json'):
            try:
                with open(f, encoding='utf-8') as fh:
                    one = json.load(fh)
            except (OSError, ValueError):   # being replaced: the next look has it
                continue
            for k, v in one.items():
                if not k.startswith('_') and v:
                    whole[k] = v, (one.get('_activity') or {}).get(k)
        read = lambda w, name: list(LOGS.setdefault((state, w, name), Log('%s/%s/harness/%s.jsonl' % (state, w, name))).read(t))
        workers, agents, rows = config.workers(s), [], []
        for a in s['agents']:
            name = a['name']
            ws = [w for w, i in workers.items() if name in (i['agent'], i.get('helps'))]
            if name not in whole:
                if name in running:
                    agents.append(dict(name=name, model=a.get('api_model'), up=True, activity=None))
                continue
            batches, activity = whole[name]
            b = next((b for b in batches if not b['final']), batches[-1])
            ws = sorted({*ws, *(v for v in b['running'].values()), *(r['key'] for r in b['results'].values() if r.get('key'))})
            logs = {w: (read(w, 'events'), read(w, 'calls')) for w in ws}
            up = name in running
            mine = batch_rows(name, b, {w: fold(*l) for w, l in logs.items()}, running.get(name), t)
            rows += mine
            agents.append(dict(
                name=name, model=a.get('api_model'), up=up, batch=b['num'], issue=b.get('issue'), pr=b.get('pr'), loop=a.get('loop') or 'rounds',
                slots=(per_key(a, state) or 0) * max(len(a.get('keys') or []), 1), pace=paces(a, state) if up else None, activity=activity if up else None,
                spending=spending(name, len(a.get('keys') or []), float(a.get('usd_per_hour') or 0), state, t),
                provider=provider([c for _, c in logs.values() for c in c], [e for e, _ in logs.values() for e in e], t)))
        out = {'now': t, 'agents': agents, 'rows': rows, 'machine': machine(), 'span': SPAN}
        if now is None:
            SEEN[:] = [time.time(), out]
        return out


def selftest():
    import tempfile
    ev = lambda t, a, what, **k: dict({'t': t, 'addr': a, 'what': what, 'best': -1.0, 'tok': [0, 0]}, **k)
    t = 1e9
    events = [ev(t - 900, 'A', 'start'), ev(t - 800, 'A', 'error'),                     # an earlier try, forgotten
              ev(t - 400, 'A', 'start', best=.5, eq=3, tot=9), ev(t - 350, 'A', 'compile', builds=3, best=.8, eq=7, tot=9, tok=[10, 5], loop='search', pass_no=2),
              ev(t - 100, 'A', 'compile', builds=1, best=.8, eq=2, tot=9, tok=[20, 9]), ev(t - 90, 'A', 'empty', best=.8, tok=[30, 9]),
              ev(t - 50, 'B', 'start'), ev(t - 40, 'B', 'error'), ev(t - 60, 'C', 'start'), ev(t - 5000, 'F', 'start'), ev(t - 6000, 'G', 'start')]
    calls = [ev(t - 80, 'A', 'ask'), ev(t - 70, 'A', 'failed', code=502, why='502 Bad Gateway'), ev(t - 30, 'A', 'ask'),
             ev(t - 55, 'C', 'ask'), ev(t - 20, 'C', 'reply', secs=35, tok=[100, 500])]
    r = fold(events, calls)
    a = r['A']
    assert (a['compiles'], a['replies'], a['empty'], a['failed'], a['restarts'], a['best'], a['tok']) == (4, 3, 1, 1, 1, [7, 9], [30, 9]), a
    assert a['phase'] == 'ask' and a['since'] == t - 30 and a['start'] == t - 400 and r['C']['phase'] == 'reply' and r['B']['error'] and r['B']['failed'] is None
    on = fold([ev(t - 50, 'H', 'start', carried=[57, 12]), ev(t - 40, 'H', 'compile', builds=2)], [])['H']   # a restart: its counts go on
    assert (on['compiles'], on['replies']) == (59, 13), on
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(d + '/x')
        a = {'name': 'x', 'jobs': 10, 'adaptive': True, 'keys': ['x_1', 'x_2']}
        assert paces(a, d) == [] and per_key(a, d) == 10   # nothing known before its first call
        with open(d + '/x/pace1.json', 'w') as f:
            json.dump(dict(at=t, limit=12, rows=15, running=11, waiting=2, note='it kept up', last={}), f)
        assert paces(a, d) == [dict(limit=12, rows=15, running=11, waiting=2, note='it kept up')] and per_key(a, d) == 15
        assert paces(dict(a, adaptive=False), d) is None and per_key(dict(a, adaptive=False), d) == 10
    b = {'num': 2, 'issue': '1', 'final': False, 'pr': None, 'rows': [['-', x, 64, ''] for x in 'ABCDEFG'], 'released': [],
         'running': {'A': 'x', 'F': 'x', 'G': 'x'}, 'queue': ['B', 'C', 'E'],   # saved before C began; G ran before a restart
         'results': {'D': {'exact': True, 'score': '9/9', 'runs': 4, 'replies': 2, 'tokens': [7, 8], 'secs': 60, 'key': 'x'}}}
    got = {x['addr']: x for x in batch_rows('x', b, {'x': r}, t - 5500, t)}
    assert {k: v['state'] for k, v in got.items()} == dict(A='running', B='error', C='running', D='exact', E='queued', F='running', G='queued')
    assert got['F']['phase'] == 'quiet' and got['D']['best'] == [9, 9] and got['D']['secs'] == 60 and got['E']['worker'] is None
    assert {x['state'] for x in batch_rows('x', b, {'x': r}, None, t) if x['addr'] in 'AFG'} == {'stopped'}
    again = fold([ev(t - 5000, 'E', 'start'), ev(t - 4900, 'E', 'compile', builds=4, best=.9, eq=9, tot=10), ev(t - 4800, 'E', 'done', runs=200)], [])
    e = next(x for x in batch_rows('x', b, {'x': again}, t - 5500, t) if x['addr'] == 'E')
    assert e['state'] == 'queued' and e.get('phase') is None and e['worker'] is None   # missed in an earlier batch, claimed again: waiting, not quiet
    p = provider(calls, events, t)
    assert (p['replies'], p['empty'], p['codes'], p['median'], p['out_tpm'], p['compiles']) == (2, 1, {502: 1}, 35, 100, 1), p
    assert provider([], [], t)['median'] is None
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(d + '/x/harness')
        with open(d + '/x/harness/events.jsonl', 'w', encoding='utf-8') as f:
            f.write(''.join(json.dumps(e) + '\n' for e in events) + '{"t": 1')   # a line still being written
        config.write(d + '/fleet-state-x.json', {'x': [b], '_activity': {'x': ['busy', t]}})
        config.write(d + '/x/spending1.json', [[t - 4000, 10], [t - 3700, 11], [t - 100, 14.5]])
        s = {'agents': [{'name': 'x', 'connect': 'direct', 'api_model': 'm', 'jobs': 4, 'keys': ['x_1'], 'usd_per_hour': 13}]}
        v = view({'x': t - 5500}, d, s, t)
        assert len(v['rows']) == 7 and v['agents'][0]['spending'] == {'usd': 3.5, 'limit': 13, 'at': t - 100} and v['agents'][0]['slots'] == 4
        with open(d + '/x/harness/events.jsonl', 'a', encoding='utf-8') as f:
            f.write('}\n' + json.dumps(ev(t - 10, 'E', 'start')) + '\n')
        assert next(x for x in view({'x': 0}, d, s, t)['rows'] if x['addr'] == 'E')['start'] == t - 10   # only the new lines were read
        assert 'x_1' not in json.dumps(v)
    print('selftest ok')


if __name__ == '__main__':
    selftest()
