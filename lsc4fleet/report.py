"""Sends your fleet board to the LSC4 map's sign-in mailbox, so the live map shows it to you, and only you, once you
sign in with GitHub there; and runs the commands you send from that board, which can do all this PC's settings page does.

On for a new install; an older settings.json without "report_to_map" keeps it off. Then the portal (server.py) calls
tick() every 3 s while it runs. How often it talks to the mailbox depends on the board (the mailbox's "next"):
  closed       asks for commands every 30 s; posts the board only when it changed, at most every 5 minutes, and at least
               every 15 (a new PR alert goes at once)
  open         posts every 15 s
  just pressed asks every 3 s for a minute after a button press, and posts each change
`python -I report.py` posts once now, flag or not, and prints the mailbox's answer (it runs no commands).

What goes: the portal's own /api/state without the team feed (the fleet's own agent cards, batch timeline, PR slots,
usage bars, PR merge/close alerts, closest misses, the code size of your merged C++), and from /api/settings all the
settings page shows except keys and paths: each agent's fields and its key names (saved or empty), the providers to add,
your GitHub account, the repos, port and PR limit, the Setup check and agents' Test and Dry-run logs, which agents run,
whether state/fleet.stop is there, and the XDK folder and game image only as found or not found. Your other Codex and
Claude sessions stay on this PC's own page. Local file paths are blanked everywhere and it all goes through config.scrub.
And the Agents page's live view (/api/workers) as numbers and states: each row of the agents' current batches, how each agent's
model answers, the last hour's spending and this PC's CPU and free memory; never a failed call's message (only its
code). Past MAX, its rows go first, the ones least worth seeing first (workers_part).

Pairing: gh's token never leaves this PC. The signed-in board shows a one-time code (Pair a PC); typed on this PC's
settings page, it is traded once for this PC's own mailbox token (state/map_pc.json), which is all it sends after that.

Keys typed on the map come locked to this PC: it makes an RSA-3072 key pair once (state/map_key.json, the private half
never leaves this PC) and posts only the public half. The browser locks each key with RSA-OAEP (SHA-256) to it, together
with the agent's name, the address its keys go to and the time; the mailbox only ever holds that. Here it opens it,
checks those three and stores the key through /api/key, as the settings page does. No key is ever sent back. The board
pins the lock's fingerprint the first time and refuses a changed one; this PC's settings page shows it to compare.

Commands: only the ones in ARGS, checked here again, and each runs only through this portal's own API (the same calls
its pages make). From the map, an agent that has keys can't change where they go (connection, API address, LiteLLM
model) or its name: remove its keys first. What could send the work or run tools elsewhere waits for an OK on this PC's
settings page: a new address that isn't this PC's model ports or a provider's own, a repo that isn't the project's, the
XDK folder or game image, and an AI app on this PC (a *-cli connection). Paths must be on a drive letter (never
\\\\server\\share). The mailbox drops a command nobody picked up in 2 minutes. With a file state/map.dryrun there, start
and restart only say what they would do. LSC4_SIGNIN in the environment points it at another mailbox (a preview Worker).
"""
import base64, hashlib, hmac, json, os, re, secrets, subprocess, sys, threading, time, urllib.error, urllib.request
from lsc4fleet import config
from lsc4fleet import pinning, tools_hold  # noqa: E402

URL = os.environ.get('LSC4_SIGNIN') or 'https://lsc4-signin.billy-60b.workers.dev'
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


# ---- the lock for keys typed on the map: RSA-OAEP with SHA-256, standard library only -------------------------------

KEYFILE = config.STATE + '/map_key.json'
PAIR = []   # (n, d), read once
SMALL = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** .5) + 1, 2))]


def prime(bits):
    while True:
        p = secrets.randbits(bits) | 3 << bits - 2 | 1   # top two bits set: p*q has all its bits
        if any(p % q == 0 for q in SMALL) or p % 65537 == 1:
            continue
        d, s = p - 1, 0
        while d % 2 == 0:
            d, s = d // 2, s + 1
        for _ in range(40):   # Miller-Rabin
            x = pow(secrets.randbelow(p - 3) + 2, d, p)
            if x in (1, p - 1):
                continue
            for _ in range(s - 1):
                x = x * x % p
                if x == p - 1:
                    break
            else:
                break
        else:
            return p


def keypair():
    if not PAIR:
        if not os.path.exists(KEYFILE):   # once per PC; under a second
            p, q = prime(1536), prime(1536)
            os.makedirs(config.STATE, exist_ok=True)
            config.write(KEYFILE, {'n': hex(p * q), 'd': hex(pow(65537, -1, (p - 1) * (q - 1)))})
        k = json.load(open(KEYFILE, encoding='utf-8'))
        PAIR[:] = [int(k['n'], 16), int(k['d'], 16)]
    return PAIR


b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b'=').decode()
unb64u = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))
kid = lambda n: hashlib.sha256(n.to_bytes(384, 'big')).hexdigest()[:16]


def public():
    """The public half as a JWK the browser's WebCrypto imports for RSA-OAEP with SHA-256."""
    n = keypair()[0]
    return {'kty': 'RSA', 'alg': 'RSA-OAEP-256', 'n': b64u(n.to_bytes(384, 'big')), 'e': 'AQAB', 'kid': kid(n)}


