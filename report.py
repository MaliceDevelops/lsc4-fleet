"""Sends your fleet board to the LSC4 map's sign-in mailbox, so the live map shows it to you, and only you, once you
sign in with GitHub there; and runs the commands you send from that board's buttons.

On for a new install; an older settings.json without "report_to_map" keeps it off. Then the portal (portal/server.py) calls tick() every 10 s while it
runs: it posts the board every 30 s and, while your board is open on the map, asks for commands in between.
`python -I report.py` posts once now, flag or not, and prints the mailbox's answer (it runs no commands).

What goes: the portal's own /api/state without the team feed: agent cards, batch timeline, PR slots, usage bars,
PR merge/close alerts (Activity), closest misses and the code size of your merged C++ (the You card); and from
/api/settings each agent's name, connection, on/off, jobs, batch size and model, which agents run, and whether
state/fleet.stop is there. Never a key: those stay on this PC. The map works out Team progress and the rest of the You
card from its own public feed.json. Local file paths are blanked and it all goes through config.scrub first. Your gh
token goes only in the Authorization header, to prove which GitHub account the board belongs to; the mailbox keeps a
hash of it, never the token.

Commands: only the ones in ARGS, checked here again, and each runs only through this portal's own API (the same calls
its pages make): start, stop, drain (state/fleet.stop: finish the batches in hand, claim no more), alerts (two test
alerts), restart one agent, set one agent's on/off, jobs, batch or model. The mailbox drops one nobody picked up in
2 minutes. With a file state/map.dryrun there, start and restart only say what they would do (for testing).
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
import config  # noqa: E402

URL = 'https://lsc4-signin.billy-60b.workers.dev'
KEEP = ('me', 'at', 'err', 'now', 'agents', 'fleet', 'usage', 'prs', 'alerts', 'near', 'mycpp', 'setup')
MAX = 65536   # the mailbox's cap
DROP = {'cwd'}   # a Codex thread's working folder
PATH = re.compile(r'(?<![\w/.:])(?:[A-Za-z]:[\\/]|\\\\|/(?:Users|home|mnt|tmp|[A-Za-z])/)[^\s"\'<>|]*')


def clean(v):
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items() if k not in DROP}
    if isinstance(v, list):
        return [clean(x) for x in v]
    return PATH.sub('[path]', v) if isinstance(v, str) else v


def payload(state, setup=None):
    s = {k: state.get(k) for k in KEEP}
    s['setup'] = setup
    for R in (s.get('prs') or {}).values():   # open PRs and the 14 newest others: what the portal itself shows
        done = sorted((p for p in R['prs'] if p['state'] != 'OPEN'), key=lambda p: p.get('mergedAt') or p.get('closedAt') or '', reverse=True)
        R['prs'] = [p for p in R['prs'] if p['state'] == 'OPEN'] + done[:14]
    for a in s.get('agents') or []:   # 6 Muse keys x 24 jobs came to 88 KB, past MAX: every row stays, with its last 3 compiles
        for k in ('active', 'recent'):
            if a.get(k):
                a[k] = [dict(r, compiles=(r.get('compiles') or [])[-3:]) for r in a[k]]
    return config.scrub(json.dumps(clean(s), separators=(',', ':'), default=str))


def portal(path, body=None):
    """This PC's portal API, as its own pages call it."""
    req = urllib.request.Request('http://127.0.0.1:%d%s' % (int(config.load()['portal_port']), path), headers={'X-Portal': '1',
                                 'Content-Type': 'application/json'}, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(json.loads(e.read() or b'{}').get('error') or 'the portal said %s' % e.code) from None


def setup():
    """The settings the board may show: never a key or a path."""
    v = portal('/api/settings')
    return {'agents': [{'name': a['name'], 'connect': a.get('connect'), 'helps': a.get('helps'), 'enabled': a.get('enabled', True),
                        'jobs': a.get('jobs', 2), 'batch': a.get('batch', 100), 'model': a.get(MODEL_KEY(a), '')}
                       for a in v['settings']['agents']],
            'running': v.get('running') or [], 'draining': os.path.exists(config.STATE + '/fleet.stop')}


MODEL_KEY = lambda a: 'litellm_model' if a.get('connect') == 'litellm' else 'api_model'   # the settings page's model box
TOKEN = [0.0, '']


def call(path, body=None):
    """The mailbox, with this PC's gh token (read again every 10 minutes, or after the mailbox turns it down)."""
    if time.time() - TOKEN[0] > 600 or not TOKEN[1]:
        TOKEN[:] = [time.time(), subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True, creationflags=config.NOWIN).stdout.strip()]
    if not TOKEN[1]:
        raise RuntimeError('gh is not signed in: run  gh auth login')
    req = urllib.request.Request(URL + path, data=None if body is None else body.encode(), method='GET' if body is None else 'POST',
                                 headers={'Authorization': 'Bearer ' + TOKEN[1], 'Content-Type': 'application/json', 'User-Agent': 'lsc4-fleet'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            TOKEN[0] = 0
        raise RuntimeError('the mailbox said %s: %s' % (e.code, e.read()[:200].decode(errors='replace'))) from None


def post(body):
    return call('/report', body)


AGENT = re.compile(r'^[a-z][a-z0-9]{0,15}$')
MODEL = re.compile(r'^[\w.:/@-]{0,100}$')
ARGS = {'start': set(), 'stop': set(), 'drain': set(), 'alerts': set(), 'restart': {'agent'}, 'set': {'agent', 'enabled', 'jobs', 'batch', 'model'}}


def check(cmd, a):
    """A command from the board as the mailbox let it in; anything else raises."""
    if cmd not in ARGS or not isinstance(a, dict) or set(a) - ARGS[cmd]:
        raise ValueError('not a command this PC runs')
    if 'agent' in ARGS[cmd] and not AGENT.match(str(a.get('agent', ''))):
        raise ValueError('no agent named')
    if 'enabled' in a and not isinstance(a['enabled'], bool) or 'model' in a and not (isinstance(a['model'], str) and MODEL.match(a['model'])):
        raise ValueError('bad value')
    for k, hi in (('jobs', 16), ('batch', 500)):
        if k in a and not (type(a[k]) is int and 1 <= a[k] <= hi):
            raise ValueError('%s takes 1 to %d' % (k, hi))
    return a


def run(cmd, a):
    """One command from the board, only through this portal's own API (the calls its settings page makes)."""
    a = check(cmd, a)
    dry = os.path.exists(config.STATE + '/map.dryrun')
    v = portal('/api/settings')
    if 'agent' in a and a['agent'] not in [x['name'] for x in v['settings']['agents']]:   # the portal's restart of a name it lacks starts every fleet
        raise ValueError('no agent named %s on this PC' % a['agent'])
    if cmd == 'start':
        return 'dry run (state/map.dryrun): nothing started; it would ask this portal for Start fleet' if dry else portal('/api/fleet', {'action': 'up'})['output']
    if cmd == 'restart':
        return ('dry run (state/map.dryrun): nothing restarted; it would ask this portal to restart ' + a['agent']) if dry \
            else portal('/api/fleet', {'action': 'restart', 'agent': a['agent']})['output']
    if cmd in ('stop', 'drain'):
        return portal('/api/fleet', {'action': cmd})['output']
    if cmd == 'alerts':
        return portal('/api/test-alert', {})['output']
    ag = next(x for x in v['settings']['agents'] if x['name'] == a['agent'])   # set: change only these fields of one agent,
    was = {k: ag.get(MODEL_KEY(ag) if k == 'model' else k) for k in a if k != 'agent'}
    for k in was:
        ag[MODEL_KEY(ag) if k == 'model' else k] = a[k]
    portal('/api/settings', {'agents': v['settings']['agents']})   # then save the agents as the settings page does
    return 'saved %s: %s. It takes effect when %s restarts.' % (a['agent'], ', '.join('%s %s -> %s' % (k, was[k], a[k]) for k in was), a['agent'])


LAST = {'report': 0.0, 'ask': 0.0, 'next': 30}


def tick():
    """The portal calls this every 10 s; with "report_to_map": true it posts the board every 30 s, asks for commands in
    between when the mailbox says the board is open (next: 10), and runs what it is handed."""
    if not config.load().get('report_to_map'):
        return 'off'
    t = time.time()
    if t - LAST['report'] >= 29:
        LAST['report'] = t   # a failed post tries again in 30 s, not 10
        r = post(payload(portal('/api/state'), setup()))
    elif t - LAST['ask'] >= LAST['next'] - 1:
        r = call('/pending')
    else:
        return 'sent'
    LAST['ask'], LAST['next'] = t, r.get('next', 30)
    for c in r.get('cmds') or []:
        try:
            ok, out = True, run(c.get('command'), c.get('args'))
        except Exception as e:
            ok, out = False, str(e) or type(e).__name__
        call('/done', json.dumps({'id': c['id'], 'ok': ok, 'result': config.scrub(clean(out))[:2000]}))
        LAST['report'] = 0   # the board sees what changed within 10 s
    return r['login']


def selftest():
    got = clean({'cwd': 'C:\\x', 'a': ['ran F:/Users/billy/x.py ok', 'https://github.com/a/b/pull/1', '/c/Users/b/y',
                                       'C:\\Users\\b\\z', 'at \\\\pc\\share\\q', '12:30 / 3:00']})
    assert got == {'a': ['ran [path] ok', 'https://github.com/a/b/pull/1', '[path]', '[path]', 'at [path]', '12:30 / 3:00']}, got
    st = {'me': 'x', 'alerts': [{'id': 1, 'kind': 'merged', 'title': 'ran C:\\a\\b'}], 'near': [['82000000', .9, '9/10', 'w', '3']],
          'mycpp': {'fns': 1, 'bytes': 2}, 'prs': {'cpp': {'prs': [{'state': 'MERGED', 'mergedAt': str(i)} for i in range(30)]}}}
    got = json.loads(payload(st))
    assert got['near'] == st['near'] and got['mycpp'] == st['mycpp'] and got['alerts'][0]['title'] == 'ran [path]', got
    assert len(got['prs']['cpp']['prs']) == 14 and 'feed' not in got, got
    row = lambda: {'addr': '82000000', 'compiles': [[i, 0, 9, 'compile', 0] for i in range(16)]}
    got = json.loads(payload({'agents': [{'name': 'muse', 'active': [row()] * 24, 'recent': [row()] * 10}]}))['agents'][0]
    assert len(got['active']) == 24 and len(got['recent']) == 10 and [c[0] for c in got['active'][0]['compiles']] == [13, 14, 15], got
    assert check('set', {'agent': 'claude', 'jobs': 3, 'enabled': False, 'model': 'gpt-6-luna'})
    for cmd, args in (('rm', {}), ('start', {'x': 1}), ('set', {'agent': 'Claude', 'jobs': 1}), ('set', {'agent': 'a', 'jobs': 0}),
                      ('set', {'agent': 'a', 'jobs': True}), ('set', {'agent': 'a', 'model': 'x; rm -rf'}), ('restart', {}), ('stop', [])):
        try:
            check(cmd, args)
            assert False, (cmd, args)
        except ValueError:
            pass
    print('report selftest ok')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        body = payload(portal('/api/state'), setup())
        print('posting %d bytes (cap %d)' % (len(body.encode()), MAX))
        print(post(body))
