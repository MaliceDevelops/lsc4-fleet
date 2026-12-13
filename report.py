"""Sends your fleet board to the LSC4 map's sign-in mailbox, so the live map shows it to you, and only you, once you
sign in with GitHub there; and runs the commands you send from that board, which can do all this PC's settings page does.

On for a new install; an older settings.json without "report_to_map" keeps it off. Then the portal (portal/server.py) calls
tick() every 3 s while it runs. How often it talks to the mailbox depends on the board (the mailbox's "next"):
  closed       asks for commands every 30 s; posts the board only when it changed, at most every 5 minutes, and at least
               every 15 (a new PR alert goes at once)
  open         posts every 15 s
  just pressed asks every 3 s for a minute after a button press, and posts each change
`python -I report.py` posts once now, flag or not, and prints the mailbox's answer (it runs no commands).

What goes: the portal's own /api/state without the team feed (agent cards, batch timeline, PR slots, usage bars, PR
merge/close alerts, closest misses, the code size of your merged C++), and from /api/settings all the settings page shows
except keys and paths: each agent's fields and its key names (saved or empty), the providers to add, your GitHub
account, the repos, port and PR limit, the Setup check and agents' Test and Dry-run logs, which agents run, whether
state/fleet.stop is there, and the XDK folder and game image only as found or not found. Local file paths are blanked
everywhere and it all goes through config.scrub first. Your gh token goes only in the Authorization header, to prove
which GitHub account the board belongs to; the mailbox keeps a hash of it, never the token.

Keys typed on the map come locked to this PC: it makes an RSA-3072 key pair once (state/map_key.json, the private half
never leaves this PC) and posts only the public half. The browser locks each key with RSA-OAEP (SHA-256) to it, together
with the agent's name, the address its keys go to and the time; the mailbox only ever holds that. Here it opens it,
checks those three and stores the key through /api/key, as the settings page does. No key is ever sent back.

Commands: only the ones in ARGS, checked here again, and each runs only through this portal's own API (the same calls
its pages make). From the map, an agent that has keys can't change where they go (connection, API address, LiteLLM
model) or its name: remove its keys first. Paths must be on a drive letter (never \\\\server\\share). The mailbox drops a
command nobody picked up in 2 minutes. With a file state/map.dryrun there, start and restart only say what they would do.
LSC4_SIGNIN in the environment points it at another mailbox (a preview Worker).
"""
import base64, hashlib, hmac, json, os, re, secrets, subprocess, sys, threading, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
import config  # noqa: E402

URL = os.environ.get('LSC4_SIGNIN') or 'https://lsc4-signin.billy-60b.workers.dev'
MAP = 'https://pvcpc.github.io/lsc4-lb-5280d8db0d/'   # the map whose Fleet tab shows this board (start.cmd opens it)
KEEP = ('me', 'at', 'err', 'now', 'agents', 'fleet', 'usage', 'prs', 'alerts', 'near', 'mycpp', 'setup')
MAX = 65536   # the mailbox's cap
DROP = {'cwd'}   # a Codex thread's working folder
PATH = re.compile(r'(?<![\w/.:])(?:[A-Za-z]:[\\/]|\\\\|/(?:Users|home|mnt|tmp|[A-Za-z])/)[^\s"\'<>|]*')
PORT = None   # the port this portal runs on (server.py sets it); else settings.json's


def clean(v):
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items() if k not in DROP}
    if isinstance(v, list):
        return [clean(x) for x in v]
    return PATH.sub('[path]', v) if isinstance(v, str) else v


def payload(state, setup=None):
    """(the board as posted, a digest of it without its timestamps: the same digest means nothing changed)"""
    s = {k: state.get(k) for k in KEEP}
    s['setup'] = setup
    for R in (s.get('prs') or {}).values():   # open PRs and the 14 newest others: what the portal itself shows
        done = sorted((p for p in R['prs'] if p['state'] != 'OPEN'), key=lambda p: p.get('mergedAt') or p.get('closedAt') or '', reverse=True)
        R['prs'] = [p for p in R['prs'] if p['state'] == 'OPEN'] + done[:14]
    s = clean(s)
    same = json.dumps({k: v for k, v in s.items() if k not in ('at', 'now')}, sort_keys=True, default=str)
    return config.scrub(json.dumps(s, separators=(',', ':'), default=str)), hashlib.sha256(same.encode()).hexdigest()


