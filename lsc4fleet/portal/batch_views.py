"""The fleet's batches as the pages show them: each fleet's state file, a running claim's progress, the batch
timeline, the last batches with their PR and stats, and the rows that came close to a match."""
import glob, json, os, re, time
from lsc4fleet.core import config
from lsc4fleet.portal import page_state, sessions, worker_view


def claim_progress(cmdline, created, events):
    """A running harness's way through its --rows file: {total, done, exact, running}, counting only events since the
    process started (an earlier pass over the same rows logged its own done lines). None without a readable rows file."""
    m = re.search(r'--rows\s+"?([^"\s]+)', cmdline)
    if not m:
        return None
    path = m.group(1) if os.path.isabs(m.group(1)) else os.path.join(page_state.STATE_DIR, m.group(1))  # relative to the state folder
    try:
        addrs = {l.split('\t')[1].upper() for l in open(path, encoding='utf-8') if len(l.split('\t')) >= 3}
    except OSError:
        return None
    state = {}
    for e in events:
        if e['t'] >= created and e.get('addr') in addrs and e.get('what') in ('start', 'done'):
            state[e['addr']] = 'running' if e['what'] == 'start' else 'exact' if e.get('exact') else 'done'
    # shortcut: rows harness.py skips (already in matches.csv, or a cached .exact.json) log nothing and never count as done
    n = lambda *k: sum(v in k for v in state.values())
    arg = lambda name, dflt: int((re.search(r'--%s\s+(\d+)' % name, cmdline) or [0, dflt])[1])  # harness.py's defaults
    return {'total': len(addrs), 'done': n('done', 'exact'), 'exact': n('exact'), 'running': n('running'),
            'rounds': arg('rounds', 8), 'passes': arg('passes', 1)}


def fleet_state(path=None):
    """fleet.py's state: one file per fleet process (Muse and Ergo run as two), merged. path: a file or a pattern, for tests."""
    whole = {'_activity': {}}
    for f in glob.glob(path or page_state.STATE_DIR + '/fleet-state-*.json'):
        one = json.load(open(f, encoding='utf-8'))   # OSError / ValueError: the caller's to handle
        whole.update((k, v) for k, v in one.items() if not k.startswith('_'))
        whole['_activity'].update(one.get('_activity') or {})
    return whole


def helper_activity(agent, path=None):
    """A helper's line, which the fleet it helps writes under the helper's agent name."""
    try:
        act = fleet_state(path)['_activity'].get(agent)
    except (OSError, ValueError):
        return None
    return {'activity': act[0], 'since': act[1]} if act else None


def fleet_progress(cmdline, w, path=None):
    """fleet.py's batch for the agent whose --fleet spec lists worker w: the open batch, else the last one."""
    m = next((m for m in re.finditer(r'--fleet\s+"?(\w+)=([\w,]+)', cmdline) if w in m.group(2).split(',')), None)
    try:
        whole = fleet_state(path) if m else {}
        st = whole.get(m.group(1)) if m else None
    except (OSError, ValueError):
        return None
    act = (whole.get('_activity') or {}).get(m.group(1)) if m else None
    b = st and (next((b for b in st if not b['final']), None) or st[-1])
    out = {'activity': act[0], 'since': act[1]} if act else {}
    if not b:
        return out or None
    res = {a: r for a, r in b['results'].items() if r.get('key') == w}  # this key's rows only, not the whole batch
    run = [a for a, k in b['running'].items() if k == w]
    cells = ''.join(('e' if res[a]['exact'] else 'm') if a in res else 'r' for a in sorted([*res, *run], key=lambda a: int(a, 16)))
    order = sorted((r[1] for r in b['rows']), key=lambda a: int(a, 16))
    return dict(out, total=len(b['rows']), done=len(res), exact=sum(r['exact'] for r in res.values()),
                running=len(run), mine=True, cells=cells, rowof={a: order.index(a) + 1 for a in run},
                rounds=8, passes=2, batch=b['num'])  # fleet.py runs harness.work with 8 rounds and 2 passes


def fleet_setup(s=None):
    """Per agent from settings.json: keys, jobs per key, claim size, stop time, and its harness workers (one per key)."""
    s = s or config.load()
    ws = config.workers(s)
    return {a['name']: dict(keys=len(a.get('keys') or []), jobs=worker_view.per_key(a), adaptive=a.get('adaptive') is True,
                            claim=a.get('batch'), stop_at=a.get('stop_at'),
                            workers=[w for w, i in ws.items() if i.get('agent') == a['name']]) for a in s.get('agents', [])}


