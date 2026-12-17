"""Commands from the map's board: only the ones in ARGS, checked here again, and each runs only through this
portal's own API (the same calls its pages make). From the map, an agent that has keys can't change where they go
(connection, API address, LiteLLM model) or its name: remove its keys first. What could send the work or run tools
elsewhere waits for an OK on this PC's settings page: a new address that isn't this PC's model ports or a provider's
own, a repo that isn't the project's, the XDK folder or game image, and an AI app on this PC (a *-cli connection).
Paths must be on a drive letter (never \\\\server\\share). The mailbox drops a command nobody picked up in 2 minutes.
"update" runs Settings > Update's Update now, on this PC's channel, only from the app's own repo (portal/updater.py).
With a file state/map.dryrun there, start and restart only say what they would do."""
import hashlib, json, os, re, subprocess, threading, time
from lsc4fleet.core import config
from lsc4fleet.map import board_payload, map_keylock


AGENT = re.compile(r'^[a-z][a-z0-9]{0,15}$')
MODEL = re.compile(r'(?i)^(?!.*os\.environ)(?!(?:.*/)?oidc/)(\w[\w.:/@-]{0,99})?$')   # never a leading '-' (a CLI would read it as a
# switch) or '@', nor os.environ/NAME or oidc/...: LiteLLM reads those as a secret of this PC's, and its errors quote the model
LOCAL = re.compile(r'^([A-Za-z]:[\\/][^<>"|?*\x00-\x1f]{0,240})?$')   # a drive path or nothing: never \\server\share
REPO = re.compile(r'^[\w.-]{1,40}/[\w.-]{1,100}$')
s_ = lambda r: lambda v: isinstance(v, str) and bool(r.match(v))
i_ = lambda lo, hi, empty=False: lambda v: type(v) is int and lo <= v <= hi or empty and v == ''
OK = {'agent': s_(AGENT), 'name': s_(AGENT), 'helps': s_(re.compile(r'^([a-z][a-z0-9]{0,15})?$')), 'enabled': lambda v: isinstance(v, bool),
      'connect': lambda v: v in board_payload.CONNECTS, 'base_url': s_(re.compile(r'^(https?://[^\s"\'<>\\]{1,200})?$')), 'api_model': s_(MODEL),
      'model': s_(MODEL), 'litellm_model': s_(MODEL), 'jobs': i_(1, 16), 'batch': i_(1, 500), 'max_tokens': i_(0, 1000000, True),
      'preset': s_(re.compile(r'^[a-z][a-z0-9-]{0,30}$')), 'kid': s_(re.compile(r'^[0-9a-f]{16}$')),
      'ct': lambda v: isinstance(v, list) and 1 <= len(v) <= 8 and all(isinstance(c, str) and re.match(r'^[\w-]{512}$', c) for c in v),
      'key': s_(re.compile(r'^[a-z][a-z0-9]{0,15}_\d{1,3}$')), 'kind': lambda v: v in ('check', 'setup', 'test', 'dryrun'),
      'cpp_repo': s_(REPO), 'rust_repo': s_(REPO), 'portal_port': i_(1024, 65535), 'max_prs': i_(1, 3),
      'field': lambda v: v in ('xdk', 'image')}
