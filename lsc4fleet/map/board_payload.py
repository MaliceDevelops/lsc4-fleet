"""What goes on the map's board: the portal's own /api/state without the team feed (the fleet's own agent
cards, batch timeline, PR slots, usage bars, PR merge/close alerts, closest misses, the code size of your merged C++),
and from /api/settings all the settings page shows except keys and paths: each agent's fields and its key names (saved
or empty), the providers to add, your GitHub account, the repos, port and PR limit, the Setup check and agents' Test
and Dry-run logs, which agents run, whether state/fleet.stop is there, and the XDK folder and game image only as found
or not found, and this copy's version against the newest on its update channel (version). Your other Codex and Claude
sessions stay on this PC's own page. Local file paths are blanked everywhere
and it all goes through config.scrub.
And the Agents page's live view (/api/workers) as numbers and states: each row of the agents' current batches, how each
agent's model answers, the last hour's spending and this PC's CPU and free memory; never a failed call's message (only
its code). Past MAX, its rows go first, the ones least worth seeing first (workers_part)."""
import hashlib, json, os, subprocess, time, urllib.error, urllib.request
from lsc4fleet.core import config, pinning
from lsc4fleet.batches import tools_hold
from lsc4fleet.map import map_keylock


KEEP = ('me', 'at', 'err', 'now', 'agents', 'fleet', 'usage', 'prs', 'alerts', 'near', 'mycpp', 'sizes', 'setup')   # sizes: the By size table
MAX = 65536   # the mailbox's cap
DROP = {'cwd'}   # a Codex thread's working folder
PATH = config.PATH   # to the end: a path may hold spaces
PORT = None   # the port this portal runs on (server.py sets it); else settings.json's


def clean(v):
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items() if k not in DROP}
    if isinstance(v, list):
        return [clean(x) for x in v]
    return PATH.sub('[path]', v) if isinstance(v, str) else v


# /api/workers's rows as short lists in this order (the board reads the order from 'cols'). Never 'why': a failed
# call's message stays on this PC. A row's batch and issue are its agent's.
W_COLS = ('addr', 'bytes', 'agent', 'worker', 'state', 'phase', 'since', 'start', 'last', 'best', 'compiles', 'replies', 'failed', 'tok',
          'secs', 'restarts', 'listings', 'local', 'empty')
W_AGENT = ('name', 'model', 'up', 'batch', 'issue', 'pr', 'loop', 'slots', 'pace', 'activity', 'spending', 'provider')
W_ORDER = ('running', 'stopped', 'error', 'exact', 'missed', 'queued', 'released')   # past MAX the last rows here go first


def workers_part(v):
    """/api/workers (worker_view.view()) as the board's Workers card draws it: each agent's totals, which stay right
    when MAX cuts rows, and its rows by W_ORDER, the latest step first in each state."""
    if not v:
        return None
    tot, rows = {}, sorted(v.get('rows') or [], key=lambda r: (W_ORDER.index(r['state']) if r.get('state') in W_ORDER else 9, -(r.get('last') or 0)))
    for r in rows:
        t = tot.setdefault(r.get('agent'), dict.fromkeys(W_ORDER + ('compiles', 'replies', 'tin', 'tout', 'failed', 'known'), 0))
        t[r.get('state')] = t.get(r.get('state'), 0) + 1
        tk = r.get('tok') or [0, 0]
        for k, n in (('compiles', r.get('compiles')), ('replies', r.get('replies')), ('tin', tk[0]), ('tout', tk[1]), ('failed', r.get('failed'))):
            t[k] += n or 0
        t['known'] |= r.get('failed') is not None   # the agent keeps a call log: its failed calls are counted

    def short(r):
        x = [round(r[k]) if isinstance(r.get(k), float) and k in ('since', 'start', 'last', 'secs') else r.get(k) for k in W_COLS]
        while x and x[-1] is None:
            x.pop()
        return x
    return {'now': round(v.get('now') or time.time()), 'span': v.get('span'), 'machine': v.get('machine'), 'cols': W_COLS, 'cut': 0,
            'agents': [{k: a.get(k) for k in W_AGENT} for a in v.get('agents') or []], 'tot': tot, 'rows': [short(r) for r in rows]}