def mgf1(seed, n):
    return b''.join(hashlib.sha256(seed + i.to_bytes(4, 'big')).digest() for i in range((n + 31) // 32))[:n]


def open_block(c):
    """One RSA-OAEP block (RFC 8017 7.1.2, SHA-256, no label). Every failure is the same error, so it tells nothing."""
    n, d = keypair()
    c = unb64u(c)
    if len(c) != 384 or int.from_bytes(c, 'big') >= n:
        raise ValueError('that key did not open: type it again')
    em, h = pow(int.from_bytes(c, 'big'), d, n).to_bytes(384, 'big'), 32
    seed = bytes(a ^ b for a, b in zip(em[1:1 + h], mgf1(em[1 + h:], h)))
    db = bytes(a ^ b for a, b in zip(em[1 + h:], mgf1(seed, 384 - h - 1)))
    rest = db[h:].lstrip(b'\0')
    if (em[0] != 0) | (not hmac.compare_digest(db[:h], hashlib.sha256(b'').digest())) | (rest[:1] != b'\1'):
        raise ValueError('that key did not open: type it again')
    return rest[1:]


def lock(nb, b):
    """Bytes (or msg as JSON) locked with RSA-OAEP (SHA-256) to the public key whose modulus is nb, as the board's browser
    locks them: the self-test's stand-in for it."""
    n, b, k, h = int.from_bytes(nb, 'big'), b if isinstance(b, bytes) else json.dumps(b).encode(), len(nb), 32
    if k != 384 or len(b) > k - 2 * h - 2:
        raise ValueError('cannot lock that')
    db, seed = hashlib.sha256(b'').digest() + b'\0' * (k - len(b) - 2 * h - 2) + b'\1' + b, secrets.token_bytes(h)
    mdb = bytes(x ^ y for x, y in zip(db, mgf1(seed, k - h - 1)))
    em = b'\0' + bytes(x ^ y for x, y in zip(seed, mgf1(mdb, h))) + mdb
    return b64u(pow(int.from_bytes(em, 'big'), 65537, n).to_bytes(k, 'big'))


def fingerprint():
    """This PC's lock as people compare it by eye: the board shows the one it locks keys to, this PC's page its own."""
    h = hashlib.sha256(keypair()[0].to_bytes(384, 'big')).hexdigest()[:20].upper()
    return ' '.join(h[i:i + 4] for i in range(0, 20, 4))


def unseal(k, ct):
    """A key the map locked to this PC: {'agent', 'to', 'key', 't'}."""
    if k != kid(keypair()[0]):
        raise ValueError("that key was locked to this PC's old lock: reload the board and type it again")
    try:
        return json.loads(b''.join(open_block(c) for c in ct))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError('that key did not open: type it again') from None


# ---- what the board shows of the settings ---------------------------------------------------------------------------

CONNECTS = ('direct', 'litellm', 'claude-cli', 'codex-cli', 'opencode-cli', 'agy-cli')
FIELDS = ('preset', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'max_tokens', 'jobs', 'batch', 'enabled', 'helps')
route = lambda a: str(a.get('litellm_model') or a.get('api_model') or '') if a.get('connect') == 'litellm' else ''   # as litellm_proxies.litellm_config
model = lambda a: route(a) or str(a.get('api_model') or '')   # the model a key is used with
dest = lambda a: ' '.join(str(x or '') for x in (a.get('connect'), a.get('base_url'), route(a) or a.get('litellm_model')))   # where its keys go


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
    return {'me': v.get('me'),
            'agents': [dict({k: a[k] for k in FIELDS if k in a}, name=a['name'], to=dest(a), keys=[{'name': x['name'], 'set': x['set']} for x in a.get('keys', [])])
                       for a in s['agents']],
            'presets': {k: {x: p[x] for x in ('label', 'connect', 'logo', 'nokey') if x in p} for k, p in v['presets'].items()},
            'files': {k: found(k, s.get(k)) for k in ('xdk', 'image')},
            'repos': {k: s.get(k) for k in ('cpp_repo', 'rust_repo', 'portal_port', 'max_prs')},
            'jobs': v.get('jobs') or {}, 'running': v.get('running') or [], 'draining': os.path.exists(config.STATE + '/fleet.stop'),
            'pub': public(), 'browse': os.name == 'nt',   # the board gets how many matches.csv rows, not the rows
            'tools': {w: dict({k: x[k] for k in x if k not in ('odd', 'never')}, odd_n=len(x['odd']), never_n=len(x['never']))
                      for w, x in tools_change(s).items()},
            # the map's asks waiting for an OK here; a path only as "waiting", never the path
            'wait': {k: '' if k.startswith('path_') else x.get('base_url') or x.get('value') or x.get('connect') or x.get('label')
                     or x.get('api_model') or x.get('agent') or ''   # (a key from the map: only which agent's)
                     for k, x in (v.get('wait') or {}).items()}}


TOOLS = {}   # (repo, its tools/ id, the OK'd commit) -> tools/ commits since, worked out once each


def git_out(*a, d=None):
    r = subprocess.run([pinning.exe('git'), '-C', d or config.WT, *a], capture_output=True, text=True, encoding='utf-8', errors='replace', creationflags=config.NOWIN)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-200:])
    return r.stdout.strip()


