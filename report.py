"""Sends your fleet board to the LSC4 map's sign-in mailbox, so the live map shows it to you, and only you, once you
sign in with GitHub there; and runs the commands you send from that board, which can do all this PC's settings page does.

On for a new install; an older settings.json without "report_to_map" keeps it off. Then the portal (portal/server.py) calls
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
And the Workers page (/api/workers) as numbers and states: each row of the agents' current batches, how each agent's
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
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
import config  # noqa: E402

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


# The Workers page's rows as short lists in this order (the board reads the order from 'cols'). Never 'why': a failed
# call's message stays on this PC. A row's batch and issue are its agent's.
W_COLS = ('addr', 'bytes', 'agent', 'worker', 'state', 'phase', 'since', 'start', 'last', 'best', 'compiles', 'replies', 'failed', 'tok',
          'secs', 'restarts', 'listings', 'local', 'empty')
W_AGENT = ('name', 'model', 'up', 'batch', 'issue', 'pr', 'loop', 'slots', 'pace', 'activity', 'spending', 'provider')
W_ORDER = ('running', 'stopped', 'error', 'exact', 'missed', 'queued', 'released')   # past MAX the last rows here go first


def workers_part(v):
    """/api/workers (portal/workers.py view()) as the board's Workers card draws it: each agent's totals, which stay right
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
    """This portal's Workers page data; None when it can't say (the board then says so)."""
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
route = lambda a: str(a.get('litellm_model') or a.get('api_model') or '') if a.get('connect') == 'litellm' else ''   # as config.litellm_config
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
            'tools': {w: dict({k: x[k] for k in x if k not in ('odd', 'never', 'stops', 'boxed', 'guide')}, odd_n=len(x['odd']),
                              never_n=len(x['never']))   # (whether this PC compiles in a sandbox stays here)
                      for w, x in tools_change(s).items()},
            # the map's asks waiting for an OK here; a path only as "waiting", never the path
            'wait': {k: '' if k.startswith('path_') else x.get('base_url') or x.get('value') or x.get('connect') or x.get('label')
                     or x.get('api_model') or x.get('agent') or ''   # (a key from the map: only which agent's)
                     for k, x in (v.get('wait') or {}).items()}}


TOOLS = {}   # (repo, its tools/ id, the OK'd commit) -> tools/ commits since, worked out once each


def git_out(*a, d=None):
    r = subprocess.run([config.exe('git'), '-C', d or config.WT, *a], capture_output=True, text=True, encoding='utf-8', errors='replace', creationflags=config.NOWIN)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[-200:])
    return r.stdout.strip()