def read_workers():
    """This portal's /api/workers data; None when it can't say (the board then says so)."""
    try:
        return portal('/api/workers')
    except (RuntimeError, OSError, ValueError):
        return None


def payload(state, setup=None, workers=None):
    """(the board as posted, a digest of it without its timestamps: the same digest means nothing changed)"""
    s = {k: state.get(k) for k in KEEP}
    s['agents'] = [a for a in s.get('agents') or [] if a.get('kind') == 'harness']   # the fleet's own: never other Codex / Claude sessions
    s['setup'] = setup
    for R in (s.get('prs') or {}).values():   # open PRs and the 14 newest others: what the portal itself shows
        done = sorted((p for p in R['prs'] if p['state'] != 'OPEN'), key=lambda p: p.get('mergedAt') or p.get('closedAt') or '', reverse=True)
        R['prs'] = [p for p in R['prs'] if p['state'] == 'OPEN'] + done[:14]
    for a in s.get('agents') or []:   # 6 Muse keys x 24 jobs came to 88 KB, past MAX: every row stays, with its last 3 compiles
        for k in ('active', 'recent'):
            if a.get(k):
                a[k] = [dict(r, compiles=(r.get('compiles') or [])[-3:]) for r in a[k]]
    s['workers'] = workers_part(workers)
    s = clean(s)
    body, W = config.scrub(json.dumps(s, separators=(',', ':'), default=str)), s['workers']
    while W and len(body.encode()) > MAX:   # the mailbox refuses more: a fifth of the rows go each time, then the card
        if W['rows']:
            keep = len(W['rows']) * 4 // 5
            W['cut'] += len(W['rows']) - keep
            del W['rows'][keep:]
        else:
            s['workers'] = W = False
        body = config.scrub(json.dumps(s, separators=(',', ':'), default=str))
    same = dict({k: v for k, v in s.items() if k not in ('at', 'now')}, workers=W and dict(W, now=0, machine=0))   # CPU alone isn't a change
    return body, hashlib.sha256(json.dumps(same, sort_keys=True, default=str).encode()).hexdigest()