def tools_change(s):
    """Each repo whose tools/ on main isn't the one this PC OK'd (tools_hold.tools_held): {'cpp'|'rust': {repo, tree, since,
    commits}}, commits newest first (up to 5; none when this clone lacks the history). Until this PC's own settings page
    OKs it, the fleet claims and compiles nothing and runs none of that repo's tools; the board shows why."""
    seen, out = tools_hold.tools_seen(), {}
    for w, d, k in (('cpp', config.WT, 'cpp_repo'), ('rust', config.RN, 'rust_repo')):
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
                  'flags_only': bool(was) and t.split()[:2] == was.get('tree', '').split()[:2]}   # tools/ and guide as OK'd
    return out


PAIRED = config.STATE + '/map_pc.json'   # this PC's own mailbox token (from /pair), or why it is signed out of the map
CODE = re.compile(r'^[A-HJ-NP-Z2-9]{8}$')   # a pairing code from the board, without its dash: 8 of 32 letters and digits


def paired(new=None):
    """{token, login, at} once paired, {out: why} once signed out; with new, saves that. The token is this PC's alone:
    it is never shown, posted or logged."""
    if new is not None:
        return config.write(PAIRED, new)
    try:
        p = json.load(open(PAIRED, encoding='utf-8'))
        return p if isinstance(p, dict) else {}
    except (OSError, ValueError):
        return {}


def send(path, body, tok=None):
    h = {'Content-Type': 'application/json', 'User-Agent': 'lsc4-fleet'}
    if tok:
        h['Authorization'] = 'Bearer ' + tok
    req = urllib.request.Request(URL + path, data=None if body is None else body.encode(), method='GET' if body is None else 'POST', headers=h)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def unpaired(p):
    """Why this PC sends nothing to the map, or '' when it is paired."""
    return '' if p.get('token') else 'this PC is signed out of the map (%s): pair it again on its settings page' % p['out'] if p.get('out') \
        else 'this PC is not paired with the map: press "Pair a PC" on the map\'s board, then type the code on this PC\'s settings page'


def pair(code):
    """"Pair" on this PC's settings page: the one-time code the signed-in board showed, traded for this PC's own mailbox
    token. Only the code goes; gh's token never leaves this PC. A code from another GitHub account than this PC's gh
    login is refused, and the token it brought is dropped at once: someone else's board can't steer this PC."""
    c = re.sub(r'[\s-]', '', str(code)).upper()
    if not CODE.match(c):
        raise ValueError('a pairing code is 8 letters and digits, like K7QF-3XPM: press "Pair a PC" on the map\'s board')
    me = config.me()
    if not me:
        raise ValueError('sign in to GitHub on this PC first (gh auth login): a PC pairs only with the GitHub account it is signed in to')
    try:
        r = send('/pair', json.dumps({'code': c, 'fp': fingerprint()}))   # its lock: your other PC's OK prompt shows it to compare
    except urllib.error.HTTPError as e:
        said = e.read()[:300].decode(errors='replace')
        try:
            said = json.loads(said).get('error') or said
        except (ValueError, AttributeError):
            pass
        raise ValueError('the map said: %s' % said[:200]) from None
    except OSError as e:
        raise ValueError("couldn't reach the map: %s" % e) from None
    if not (isinstance(r, dict) and re.match(r'^lsc4pc_[\w-]{43}$', str(r.get('token')))):
        raise ValueError('the map gave no PC token')
    who = re.sub(r'[^\w-]', '', str(r.get('login') or ''))[:39]
    if who.lower() != me.lower():
        try:
            send('/unpair', '{}', r['token'])
        except (OSError, ValueError):
            pass
        raise ValueError('that code is from the GitHub account "%s", but this PC is signed in to GitHub as %s. A PC pairs only with its own '
                         'account: sign in to the map as %s, press "Pair a PC" there, and type that code here.' % (who or '?', me, me))
    # a PC paired while you have one counts only once that one OKs it on its own settings page: till then it sends nothing
    paired(dict({'token': r['token'], 'login': who, 'at': int(time.time())}, **({'waiting': True} if r.get('waiting') is True else {})))
    return r.get('login')


def call(path, body=None):
    """The mailbox, with this PC's own token. Not paired, or signed out: nothing is sent at all."""
    p = paired()
    if unpaired(p):
        raise RuntimeError(unpaired(p))
    try:
        return send(path, body, p['token'])
    except urllib.error.HTTPError as e:
        said = e.read()[:300].decode(errors='replace')
        if e.code == 401 and '"out":true' in said.replace(' ', ''):   # "Sign out all my PCs" on the board
            paired({'out': 'signed out from the map', 'at': int(time.time())})
        raise RuntimeError('the mailbox said %s: %s' % (e.code, said[:200])) from None


def sign_out():
    """"Sign this PC out" on its settings page: its token stops working, and it sends nothing until paired again."""
    p = paired()
    if p.get('token'):
        try:
            send('/unpair', '{}', p['token'])
        except (OSError, ValueError):
            pass   # the mark below keeps it out either way; "Sign out all my PCs" on the board ends the token too
    paired({'out': 'signed out on this PC', 'at': int(time.time())})


def map_state():
    """What the settings page shows of this PC's map sign-in (never the token), and its lock's fingerprint."""
    p = paired()
    return {'login': p.get('login'), 'paired': bool(p.get('token')), 'waiting': bool(p.get('waiting')), 'out': p.get('out'), 'fp': fingerprint()}


ASK_ID = re.compile(r'^[0-9a-f]{12}$')
FP = re.compile(r'^[0-9A-F]{4}( [0-9A-F]{4}){4}$')   # a lock fingerprint, as fingerprint() writes it