def portal(path, body=None):
    """This PC's portal API, as its own pages call it."""
    req = urllib.request.Request('http://127.0.0.1:%d%s' % (PORT or int(config.load()['portal_port']), path), headers={'X-Portal': '1',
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
    """Bytes (or msg as JSON) locked with RSA-OAEP (SHA-256) to the public key whose modulus is nb: a board page's own key."""
    n, b, k, h = int.from_bytes(nb, 'big'), b if isinstance(b, bytes) else json.dumps(b).encode(), len(nb), 32
    if k != 384 or len(b) > k - 2 * h - 2:
        raise ValueError('cannot lock that')
    db, seed = hashlib.sha256(b'').digest() + b'\0' * (k - len(b) - 2 * h - 2) + b'\1' + b, secrets.token_bytes(h)
    mdb = bytes(x ^ y for x, y in zip(db, mgf1(seed, k - h - 1)))
    em = b'\0' + bytes(x ^ y for x, y in zip(seed, mgf1(mdb, h))) + mdb
    return b64u(pow(int.from_bytes(em, 'big'), 65537, n).to_bytes(k, 'big'))


def unseal(k, ct):
    """A key the map locked to this PC: {'agent', 'to', 'key', 't'}."""
    if k != kid(keypair()[0]):
        raise ValueError("that key was locked to this PC's old lock: reload the board and type it again")
    try:
        return json.loads(b''.join(open_block(c) for c in ct))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError('that key did not open: type it again') from None


# ---- what the board shows of the settings ---------------------------------------------------------------------------

CONNECTS = ('direct', 'litellm', 'claude-cli', 'codex-cli', 'opencode-cli')
FIELDS = ('preset', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'max_tokens', 'jobs', 'batch', 'enabled', 'helps')
dest = lambda a: ' '.join(str(a.get(k) or '') for k in ('connect', 'base_url', 'litellm_model'))   # where an agent's keys go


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
            'pub': public(), 'browse': os.name == 'nt', 'wait': {k: x.get('base_url') or x.get('value') for k, x in (v.get('wait') or {}).items()}}


TOKEN = [0.0, '']


PAIRED = config.STATE + '/map_pc.json'   # this PC's own mailbox token (from /pair), or why it is signed out of the map


def paired(new=None):
    """{token, login} once paired, {out: why} once signed out, {legacy: when} while the mailbox has no /pair; with new,
    saves that. The token is this PC's alone: it is never shown, posted or logged."""
    if new is not None:
        return config.write(PAIRED, new)
    try:
        p = json.load(open(PAIRED, encoding='utf-8'))
        return p if isinstance(p, dict) else {}
    except (OSError, ValueError):
        return {}


def gh_token():
    """gh's token, read again every 10 minutes (or after the mailbox turned it down): only for /pair, and LEGACY."""
    if time.time() - TOKEN[0] > 600 or not TOKEN[1]:
        TOKEN[:] = [time.time(), subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True, creationflags=config.NOWIN).stdout.strip()]
    if not TOKEN[1]:
        raise RuntimeError('gh is not signed in: run  gh auth login')
    return TOKEN[1]