def portal(path, body=None):
    """This PC's portal API, as its own pages call it: only once it proved it is this app's own (config.ours)."""
    port = PORT or int(config.load()['portal_port'])
    if not config.ours(port):
        raise RuntimeError("what answers on port %d isn't this app's own settings page (or nothing does): nothing sent" % port)
    req = urllib.request.Request('http://127.0.0.1:%d%s' % (port, path), headers={'X-Portal': '1', 'X-Portal-Token': config.portal_token(port),
                                 'Content-Type': 'application/json'}, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(json.loads(e.read() or b'{}').get('error') or 'the portal said %s' % e.code) from None


CONNECTS = ('direct', 'litellm', 'claude-cli', 'codex-cli', 'opencode-cli', 'agy-cli')
FIELDS = ('preset', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'max_tokens', 'jobs', 'batch', 'enabled', 'helps')
route = lambda a: str(a.get('litellm_model') or a.get('api_model') or '') if a.get('connect') == 'litellm' else ''   # as litellm_proxies.litellm_config
model = lambda a: route(a) or str(a.get('api_model') or '')   # the model a key is used with
dest = lambda a: ' '.join(str(x or '') for x in (a.get('connect'), a.get('base_url'), route(a) or a.get('litellm_model')))   # where its keys go


def version(u):
    """Settings > Update's check (updater.check, as /api/update answers it) as the board shows it: this copy's version,
    the newest on its channel, and whether Update now has something to install. Its being there says this PC runs the
    map's "update" command."""
    top = u.get('newest')
    name = lambda sha, tag: tag or (sha[:7] if sha else None)
    return {'channel': u.get('channel'), 'current': name(u.get('current'), u.get('tag')) or 'unknown',
            'newest': top and name(top.get('sha'), top.get('tag')),
            'available': bool(top) and u.get('current') != top.get('sha'),
            'note': u.get('note') or u.get('error') or ''}


def found(k, p):
    """A path as the board may show it: unset, found (what the field needs: a folder holding bin/win32/cl.exe, or a file
    the TU8 image's size that starts MZ), or wrong. Never whether anything else is there: the map can ask about any path."""
    if not p:
        return 'unset'
    try:
        if k == 'xdk':
            return 'found' if os.path.isfile(p.rstrip('/\\') + '/bin/win32/cl.exe') else 'wrong'
        return 'found' if config.is_image(p) else 'wrong'
    except OSError:
        return 'wrong'


def setup():
    """All the settings page shows, for the board: never a key, and paths only as found or not."""
    v = portal('/api/settings')
    s = v['settings']
    try:   # the check Settings > Update makes, kept 10 minutes (updater.cached): no more GitHub calls than the card's
        ver = version(portal('/api/update?cached=1'))
    except (RuntimeError, OSError, ValueError):
        ver = None
    return {'me': v.get('me'), 'version': ver,
            'agents': [dict({k: a[k] for k in FIELDS if k in a}, name=a['name'], to=dest(a),
                            keys=[{'name': x['name'], 'set': x['set']} for x in a.get('keys', [])])
                       for a in s['agents']],
            'presets': {k: {x: p[x] for x in ('label', 'connect', 'logo', 'nokey') if x in p} for k, p in v['presets'].items()},
            'files': {k: found(k, s.get(k)) for k in ('xdk', 'image')},
            'repos': {k: s.get(k) for k in ('cpp_repo', 'rust_repo', 'portal_port', 'max_prs')},
            'jobs': v.get('jobs') or {}, 'running': v.get('running') or [], 'draining': os.path.exists(config.STATE + '/fleet.stop'),
            'pub': map_keylock.public(), 'browse': os.name == 'nt',   # the board gets how many matches.csv rows, not the rows
            'tools': {w: dict({k: x[k] for k in x if k not in ('odd', 'never')}, odd_n=len(x['odd']), never_n=len(x['never']))
                      for w, x in tools_change(s).items()},
            # the map's asks waiting for an OK here; a path only as "waiting", never the path
            'wait': {k: '' if k.startswith('path_') else x.get('base_url') or x.get('value') or x.get('connect') or x.get('label')
                     or x.get('api_model') or x.get('agent') or ''   # (a key from the map: only which agent's)
                     for k, x in (v.get('wait') or {}).items()}}


TOOLS = {}   # (repo, its tools/ id, the OK'd commit) -> tools/ commits since, worked out once each


def git_out(*a, d=None):
    r = subprocess.run([pinning.exe('git'), '-C', d or config.CPP_CLONE, *a], capture_output=True, text=True, encoding='utf-8', errors='replace',
                       creationflags=config.NOWIN)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-200:])
    return r.stdout.strip()


def tools_change(s):
    """Each repo whose tools/ on main isn't the one this PC OK'd (tools_hold.tools_held): {'cpp'|'rust': {repo, tree, since,
    commits}}, commits newest first (up to 5; none when this clone lacks the history). Until this PC's own settings page
    OKs it, the fleet claims and compiles nothing and runs none of that repo's tools; the board shows why."""
    seen, out = tools_hold.tools_seen(), {}
    for w, d, k in (('cpp', config.CPP_CLONE, 'cpp_repo'), ('rust', config.RUST_CLONE, 'rust_repo')):
        t, was = tools_hold.tools_tree(d), seen.get(w) or {}
        if not tools_hold.tool_hold(w,d,t,was):
            continue
        key = (w, t, was.get('commit'))
        if key not in TOOLS:
            try:
                new = git_out('log', '-5', '--format=%h%x09%cs%x09%s', '%s..origin/main' % was['commit'], '--', *tools_hold.STEER, d=d).splitlines()
            except (KeyError, OSError, RuntimeError):
                new = []
            TOOLS[key] = [l.split('\t', 2) for l in new if l.count('\t') == 2]
        rows, oid = tools_hold.ODD_AT.get((d, 'origin/main')) or {'odd': [], 'never': []}, [x for x in t.split() if x.startswith('odd-')]
        out[w] = {'repo': s.get(k), 'tree': t, 'since': was.get('at', 0), 'commits': TOOLS[key],
                  # matches.csv rows with other flags, all of them as they are (the OK is for exactly these), unless OK'd
                  # already; and rows no OK can pass
                  'odd': rows['odd'] if oid and oid[0] not in was.get('tree', '').split() else [], 'never': rows['never'],
                  'flags_only': bool(was) and tools_hold.steered(t) == tools_hold.steered(was.get('tree', ''))}   # tools/, guide, study as OK'd
    return out