def asks(a):
    """PCs paired as you after this one: each counts only once you OK it on this PC's settings page (pair_<id> asks)."""
    a = {'pair_' + x['id']: {'id': x['id'], 'at': x['at'], 'fp': x['fp'] if FP.match(str(x.get('fp'))) else ''} for x in (a if isinstance(a, list) else [])[:5]
         if isinstance(x, dict) and ASK_ID.match(str(x.get('id'))) and type(x.get('at')) is int}
    w = waits()
    nw = dict({k: x for k, x in w.items() if not k.startswith('pair_') or k in a}, **{k: w.get(k, x) for k, x in a.items()})
    if nw != w:
        waits(nw)


def polled(r):
    """The mailbox answered this PC: if it was waiting for the OK of your PC paired before it, it has it now; and the PCs
    paired as you after this one ask for this PC's OK."""
    if paired().get('waiting'):
        paired({k: v for k, v in paired().items() if k != 'waiting'})
    asks(r.get('asks'))


def pair_ok(i, ok):
    """This PC's OK (or No) for a PC paired as you after it."""
    return call('/pair-ok', json.dumps({'id': i, 'ok': ok is True}))


def post(body):
    return call('/report', body)


# ---- commands from the board ----------------------------------------------------------------------------------------

AGENT = re.compile(r'^[a-z][a-z0-9]{0,15}$')
MODEL = re.compile(r'(?i)^(?!.*os\.environ)(?!(?:.*/)?oidc/)(\w[\w.:/@-]{0,99})?$')   # never a leading '-' (a CLI would read it as a
# switch) or '@', nor os.environ/NAME or oidc/...: LiteLLM reads those as a secret of this PC's, and its errors quote the model
LOCAL = re.compile(r'^([A-Za-z]:[\\/][^<>"|?*\x00-\x1f]{0,240})?$')   # a drive path or nothing: never \\server\share
REPO = re.compile(r'^[\w.-]{1,40}/[\w.-]{1,100}$')
s_ = lambda r: lambda v: isinstance(v, str) and bool(r.match(v))
i_ = lambda lo, hi, empty=False: lambda v: type(v) is int and lo <= v <= hi or empty and v == ''
OK = {'agent': s_(AGENT), 'name': s_(AGENT), 'helps': s_(re.compile(r'^([a-z][a-z0-9]{0,15})?$')), 'enabled': lambda v: isinstance(v, bool),
      'connect': lambda v: v in CONNECTS, 'base_url': s_(re.compile(r'^(https?://[^\s"\'<>\\]{1,200})?$')), 'api_model': s_(MODEL),
      'model': s_(MODEL), 'litellm_model': s_(MODEL), 'jobs': i_(1, 16), 'batch': i_(1, 500), 'max_tokens': i_(0, 1000000, True),
      'preset': s_(re.compile(r'^[a-z][a-z0-9-]{0,30}$')), 'kid': s_(re.compile(r'^[0-9a-f]{16}$')),
      'ct': lambda v: isinstance(v, list) and 1 <= len(v) <= 8 and all(isinstance(c, str) and re.match(r'^[\w-]{512}$', c) for c in v),
      'key': s_(re.compile(r'^[a-z][a-z0-9]{0,15}_\d{1,3}$')), 'kind': lambda v: v in ('check', 'setup', 'test', 'dryrun'),
      'cpp_repo': s_(REPO), 'rust_repo': s_(REPO), 'portal_port': i_(1024, 65535), 'max_prs': i_(1, 3),
      'field': lambda v: v in ('xdk', 'image')}
EDIT = {'name', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'max_tokens', 'jobs', 'batch', 'enabled', 'helps'}
ARGS = {'start': set(), 'stop': set(), 'drain': set(), 'alerts': set(), 'restart': {'agent'}, 'set': {'agent'} | EDIT,
        'add': {'preset'}, 'remove': {'agent'}, 'key': {'agent', 'kid', 'ct'}, 'dropkey': {'agent', 'key'}, 'job': {'kind', 'agent'},
        'files': {'cpp_repo', 'rust_repo', 'portal_port', 'max_prs'}, 'path': {'kid', 'ct'}, 'browse': {'field'}}
NEED = {'restart': {'agent'}, 'set': {'agent'}, 'add': {'preset'}, 'remove': {'agent'}, 'key': {'agent', 'kid', 'ct'},
        'dropkey': {'agent', 'key'}, 'job': {'kind'}, 'path': {'kid', 'ct'}, 'browse': {'field'}}
LABEL = {'xdk': 'XDK folder', 'image': 'Game image'}
JOB = {'check': 'Check setup', 'setup': 'Set up repos', 'test': 'Test', 'dryrun': 'Dry-run claim'}
SAID = {'found': 'found', 'wrong': 'not the right thing (see Setup check)', 'unset': 'not set'}
USED = {}   # the locked keys and paths already opened here, by digest: each is taken once
WAIT = config.STATE + '/map_wait.json'   # what the map asked for that waits for an OK on this PC's settings page
HOME = re.compile(r'https?://(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?(/[\w.~/-]*)?')   # this PC itself: no @, ? or #
# a model on this PC: Ollama, LM Studio, and this app's own LiteLLM proxies (one port each from LITELLM_PORT up)
MODEL_PORTS = {11434, 1234} | set(range(config.LITELLM_PORT, config.LITELLM_PORT + 100))
PICKED = [0.0]   # when Browse last opened the picker: at most once a minute