def send(path, body, tok):
    req = urllib.request.Request(URL + path, data=None if body is None else body.encode(), method='GET' if body is None else 'POST',
                                 headers={'Authorization': 'Bearer ' + tok, 'Content-Type': 'application/json', 'User-Agent': 'lsc4-fleet'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def call(path, body=None):
    """The mailbox, with this PC's own token. The first call swaps the gh token for it (/pair): the one time the gh token
    goes to the mailbox. LEGACY: a mailbox without /pair (404) still takes the gh token, and /pair is tried again daily."""
    p = paired()
    if p.get('out'):
        raise RuntimeError('this PC is signed out of the map (%s): sign it in again on its settings page' % p['out'])
    try:
        if not p.get('token') and time.time() - p.get('legacy', 0) > 86400:
            try:
                r = send('/pair', '{}', gh_token())
                p = {'token': r['token'], 'login': r['login'], 'at': int(time.time())}
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                p = {'legacy': int(time.time())}
            paired(p)
        return send(path, body, p.get('token') or gh_token())
    except urllib.error.HTTPError as e:
        said = e.read()[:300].decode(errors='replace')
        if e.code == 401 and p.get('token') and '"out":true' in said.replace(' ', ''):   # "Sign out all my PCs" on the board
            paired({'out': 'signed out from the map', 'at': int(time.time())})
        if e.code in (401, 403):
            TOKEN[0] = 0
        raise RuntimeError('the mailbox said %s: %s' % (e.code, said[:200])) from None


def sign_out():
    """"Sign this PC out" on its settings page: its token stops working, and it sends nothing until signed in again."""
    p = paired()
    if p.get('token'):
        try:
            send('/unpair', '{}', p['token'])
        except (OSError, ValueError):
            pass   # the mark below keeps it out either way; "Sign out all my PCs" on the board ends the token too
    paired({'out': 'signed out on this PC', 'at': int(time.time())})


def sign_in():
    """"Sign this PC in" on its settings page: the next ask pairs it again."""
    paired({})


def map_state():
    """What the settings page shows of this PC's map sign-in (never the token)."""
    p = paired()
    return {'login': p.get('login'), 'paired': bool(p.get('token')), 'out': p.get('out'), 'legacy': bool(p.get('legacy'))}


def post(body):
    return call('/report', body)


# ---- commands from the board ----------------------------------------------------------------------------------------

AGENT = re.compile(r'^[a-z][a-z0-9]{0,15}$')
MODEL = re.compile(r'^[\w.:/@-]{0,100}$')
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
      'field': lambda v: v in ('xdk', 'image'), 'pub': s_(re.compile(r'^[\w-]{512}$'))}
EDIT = {'name', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'max_tokens', 'jobs', 'batch', 'enabled', 'helps'}
ARGS = {'start': set(), 'stop': set(), 'drain': set(), 'alerts': set(), 'restart': {'agent'}, 'set': {'agent'} | EDIT,
        'add': {'preset'}, 'remove': {'agent'}, 'key': {'agent', 'kid', 'ct'}, 'dropkey': {'agent', 'key'}, 'job': {'kind', 'agent'},
        'files': {'cpp_repo', 'rust_repo', 'portal_port', 'max_prs'}, 'path': {'kid', 'ct'}, 'browse': {'field', 'pub'}}
NEED = {'restart': {'agent'}, 'set': {'agent'}, 'add': {'preset'}, 'remove': {'agent'}, 'key': {'agent', 'kid', 'ct'},
        'dropkey': {'agent', 'key'}, 'job': {'kind'}, 'path': {'kid', 'ct'}, 'browse': {'field', 'pub'}}
LABEL = {'xdk': 'XDK folder', 'image': 'Game image'}
JOB = {'check': 'Check setup', 'setup': 'Set up repos', 'test': 'Test', 'dryrun': 'Dry-run claim'}
SAID = {'found': 'found', 'wrong': 'not the right thing (see Setup check)', 'unset': 'not set'}
USED = {}   # the locked keys and paths already opened here, by digest: each is taken once
WAIT = config.STATE + '/map_wait.json'   # web addresses and repos the map asked for, waiting for an OK on this PC's settings page
HOME = re.compile(r'https?://(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?(/[\w.~/-]*)?')   # this PC itself: no @, ? or #


def near(url, presets):
    """An address the map may set without asking: none, this PC itself, or a provider preset's own address. Anything else
    could be a made-up "AI" that is sent the work prompts, so it waits for an OK on this PC."""
    return not url or bool(HOME.fullmatch(url)) or url.rstrip('/') in {p['base_url'].rstrip('/') for p in presets.values() if p.get('base_url')}


def waits(new=None):
    """The map's asks waiting for an OK on this PC: {agent: {base_url, at}} and {cpp_repo or rust_repo: {value, at}}
    (an agent's name never has an _). With new, saves those."""
    if new is not None:
        return config.write(WAIT, new)
    try:
        w = json.load(open(WAIT, encoding='utf-8'))
        return w if isinstance(w, dict) else {}
    except (OSError, ValueError):
        return {}
PICKING = threading.Lock()   # one picker on screen at a time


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


def browse(field, pub):
    """Browse on the board: the picker on this PC's screen for 3 minutes; the path it gives is saved and goes back locked
    to the board page that asked (its own key), so only that page can show it."""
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
    return '%s picked on your PC: %s' % (LABEL[field], SAID[found(field, s[field])]), lock(unb64u(pub), {'f': field, 'p': s[field]})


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
        for k in ('cpp_repo', 'rust_repo'):
            if k in a and a[k] not in (s.get(k), config.DEFAULTS[k]):
                held[k] = a.pop(k)
        w = waits()
        waits(dict({k: x for k, x in w.items() if k not in ('cpp_repo', 'rust_repo') or k not in a}, **{k: {'value': x, 'at': int(time.time())} for k, x in held.items()}))
        if a:
            s = portal('/api/settings', a)['settings']
        return ('saved. ' + '; '.join('%s: %s' % (k, s.get(k)) for k in a) + '.' if a else '') + \
            ''.join(' %s %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.' % (k, x, PORT or 8787) for k, x in held.items()) + \
            (' The new port takes effect when the portal restarts (start.cmd).' if 'portal_port' in a else '')
    if cmd == 'path':
        o = unseal(a['kid'], a['ct'])
        if not isinstance(o, dict) or o.get('f') not in LABEL or not isinstance(o.get('p'), str) or not LOCAL.match(o['p'].strip().strip('"')):
            raise ValueError('that is not a path on one of your drives')
        fresh(o, a['ct'])
        s = portal('/api/settings', {o['f']: o['p']})['settings']
        return '%s: %s' % (LABEL[o['f']], SAID[found(o['f'], s[o['f']])])
    if cmd == 'browse':
        return lambda: browse(a['field'], a['pub'])   # the picker waits for you: tick answers when it closes
    if cmd == 'key':
        if ag['connect'].endswith('-cli') or v['presets'].get(ag.get('preset'), {}).get('nokey'):
            raise ValueError('%s takes no key' % ag['name'])
        o = unseal(a['kid'], a['ct'])
        if not isinstance(o, dict) or o.get('agent') != ag['name'] or not isinstance(o.get('key'), str) or not 8 <= len(o['key'].strip()) <= 4000:
            raise ValueError('that key did not open: type it again')
        if o.get('to') != dest(ag):
            raise ValueError("%s's address changed since you typed the key: type it again" % ag['name'])
        fresh(o, a['ct'])
        portal('/api/key', {'agent': ag['name'], 'value': o['key']})
        return 'saved a key for %s (key %d). It stays in keys.json on this PC and is never shown again.' % (ag['name'], len(ag.get('keys', [])) + 1)
    if cmd == 'dropkey':
        if a['key'] not in [k['name'] for k in ag.get('keys', [])]:
            raise ValueError('%s has no key %s' % (ag['name'], a['key']))
        portal('/api/key', {'agent': ag['name'], 'drop': a['key']})
        return 'removed %s from %s and from keys.json' % (a['key'], ag['name'])
    new = [dict(x) for x in ags]   # add, remove, set: the agents, saved as the settings page saves them
    if cmd == 'add':
        p, names = v['presets'].get(a['preset']), {x['name'] for x in ags}
        if not p:
            raise ValueError('no provider %s on this PC' % a['preset'])
        name = base = re.sub(r'[^a-z0-9]', '', a['preset'])[:13]
        for n in range(2, 999):   # muse, muse2, muse3 ...
            if name not in names:
                break
            name = base + str(n)
        cli = p['connect'].endswith('-cli')
        new.append({k: x for k, x in dict(name=name, preset=a['preset'], connect=p['connect'], base_url=p.get('base_url', ''), api_model=p.get('api_model', ''),
                    litellm_model=p.get('litellm_model'), litellm_params=p.get('litellm_params'), jobs=1 if cli else 3, batch=20 if cli else 60,
                    enabled=True).items() if x is not None})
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
        b = next(x for x in new if x['name'] == ag['name'])
        b.update(ch)
        out = 'saved %s: %s. It takes effect when %s restarts.' % (ag['name'], ', '.join('%s %s -> %s' % (k, ag.get(k, '') if ag.get(k, '') != '' else '(empty)',
              x if x != '' else '(empty)') for k, x in ch.items()) or ('nothing else changed' if held else 'nothing changed'), b['name'])
        if held:
            out += ' Its new address %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.' % (held, PORT or 8787)
    guard(ags, new)
    portal('/api/settings', {'agents': new})
    if cmd == 'set' and ('base_url' in a or 'name' in a) and ag['name'] in waits():   # a newer address, or a new name: the old ask goes
        w = waits(); w.pop(ag['name']); waits(w)
    if cmd == 'set' and held:
        waits(dict(waits(), **{b['name']: {'base_url': held, 'at': int(time.time())}}))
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
    if paired().get('out'):
        return 'signed out of the map: sign this PC in again on its settings page'
    t, nx = time.time(), LAST['next']
    if t - LAST['ask'] < nx - 1:
        return 'waiting'
    LAST['ask'] = t   # a failed call tries again at the next ask, never sooner
    st, r = portal('/api/state'), None
    alert = max([x.get('id', 0) for x in st.get('alerts') or []] or [0])
    if t - LAST['post'] >= GAP[nx] - 1 or alert != LAST['alert']:   # building the board reads the process list: only when it may go
        body, dg = payload(st, setup())
        if dg != LAST['digest'] or alert != LAST['alert'] or t - LAST['post'] >= BEAT[nx] - 1:
            r = post(body)
            LAST.update(post=t, digest=dg, alert=alert)
    r = r or call('/pending')
    LAST['next'] = r.get('next') if r.get('next') in GAP else SLOW
    if LAST['next'] < nx:   # the board just opened, or a button was pressed: a fresh board at the next tick
        LAST['ask'] = LAST['post'] = 0
    for c in r.get('cmds') or []:
        answer(c['id'], lambda c=c: run(c.get('command'), c.get('args')))
    return '%s, every %d s' % (r['login'], LAST['next'])


def answer(cid, fn):
    """Runs one command and posts its answer; one that waits for you (Browse) answers from its own thread when done.
    The answer is scrubbed of paths and keys; a line locked to the board page's own key goes after it as it is."""
    try:
        ok, out = True, fn()
        if callable(out):
            return threading.Thread(target=answer, args=(cid, out), daemon=True).start()
    except Exception as e:
        ok, out = False, str(e) or type(e).__name__
    text, locked = out if isinstance(out, tuple) else (out, None)
    call('/done', json.dumps({'id': cid, 'ok': ok, 'result': config.scrub(clean(text))[:1400] + ('\nlocked:' + locked if locked else '')}))
    LAST['ask'] = LAST['post'] = 0   # the board sees what changed at the next tick, 3 s on


def selftest():
    got = clean({'cwd': 'C:\\x', 'a': ['ran F:/Users/billy/x.py ok', 'https://github.com/a/b/pull/1', '/c/Users/b/y',
                                       'C:\\Users\\b\\z', 'at \\\\pc\\share\\q', '12:30 / 3:00', 'http://127.0.0.1:11434/v1']})
    assert got == {'a': ['ran [path] ok', 'https://github.com/a/b/pull/1', '[path]', '[path]', 'at [path]', '12:30 / 3:00', 'http://127.0.0.1:11434/v1']}, got
    st = {'me': 'x', 'alerts': [{'id': 1, 'kind': 'merged', 'title': 'ran C:\\a\\b'}], 'near': [['82000000', .9, '9/10', 'w', '3']],
          'mycpp': {'fns': 1, 'bytes': 2}, 'prs': {'cpp': {'prs': [{'state': 'MERGED', 'mergedAt': str(i)} for i in range(30)]}}, 'at': {'x': 1}, 'now': 5}
    body, dg = payload(json.loads(json.dumps(st)))
    got = json.loads(body)
    assert got['near'] == st['near'] and got['mycpp'] == st['mycpp'] and got['alerts'][0]['title'] == 'ran [path]', got
    assert len(got['prs']['cpp']['prs']) == 14 and 'feed' not in got, got
    assert payload(dict(json.loads(json.dumps(st)), at={'x': 2}, now=9))[1] == dg != payload(dict(json.loads(json.dumps(st)), me='y'))[1]
    for cmd, args in (('set', {'agent': 'claude', 'jobs': 3, 'enabled': False, 'api_model': 'gpt-6-luna', 'max_tokens': ''}),
                      ('set', {'agent': 'local', 'base_url': 'http://127.0.0.1:11434/v1', 'connect': 'direct'}), ('add', {'preset': 'custom'}),
                      ('files', {'cpp_repo': 'a/b', 'max_prs': 3}), ('path', {'kid': '0123456789abcdef', 'ct': ['A' * 512]}),
                      ('browse', {'field': 'xdk', 'pub': 'A' * 512}), ('job', {'kind': 'check'}), ('job', {'kind': 'test', 'agent': 'a'}),
                      ('dropkey', {'agent': 'muse', 'key': 'muse_1'}), ('key', {'agent': 'a', 'kid': '0123456789abcdef', 'ct': ['A' * 512]})):
        assert check(cmd, args), (cmd, args)
    for cmd, args in (('rm', {}), ('start', {'x': 1}), ('set', {'agent': 'Claude', 'jobs': 1}), ('set', {'agent': 'a', 'jobs': 0}),
                      ('set', {'agent': 'a', 'jobs': True}), ('set', {'agent': 'a', 'model': 'x; rm -rf'}), ('restart', {}), ('stop', []),
                      ('set', {'agent': 'a'}), ('set', {'agent': 'a', 'base_url': 'file:///c:/x'}), ('files', {'xdk': 'C:/x'}), ('browse', {'field': 'xdk'}),
                      ('browse', {'field': 'cl', 'pub': 'A' * 512}), ('files', {'cpp_repo': 'a/b c'}), ('job', {'kind': 'test'}), ('job', {'kind': 'rm'}),
                      ('job', {'kind': 'check', 'agent': 'a'}), ('key', {'agent': 'a', 'kid': 'x', 'ct': ['A' * 512]}), ('dropkey', {'agent': 'a', 'key': '../k'})):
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
    print('report selftest ok')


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


def selftest_pair():
    """The gh token goes to the mailbox once (/pair); after that only this PC's own token; signed out, nothing."""
    global send, PAIRED, gh_token
    import tempfile, io
    keep, sent = (send, PAIRED, gh_token), []
    PAIRED, gh_token = tempfile.mkdtemp() + '/pc.json', lambda: 'gh_secret'
    def fake(path, body, tok):
        sent.append((path, tok))
        if path == '/pair':
            return {'token': 'lsc4pc_' + 'a' * 43, 'login': 'alice'}
        if tok == 'lsc4pc_dead':
            raise urllib.error.HTTPError(URL + path, 401, 'out', {}, io.BytesIO(b'{"error":"signed out","out":true}'))
        return {'login': 'alice', 'cmds': [], 'next': 30}
    send = fake
    try:
        call('/pending'); call('/pending'); call('/report', '{}')
        assert [t for _, t in sent] == ['gh_secret'] + ['lsc4pc_' + 'a' * 43] * 3 and sent[0][0] == '/pair', sent
        assert map_state() == {'login': 'alice', 'paired': True, 'out': None, 'legacy': False}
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
        sign_in(); call('/pending')
        assert sent[n][0] == '/pair' and paired()['token']
        sign_out()
        assert sent[-1] == ('/unpair', 'lsc4pc_' + 'a' * 43) and paired()['out'] == 'signed out on this PC'
        def old(path, body, tok):   # LEGACY: a mailbox with no /pair still takes the gh token, and is asked again daily
            sent.append((path, tok))
            if path == '/pair':
                raise urllib.error.HTTPError(URL + path, 404, 'nf', {}, io.BytesIO(b'{}'))
            return {'login': 'alice'}
        send = old
        sign_in(); call('/pending'); call('/pending')
        assert sent[-3:] == [('/pair', 'gh_secret'), ('/pending', 'gh_secret'), ('/pending', 'gh_secret')] and paired()['legacy']
    finally:
        send, PAIRED, gh_token = keep


def selftest_wait():
    """The map's new address: none, this PC's or a provider preset's goes through; any other waits for an OK on this PC."""
    global portal, WAIT
    P = {'openai': {'base_url': 'https://api.openai.com/v1'}, 'custom': {'base_url': ''}}
    assert near('', P) and near('http://127.0.0.1:11434/v1', P) and near('http://localhost:8000', P) and near('https://api.openai.com/v1/', P)
    for u in ('https://evil.example/v1', 'http://127.0.0.1@evil.example/v1', 'http://127.0.0.1.evil.example/v1', 'http://localhost#@evil/v1',
              'https://api.openai.com.evil/v1', 'http://localhost:80@evil/v1', 'http://[::1]@evil/v1'):
        assert not near(u, P), u
    import tempfile
    keep, saved, ags = (portal, WAIT), [], [{'name': 'b', 'connect': 'direct', 'base_url': '', 'keys': []}]
    cfg = {'cpp_repo': 'SuperSloppers/large-steal-car-4-cpp', 'rust_repo': 'SuperSloppers/large-steal-car-4'}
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
        run('files', {'cpp_repo': 'SuperSloppers/large-steal-car-4-cpp'})   # back to the project's own: no ask, and the old ask goes
        assert saved[-1] == {'cpp_repo': 'SuperSloppers/large-steal-car-4-cpp'}
        assert 'cpp_repo' not in waits(), waits()
        ags[0]['keys'] = [{'name': 'b_1', 'set': True}]   # an agent with keys: never held, refused (guard)
        try:
            run('set', {'agent': 'b', 'base_url': 'https://evil.example/v1'}); assert False
        except ValueError as e:
            assert 'has keys' in str(e)
    finally:
        portal, WAIT = keep


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    elif '--pick' in sys.argv:   # browse(): in its own process, so a picker nobody answers can be closed
        print(pick(sys.argv[-1]))
    else:
        body = payload(portal('/api/state'), setup())[0]
        print('posting %d bytes (cap %d)' % (len(body.encode()), MAX))
        print(post(body))
