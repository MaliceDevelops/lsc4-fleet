"""/api/workers, the Agents page's live view (agents-now.js): every row of each agent's current batch, live, with what its worker is doing now,
its compiles, replies, failed calls and tokens, and how each agent's provider is answering.

It only reads what the fleet writes: state/fleet-state-*.json (which rows, who has them), each worker's harness/
events.jsonl (compiles, replies) and calls.jsonl (one line as each model call goes out, comes back or fails; it starts
with the first call after the fleet got it). server.py serves view() as /api/workers; nothing is read while no page asks.

Tests: python -I tests/worker_view_checks.py"""
import collections, ctypes, glob, json, os, re, statistics, sys, threading, time

from lsc4fleet.core import config, function_sizes
from lsc4fleet.portal import page_state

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
            rows[a]['compiles'], rows[a]['replies'] = (e.get('carried') or [0, 0])[:2]   # (a restart: its counts go on)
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
        elif what in ('cpu_preflight_result', 'sibling_probe'):   # Fleet's own compiles, with no reply
            r['compiles'] += e.get('builds') or 0
        elif what in ('compile', 'repeat', 'empty', 'format', 'banned'):   # a reply (fleet.REPLY); stall and others are no reply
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
        actor = (res or {}).get('helper') or (res or {}).get('key') or key
        mine = [x for x in ran[a] if x[1] == actor] or ran[a]
        w, r = max(mine, key=lambda x: x[0])[1:] if mine else (None, None)
        row = dict({'addr': a, 'bytes': size, 'agent': agent, 'worker': (res or {}).get('helper') or (res or {}).get('key') or w,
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


def dashboard_mode(a):
    return 'Rolling' if a.get('rolling') else 'Standard'


def view(running, state=None, settings=None, now=None):
    """The page's data. running: agent -> when its fleet process started, for those that run."""
    with LOCK:   # several open pages share one read
        if now is None and time.time() - SEEN[0] < 2:
            return SEEN[1]
        t, state, s = now or time.time(), state or config.STATE, settings or config.load()
        whole = {}
        for f in glob.glob(state + '/fleet-state-*.json'):
            try:
                one = page_state.read_json(f)
            except (OSError, ValueError):   # being replaced: the next look has it
                continue
            for k, v in one.items():
                if not k.startswith('_') and v:
                    whole[k] = v, (one.get('_activity') or {}).get(k)
        read = lambda w, name: list(LOGS.setdefault((state, w, name), Log('%s/%s/harness/%s.jsonl' % (state, w, name))).read(t))
        workers, agents, rows = config.workers(s), [], []
        for a in s['agents']:
            name = a['name']
            if a.get('helps'):
                continue
            mode = dashboard_mode(a)
            rules = function_sizes.rules(a)
            slots = (per_key(a, state) or 0) * max(len(a.get('keys') or []), 1)
            if not a.get('enabled', True) and name not in running:
                continue
            ws = [w for w, i in workers.items() if name in (i['agent'], i.get('helps'))]
            own_workers = set(ws)
            batches, activity = whole.get(name, ([], None))
            b = next((b for b in batches if not b['final']), batches[-1] if batches else {})
            current = [x for x in batches if not x.get('settled')] or batches[-1:]
            for batch in current:
                ws.extend(batch['running'].values())
                ws.extend(r['helper'] for r in batch['results'].values() if r.get('helper'))
                ws.extend(r['key'] for r in batch['results'].values() if r.get('key'))
            ws = sorted(set(ws))
            logs = {w: (read(w, 'events'), read(w, 'calls')) for w in ws}
            up = name in running
            tries = {w: fold(*l) for w, l in logs.items()}
            for batch in current:
                mine = batch_rows(name, batch, tries, running.get(name), t)
                for row in mine:
                    addr = row['addr']
                    res = batch['results'].get(addr, {})
                    progress = batch.get('route_results', {}).get(addr)
                    if progress and not res and row['state'] == 'queued':
                        row['state'] = 'handoff'
                    actor = workers.get(row.get('worker'), {}).get('agent')
                    row.update(actor=actor, path=res.get('path') or batch.get('visits', {}).get(addr, []),
                               route=batch.get('routes', {}).get(addr, {}), started=batch.get('started'),
                               pr=batch.get('pr'), pushed=addr in batch.get('pushed', []), draft=batch.get('draft', False),
                               settled=batch.get('settled', False), final=batch['final'], returned=addr in batch.get('released', []))
                rows += mine
            own_logs = [logs[w] for w in own_workers]
            agents.append(dict(
                name=name, connect=a.get('connect'), account=a.get('claude_dir', ''),
                model=a.get('api_model'), up=up, batch=b.get('num'), issue=b.get('issue'), pr=b.get('pr'),
                loop=a.get('loop') or 'rounds', suggested=function_sizes.suggested(a),
                slots=slots, mode=mode, rules=rules, pace=paces(a, state) if up else None, activity=activity if up else None,
                prRows=a.get('pr_rows') or (20 if mode == 'Rolling' else None),
                spending=spending(name, len(a.get('keys') or []), float(a.get('usd_per_hour') or 0), state, t),
                provider=provider([c for _, c in own_logs for c in c], [e for e, _ in own_logs for e in e], t)))
        out = {'bands': function_sizes.BANDS, 'repo': s.get('cpp_repo'),
               'targets': function_sizes.targets(s['agents']),
               'paused': os.path.exists(state + '/regular.pause'), 'draining': os.path.exists(state + '/fleet.stop'),
               'now': t, 'agents': agents, 'rows': rows, 'machine': machine(), 'span': SPAN}
        if now is None:
            SEEN[:] = [time.time(), out]
        return out