def near(url, presets):
    """An address the map may set without asking: none, a model port on this PC, or a provider preset's own address.
    Anything else could be a made-up "AI" that is sent the work prompts, or another service on this PC, so it waits for
    an OK on this PC."""
    m = HOME.fullmatch(url or '')
    return not url or bool(m and m.group(2) and int(m.group(2)[1:]) in MODEL_PORTS) or \
        url.rstrip('/') in {p['base_url'].rstrip('/') for p in presets.values() if p.get('base_url')}


def add_agent(ags, presets, preset):
    """The agents with a new one from a provider preset, as Add an agent makes it here and on the map; and its name."""
    p, names = presets[preset], {x['name'] for x in ags}
    name = base = re.sub(r'[^a-z0-9]', '', preset)[:13]
    for n in range(2, 999):   # muse, muse2, muse3 ...
        if name not in names:
            break
        name = base + str(n)
    cli = p['connect'].endswith('-cli')
    return [dict(x) for x in ags] + [{k: x for k, x in dict(name=name, preset=preset, connect=p['connect'], base_url=p.get('base_url', ''),
            api_model=p.get('api_model', ''), litellm_model=p.get('litellm_model'), litellm_params=p.get('litellm_params'),
            **{**dict(jobs=1 if cli else 3, batch=20 if cli else 60, enabled=True), **(p.get('defaults') or {})}).items() if x is not None}], name


def waits(new=None):
    """The map's asks waiting for an OK on this PC; with new, saves them. By key: an agent's name {base_url}, cpp_repo or
    rust_repo {value}, path_xdk or path_image {value}, cli_<agent> {connect}, add_<preset> {preset, label}, drop_<key>
    {agent, key}; each with its time. (An agent's name never has an _.)"""
    if new is not None:
        return config.write(WAIT, new)
    try:
        w = json.load(open(WAIT, encoding='utf-8'))
        return w if isinstance(w, dict) else {}
    except (OSError, ValueError):
        return {}
PICKING = threading.Lock()   # one picker on screen at a time


def shown(x):
    """An ask as the settings page gets it: a key's locked text stays here."""
    return {k: v for k, v in x.items() if k != 'ct'}


def fresh(o, ct):
    """A locked message is taken once, and only within 15 minutes of being locked."""
    h = hashlib.sha256(''.join(ct).encode()).hexdigest()
    if not isinstance(o.get('t'), (int, float)) or abs(time.time() - o['t']) > 900 or h in USED:
        raise ValueError('that was locked over 15 minutes ago, or was already used: type it again')
    USED.update({k: t for k, t in USED.items() if time.time() - t < 1800} | {h: time.time()})