def fleet_timeline(path=None, setup=None):
    """One strip per fleet agent for the batch headed to its next PR, rows in address order:
    e exact, m miss, r running, q queued. Also its setup and its pace (rows finished in the last 30 min, per hour)."""
    try:
        whole = fleet_state(path)
    except (OSError, ValueError):
        return []
    setup, now = fleet_setup() if setup is None else setup, time.time()
    out = []
    for ag, st in whole.items():
        if ag.startswith('_') or not st:
            continue
        b = next((b for b in st if not b['final']), None) or st[-1]
        if b['final'] and (not b.get('pr') or b.get('settled')):
            continue   # closed out: released with no PR (Ergo's batch 9), or settled into its PR (OpenCode's #523)
        res, run = b['results'], b['running']
        rows = sorted(b['rows'], key=lambda r: int(r[1], 16))
        cells = ''.join(('e' if res[r[1]]['exact'] else 'm') if r[1] in res else 'r' if r[1] in run else 'q' for r in rows)
        tips = [[r[1], r[2], res[r[1]].get('key') if r[1] in res else run.get(r[1]),
                 res[r[1]].get('score') if r[1] in res else None] for r in rows]  # addr, bytes, key, score
        act = (whole.get('_activity') or {}).get(ag)
        # the batch's clock, from the keys' harness events: its first row starting, and once it is final, its last row ending
        # only rows begun in this batch, at their latest start: a retried row's first try (days back) is a past batch's
        here, last = set(res) | set(run), {}
        for ev in list(sessions.EVENTS.values()):
            for e in ev:
                if e.get('what') in ('start', 'done') and e.get('addr') in here:
                    last[e['addr'], e['what']] = max(last.get((e['addr'], e['what']), 0), e['t'])
        ts = [(t, w) for (a, w), t in last.items()]
        su = setup.get(ag) or {}
        done = [e for w in su.get('workers', []) for e in list(sessions.EVENTS.get(w, [])) if e.get('what') == 'done' and now - e['t'] < 1800]
        out.append({'keys': su.get('keys'), 'jobs': su.get('jobs'), 'adaptive': su.get('adaptive'), 'claim': su.get('claim'), 'stop_at': su.get('stop_at'),
                    'pace': 2 * len(done), 'pace_exact': 2 * sum(bool(e.get('exact')) for e in done), 'agent': ag,
                    'started': min((t for t, w in ts if w == 'start'), default=None),
                    'ended': max((t for t, w in ts if w == 'done'), default=None) if b['final'] else None,
                    'batch': b['num'], 'issue': b.get('issue'), 'pr': b.get('pr'), 'final': b['final'],
                    'cells': cells, 'tips': tips, 'activity': act[0] if act else None, 'bytes': sum(r[2] for r in b['rows']),
                    'exact_bytes': sum(r[2] for r in b['rows'] if res.get(r[1], {}).get('exact'))})
    return out


def score_ratio(score):
    """'8/10' (equal words / target words) -> 0.8; None for '-', '' or anything else."""
    eq, _, total = str(score or '').partition('/')
    return int(eq) / int(total) if eq.isdigit() and total.isdigit() and int(total) else None


def batch_history(path=None, keep=10, near=10):
    """The Agents page's two history cards, per agent: `done`, its last `keep` settled batches (newest first) with their
    PR and numbers, and `near`, the current batch's misses that got closer than any earlier try of the same row
    (closest first, at most `near`). Reads the state file once; the collector runs it once a minute."""
    try:
        whole = fleet_state(path)
    except (OSError, ValueError):
        return {}
    out = {}
    for agent, batches in whole.items():
        if agent.startswith('_') or not batches:
            continue
        done = []
        for b in [b for b in batches if b.get('settled')][-keep:][::-1]:
            res = b['results']
            done.append(dict(num=b['num'], pr=b.get('pr'), rows=len(b['rows']),
                             exact=sum(1 for r in res.values() if r.get('exact')),
                             bytes=sum(r[2] for r in b['rows']),
                             exact_bytes=sum(r[2] for r in b['rows'] if res.get(r[1], {}).get('exact')),
                             released=len(b.get('released') or []), started=b.get('started')))
        current = next((b for b in reversed(batches) if not b.get('settled')), None)
        misses = []
        if current:
            before = {}   # each row's best score from the batches before this one
            for b in batches:
                if b is current:
                    break
                for a, r in b['results'].items():
                    ratio = score_ratio(r.get('score'))
                    if ratio is not None and (a not in before or ratio > score_ratio(before[a])):
                        before[a] = r['score']
            size = {r[1]: r[2] for r in current['rows']}
            for a, r in current['results'].items():
                now, was = score_ratio(r.get('score')), score_ratio(before.get(a))
                if r.get('exact') or not now or (was is not None and now <= was):
                    continue   # a match, no score yet, or no closer than an earlier try
                misses.append(dict(addr=a, bytes=size.get(a, 0), score=r['score'], before=before.get(a)))
            misses.sort(key=lambda m: (-score_ratio(m['score']), m['addr']))
        out[agent] = dict(repo=page_state.REPOS['cpp'], done=done, near=misses[:near])
    return out


def near_misses():
    """Rows any harness worker got to 85% or more without an exact match, and still unmatched on main."""
    matched = {l.split(',')[0].upper() for l in page_state.run(['gh', 'api', 'repos/%s/contents/matches.csv' % page_state.REPOS['cpp'], '-H',
                                                      'Accept: application/vnd.github.raw']).splitlines()[1:]}
    best = {}
    for w in sessions.harness_workers():
        p = '%s/%s/harness/results.tsv' % (page_state.STATE_DIR, w)
        for l in open(p, encoding='utf-8').read().splitlines() if os.path.exists(p) else []:
            c = l.split('\t')
            m = re.match(r'(\d+)/(\d+)$', c[3]) if len(c) > 3 else None
            if m and int(m[2]) and c[1].upper() not in matched:
                r = int(m[1]) / int(m[2])
                if r > best.get(c[1].upper(), (0,))[0]:
                    best[c[1].upper()] = (r, '%s/%s' % (m[1], m[2]), w, c[0])
    rows = sorted(([a, *v] for a, v in best.items() if 0.85 <= v[0] < 1), key=lambda x: -x[1])
    return rows[:15]
