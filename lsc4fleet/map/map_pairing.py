"""Pairing with the map: gh's token never leaves this PC. The signed-in board shows a one-time code (Pair a PC);
typed on this PC's settings page, it is traded once for this PC's own mailbox token (state/map_pc.json), which is all
it sends after that. Also the mailbox calls themselves (post, the commands' polls) and the map's own pairing asks.
LSC4_SIGNIN in the environment points it at another mailbox (a preview Worker)."""
import json, os, re, time, urllib.error, urllib.request
from lsc4fleet.core import config
from lsc4fleet.map import map_commands, map_keylock


URL = os.environ.get('LSC4_SIGNIN') or 'https://lsc4-signin.billy-60b.workers.dev'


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
        r = send('/pair', json.dumps({'code': c, 'fp': map_keylock.fingerprint()}))   # its lock: your other PC's OK prompt shows it to compare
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
    return {'login': p.get('login'), 'paired': bool(p.get('token')), 'waiting': bool(p.get('waiting')), 'out': p.get('out'), 'fp': map_keylock.fingerprint()}


ASK_ID = re.compile(r'^[0-9a-f]{12}$')
FP = re.compile(r'^[0-9A-F]{4}( [0-9A-F]{4}){4}$')   # a lock fingerprint, as fingerprint() writes it


def asks(a):
    """PCs paired as you after this one: each counts only once you OK it on this PC's settings page (pair_<id> asks)."""
    a = {'pair_' + x['id']: {'id': x['id'], 'at': x['at'], 'fp': x['fp'] if FP.match(str(x.get('fp'))) else ''} for x in (a if isinstance(a, list) else [])[:5]
         if isinstance(x, dict) and ASK_ID.match(str(x.get('id'))) and type(x.get('at')) is int}
    w = map_commands.waits()
    nw = dict({k: x for k, x in w.items() if not k.startswith('pair_') or k in a}, **{k: w.get(k, x) for k, x in a.items()})
    if nw != w:
        map_commands.waits(nw)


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