def pick(field):
    """Windows' own Open dialog (IFileOpenDialog) in front of everything: the XDK folder, or the game image; '' when cancelled."""
    import ctypes, uuid
    from ctypes import wintypes as W
    ole, u = ctypes.OleDLL('ole32'), ctypes.WinDLL('user32')
    ole.CoInitializeEx(None, 2)   # apartment-threaded
    guid = lambda g: ctypes.byref(ctypes.create_string_buffer(uuid.UUID(g).bytes_le, 16))
    dlg = ctypes.c_void_p()
    ole.CoCreateInstance(guid('DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7'), None, 1, guid('d57c7288-d4ad-4768-be02-9d969532d960'), ctypes.byref(dlg))
    def m(obj, i, *at):   # method i of a COM object's vtable
        return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *at)(ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[i])
    class Spec(ctypes.Structure):
        _fields_ = [('name', W.LPCWSTR), ('spec', W.LPCWSTR)]
    folder = field == 'xdk'
    m(dlg, 9, ctypes.c_uint)(dlg, 0x40 | 0x800 | 0x8 | (0x20 if folder else 0x1000))   # SetOptions: file system, must exist, (folders)
    m(dlg, 17, W.LPCWSTR)(dlg, 'LSC4 fleet: pick your XDK folder (the one with bin\\win32\\cl.exe)' if folder else 'LSC4 fleet: pick your game image (image.bin)')
    if not folder:
        specs = (Spec * 2)(Spec('Game image (image.bin)', '*.bin'), Spec('All files', '*.*'))
        m(dlg, 4, ctypes.c_uint, ctypes.POINTER(Spec))(dlg, 2, specs)
    u.CreateWindowExW.restype, u.CreateWindowExW.argtypes = W.HWND, [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD] + [ctypes.c_int] * 4 + [W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
    owner = u.CreateWindowExW(0x8 | 0x80, 'STATIC', 'LSC4 fleet', 0x80000000, 0, 0, 0, 0, None, None, None, None)   # a topmost owner, never shown
    try:
        m(dlg, 3, W.HWND)(dlg, owner)   # Show: an error when cancelled
    except OSError:
        return ''
    item, out = ctypes.c_void_p(), ctypes.c_wchar_p()
    m(dlg, 20, ctypes.POINTER(ctypes.c_void_p))(dlg, ctypes.byref(item))
    m(item, 5, ctypes.c_uint, ctypes.POINTER(ctypes.c_wchar_p))(item, 0x80058000, ctypes.byref(out))   # GetDisplayName(SIGDN_FILESYSPATH)
    return out.value


def browse(field):
    """Browse on the board: the picker on this PC's screen for 3 minutes. What you pick there is saved here (picking it on
    this PC is the OK) and the board learns only found or not: the path itself never leaves this PC."""
    if not PICKING.acquire(blocking=False):
        raise ValueError('a picker is already open on your PC')
    try:
        p = subprocess.run([config.PY, '-I', config.HERE + '/report.py', '--pick', field], capture_output=True, text=True, encoding='utf-8',
                           timeout=180).stdout.strip().replace('\\', '/')
    except subprocess.TimeoutExpired:
        return 'nothing picked: nobody answered the picker on your PC within 3 minutes', None
    finally:
        PICKING.release()
    if not p:
        return 'nothing picked on your PC', None
    if not LOCAL.match(p):
        raise ValueError('that is not a path on one of your drives')
    s = portal('/api/settings', {field: p})['settings']
    w = waits()
    if w.pop('path_' + field, None):   # picked here: an older ask from the map for this field goes
        waits(w)
    return '%s picked on your PC: %s' % (LABEL[field], SAID[found(field, s[field])])


def check(cmd, a):
    """A command from the board as the mailbox let it in; anything else raises."""
    if cmd not in ARGS or not isinstance(a, dict) or set(a) - ARGS[cmd] or NEED.get(cmd, set()) - set(a):
        raise ValueError('not a command this PC runs')
    for k, v in a.items():
        if not OK[k](v):
            raise ValueError('bad value for %s' % k)
    if cmd in ('set', 'files') and len(set(a) - {'agent'}) < 1 or cmd == 'job' and (a['kind'] in ('test', 'dryrun')) != bool(a.get('agent')):
        raise ValueError('not a command this PC runs')
    return a


def guard(old, new):
    """From the map, an agent with keys keeps its name and where its keys go; the PC's own page can change both."""
    was = {a['name']: a for a in old}
    for a in new:
        o = was.get(a['name'])
        if o and o.get('keys') and dest(a) != dest(o):
            raise ValueError('%s has keys: remove them before changing where it sends them (they go only to the address they were typed for)' % a['name'])


def run(cmd, a):
    """One command from the board, only through this portal's own API (the calls its pages make)."""
    a = check(cmd, a)
    dry = os.path.exists(config.STATE + '/map.dryrun')
    v = portal('/api/settings')
    ags = v['settings']['agents']
    if a.get('agent') and a['agent'] not in [x['name'] for x in ags]:   # the portal's restart of a name it lacks starts every fleet
        raise ValueError('no agent named %s on this PC' % a['agent'])
    ag = next((x for x in ags if x['name'] == a.get('agent')), None)
    if cmd == 'start':
        return 'dry run (state/map.dryrun): nothing started; it would ask this portal for Start fleet' if dry else portal('/api/fleet', {'action': 'up'})['output']
    if cmd == 'restart':
        return ('dry run (state/map.dryrun): nothing restarted; it would ask this portal to restart ' + a['agent']) if dry \
            else portal('/api/fleet', {'action': 'restart', 'agent': a['agent']})['output']
    if cmd in ('stop', 'drain'):
        return portal('/api/fleet', {'action': cmd})['output']
    if cmd == 'alerts':
        return portal('/api/test-alert', {})['output']
    if cmd == 'job':
        portal('/api/job', {'kind': a['kind'], 'agent': a.get('agent', '')})
        return 'started %s%s: its lines show on the board as they come' % (JOB[a['kind']], ' for ' + a['agent'] if a.get('agent') else '')
    if cmd == 'files':
        # the fleet runs the C++ repo's tools (tools/match.py) and the Rust repo's on this PC: from the map, only the
        # project's own repos go through; any other waits for an OK on this PC's settings page
        s, held = v['settings'], {}
        for k in ('cpp_repo', 'rust_repo', 'portal_port'):   # the port: start.cmd opens this PC's page, with its pass, there
            if k in a and a[k] not in (s.get(k), config.DEFAULTS[k] if k != 'portal_port' else s.get(k)):
                held[k] = a.pop(k)
        w = waits()
        waits(dict({k: x for k, x in w.items() if k not in ('cpp_repo', 'rust_repo', 'portal_port') or k not in a},
                   **{k: {'value': x, 'at': int(time.time())} for k, x in held.items()}))
        if a:
            s = portal('/api/settings', a)['settings']
        return ('saved. ' + '; '.join('%s: %s' % (k, s.get(k)) for k in a) + '.' if a else '') + \
            ''.join(' %s %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.' % (k, x, PORT or 8787) for k, x in held.items()) + \
            (' The new port takes effect when the portal restarts (start.cmd).' if 'portal_port' in held else '')
    if cmd == 'path':
        o = unseal(a['kid'], a['ct'])
        if not isinstance(o, dict) or o.get('f') not in LABEL or not isinstance(o.get('p'), str) or not LOCAL.match(o['p'].strip().strip('"')):
            raise ValueError('that is not a path on one of your drives')
        fresh(o, a['ct'])
        # the XDK folder decides which cl.exe runs here, the image what the model is shown: from the map, an OK here first
        f, p, w = o['f'], o['p'].strip().strip('"').replace('\\', '/'), waits()
        w.pop('path_' + f, None)
        if p and p != v['settings'].get(f):
            waits(dict(w, **{'path_' + f: {'value': p, 'at': int(time.time())}}))
            return '%s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks. Browse… picks it there at once.' % (LABEL[f], PORT or 8787)
        waits(w)
        s = portal('/api/settings', {f: p})['settings'] if not p else v['settings']   # emptying it needs no OK
        return '%s: %s' % (LABEL[f], SAID[found(f, s[f])])
    if cmd == 'browse':
        if time.time() - PICKED[0] < 60:   # a stolen sign-in can't keep a picker in front of you
            raise ValueError('Browse opens the picker on your PC once a minute at most: try again in %d s' % (61 - (time.time() - PICKED[0])))
        PICKED[0] = time.time()
        return lambda: browse(a['field'])   # the picker waits for you: tick answers when it closes
    if cmd == 'key':
        if ag['connect'].endswith('-cli') or v['presets'].get(ag.get('preset'), {}).get('nokey'):
            raise ValueError('%s takes no key' % ag['name'])
        o = unseal(a['kid'], a['ct'])
        if not isinstance(o, dict) or o.get('agent') != ag['name'] or not isinstance(o.get('key'), str) or not 8 <= len(o['key'].strip()) <= 4000:
            raise ValueError('that key did not open: type it again')
        if o['key'].strip().lower().startswith('env:'):   # env:NAME would send this PC's variable NAME as the key
            raise ValueError("a key from the map can't be env:NAME: paste the key itself (env:NAME works on this PC's own page)")
        if o.get('to') != dest(ag):
            raise ValueError("%s's address changed since you typed the key: type it again" % ag['name'])
        fresh(o, a['ct'])   # still locked: this PC's settings page opens and saves it on your OK, for this agent, model and address
        waits(dict(waits(), **{'addkey_' + hashlib.sha256(''.join(a['ct']).encode()).hexdigest()[:12]: {
            'agent': ag['name'], 'model': model(ag), 'to': o['to'], 'kid': a['kid'], 'ct': a['ct'], 'at': int(time.time())}}))
        return ('a new key for %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks. Once OK\'d it stays in '
                'keys.json on this PC and is never shown again.' % (ag['name'], PORT or 8787))
    if cmd == 'dropkey':   # a key removed is gone for good: done only once you OK it on this PC
        if a['key'] not in [k['name'] for k in ag.get('keys', [])]:
            raise ValueError('%s has no key %s' % (ag['name'], a['key']))
        waits(dict(waits(), **{'drop_' + a['key']: {'agent': ag['name'], 'key': a['key'], 'at': int(time.time())}}))
        return "removing %s from %s waits for OK on this PC's own settings page" % (a['key'], ag['name'])
    new, held_cli, held_lm, held_model = [dict(x) for x in ags], None, None, None   # add, remove, set: the agents, saved as the settings page saves them
    if cmd == 'add':
        p = v['presets'].get(a['preset'])
        if not p:
            raise ValueError('no provider %s on this PC' % a['preset'])
        if p['connect'].endswith('-cli'):   # an AI app on this PC (Claude, Codex, OpenCode): only with an OK here
            waits(dict(waits(), **{'add_' + a['preset']: {'preset': a['preset'], 'label': p['label'], 'at': int(time.time())}}))
            return 'adding %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.' % (p['label'], PORT or 8787)
        new, name = add_agent(ags, v['presets'], a['preset'])
        out = 'added %s (%s). Fill in its card, then Save.' % (name, p['label'])
    elif cmd == 'remove':
        new = [x for x in new if x['name'] != a['agent']]
        out = 'removed %s.%s' % (a['agent'], ' Its keys stay in keys.json until you remove them.' if ag.get('keys') else '')
    else:
        if ag.get('keys') and a.get('name', ag['name']) != ag['name']:
            raise ValueError('%s has keys: remove them before renaming it' % ag['name'])
        ch = {k: x for k, x in a.items() if k != 'agent' and ag.get(k, '') != x}
        # a new address that isn't this PC or a provider's own waits for an OK here (an agent with keys: guard refuses it)
        held = ch.pop('base_url') if 'base_url' in ch and not ag.get('keys') and not near(ch['base_url'], v['presets']) else None
        # an AI app on this PC (a *-cli connection) can use tools here: switching to one waits for an OK on this PC
        held_cli = ch.pop('connect') if str(ch.get('connect', '')).endswith('-cli') else None
        # LiteLLM's route (its litellm_model, else its api_model) picks the provider it goes to, and with a cloud sign-in
        # whose account: a new one, or a switch to LiteLLM, waits for an OK here too (an agent with keys: guard refuses it)
        lm = ch.get('connect', ag.get('connect')) == 'litellm'
        held_lm = {k: ch.pop(k) for k in ('connect', 'litellm_model', 'api_model') if k in ch and not ag.get('keys') and
                   (k == 'litellm_model' or lm and (k == 'api_model' or ag.get('connect') != 'litellm'))} or None
        # an agent with keys: a new model spends them on another model, so it waits for an OK here too (one that would
        # send them elsewhere stays in ch: guard refuses it)
        held_model = ch.pop('api_model') if ag.get('keys') and 'api_model' in ch and dest(dict(ag, api_model=ch['api_model'])) == dest(ag) else None
        b = next(x for x in new if x['name'] == ag['name'])
        b.update(ch)
        lm_to = held_lm and route(dict(b, **held_lm))
        out = 'saved %s: %s. It takes effect when %s restarts.' % (ag['name'], ', '.join('%s %s -> %s' % (k, ag.get(k, '') if ag.get(k, '') != '' else '(empty)',
              x if x != '' else '(empty)') for k, x in ch.items()) or ('nothing else changed' if held or held_cli or held_lm or held_model is not None
                                                                       else 'nothing changed'), b['name'])
        for what, x in (('address', held), ('connection', held_cli), ('LiteLLM route', held_lm and (lm_to or '(none)')), ('model', held_model)):
            if x is not None:
                out += ' Its new %s %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.' % (what, x, PORT or 8787)
    guard(ags, new)
    portal('/api/settings', {'agents': new})
    if cmd == 'set':   # a newer ask, or a new name: the older asks for this agent go
        w = waits()
        if 'base_url' in a or 'name' in a:
            w.pop(ag['name'], None)
        if 'connect' in a or 'name' in a:
            w.pop('cli_' + ag['name'], None)
        if {'litellm_model', 'api_model', 'connect', 'name'} & set(a):
            w.pop('lm_' + ag['name'], None)
            w.pop('model_' + ag['name'], None)
        if held:
            w[b['name']] = {'base_url': held, 'at': int(time.time())}
        if held_cli:
            w['cli_' + b['name']] = {'connect': held_cli, 'at': int(time.time())}
        if held_lm:   # with the route it gives, which the OK must still give
            w['lm_' + b['name']] = dict(held_lm, route=lm_to, at=int(time.time()))
        if held_model is not None:
            w['model_' + b['name']] = {'api_model': held_model, 'was': ag.get('api_model', ''), 'at': int(time.time())}
        waits(w)
    return out


# ---- the loop ---------------------------------------------------------------------------------------------------------

FAST, OPEN, SLOW = 3, 15, 30   # seconds between asks: just after a button press on the board, while it is open, otherwise
GAP = {FAST: 3, OPEN: 15, SLOW: 300}   # the shortest time between two posts of a changed board
BEAT = {FAST: 15, OPEN: 15, SLOW: 900}   # the longest it goes without posting, changed or not
LAST = {'post': 0.0, 'ask': 0.0, 'next': SLOW, 'digest': '', 'alert': None}


def tick():
    """The portal calls this every 3 s; with "report_to_map": true it asks the mailbox for commands, or posts the board,
    as often as the board's state says (LAST['next']), and runs what it is handed."""
    if not config.load().get('report_to_map'):
        return 'off'
    if unpaired(paired()):
        return unpaired(paired())
    t, nx = time.time(), LAST['next']
    if t - LAST['ask'] < nx - 1:
        return 'waiting'
    LAST['ask'] = t   # a failed call tries again at the next ask, never sooner
    st, r = portal('/api/state'), None
    alert = max([x.get('id', 0) for x in st.get('alerts') or []] or [0])
    if t - LAST['post'] >= GAP[nx] - 1 or alert != LAST['alert']:   # building the board reads the process list: only when it may go
        body, dg = payload(st, setup(), read_workers())
        if dg != LAST['digest'] or alert != LAST['alert'] or t - LAST['post'] >= BEAT[nx] - 1:
            r = post(body)
            LAST.update(post=t, digest=dg, alert=alert)
    r = r or call('/pending')
    polled(r)
    LAST['next'] = r.get('next') if r.get('next') in GAP else SLOW
    if LAST['next'] < nx:   # the board just opened, or a button was pressed: a fresh board at the next tick
        LAST['ask'] = LAST['post'] = 0
    handle(r.get('cmds'))
    return '%s, every %d s' % (r['login'], LAST['next'])


CMDS_PER_POLL = 10   # the map hands out at most this many at once: more in one poll is not the map's doing
CMDS_PER_10MIN = 30   # the map takes at most this many in 10 minutes (worker.js): this PC holds to it too, whatever the map says
RAN = []   # when this PC ran the map's commands, the last 10 minutes


def handle(cmds):
    """Runs the commands one poll brought, CMDS_PER_POLL at most (the rest are dropped unanswered) and CMDS_PER_10MIN in
    any 10 minutes (the rest are answered as refused)."""
    def refuse():
        raise ValueError('over %d commands in 10 minutes on this PC: wait a little' % CMDS_PER_10MIN)
    for c in (cmds if isinstance(cmds, list) else [])[:CMDS_PER_POLL]:
        t = time.time()
        RAN[:] = [x for x in RAN if x > t - 600]
        if len(RAN) >= CMDS_PER_10MIN:
            answer(c['id'], refuse)
            continue
        RAN.append(t)
        answer(c['id'], lambda c=c: run(c.get('command'), c.get('args')))


def answer(cid, fn):
    """Runs one command and posts its answer, scrubbed of paths and keys; one that waits for you (Browse) answers from its
    own thread when done."""
    try:
        ok, out = True, fn()
        if callable(out):
            return threading.Thread(target=answer, args=(cid, out), daemon=True).start()
    except Exception as e:
        ok, out = False, str(e) or type(e).__name__
    call('/done', json.dumps({'id': cid, 'ok': ok, 'result': config.scrub(clean(out))[:1400]}))
    LAST['ask'] = LAST['post'] = 0   # the board sees what changed at the next tick, 3 s on


def cli():
    """The command line: the launcher report.py in the app's folder runs this."""
    if '--selftest' in sys.argv:   # moved; refused here, since any other argument posts the board
        sys.exit('report.py has no --selftest now: its checks are python -I tests/report_checks.py')
    elif '--pick' in sys.argv:   # browse(): in its own process, so a picker nobody answers can be closed
        print(pick(sys.argv[-1]))
    else:
        body = payload(portal('/api/state'), setup(), read_workers())[0]
        print('posting %d bytes (cap %d)' % (len(body.encode()), MAX))
        print(post(body))