EDIT = {'name', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'max_tokens', 'jobs', 'batch', 'enabled', 'helps'}
ARGS = {'start': set(), 'stop': set(), 'drain': set(), 'alerts': set(), 'update': set(),
        'restart': {'agent'}, 'set': {'agent'} | EDIT,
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
UPDATE_SECS = 1800   # the longest the board's update waits for its answer (pip and the pages' build can take minutes)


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
    m(dlg, 17, W.LPCWSTR)(dlg, 'LSC4 fleet: pick your XDK folder (the one with bin\\win32\\cl.exe)' if folder
                          else 'LSC4 fleet: pick your game image (image.bin)')
    if not folder:
        specs = (Spec * 2)(Spec('Game image (image.bin)', '*.bin'), Spec('All files', '*.*'))
        m(dlg, 4, ctypes.c_uint, ctypes.POINTER(Spec))(dlg, 2, specs)
    u.CreateWindowExW.restype, u.CreateWindowExW.argtypes = (
        W.HWND, [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD] + [ctypes.c_int] * 4 + [W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID])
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
        p = subprocess.run([config.PY, '-I', config.HERE + '/scripts/report.py', '--pick', field], capture_output=True,
                           text=True, encoding='utf-8', timeout=180).stdout.strip().replace('\\', '/')
    except subprocess.TimeoutExpired:
        return 'nothing picked: nobody answered the picker on your PC within 3 minutes', None
    finally:
        PICKING.release()
    if not p:
        return 'nothing picked on your PC', None
    if not LOCAL.match(p):
        raise ValueError('that is not a path on one of your drives')
    s = board_payload.portal('/api/settings', {field: p})['settings']
    w = waits()
    if w.pop('path_' + field, None):   # picked here: an older ask from the map for this field goes
        waits(w)
    return '%s picked on your PC: %s' % (LABEL[field], SAID[board_payload.found(field, s[field])])


def follow(to):
    """The answer to the board's "update": how Update now (the portal's job) went. A failed step comes back as the
    error, with this PC's code as it was; once the job is restarting the app, the answer goes before the portal ends."""
    end = time.time() + UPDATE_SECS
    while time.time() < end:
        time.sleep(0.5)
        try:
            job = board_payload.portal('/api/settings')['jobs'].get('update') or {}
        except (RuntimeError, OSError, ValueError):   # the portal is already restarting
            return 'updating your PC to %s: the app is restarting' % to
        log = job.get('log') or []
        if any(x.startswith('restarting the app') for x in log):
            return 'updated your PC to %s (%s). It restarts now: the board shows the new version once it is back.' % (
                to, '; '.join(x for x in log if not x.startswith('restarting the app'))[-600:])
        if not job.get('running'):
            errors = [x for x in log if x.startswith('error')]
            if errors:
                raise ValueError('the update failed, and your PC keeps its code as it was: %s' % errors[-1][7:])
            return log[-1] if log else 'the update ended'
    raise ValueError("the update still runs after %d minutes: look at your PC's Settings > Update"
                     % (UPDATE_SECS // 60))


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
        if o and o.get('keys') and board_payload.dest(a) != board_payload.dest(o):
            raise ValueError('%s has keys: remove them before changing where it sends them (they go only to the address they were typed for)' % a['name'])


def run(cmd, a):
    """One command from the board, only through this portal's own API (the calls its pages make)."""
    a = check(cmd, a)
    dry = os.path.exists(config.STATE + '/map.dryrun')
    v = board_payload.portal('/api/settings')
    ags = v['settings']['agents']
    if a.get('agent') and a['agent'] not in [x['name'] for x in ags]:   # the portal's restart of a name it lacks starts every fleet
        raise ValueError('no agent named %s on this PC' % a['agent'])
    ag = next((x for x in ags if x['name'] == a.get('agent')), None)
    if cmd == 'start':
        return ('dry run (state/map.dryrun): nothing started; it would ask this portal for Start fleet' if dry
                else board_payload.portal('/api/fleet', {'action': 'up'})['output'])
    if cmd == 'restart':
        return ('dry run (state/map.dryrun): nothing restarted; it would ask this portal to restart ' + a['agent']) if dry \
            else board_payload.portal('/api/fleet', {'action': 'restart', 'agent': a['agent']})['output']
    if cmd in ('stop', 'drain'):
        return board_payload.portal('/api/fleet', {'action': cmd})['output']
    if cmd == 'update':   # Settings > Update's own check (kept 10 minutes) and its Update now
        u = board_payload.version(board_payload.portal('/api/update?cached=1'))
        if not u['available']:
            return 'nothing to update: %s' % (
                u['note'] or 'your PC runs %s, the newest on its %s channel' % (u['current'], u['channel']))
        if dry:
            return ('dry run (state/map.dryrun): nothing updated; it would update your PC from %s to %s'
                    % (u['current'], u['newest']))
        board_payload.portal('/api/update', {})
        return lambda: follow(u['newest'])   # it takes minutes: tick answers when it has gone one way or the other
    if cmd == 'alerts':
        return board_payload.portal('/api/test-alert', {})['output']
    if cmd == 'job':
        board_payload.portal('/api/job', {'kind': a['kind'], 'agent': a.get('agent', '')})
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
            s = board_payload.portal('/api/settings', a)['settings']
        return ('saved. ' + '; '.join('%s: %s' % (k, s.get(k)) for k in a) + '.' if a else '') + \
            ''.join(' %s %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.'
                    % (k, x, board_payload.PORT or 8787) for k, x in held.items()) + \
            (' The new port takes effect when the portal restarts (start.cmd).' if 'portal_port' in held else '')
    if cmd == 'path':
        o = map_keylock.unseal(a['kid'], a['ct'])
        if not isinstance(o, dict) or o.get('f') not in LABEL or not isinstance(o.get('p'), str) or not LOCAL.match(o['p'].strip().strip('"')):
            raise ValueError('that is not a path on one of your drives')
        fresh(o, a['ct'])
        # the XDK folder decides which cl.exe runs here, the image what the model is shown: from the map, an OK here first
        f, p, w = o['f'], o['p'].strip().strip('"').replace('\\', '/'), waits()
        w.pop('path_' + f, None)
        if p and p != v['settings'].get(f):
            waits(dict(w, **{'path_' + f: {'value': p, 'at': int(time.time())}}))
            return ('%s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks. Browse… picks it there at once.'
                    % (LABEL[f], board_payload.PORT or 8787))
        waits(w)
        s = board_payload.portal('/api/settings', {f: p})['settings'] if not p else v['settings']   # emptying it needs no OK
        return '%s: %s' % (LABEL[f], SAID[board_payload.found(f, s[f])])
    if cmd == 'browse':
        if time.time() - PICKED[0] < 60:   # a stolen sign-in can't keep a picker in front of you
            raise ValueError('Browse opens the picker on your PC once a minute at most: try again in %d s' % (61 - (time.time() - PICKED[0])))
        PICKED[0] = time.time()
        return lambda: browse(a['field'])   # the picker waits for you: tick answers when it closes
    if cmd == 'key':
        if ag['connect'].endswith('-cli') or v['presets'].get(ag.get('preset'), {}).get('nokey'):
            raise ValueError('%s takes no key' % ag['name'])
        o = map_keylock.unseal(a['kid'], a['ct'])
        if not isinstance(o, dict) or o.get('agent') != ag['name'] or not isinstance(o.get('key'), str) or not 8 <= len(o['key'].strip()) <= 4000:
            raise ValueError('that key did not open: type it again')
        if o['key'].strip().lower().startswith('env:'):   # env:NAME would send this PC's variable NAME as the key
            raise ValueError("a key from the map can't be env:NAME: paste the key itself (env:NAME works on this PC's own page)")
        if o.get('to') != board_payload.dest(ag):
            raise ValueError("%s's address changed since you typed the key: type it again" % ag['name'])
        fresh(o, a['ct'])   # still locked: this PC's settings page opens and saves it on your OK, for this agent, model and address
        waits(dict(waits(), **{'addkey_' + hashlib.sha256(''.join(a['ct']).encode()).hexdigest()[:12]: {
            'agent': ag['name'], 'model': board_payload.model(ag), 'to': o['to'], 'kid': a['kid'], 'ct': a['ct'], 'at': int(time.time())}}))
        return ('a new key for %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks. Once OK\'d it stays in '
                'keys.json on this PC and is never shown again.' % (ag['name'], board_payload.PORT or 8787))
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
            return 'adding %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.' % (p['label'], board_payload.PORT or 8787)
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
        held_model = (ch.pop('api_model') if ag.get('keys') and 'api_model' in ch
                      and board_payload.dest(dict(ag, api_model=ch['api_model'])) == board_payload.dest(ag) else None)
        b = next(x for x in new if x['name'] == ag['name'])
        b.update(ch)
        lm_to = held_lm and board_payload.route(dict(b, **held_lm))
        out = 'saved %s: %s. It takes effect when %s restarts.' % (
            ag['name'],
            ', '.join('%s %s -> %s' % (k, ag.get(k, '') if ag.get(k, '') != '' else '(empty)', x if x != '' else '(empty)')
                      for k, x in ch.items())
            or ('nothing else changed' if held or held_cli or held_lm or held_model is not None else 'nothing changed'),
            b['name'])
        for what, x in (('address', held), ('connection', held_cli), ('LiteLLM route', held_lm and (lm_to or '(none)')), ('model', held_model)):
            if x is not None:
                out += (' Its new %s %s waits for OK on your PC: its settings page (http://127.0.0.1:%s/settings.html) asks.'
                        % (what, x, board_payload.PORT or 8787))
    guard(ags, new)
    board_payload.portal('/api/settings', {'agents': new})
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