def tools_change(s):
    """Each repo whose tools/ on main isn't the one this PC OK'd (config.tools_held): {'cpp'|'rust': {repo, tree, since,
    commits}}, commits newest first (up to 5; none when this clone lacks the history). Until this PC's own settings page
    OKs it, the fleet claims and compiles nothing and runs none of that repo's tools; the board shows why."""
    seen, out = config.tools_seen(), {}
    for w, d, k in (('cpp', config.WT, 'cpp_repo'), ('rust', config.RN, 'rust_repo')):
        t, was = config.tools_tree(d), seen.get(w) or {}
        if not config.tool_hold(w,d,t,was):
            continue
        key = (w, t, was.get('commit'))
        if key not in TOOLS:
            try:
                new = git_out('log', '-5', '--format=%h%x09%cs%x09%s', '%s..origin/main' % was['commit'], '--', *config.STEER, d=d).splitlines()
            except (KeyError, OSError, RuntimeError):
                new = []
            TOOLS[key] = [l.split('\t', 2) for l in new if l.count('\t') == 2]
        rows, oid = config.ODD_AT.get((d, 'origin/main')) or {'odd': [], 'never': []}, [x for x in t.split() if x.startswith('odd-')]
        out[w] = {'repo': s.get(k), 'tree': t, 'since': was.get('at', 0), 'commits': TOOLS[key],
                  # matches.csv rows with other flags, all of them as they are (the OK is for exactly these), unless OK'd
                  # already; and rows no OK can pass
                  'odd': rows['odd'] if oid and oid[0] not in was.get('tree', '').split() else [], 'never': rows['never'],
                  'flags_only': bool(was) and t.split()[:2] == was.get('tree', '').split()[:2],   # tools/ and guide as OK'd
                  # whether it stops the fleet until it's OK'd (config.tools_stopped); and with a sandbox, whether a new
                  # tools/ is already in use (from the next full check), so the page says what goes on meanwhile
                  'stops': w == 'rust' or bool(config.cpp_stop(t, was, s)),
                  'boxed': w == 'cpp' and bool(config.boxed(s)) and t.split()[:1] != was.get('tree', '').split()[:1],
                  'guide': w == 'cpp' and t.split()[1:2] != was.get('tree', '').split()[1:2]}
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
        p = subprocess.run([config.PY, '-I', os.path.abspath(__file__), '--pick', field], capture_output=True, text=True, encoding='utf-8',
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


def selftest():
    config.PINS = __import__('tempfile').mkdtemp() + '/pins.json'   # (never this PC's own)
    config.RUN = __import__('tempfile').mkdtemp().replace('\\', '/') + '/run'   # nor its copies: pin() removes every other copy there (12-14: this took the live XDK copy)
    got = clean({'cwd': 'C:\\x', 'a': ['ran F:/Users/billy/x.py ok', 'https://github.com/a/b/pull/1', '/c/Users/b/y',
                                       'C:\\Users\\b\\z', 'at \\\\pc\\share\\q', '12:30 / 3:00', 'http://127.0.0.1:11434/v1']})
    assert clean('cl at C:/Users/Jane Doe/xdk/cl.exe') == 'cl at [path]' and clean('image D:\\My Games\\GTA IV\\a.bin') == 'image [path]'
    assert got == {'a': ['ran [path]', 'https://github.com/a/b/pull/1', '[path]', '[path]', 'at [path]', '12:30 / 3:00', 'http://127.0.0.1:11434/v1']}, got
    # the review's cases: a path right after a colon, and file: links
    assert clean('code 2:/home/jane/k') == 'code 2:[path]'   # (after a colon)
    assert [clean(s) for s in ('error:C:/Users/Jane/x.cpp', 'at ab:/home/jane/k', 'open file:///C:/Users/Jane/k.json', 'FILE://pc/share/k',
                               'see file:/tmp/x', 'https://a.b/file:/x', 'ok: 3/4 equal')] == \
        ['error:[path]', 'at a[path]', 'open [path]', '[path]', 'see [path]', 'https://a.b/[path]', 'ok: 3/4 equal']
    st = {'me': 'x', 'alerts': [{'id': 1, 'kind': 'merged', 'title': 'ran C:\\a\\b'}], 'near': [['82000000', .9, '9/10', 'w', '3']],
          'mycpp': {'fns': 1, 'bytes': 2}, 'sizes': [{'label': 'up to 32 B', 'total': 3, 'held': {'open': 2}}], 'prs': {'cpp': {'prs': [{'state': 'MERGED', 'mergedAt': str(i)} for i in range(30)]}}, 'at': {'x': 1}, 'now': 5}
    body, dg = payload(json.loads(json.dumps(st)))
    got = json.loads(body)
    assert got['near'] == st['near'] and got['mycpp'] == st['mycpp'] and got['sizes'] == st['sizes'] and got['alerts'][0]['title'] == 'ran [path]', got
    assert len(got['prs']['cpp']['prs']) == 14 and 'feed' not in got, got
    assert payload(dict(json.loads(json.dumps(st)), at={'x': 2}, now=9))[1] == dg != payload(dict(json.loads(json.dumps(st)), me='y'))[1]
    row = lambda: {'addr': '82000000', 'compiles': [[i, 0, 9, 'compile', 0] for i in range(16)]}
    got = json.loads(payload({'agents': [{'name': 'muse', 'kind': 'harness', 'active': [row()] * 24, 'recent': [row()] * 10}]})[0])['agents'][0]
    assert len(got['active']) == 24 and len(got['recent']) == 10 and [c[0] for c in got['active'][0]['compiles']] == [13, 14, 15], got
    for cmd, args in (('set', {'agent': 'claude', 'jobs': 3, 'enabled': False, 'api_model': 'gpt-6-luna', 'max_tokens': ''}),
                      ('set', {'agent': 'local', 'base_url': 'http://127.0.0.1:11434/v1', 'connect': 'direct'}), ('add', {'preset': 'custom'}),
                      ('files', {'cpp_repo': 'a/b', 'max_prs': 3}), ('path', {'kid': '0123456789abcdef', 'ct': ['A' * 512]}),
                      ('browse', {'field': 'xdk'}), ('job', {'kind': 'check'}), ('job', {'kind': 'test', 'agent': 'a'}),
                      ('dropkey', {'agent': 'muse', 'key': 'muse_1'}), ('key', {'agent': 'a', 'kid': '0123456789abcdef', 'ct': ['A' * 512]})):
        assert check(cmd, args), (cmd, args)
    for cmd, args in (('rm', {}), ('start', {'x': 1}), ('set', {'agent': 'Claude', 'jobs': 1}), ('set', {'agent': 'a', 'jobs': 0}),
                      ('set', {'agent': 'a', 'jobs': True}), ('set', {'agent': 'a', 'model': 'x; rm -rf'}), ('restart', {}), ('stop', []),
                      ('set', {'agent': 'a'}), ('set', {'agent': 'a', 'base_url': 'file:///c:/x'}), ('files', {'xdk': 'C:/x'}), ('browse', {'field': 'xdk', 'pub': 'A' * 512}),
                      ('browse', {'field': 'cl', 'pub': 'A' * 512}), ('files', {'cpp_repo': 'a/b c'}), ('job', {'kind': 'test'}), ('job', {'kind': 'rm'}),
                      ('job', {'kind': 'check', 'agent': 'a'}), ('key', {'agent': 'a', 'kid': 'x', 'ct': ['A' * 512]}), ('dropkey', {'agent': 'a', 'key': '../k'}),
                      # the review's cases: a model a CLI would read as a switch (--share uploads the session), or an @mention
                      ('set', {'agent': 'a', 'api_model': '--share'}), ('set', {'agent': 'a', 'model': '-x'}), ('set', {'agent': 'a', 'litellm_model': '--help'}),
                      ('set', {'agent': 'a', 'model': '@octocat'}),
                      # round 9: a model LiteLLM would read as a secret of this PC's (its Test error quotes the model)
                      ('set', {'agent': 'a', 'api_model': 'os.environ/AWS_SECRET_ACCESS_KEY'}), ('set', {'agent': 'a', 'litellm_model': 'oidc/env/X'}),
                      ('set', {'agent': 'a', 'litellm_model': 'bedrock/OS.ENVIRON/X'}), ('set', {'agent': 'a', 'model': 'a/oidc/file/x'})):
        try:
            check(cmd, args)
            assert False, (cmd, args)
        except ValueError:
            pass
    # the lock: a key sealed the way the browser seals it (RSA-OAEP, SHA-256) opens here, a changed byte doesn't
    import tempfile
    keep = KEYFILE
    with tempfile.TemporaryDirectory() as d:
        globals()['KEYFILE'] = d + '/k.json'
        PAIR.clear()
        n, e = keypair()[0], 65537
        msg = json.dumps({'agent': 'a', 'to': 'direct https://x/v1 ', 'key': 'sk-' + 'k' * 400, 't': 1}).encode()
        ct = [lock(n.to_bytes(384, 'big'), msg[i:i + 318]) for i in range(0, len(msg), 318)]   # as the browser locks: 318-byte blocks
        assert len(ct) == 2 and check('key', {'agent': 'a', 'kid': public()['kid'], 'ct': ct})
        assert unseal(public()['kid'], ct)['key'] == 'sk-' + 'k' * 400
        assert fingerprint().replace(' ', '').lower()[:16] == public()['kid'] and len(fingerprint()) == 24   # what the board compares
        bad = unb64u(ct[0])
        for c in (b64u(bad[:-1] + bytes([bad[-1] ^ 1])), b64u(bad[:383])):
            try:
                unseal(public()['kid'], [c])
                assert False
            except ValueError:
                pass
        PAIR.clear()
        globals()['KEYFILE'] = keep
    old = [{'name': 'a', 'connect': 'direct', 'base_url': 'https://x/v1', 'keys': [{'name': 'a_1', 'set': True}]}, {'name': 'b', 'connect': 'direct', 'base_url': 'https://evil/v1'}]
    guard(old, [dict(old[0], jobs=4), old[1]])
    for new in ([dict(old[0], base_url='https://evil/v1')], [dict(old[1], name='a'), dict(old[0], name='b')], [dict(old[0], connect='litellm')]):
        try:
            guard(old, new)
            assert False, new
        except ValueError:
            pass
    selftest_wait()
    selftest_found()
    selftest_pair()
    selftest_tools()
    selftest_workers()
    print('report selftest ok')


def selftest_workers():
    """The Workers card: numbers and states only, and under MAX however many rows the batches have."""
    t, S = 1e9, W_COLS.index('state')
    row = lambda a, st, **k: dict({'addr': a, 'bytes': 64, 'agent': 'muse', 'worker': 'muse', 'issue': '7', 'batch': 3, 'state': st}, **k)
    v = {'now': t, 'span': 300, 'machine': {'cpu': 12, 'free': 20.5, 'total': 32},
         'agents': [{'name': 'muse', 'model': 'm', 'up': True, 'batch': 3, 'slots': 8, 'key': 'sk-' + 'k' * 40, 'provider': {'codes': {'429': 3}}}],
         'rows': [row('82000000', 'exact', compiles=4, replies=5, tok=[10, 5], failed=None, last=t - 50.5),
                  row('82000004', 'running', phase='failed', why='429 Too Many Requests for org-SECRET at C:/Users/Jane/x', since=t - 3.2, start=t - 90,
                      last=t - 3, compiles=2, replies=2, failed=1, tok=[20, 9], best=[3, 9]),
                  row('82000008', 'queued')]}
    W = workers_part(v)
    assert [r[0] for r in W['rows']] == ['82000004', '82000000', '82000008'] and W['rows'][2] == ['82000008', 64, 'muse', 'muse', 'queued'], W
    assert W['rows'][0][W_COLS.index('since')] == t - 3 and W['tot']['muse'] == dict(dict.fromkeys(W_ORDER, 0), running=1, exact=1, queued=1,
                                                                                     compiles=6, replies=7, tin=30, tout=14, failed=1, known=1), W
    body = payload({}, None, v)[0]
    for never in ('Too Many', 'SECRET', 'Jane', 'kkkk', 'why', '"key"'):   # a failed call's message, a path, a key
        assert never not in body, never
    assert json.loads(body)['workers']['agents'][0]['provider'] == {'codes': {'429': 3}} and json.loads(payload({})[0])['workers'] is None
    # 3000 rows come to ~250 KB: past MAX the rows go, running ones last, and the totals still count them all
    lots = dict(v, rows=[row('82%06X' % (4 * i), ('running', 'exact', 'queued')[i % 3], tok=[i, i], compiles=1, start=t - i, last=t - i,
                             best=[i % 9, 9], phase='ask', since=t) for i in range(3000)])
    body, dg = payload({}, None, lots)
    W = json.loads(body)['workers']
    assert len(body.encode()) <= MAX and W['cut'] > 0 and len(W['rows']) + W['cut'] == 3000 and W['tot']['muse']['running'] == 1000, (len(body), W['cut'])
    assert {r[S] for r in W['rows'][:1000]} == {'running'} and 'running' not in {r[S] for r in W['rows'][1000:]}
    assert payload({}, None, dict(lots, now=t + 3, machine={'cpu': 99}))[1] == dg != payload({}, None, v)[1]   # CPU or the time alone: no change
    assert json.loads(payload({'agents': [{'kind': 'harness', 'name': 'x' * MAX}]}, None, v)[0])['workers'] is False   # not even its totals fit


def selftest_found():
    """The board learns only whether a path is what its field needs: never whether anything else exists."""
    import tempfile
    d = tempfile.mkdtemp()
    os.makedirs(d + '/xdk/bin/win32')
    open(d + '/xdk/bin/win32/cl.exe', 'wb').close()
    with open(d + '/image.bin', 'wb') as f:
        f.write(b'MZ'); f.truncate(config.IMAGE_SIZE)
    with open(d + '/short.bin', 'wb') as f:
        f.write(b'MZ' + b'0' * 100)
    assert found('xdk', d + '/xdk') == found('xdk', d + '/xdk/') == found('image', d + '/image.bin') == 'found'
    assert found('xdk', '') == found('image', '') == 'unset'
    for k, q in (('xdk', d), ('xdk', d + '/none'), ('xdk', d + '/image.bin'), ('image', d + '/short.bin'), ('image', d + '/none'),
                 ('image', d), ('image', d + '/xdk/bin/win32/cl.exe')):
        assert found(k, q) == 'wrong', (k, q)   # there or not: the same answer


def selftest_tools():
    """The tools/ hold: Set up or Start records each repo's tools/ once; a later change on main holds the fleet
    (config.tools_held) and shows its commits, newest first, until this PC's page OKs that very tools/. Start again
    (which the map can press) OKs nothing."""
    import shutil, tempfile
    d, r, old = tempfile.mkdtemp(), tempfile.mkdtemp(), (config.WT, config.RN, config.TOOLS_SEEN)
    def commit(repo, path, text, msg):
        os.makedirs(os.path.dirname(repo + '/' + path), exist_ok=True)
        open(repo + '/' + path, 'w').write(text)
        for a in (['add', '-A'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', msg], ['update-ref', 'refs/remotes/origin/main', 'HEAD']):
            subprocess.run(['git', '-C', repo, *a], capture_output=True, check=True)
    try:
        config.WT, config.RN, config.TOOLS_SEEN = d, r, d + '/seen.json'
        for x in (d, r):
            subprocess.run(['git', 'init', '-q', x], capture_output=True, check=True)
            commit(x, 'tools/match.py', 'a', 'first')
        TOOLS.clear()
        assert sorted(config.tools_held()) == ['cpp', 'rust'] and tools_change({})['rust']['since'] == 0   # never recorded: held
        config.tools_record()   # Set up repos / Start fleet
        assert config.tools_held() == [] and tools_change({}) == {}
        commit(d, 'src/x.cpp', 'b', 'not tools')
        assert config.tools_held() == [] and tools_change({}) == {}
        commit(d, 'tools/match.py', 'c', 'match.py: runs more')
        commit(d, 'tools/sub/y.py', 'd', 'y.py added')
        commit(r, 'tools/nextbatch.py', 'e', 'nextbatch: new')
        assert config.tools_held() == ['cpp', 'rust']
        t = tools_change({'cpp_repo': 'a/b'})
        assert [c[2] for c in t['cpp']['commits']] == ['y.py added', 'match.py: runs more'] and t['cpp']['repo'] == 'a/b' and t['cpp']['since'] > 0, t
        assert not t['cpp']['flags_only'] and not t['rust']['flags_only']
        kb = config.boxed
        try:   # what stops the fleet meanwhile (config.tools_stopped), for the page to say
            config.boxed = lambda s=None: ''   # no sandbox: the new match.py would run on this PC
            assert t['cpp']['stops'] and t['rust']['stops'] and not t['cpp']['boxed'] and not t['cpp']['guide']
            t2 = tools_change({})
            assert t2['cpp']['stops'] and not t2['cpp']['boxed']
            config.boxed = lambda s=None: 'img'   # with one it runs only in the container: the fleet goes on with it
            t2 = tools_change({})
            assert not t2['cpp']['stops'] and t2['cpp']['boxed'] and not t2['cpp']['guide'] and t2['rust']['stops'] and not t2['rust']['boxed']
        finally:
            config.boxed = kb
        config.tools_record()   # Start fleet again (the map can press it): OKs nothing
        assert config.tools_held() == ['cpp', 'rust']
        try:
            config.tools_record({'cpp': t['cpp']['tree'], 'rust': '0' * 40}); assert False   # not what main has now
        except ValueError as e:
            assert 'changed again' in str(e)
        config.tools_record({'cpp': t['cpp']['tree']})   # OK on this PC's page, for what it showed
        assert config.tools_held() == ['rust'] and list(tools_change({})) == ['rust']
        config.tools_record({'rust': t['rust']['tree']})
        assert config.tools_held() == [] and tools_change({}) == {}
        commit(d, 'HOW-TO-MATCH.md', 'match like this', 'guide: new rule')   # the guide the AI is told: held the same way
        assert config.tools_held() == ['cpp'] and [c[2] for c in tools_change({})['cpp']['commits']] == ['guide: new rule']
        assert tools_change({})['cpp']['guide'] and not tools_change({})['cpp']['stops'] and config.tools_stopped() == []   # the OK'd guide goes on
        config.tools_record({'cpp': tools_change({})['cpp']['tree']})
        commit(d, 'HOW-TO-MATCH.md', 'match like that', 'guide: changed')
        assert config.tools_held() == ['cpp']
        config.tools_record({'cpp': tools_change({})['cpp']['tree']})
        assert config.tools_held() == []
        # the review's flags case: matches.csv rows with other flags wait for the same OK (match.py puts them on cl's line)
        commit(d, 'matches.csv', 'address,symbol,flags\n82000000,a,/O2\n82000010,b,/O2 /GR\n', 'rows')
        assert config.tools_held() == [] and config.flags_held(d) == '' and tools_change({}) == {}
        commit(d, 'matches.csv', 'address,symbol,flags\r\n82000000,a,/O2\r\n82000010,b,/O2 /FA /Fa..\\..\\start.cmd\r\n', 'odd row')
        t = tools_change({})
        assert config.tools_held() == ['cpp'] and t['cpp']['odd'] == [] and t['cpp']['never'][0][:2] == ['82000010', '/O2 /FA /Fa..\\..\\start.cmd'], t
        try:
            config.tools_record({'cpp': t['cpp']['tree']}); assert False   # no OK passes a row that names files
        except ValueError as e:
            assert 'no OK can pass' in str(e)
        assert 'no OK can pass' in config.flags_held(d)
        commit(d, 'matches.csv', 'address,symbol,flags\r\n82000000,a,/O2\r\n82000010,b,/O2 /Od /Oy-\r\n', 'odd row')
        t = tools_change({})
        assert config.tools_held() == ['cpp'] and t['cpp']['odd'] == [['82000010', '/O2 /Od /Oy-']] and t['cpp']['never'] == [], t
        assert t['cpp']['flags_only']   # the page and board say matches.csv, not tools/
        assert "aren't /O1" in config.flags_held(d)   # the clone's own file, as match.py reads it
        os.remove(config.TOOLS_SEEN); config.tools_record()   # a first Set up or Start never OKs them
        assert config.tools_held() == ['cpp'] and config.flags_held(d)
        config.tools_record({'cpp': t['cpp']['tree']})   # this PC's page OKs what it showed
        assert config.tools_held() == [] and config.flags_held(d) == '' and tools_change({}) == {}
        open(d + '/matches.csv', 'a').write('82000020,c,/O1 /FIx.h\n')   # one more in the clone's file: held again
        assert config.flags_held(d)
        long = '/O2' + ' /Oy' * 30   # the review's page case: every odd row, whole, as the file has it
        commit(d, 'matches.csv', 'address,symbol,flags\n' + ''.join('820000%02X,s,%s\n' % (i * 16, long) for i in range(12)), 'many odd rows')
        t = tools_change({})
        assert len(t['cpp']['odd']) == 12 and t['cpp']['odd'][11] == ['820000B0', long] and t['cpp']['never'] == [], t
    finally:
        config.WT, config.RN, config.TOOLS_SEEN = old
        TOOLS.clear()
        shutil.rmtree(d, ignore_errors=True); shutil.rmtree(r, ignore_errors=True)


def selftest_pair():
    """Pairing: only the board's one-time code goes, never gh's token; then only this PC's own token; signed out or not
    paired, nothing at all."""
    global send, PAIRED
    import tempfile, io
    keep, sent = (send, PAIRED), []
    PAIRED = tempfile.mkdtemp() + '/pc.json'
    def fake(path, body, tok=None):
        sent.append((path, body, tok))
        if path == '/pair' and json.loads(body)['code'] == 'MAQQRRYX':   # a code from someone else's board
            return {'token': 'lsc4pc_' + 'm' * 43, 'login': 'mallory'}
        if path == '/pair' and json.loads(body)['code'] == 'W8TQ2NNP':   # you have a PC paired already: this one waits for its OK
            return {'token': 'lsc4pc_' + 'w' * 43, 'login': 'alice', 'waiting': True}
        if path == '/pair':
            if json.loads(body) != {'code': 'K7QF3XPM', 'fp': fingerprint()}:
                raise urllib.error.HTTPError(URL + path, 401, 'no', {}, io.BytesIO(b'{"error":"that pairing code is wrong, used or expired"}'))
            return {'token': 'lsc4pc_' + 'a' * 43, 'login': 'alice'}
        if tok == 'lsc4pc_dead':
            raise urllib.error.HTTPError(URL + path, 401, 'out', {}, io.BytesIO(b'{"error":"signed out","out":true}'))
        if tok == 'lsc4pc_' + 'w' * 43:
            raise urllib.error.HTTPError(URL + path, 401, 'wait', {}, io.BytesIO(b'{"error":"this PC waits for an OK","waiting":true}'))
        return {'login': 'alice', 'cmds': [], 'next': 30}
    send, me = fake, config.me
    config.me = lambda: 'Alice'   # this PC's gh login
    try:
        for c in ('', 'K7QF', 'K7QF-3XP0', 'gho_' + 'x' * 36):   # not a code: nothing goes out
            try:
                pair(c); assert False, c
            except ValueError:
                pass
        assert not sent
        try:
            call('/pending'); assert False
        except RuntimeError as e:
            assert 'not paired' in str(e) and not sent   # not paired: nothing is sent at all
        try:
            pair('ZZZZ-ZZZZ'); assert False
        except ValueError as e:
            assert 'wrong, used or expired' in str(e) and not paired()
        try:
            pair('MAQQ-RRYX'); assert False   # another account's code: refused, and its token dropped at once
        except ValueError as e:
            assert '"mallory"' in str(e) and 'as Alice' in str(e) and not paired() and sent[-1] == ('/unpair', '{}', 'lsc4pc_' + 'm' * 43)
        assert pair(' k7qf-3xpm ') == 'alice' and sent[-1] == ('/pair', json.dumps({'code': 'K7QF3XPM', 'fp': fingerprint()}), None)   # no Authorization at all
        call('/pending'); call('/report', '{}')
        assert [t for _, _, t in sent[-2:]] == ['lsc4pc_' + 'a' * 43] * 2
        assert map_state()['paired'] and map_state()['login'] == 'alice' and 'token' not in map_state()
        paired({'token': 'lsc4pc_dead', 'login': 'alice'})   # "Sign out all my PCs" on the board
        try:
            call('/pending'); assert False
        except RuntimeError:
            pass
        assert paired()['out'] == 'signed out from the map' and not paired().get('token')
        n = len(sent)
        try:
            call('/pending'); assert False
        except RuntimeError as e:
            assert 'signed out' in str(e) and len(sent) == n   # signed out: nothing is sent at all
        pair('K7QF3XPM'); sign_out()
        assert sent[-1][0] == '/unpair' and sent[-1][2] == 'lsc4pc_' + 'a' * 43 and paired()['out'] == 'signed out on this PC'
        assert pair('W8TQ-2NNP') == 'alice' and map_state()['waiting'] and map_state()['paired']   # waits for the other PC's OK
        try:
            call('/pending'); assert False
        except RuntimeError as e:
            assert 'waits for an OK' in str(e) and paired().get('token') and not paired().get('out')   # kept, not signed out
        polled({'login': 'alice'})   # it was OK'd: the mailbox answers it now
        assert not map_state()['waiting'] and paired().get('token')
        keep_w, WAIT_ = globals()['WAIT'], tempfile.mkdtemp() + '/w.json'
        globals()['WAIT'] = WAIT_
        try:   # the PCs paired as you after this one: each an ask on this PC's page, gone when the map drops it
            polled({'asks': [{'id': '0123456789ab', 'at': 5, 'fp': 'AB12 CD34 EF56 0789 ABCD'}, {'id': '../x', 'at': 1}, {'id': 'abcdefabcdef', 'at': '1'}, 'x',
                             {'id': '0123456789ac', 'at': 6, 'fp': '<b>AB12</b>'}]})   # each with the lock its PC sent, to compare
            assert waits() == {'pair_0123456789ab': {'id': '0123456789ab', 'at': 5, 'fp': 'AB12 CD34 EF56 0789 ABCD'},
                               'pair_0123456789ac': {'id': '0123456789ac', 'at': 6, 'fp': ''}}, waits()
            polled({'asks': [{'id': '0123456789ab', 'at': 5}]}); assert list(waits()) == ['pair_0123456789ab']
            polled({}); assert waits() == {}
            paired({'token': 'lsc4pc_' + 'a' * 43, 'login': 'alice'})   # (the stand-in mailbox still holds the w token back)
            pair_ok('0123456789ab', 'yes')
            assert sent[-1] == ('/pair-ok', '{"id": "0123456789ab", "ok": false}', paired()['token'])   # only True is an OK
        finally:
            globals()['WAIT'] = keep_w
    finally:
        send, PAIRED = keep
        config.me = me


def selftest_wait():
    """From the map, what could send the work elsewhere or run tools here waits for an OK on this PC: an address that
    isn't a model port here or a provider's own, a repo that isn't the project's, the XDK folder or game image, and an
    AI app on this PC (*-cli). A key can't be env:NAME. Browse opens once a minute. Only the fleet's cards are posted."""
    global portal, WAIT, unseal
    P = {'openai': {'base_url': 'https://api.openai.com/v1', 'connect': 'direct', 'label': 'OpenAI'}, 'custom': {'base_url': '', 'connect': 'direct', 'label': 'Custom'},
         'opencode-free': {'connect': 'opencode-cli', 'label': 'OpenCode free models'}}
    assert near('', P) and near('http://127.0.0.1:11434/v1', P) and near('http://localhost:1234/v1', P) and near('http://127.0.0.1:4101/v1', P)
    assert near('https://api.openai.com/v1/', P)
    for u in ('https://evil.example/v1', 'http://127.0.0.1@evil.example/v1', 'http://127.0.0.1.evil.example/v1', 'http://localhost#@evil/v1',
              'https://api.openai.com.evil/v1', 'http://localhost:80@evil/v1', 'http://[::1]@evil/v1',
              'http://localhost:8000', 'http://127.0.0.1:8787/api', 'http://127.0.0.1/v1', 'http://127.0.0.1:6379'):   # other services here
        assert not near(u, P), u
    import tempfile
    keep, saved, ags = (portal, WAIT, unseal), [], [{'name': 'b', 'connect': 'direct', 'base_url': '', 'keys': []}]
    cfg = {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp', 'rust_repo': 'LSC4Team/large-steal-car-4', 'xdk': 'C:/xdk', 'image': ''}
    portal = lambda path, body=None: (body and saved.append(body)) or {'settings': dict(cfg, agents=ags), 'presets': P}
    WAIT = tempfile.mkdtemp() + '/w.json'
    try:
        out = run('set', {'agent': 'b', 'base_url': 'https://evil.example/v1', 'jobs': 2})
        assert 'waits for OK' in out and saved[-1]['agents'][0]['base_url'] == '' and saved[-1]['agents'][0]['jobs'] == 2, out
        assert waits()['b']['base_url'] == 'https://evil.example/v1'
        run('set', {'agent': 'b', 'base_url': 'http://127.0.0.1:11434/v1'})
        assert saved[-1]['agents'][0]['base_url'] == 'http://127.0.0.1:11434/v1' and waits() == {}
        out = run('files', {'cpp_repo': 'someone/evil', 'max_prs': 2})   # repos: only the project's own go through
        assert saved[-1] == {'max_prs': 2} and waits()['cpp_repo']['value'] == 'someone/evil' and 'waits for OK' in out, out
        cfg['cpp_repo'] = 'someone/other'
        run('files', {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp'})   # back to the project's own: no ask, and the old ask goes
        assert saved[-1] == {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp'}
        assert 'cpp_repo' not in waits(), waits()
        cfg['portal_port'] = 8787   # the review's port case: start.cmd opens this PC's page with its pass there, so a new one waits
        out = run('files', {'portal_port': 8799, 'max_prs': 3})
        assert saved[-1] == {'max_prs': 3} and waits()['portal_port']['value'] == 8799 and 'waits for OK' in out, out
        run('files', {'portal_port': 8787})   # back to the one it has: no ask, and the old ask goes
        assert 'portal_port' not in waits(), waits()
        # an AI app on this PC: adding one, or switching an agent to one, waits; the rest of that save goes through
        n = len(saved)
        out = run('add', {'preset': 'opencode-free'})
        assert 'waits for OK' in out and len(saved) == n and waits()['add_opencode-free']['preset'] == 'opencode-free', out
        out = run('set', {'agent': 'b', 'connect': 'codex-cli', 'api_model': 'gpt-5', 'jobs': 3})
        assert 'waits for OK' in out and saved[-1]['agents'][0]['connect'] == 'direct' and saved[-1]['agents'][0]['jobs'] == 3, out
        assert waits()['cli_b']['connect'] == 'codex-cli'
        run('set', {'agent': 'b', 'connect': 'direct'})   # a newer choice: the old ask goes
        assert 'cli_b' not in waits()
        out = run('set', {'agent': 'b', 'litellm_model': 'openai/x', 'jobs': 4})   # LiteLLM's model picks the provider: waits too
        assert 'LiteLLM route (none) waits for OK' in out and saved[-1]['agents'][0].get('litellm_model', '') == '' and saved[-1]['agents'][0]['jobs'] == 4, out
        assert waits()['lm_b'] == {'litellm_model': 'openai/x', 'route': '', 'at': waits()['lm_b']['at']}
        run('set', {'agent': 'b', 'litellm_model': ''})   # a newer ask, for what it has now: the old ask goes
        assert 'lm_b' not in waits()
        # the review's route case: config.litellm_config routes by api_model when litellm_model is empty. A switch to
        # LiteLLM waits with its route, and so does a new api_model once it's on LiteLLM; elsewhere api_model is a model name
        out = run('set', {'agent': 'b', 'connect': 'litellm', 'api_model': 'vertex_ai/gemini-pro', 'jobs': 5})
        assert 'LiteLLM route vertex_ai/gemini-pro waits for OK' in out and saved[-1]['agents'][0]['connect'] == 'direct', out
        assert saved[-1]['agents'][0].get('api_model', '') == '' and saved[-1]['agents'][0]['jobs'] == 5
        assert waits()['lm_b'] == {'connect': 'litellm', 'api_model': 'vertex_ai/gemini-pro', 'route': 'vertex_ai/gemini-pro', 'at': waits()['lm_b']['at']}
        ags[0]['api_model'] = 'vertex_ai/x'   # set while it was direct, then a bare switch: waits with the route it gives
        run('set', {'agent': 'b', 'connect': 'litellm'})
        assert saved[-1]['agents'][0]['connect'] == 'direct' and waits()['lm_b'] == {'connect': 'litellm', 'route': 'vertex_ai/x', 'at': waits()['lm_b']['at']}
        run('set', {'agent': 'b', 'api_model': 'gpt-5'})   # still direct: a model name, saved; the switch's ask goes
        assert saved[-1]['agents'][0]['api_model'] == 'gpt-5' and 'lm_b' not in waits()
        ags[:] = [{'name': 'b', 'connect': 'litellm', 'base_url': '', 'api_model': 'openrouter/x', 'keys': [{'name': 'b_1', 'set': True}]}]
        for ch in ({'api_model': 'bedrock/converse/y'}, {'litellm_model': 'bedrock/y'}, {'connect': 'direct'}):
            try:   # with keys: its route is where they go, so the map can't change it
                run('set', dict(ch, agent='b')); assert False, ch
            except ValueError as e:
                assert 'has keys' in str(e)
        ags[0]['litellm_model'] = 'openrouter/x'
        out = run('set', {'agent': 'b', 'api_model': 'y'})   # keys and a route of its own: the keys' model, which waits
        assert 'lm_b' not in waits() and saved[-1]['agents'][0]['api_model'] == 'openrouter/x' and 'model y waits for OK' in out, out
        assert waits()['model_b'] == {'api_model': 'y', 'was': 'openrouter/x', 'at': waits()['model_b']['at']}
        run('set', {'agent': 'b', 'api_model': 'openrouter/x'})   # set back: the ask goes
        assert 'model_b' not in waits()
        del ags[0]['litellm_model']
        ags[0]['keys'] = []   # on LiteLLM with no keys: a new model id is a new route, and waits
        run('set', {'agent': 'b', 'api_model': 'bedrock/converse/y'})
        assert saved[-1]['agents'][0]['api_model'] == 'openrouter/x' and waits()['lm_b']['route'] == 'bedrock/converse/y' and 'connect' not in waits()['lm_b']
        waits({})
        assert dest(ags[0]) == 'litellm  openrouter/x' and dest(dict(ags[0], connect='direct')) == 'direct  ' and \
            dest({'connect': 'direct', 'litellm_model': 'z'}) == 'direct  z'   # unchanged for an agent off LiteLLM
        ags[:] = [{'name': 'b', 'connect': 'direct', 'base_url': '', 'keys': []}]
        new = add_agent(ags, config.PRESETS, 'mikus')[0][-1]   # a preset's own settings come with it
        assert (new['loop'], new['jobs'], new['usd_per_hour'], new['stream']) == ('search', 10, 13, True), new
        assert add_agent(ags, P, 'opencode-free')[1] == 'opencodefree' and add_agent(ags, P, 'opencode-free')[0][-1]['connect'] == 'opencode-cli'
        # paths: typed on the map they wait; the board learns only that one waits, never the path
        opened = {}
        unseal = lambda k, ct: opened['o']
        globals()['USED'].clear()
        opened['o'] = {'f': 'image', 'p': 'D:\\x\\image.bin', 't': time.time()}
        n = len(saved)
        out = run('path', {'kid': '0' * 16, 'ct': ['B' * 512]})
        assert 'waits for OK' in out and len(saved) == n and waits()['path_image']['value'] == 'D:/x/image.bin', out
        v = {'settings': dict(cfg, agents=ags), 'presets': P, 'wait': waits()}
        globals()['portal'] = lambda path, body=None: v if path == '/api/settings' and body is None else (body and saved.append(body)) or v
        assert setup()['wait']['path_image'] == '' and 'D:' not in json.dumps(setup())
        tc, globals()['tools_change'] = tools_change, lambda s: {'cpp': {'commits': [['abc1234', '2026-12-13', 'match.py: x']],
                                                                         'odd': [['82000000', '/Od']] * 3, 'never': [['', '', 'x']],
                                                                         'stops': False, 'boxed': True, 'guide': False}}
        assert setup()['tools']['cpp'] == {'commits': [['abc1234', '2026-12-13', 'match.py: x']], 'odd_n': 3, 'never_n': 1}   # counts only
        # (and never whether this PC compiles in a sandbox)
        globals()['tools_change'] = tc
        globals()['portal'] = lambda path, body=None: (body and saved.append(body)) or {'settings': dict(cfg, agents=ags), 'presets': P}
        opened['o'] = {'f': 'xdk', 'p': '', 't': time.time()}   # emptying a path needs no OK
        run('path', {'kid': '0' * 16, 'ct': ['C' * 512]})
        assert saved[-1] == {'xdk': ''}
        # a key from the map is never env:NAME
        ags[0].update(base_url='https://api.openai.com/v1')
        opened['o'] = {'agent': 'b', 'to': dest(ags[0]), 'key': 'env:GH_TOKEN', 't': time.time()}
        try:
            run('key', {'agent': 'b', 'kid': '0' * 16, 'ct': ['D' * 512]}); assert False
        except ValueError as e:
            assert 'env:NAME' in str(e) and not any(x.get('value') == 'env:GH_TOKEN' for x in saved)
        opened['o'] = dict(opened['o'], key=' ENV:aws_secret_access_key ')
        try:
            run('key', {'agent': 'b', 'kid': '0' * 16, 'ct': ['E' * 512]}); assert False
        except ValueError:
            pass
        # the review's key case: a key from the map is saved only once this PC's page OKs it, for the agent, model and address shown
        n, ags[0]['api_model'] = len(saved), 'gpt-5'
        opened['o'] = {'agent': 'b', 'to': dest(ags[0]), 'key': 'sk-test-0123456789', 't': time.time()}
        out = run('key', {'agent': 'b', 'kid': '0' * 16, 'ct': ['F' * 512]})
        k = [x for x in waits() if x.startswith('addkey_')]
        assert 'waits for OK' in out and len(saved) == n and len(k) == 1 and 'sk-test' not in json.dumps(waits()), out
        assert waits()[k[0]] == {'agent': 'b', 'model': 'gpt-5', 'to': dest(ags[0]), 'kid': '0' * 16, 'ct': ['F' * 512], 'at': waits()[k[0]]['at']}
        assert shown(waits()[k[0]]) == {x: y for x, y in waits()[k[0]].items() if x != 'ct'}
        p, globals()['portal'] = portal, lambda path, body=None: {'settings': dict(cfg, agents=ags), 'presets': P,
                                                                  'wait': dict(waits(), model_b={'api_model': 'y', 'at': 1}, portal_port={'value': 8790, 'at': 1})}
        assert {x: y for x, y in setup()['wait'].items() if x in (k[0], 'model_b', 'portal_port')} == {k[0]: 'b', 'model_b': 'y', 'portal_port': 8790}
        globals()['portal'] = p
        w = waits(); w.pop(k[0]); waits(w)
        # Browse: once a minute at most; the path stays on this PC
        PICKED[0] = 0
        assert callable(run('browse', {'field': 'xdk'}))
        try:
            run('browse', {'field': 'image'}); assert False
        except ValueError as e:
            assert 'once a minute' in str(e)
        ags[0]['keys'] = [{'name': 'b_1', 'set': True}]   # an agent with keys: never held, refused (guard)
        try:
            run('set', {'agent': 'b', 'base_url': 'https://evil.example/v1'}); assert False
        except ValueError as e:
            assert 'has keys' in str(e)
        n = len(saved)
        out = run('dropkey', {'agent': 'b', 'key': 'b_1'})   # a key removed from the map: only once it's OK'd here
        assert 'waits for OK' in out and len(saved) == n and waits()['drop_b_1']['agent'] == 'b' and waits()['drop_b_1']['key'] == 'b_1', out
    finally:
        portal, WAIT, unseal = keep
        PICKED[0] = 0
    # only the fleet's own agent cards go to the map: never another Codex or Claude session's text
    st = {'agents': [{'kind': 'harness', 'name': 'muse'}, {'kind': 'codex', 'name': 'Codex', 'threads': [{'said': 'the prod DB password is Hunter2Prod'}]},
                     {'kind': 'claude', 'name': 'Claude', 'said': 'x'}]}
    body = payload(st)[0]
    assert json.loads(body)['agents'] == [{'kind': 'harness', 'name': 'muse'}] and 'Hunter2Prod' not in body
    got, keep = [], answer   # a poll that brings a flood of commands: CMDS_PER_POLL of them run, no more
    def fake(cid, fn):
        try:
            got.append((cid, fn.__name__ == 'refuse' and fn()))
        except ValueError as e:
            got.append((cid, str(e)))
    globals()['answer'] = fake
    try:
        RAN.clear()
        handle([{'id': 'c%d' % i, 'command': 'stop', 'args': {}} for i in range(25)])
        assert [c for c, _ in got] == ['c%d' % i for i in range(CMDS_PER_POLL)] and len(RAN) == CMDS_PER_POLL
        for p in range(3):   # the review's case: a map that hands out more than its own cap, poll after poll
            handle([{'id': 'p%d_%d' % (p, i), 'command': 'stop', 'args': {}} for i in range(CMDS_PER_POLL)])
        ran = [c for c, said in got if not said]
        assert len(ran) == CMDS_PER_10MIN and all('over 30 commands in 10 minutes' in said for c, said in got[CMDS_PER_10MIN:]), got
        RAN[:] = [x - 601 for x in RAN]   # 10 minutes on
        got.clear(); handle([{'id': 'n', 'command': 'stop', 'args': {}}])
        assert got == [('n', False)]
    finally:
        globals()['answer'] = keep
        RAN.clear()


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        with config.scratch():
            selftest()
    elif '--pick' in sys.argv:   # browse(): in its own process, so a picker nobody answers can be closed
        print(pick(sys.argv[-1]))
    else:
        body = payload(portal('/api/state'), setup(), read_workers())[0]
        print('posting %d bytes (cap %d)' % (len(body.encode()), MAX))
        print(post(body))
