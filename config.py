"""Everything one person's fleet needs to know, in two local files beside this one (both gitignored):

  settings.json  paths, repos, agents (written by the settings page, http://127.0.0.1:8787/settings.html)
  keys.json      API keys, by name. Never sent anywhere but the agent's own provider, never shown back by the portal.

state/ holds the fleet's own clones (state/cpp, state/rust), each worker's harness logs and the fleet's batch files.

  python -I config.py --selftest
"""
import csv, hashlib, io, json, os, re, secrets, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__)).replace('\\', '/')
STATE = HERE + '/state'
SETTINGS_FILE, KEYS_FILE = HERE + '/settings.json', HERE + '/keys.json'
WT, RN = STATE + '/cpp', STATE + '/rust'   # the fleet's own C++ clone, and a sparse clone of the Rust repo for nextbatch
PY = sys.executable.replace('\\', '/')
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LITELLM_PORT = 4100   # the first LiteLLM proxy; one port per proxied worker after it

DEFAULTS = {'cpp_repo': 'SuperSloppers/large-steal-car-4-cpp', 'rust_repo': 'SuperSloppers/large-steal-car-4',
            'xdk': '', 'image': os.environ.get('GTA4_IMAGE', '').replace('\\', '/'), 'portal_port': 8787, 'max_prs': 3,
            'agents': [], 'report_to_map': False,   # report_to_map: report.py sends your board to the map's sign-in mailbox
            'map_url': 'https://pvcpc-org.github.io/lsc4-lb-5280d8db0d/'}   # the map whose Fleet tab shows that board (start.cmd opens it)
# (on for a new install, see load(); an older settings.json without it keeps it off)

# What the settings page offers. connect: direct (OpenAI-format chat completions, key sent to base_url), litellm (a local
# LiteLLM proxy translates; for providers that don't speak that format), claude-cli / codex-cli (your subscription),
# opencode-cli (OpenCode's free models, through the OpenCode app).
PRESETS = {
    'muse': dict(label='Meta Muse', connect='direct', base_url='https://api.meta.ai/v1', api_model='muse-ember-1.1', logo='meta.svg'),
    'deepseek': dict(label='DeepSeek', connect='direct', base_url='https://api.deepseek.com/v1', api_model='deepseek-chat'),
    'openai': dict(label='OpenAI API', connect='direct', base_url='https://api.openai.com/v1', api_model='', logo='openai.svg'),
    'gemini': dict(label='Google Gemini', connect='direct', base_url='https://generativelanguage.googleapis.com/v1beta/openai', api_model=''),
    'openrouter': dict(label='OpenRouter', connect='direct', base_url='https://openrouter.ai/api/v1', api_model=''),
    'groq': dict(label='Groq', connect='direct', base_url='https://api.groq.com/openai/v1', api_model=''),
    'xai': dict(label='xAI', connect='direct', base_url='https://api.x.ai/v1', api_model=''),
    'mistral': dict(label='Mistral', connect='direct', base_url='https://api.mistral.ai/v1', api_model=''),
    # OpenCode Console or Go: one key for many paid models. Its free models answer only OpenCode's own tool-using agent,
    # never an API key (they say "Free usage limit reached"), so they can't be used here.
    'opencode': dict(label='OpenCode (Console or Go API key)', connect='direct', base_url='https://opencode.ai/inference/openai/v1',
                     api_model=''),
    'custom': dict(label='Any OpenAI-compatible API', connect='direct', base_url='', api_model=''),
    'anthropic': dict(label='Claude API key (Anthropic)', connect='litellm', litellm_model='anthropic/claude-opus-5-5',
                      api_model='claude-opus-5-5', logo='claude-code.svg'),
    'bedrock': dict(label='Amazon Bedrock (aws login, no key)', connect='litellm', api_model='global.amazon.ergo-1.0',
                    litellm_model='bedrock/converse/global.amazon.ergo-1.0',
                    litellm_params={'aws_profile_name': 'default', 'aws_region_name': 'us-east-1'}, nokey=True, logo='amazon-badge.svg'),
    # OpenCode's free models, through the OpenCode app's CLI: they answer only its stock agent, which can use tools on this PC.
    'opencode-free': dict(label='OpenCode free models (OpenCode app, no key)', connect='opencode-cli',
                          api_model='opencode/muse-ember-1.1-free', nokey=True),
    'claude-cli': dict(label='Claude subscription (claude CLI)', connect='claude-cli', api_model='claude-opus-5-5', nokey=True,
                       logo='claude-code.svg'),
    'codex-cli': dict(label='ChatGPT subscription (codex CLI)', connect='codex-cli', api_model='', nokey=True, logo='openai.svg'),
}


def load():
    s = dict(DEFAULTS)
    if os.path.exists(SETTINGS_FILE):
        s.update(json.load(open(SETTINGS_FILE, encoding='utf-8')))
    else:
        s['report_to_map'] = True   # a new install shows its board on the LSC4 website; existing ones keep what they had
    return s


def save(s):
    write(SETTINGS_FILE, {k: v for k, v in s.items() if k in DEFAULTS})


def token_file(port):
    """This start's pass for the portal on that port: in this user's own profile, which other users of the PC can't
    open (the app's folder may let them), so only this user's own pages and programs can call the portal."""
    return os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~/.local/state'), 'lsc4-fleet', 'portal-%d.token' % int(port))


def new_token(port):
    """A new pass for this start, written where token_file() says, readable by this user only."""
    t, f = secrets.token_urlsafe(32), token_file(port)
    os.makedirs(os.path.dirname(f), mode=0o700, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, t.encode()), os.close(fd)
    return t


def portal_token(port):
    try:
        with open(token_file(port), encoding='ascii') as f:
            return f.read().strip()
    except OSError:
        return ''


def write(path, obj):
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=1)
    os.replace(path + '.tmp', path)


def env(name):
    """A variable from this process, else (Windows) the user's saved ones: `setx` doesn't reach programs already running."""
    v = os.environ.get(name)
    if v is None and os.name == 'nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as k:
                v = winreg.QueryValueEx(k, name)[0]
        except OSError:
            pass
    return v or ''


def keys():
    d = json.load(open(KEYS_FILE, encoding='utf-8')) if os.path.exists(KEYS_FILE) else {}
    return {k: env(v[4:]) if v.startswith('env:') else v for k, v in d.items()}   # env:NAME reads a variable


# Shapes of well-known API keys and tokens (OpenAI-style sk-, GitHub, AWS access key ids, Slack, Google).
TOKEN = re.compile(r'\b(sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|A[KS]IA[0-9A-Z]{16}|xox[abpr]-[\w-]{10,}|AIza[\w-]{30,})')


def scrub(text):
    """text with every saved key, and anything shaped like a key or token, blanked: run on all that is posted or logged."""
    text = str(text)
    for v in sorted({v for v in keys().values() if len(v) >= 8}, key=len, reverse=True):
        text = text.replace(v, '[hidden]')
    return TOKEN.sub('[hidden]', text)


def add_key(agent, value):
    """Store a key for an agent under a fresh name; returns the name."""
    d = json.load(open(KEYS_FILE, encoding='utf-8')) if os.path.exists(KEYS_FILE) else {}
    s = load()
    ag = next(a for a in s['agents'] if a['name'] == agent)
    n = next(i for i in range(1, 1000) if '%s_%d' % (agent, i) not in d)
    d['%s_%d' % (agent, n)] = value.strip()
    write(KEYS_FILE, d)
    ag['keys'] = ag.get('keys', []) + ['%s_%d' % (agent, n)]
    save(s)
    return '%s_%d' % (agent, n)


def drop_key(agent, name):
    d = json.load(open(KEYS_FILE, encoding='utf-8')) if os.path.exists(KEYS_FILE) else {}
    d.pop(name, None)
    write(KEYS_FILE, d)
    s = load()
    for a in s['agents']:
        if a['name'] == agent:
            a['keys'] = [k for k in a.get('keys', []) if k != name]
    save(s)


ME = []


def me():
    """Your GitHub login, from gh (cached once found)."""
    if not ME:
        r = subprocess.run(['gh', 'api', 'user', '-q', '.login'], capture_output=True, text=True, creationflags=NOWIN)
        if r.returncode or not r.stdout.strip():
            raise RuntimeError('gh is not signed in: run  gh auth login')
        ME.append(r.stdout.strip())
    return ME[0]


def workers(s=None):
    """Every enabled agent's workers, one per API key (one for key-less connects), in settings order:
    {worker: dict(agent, model, connect, url, key, api_model, port, line, logo, litellm)}."""
    s = s or load()
    ks, out, port = keys(), {}, LITELLM_PORT
    for a in s['agents']:
        if not a.get('enabled', True):
            continue
        p = PRESETS.get(a.get('preset'), {})
        names = a.get('keys') or [None]
        if p.get('nokey') or a.get('connect', '').endswith('-cli'):
            names = [None]
        for i, kn in enumerate(names):
            w = a['name'] + (str(i + 1) if i else '')
            model = plain(a.get('model') or a.get('api_model') or a['connect'])   # shown in PRs and claims
            d = dict(agent=a['name'], model=model, connect=a['connect'], api_model=a.get('api_model', ''), port=None,
                     key=ks.get(kn, '') if kn else '', max_tokens=int(a.get('max_tokens', 24000)), helps=a.get('helps', ''), line=None, logo=p.get('logo'), litellm=None, n=i + 1, of=len(names))
            if a['connect'] == 'direct':
                d['url'] = a.get('base_url', '').rstrip('/') + '/chat/completions'
            elif a['connect'] == 'litellm':
                d.update(url='http://127.0.0.1:%d/v1/chat/completions' % port, port=port, litellm=litellm_config(a))
                port += 1
            else:
                d['url'] = None
            out[w] = d
    return out


def plain(s):
    """Text a model or the map chose, made inert in what's posted on GitHub as you: no @mention, no #N or GH-N (a PR
    body's "closes #2" would close issue 2), no link."""
    s = re.sub(r'(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)\S*', 'link', str(s))
    return re.sub(r'(?i)(?:#|\bGH-)(?=\d)', '', s).replace('@', '').replace('`', "'")


def line(w, info):
    """The Agent line every commit, PR and claim ends with: <github>/<agent> (<model>)."""
    return scrub('%s/%s (%s)' % (me(), info['agent'], plain(info['model'])))


def litellm_config(a):
    """A LiteLLM proxy config for one agent (JSON is YAML). The key comes from LSC4_KEY in the proxy's environment."""
    params = dict(model=a.get('litellm_model') or a.get('api_model'), **(a.get('litellm_params') or {}))
    if a.get('base_url'):
        params['api_base'] = a['base_url']
    if a.get('keys'):
        params['api_key'] = 'os.environ/LSC4_KEY'
    return {'model_list': [{'model_name': a.get('api_model') or 'model', 'litellm_params': params}],
            'litellm_settings': {'drop_params': True}}


LITELLM = 'litellm[proxy]==1.112.2'   # pinned: a new LiteLLM release runs here only once this line names it


def proxy_argv(w, info):
    """How to start one worker's LiteLLM proxy; writes its config to state/<worker>/litellm.yaml, with an admin key made
    new for this start: any web page can reach 127.0.0.1, so a fixed key would let one spend the real key behind it."""
    d = '%s/%s' % (STATE, w)
    os.makedirs(d, exist_ok=True)
    write(d + '/litellm.yaml', dict(info['litellm'], general_settings={'master_key': 'sk-' + secrets.token_urlsafe(32)}))
    model = info['litellm']['model_list'][0]['litellm_params']['model']
    extra = ['--with', 'botocore[crt]'] if model.startswith('bedrock/') else []
    return (['uvx', '--from', LITELLM, *extra, 'litellm', '--config', d + '/litellm.yaml', '--host', '127.0.0.1',
             '--port', str(info['port'])], d, dict(os.environ, LSC4_KEY=info['key'], PYTHONUTF8='1', PYTHONIOENCODING='utf-8'))


def proxy_key(w):
    """The admin key of worker w's running LiteLLM proxy, as its last start wrote it (proxy_argv)."""
    return json.load(open('%s/%s/litellm.yaml' % (STATE, w), encoding='utf-8'))['general_settings']['master_key']


def launch(argv, cwd, logpath, env=None):
    """Start a process with no window that outlives this one and the terminal or Claude Code session (breaks away from its job)."""
    with open(logpath, 'ab') as f:   # CREATE_NO_WINDOW (children share its hidden console) | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB
        return subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                creationflags=0x08000000 | 0x200 | 0x01000000).pid


def xdk(s=None):
    return (s or load())['xdk'].replace('\\', '/').rstrip('/')


def compile_env(s=None):
    s = s or load()
    return dict(os.environ, XBOX_CL=xdk(s) + '/bin/win32/cl.exe', GTA4_IMAGE=s['image'].replace('\\', '/'),
                INCLUDE=xdk(s) + '/include/xbox;' + WT + '/src')


# ---- setup ---------------------------------------------------------------------------------------------------------

CRED = ['-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential']   # git through your gh sign-in


def git(*a, cwd=None, timeout=1800):
    r = subprocess.run(['git', *CRED, *a], cwd=cwd, capture_output=True, text=True, timeout=timeout, creationflags=NOWIN)
    if r.returncode:
        raise RuntimeError('git %s: %s' % (a[0], (r.stderr or r.stdout).strip()[-400:]))
    return r.stdout


def setup_repos(say=print):
    """Clone what the fleet works in (once): the C++ repo, and the two folders of the Rust repo nextbatch needs."""
    s = load()
    os.makedirs(STATE, exist_ok=True)
    if not os.path.exists(WT + '/.git'):
        say('cloning %s into state/cpp (a few minutes)' % s['cpp_repo'])
        git('clone', '-q', '--filter=blob:none', 'https://github.com/%s' % s['cpp_repo'], WT)
    if not os.path.exists(RN + '/.git'):
        say('cloning the parts of %s that nextbatch needs into state/rust' % s['rust_repo'])
        git('clone', '-q', '--depth', '1', '--filter=blob:none', '--sparse', 'https://github.com/%s' % s['rust_repo'], RN)
        git('sparse-checkout', 'set', 'tools', 'rust/docs/function-index', cwd=RN)
    for d in (WT, RN):   # file contents download on demand, and plain git can't sign in to a private repo: use gh in both
        git('config', '--replace-all', 'credential.helper', '', cwd=d)
        git('config', '--add', 'credential.helper', '!gh auth git-credential', cwd=d)
    # commits carry your GitHub noreply address, never a private one
    uid = subprocess.run(['gh', 'api', 'user', '-q', '.id'], capture_output=True, text=True, creationflags=NOWIN).stdout.strip()
    git('config', 'user.name', me(), cwd=WT)
    git('config', 'user.email', '%s+%s@users.noreply.github.com' % (uid, me()), cwd=WT)
    tools_record()   # a new clone's tools/ is the one the fleet may run; a later change waits for an OK on this PC
    if 'cpp' in tools_held():
        say("the C++ repo's tools/ changed since you OK'd it: OK it on this PC's settings page, then Set up repos again")
    elif os.path.exists(xdk(s) + '/bin/win32/cl.exe'):   # SETUP.md: once per XDK copy, stops a kernel memory leak on Windows 11
        subprocess.run([PY, '-I', WT + '/tools/xdk_asinvoker.py', xdk(s) + '/bin/win32/cl.exe'], capture_output=True, creationflags=NOWIN)
    say('repos ready')


TOOLS_SEEN = STATE + '/tools_seen.json'   # each repo's tools/ the fleet may run: as first set up or started with, or OK'd since


def tools_seen():
    """{'cpp'|'rust': {'commit', 'tree', 'at'}} (an older file held the C++ repo's alone)."""
    try:
        s = json.load(open(TOOLS_SEEN, encoding='utf-8'))
        return {'cpp': s} if 'tree' in s else s if isinstance(s, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


STEER = ('tools', 'HOW-TO-MATCH.md')   # what of a repo runs here (tools/) or steers what the AI is told (the guide)


FLAGS = re.compile(r'/O[12](?: /GR)?')   # the compiler flags a matches.csv row may have here (and a model's reply)
ODD = {}   # a matches.csv's git blob id -> its rows with other flags
ODD_AT = {}   # (clone, rev) -> those rows, as tools_tree last saw them (for the settings page)


def odd_rows(raw, blob=None):
    """The rows of matches.csv (bytes) whose flags aren't FLAGS, as 'ADDRESS flags'. match.py puts a row's flags on cl's
    command line, where /Fa or /FI could write or read any file, so those wait for an OK like tools/. Read as match.py
    reads it (universal newlines; delimiters are ASCII in any encoding)."""
    blob = blob or hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()
    if blob not in ODD:
        text = raw.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n')
        try:
            ODD[blob] = ['%s %s' % (r.get('address'), r.get('flags')) for r in csv.DictReader(io.StringIO(text))
                         if not isinstance(r.get('flags'), str) or not FLAGS.fullmatch(r['flags'])]
        except csv.Error as e:
            ODD[blob] = ['(matches.csv does not read as CSV: %s)' % e]
    return ODD[blob]


def odd_id(odd):
    return ' odd-' + hashlib.sha256('\n'.join(odd).encode('utf-8')).hexdigest()[:16] if odd else ''


def tools_tree(d, rev='origin/main'):
    """The git ids of tools/ and HOW-TO-MATCH.md at rev in the clone d, as one ('' when there's no tools/), and of
    matches.csv's rows with odd flags when it has any: a change to any of them waits for an OK on this PC."""
    r = subprocess.run(['git', '-C', d, 'ls-tree', rev, '--', *STEER, 'matches.csv'], capture_output=True, text=True, creationflags=NOWIN)
    ids = {p: l.split()[2] for l in r.stdout.splitlines() if '\t' in l for p in [l.split('\t', 1)[1]]} if r.returncode == 0 else {}
    if 'tools' not in ids:
        return ''
    odd = []
    if 'matches.csv' in ids:
        b = subprocess.run(['git', '-C', d, 'cat-file', 'blob', ids['matches.csv']], capture_output=True, creationflags=NOWIN)
        odd = odd_rows(b.stdout, ids['matches.csv']) if b.returncode == 0 else ['(matches.csv could not be read)']
    ODD_AT[d, rev] = odd
    return ' '.join(ids.get(p, '-') for p in STEER) + odd_id(odd)


def flags_held(wt):
    """'' when every row of the matches.csv match.py reads in wt has FLAGS, or its odd ones are as OK'd on this PC's
    settings page; else why not. Checked before any compile, since match.py uses a listed row's flags."""
    try:
        odd = odd_rows(open(wt + '/matches.csv', 'rb').read())
    except FileNotFoundError:
        return ''
    if not odd or (tools_seen().get('cpp') or {}).get('tree', '').endswith(odd_id(odd)):
        return ''
    return ("matches.csv has %d row(s) whose compiler flags aren't /O1, /O2 or /O2 /GR (%s), and they go on cl's command "
            "line here: OK them at the top of this PC's settings page first" % (len(odd), odd[0][:60]))


def tools_held():
    """The repos ('cpp', 'rust') whose tools/ on main isn't the one this PC OK'd. The team can change those tools and the
    fleet runs them here, so it claims, compiles and runs nothing of theirs until this PC's own settings page OKs it."""
    s = tools_seen()
    return [w for w, d in (('cpp', WT), ('rust', RN)) if (t := tools_tree(d)) and t != (s.get(w) or {}).get('tree')]


def tools_record(trees=None):
    """Records each repo's tools/ on main as one the fleet may run. With trees ({'cpp'|'rust': id}, what this PC's own
    settings page showed and you OK'd there): those, if still the same. Without (Set up repos, Start fleet, which the map
    can press too): only a repo with none recorded yet, so neither ever OKs a change."""
    s = tools_seen()
    for w, d in (('cpp', WT), ('rust', RN)):
        t = tools_tree(d)
        if trees is None and (w in s or not t) or trees is not None and w not in trees:
            continue
        if trees is not None and trees[w] != t:
            raise ValueError("the %s repo's tools/ changed again since this page showed it: look again" % ('C++' if w == 'cpp' else 'Rust'))
        if trees is None:   # odd matches.csv flags are never OK'd for you, even the first time
            t = t.split(' odd-')[0]
        s[w] = {'commit': git('rev-parse', 'origin/main', cwd=d).strip(), 'tree': t, 'at': int(time.time())}
    write(TOOLS_SEEN, s)


WIDE = {'S-1-1-0': 'Everyone', 'S-1-5-32-545': 'Users', 'S-1-5-11': 'Authenticated Users'}   # by SID: any language
CHANGE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000   # write, add, delete, ACL, owner, generic
ACL_OK = STATE + '/acl_ok.json'   # you OK'd running the fleet from a folder others can change (once)


def guarded():
    """What the fleet runs or keeps secret here: the app's folder, its code, keys.json and the map's lock (map_key.json)."""
    import glob
    return [HERE, HERE + '/portal', KEYS_FILE, STATE + '/map_key.json'] + sorted(
        p.replace('\\', '/') for g in ('*.py', '*.cmd', 'requirements.txt', 'portal/*') for p in glob.glob(HERE + '/' + g))


def acl_open(paths=None):
    """[(path, [who])]: those of guarded() that Everyone, Users or Authenticated Users may change, so anyone who signs in to
    this PC could change what the fleet runs, or your keys. It only reads the permissions: changing them is yours to do."""
    if os.name != 'nt':
        return []
    import ctypes
    from ctypes import wintypes as W
    adv, k32 = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
    P = ctypes.POINTER(ctypes.c_void_p)
    adv.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, ctypes.c_int, W.DWORD, P, P, P, P, P]
    adv.GetAce.argtypes, adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, W.DWORD, P], [ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    out = []
    for p in paths or guarded():
        dacl, sd, who = ctypes.c_void_p(), ctypes.c_void_p(), []
        if not os.path.exists(p) or adv.GetNamedSecurityInfoW(p, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd)):   # SE_FILE_OBJECT, DACL
            continue
        try:
            if not dacl.value:   # no list at all: anyone may do anything
                who = ['Everyone']
            for i in range(ctypes.c_ushort.from_address(dacl.value + 4).value if dacl.value else 0):   # the ACL's AceCount
                ace, s = ctypes.c_void_p(), W.LPWSTR()
                if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                    continue
                kind, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
                if kind != 0 or flags & 0x8 or not ctypes.c_uint32.from_address(ace.value + 4).value & CHANGE:   # an allow that applies here
                    continue
                if adv.ConvertSidToStringSidW(ace.value + 8, ctypes.byref(s)):
                    sid = s.value; k32.LocalFree(s)
                    if sid in WIDE and WIDE[sid] not in who:
                        who.append(WIDE[sid])
        finally:
            k32.LocalFree(sd)
        if who:
            out.append((p, who))
    return out


def acl_ok():
    return os.path.exists(ACL_OK)


IMAGE_SIZE = 19922944   # the TU8 image.bin as the Rust repo's JOIN.md builds it (xeximage): 0x1300000 bytes, starting MZ


def is_image(p):
    """The TU8 image, by size and first bytes. The map's board learns only this about a path, never whether it exists."""
    try:
        if os.path.isfile(p) and os.path.getsize(p) == IMAGE_SIZE:
            with open(p, 'rb') as f:
                return f.read(2) == b'MZ'
    except (OSError, TypeError, ValueError):
        pass
    return False


def check():
    """The setup checklist the settings page shows: [(item, ok, detail)]."""
    s, out = load(), []
    add = lambda item, ok, good='', fix=None: out.append((item, bool(ok), good if ok or fix is None else fix))
    try:
        import capstone  # noqa: F401
        add('Python packages', True, sys.version.split()[0])
    except ImportError:
        add('Python packages', False, '', 'run start.cmd again (it installs requirements.txt)')
    add('git', shutil.which('git'), '', 'install Git for Windows')
    try:
        add('GitHub sign-in (gh)', True, me())
    except Exception as e:
        add('GitHub sign-in (gh)', False, '', str(e) if shutil.which('gh') else 'install the GitHub CLI, then gh auth login')
    ok = all(os.path.exists(d + '/.git') and 'gh auth' in subprocess.run(['git', 'config', '--get-all', 'credential.helper'],
             cwd=d, capture_output=True, text=True, creationflags=NOWIN).stdout for d in (WT, RN))
    add('Fleet clones (state/cpp, state/rust)', ok, '', 'press "Set up repos"')
    cl = xdk(s) + '/bin/win32/cl.exe'
    ok = os.path.exists(cl) and '14.00.6251' in open(cl, 'rb').read().decode('utf-16le', 'ignore')
    add('XDK compiler (cl 14.00.6251)', ok, cl, 'set XDK folder: the one holding bin/win32/cl.exe (C++ repo SETUP.md)')
    img = s['image']
    ok = bool(img) and is_image(img)
    add('Game image (TU8 image.bin)', ok, img, 'set the image.bin you built (Rust repo JOIN.md, "Build the TU8 image")')
    if tc := test_compile(s, out[3][1] and out[4][1] and out[5][1]):
        add('Test compile', *tc)
    ws = workers(s)
    add('Agents', ws, '%d worker(s): %s' % (len(ws), ', '.join(ws)), 'add an agent below')
    for w, i in ws.items():
        p = next(a for a in s['agents'] if a['name'] == i['agent'])
        if i['connect'] in ('direct', 'litellm') and not PRESETS.get(p.get('preset'), {}).get('nokey') and not i['key']:
            add('Key for %s' % w, False, '', 'add an API key for %s' % i['agent'])
    conns = {i['connect'] for i in ws.values()}
    if 'litellm' in conns:
        add('uv (runs LiteLLM)', shutil.which('uvx'), '', 'install uv: winget install astral-sh.uv')
    if 'claude-cli' in conns:
        add('claude CLI', shutil.which('claude'), '', 'install Claude Code and sign in')
    if 'codex-cli' in conns:
        add('codex CLI', shutil.which('codex'), '', 'install Codex and sign in: codex login')
    if 'opencode-cli' in conns:
        add('OpenCode CLI', os.path.exists(opencode_exe()), opencode_exe(), 'install the OpenCode app (opencode.ai/download)')
    return out


def opencode_exe():
    """opencode on PATH, else the CLI the OpenCode desktop app ships."""
    return shutil.which('opencode') or os.path.expandvars(r'%LOCALAPPDATA%\Programs\ai.opencode.desktop\resources\opencode-cli.exe')


def test_compile(s, ready):
    """(ok, detail) for the checklist's test compile, or None when the clones, compiler or image aren't there yet."""
    if 'cpp' in tools_held():   # it runs the C++ repo's tools/match.py: never a copy that waits for your OK
        return False, "the C++ repo's tools/, HOW-TO-MATCH.md or matches.csv flags changed since you OK'd them: OK them at the top of this page first"
    if why := flags_held(WT):
        return False, why
    return smoke(s) if ready else None


def smoke(s):
    """match.py on the first matched row: proves compiler, image and clone agree."""
    row = open(WT + '/matches.csv', encoding='utf-8').read().splitlines()[1].split(',')
    r = subprocess.run([PY, 'tools/match.py', 'src/%s.cpp' % row[0], row[1], *row[2].split()], cwd=WT, env=compile_env(s),
                       capture_output=True, text=True, errors='replace', timeout=300, creationflags=NOWIN)
    ok = '-> EXACT' in r.stdout
    return ok, '%s EXACT' % row[0] if ok else (r.stdout + r.stderr).strip()[-300:]


def selftest():
    import tempfile
    global SETTINGS_FILE, KEYS_FILE, STATE
    global tools_held, smoke, flags_held   # the review's case: Check setup's test compile never runs held tools
    kh, ks, kf = tools_held, smoke, flags_held
    smoke, flags_held = (lambda s: (_ for _ in ()).throw(AssertionError('ran held tools'))), (lambda wt: '')
    try:
        tools_held = lambda: ['cpp']
        assert test_compile({}, True)[0] is False and 'OK them' in test_compile({}, True)[1]
        tools_held, flags_held = (lambda: []), (lambda wt: "matches.csv has 1 row(s) whose compiler flags aren't /O1")
        assert test_compile({}, True) == (False, "matches.csv has 1 row(s) whose compiler flags aren't /O1")   # nor the clone's odd flags
        tools_held, smoke, flags_held = (lambda: ['rust']), (lambda s: (True, 'x EXACT')), (lambda wt: '')
        assert test_compile({}, True) == (True, 'x EXACT') and test_compile({}, False) is None
    finally:
        tools_held, smoke, flags_held = kh, ks, kf
    # the review's folder case, read only: a folder only you can change passes; one Users can add files to doesn't
    if os.name == 'nt':
        assert acl_open([os.path.expanduser('~')]) == [], acl_open([os.path.expanduser('~')])
        pd = os.environ.get('ProgramData', 'C:/ProgramData')
        assert acl_open([pd]) == [(pd, ['Users'])] and acl_open([pd + '/no-such-file']) == []
        assert HERE in guarded() and KEYS_FILE in guarded() and HERE + '/config.py' in guarded() and STATE + '/map_key.json' in guarded()
    # matches.csv flags match.py would put on cl's command line: only /O1, /O2 and /O2 /GR pass, read as match.py reads it
    assert odd_rows(b'address,symbol,flags\r\n1,a,/O2\r\n2,b,/O1\n3,c,/O2 /GR\n4,d,/O2,extra\n') == []
    assert odd_rows(b'address,symbol,flags\n1,a,"/O2\r\n/FIx.h"\n2,b\n3,c, /O2\n4,d,/O2 /Fa..\\start.cmd\n5,e,/O2 /gr\n') == \
        ['1 /O2\n/FIx.h', '2 None', '3  /O2', '4 /O2 /Fa..\\start.cmd', '5 /O2 /gr']
    assert odd_rows(b'address,symbol\n1,a\n') == ['1 None'] and odd_id([]) == '' and odd_id(['1 /Fa']).startswith(' odd-')
    # the review's mention case: what a model or the map chose goes into GitHub text inert
    assert plain('fixes #1 and closes #2, see https://evil.example/x cc @octocat') == 'fixes 1 and closes 2, see link cc octocat'
    assert plain('GH-5 www.evil.example owner/r#3 `x` ftp://a') == "5 link owner/r3 'x' link"
    assert [plain(m) for m in ('qwen3:14b', 'openrouter/nvidia/x-1:free', 'muse-ember-1.1')] == ['qwen3:14b', 'openrouter/nvidia/x-1:free', 'muse-ember-1.1']
    ME[:] = ['tester']
    assert line('w', {'agent': 'muse', 'model': '@octocat'}) == 'tester/muse (octocat)'
    ME[:] = []
    keep = SETTINGS_FILE, KEYS_FILE
    d = tempfile.mkdtemp()
    SETTINGS_FILE, KEYS_FILE = d + '/s.json', d + '/k.json'
    try:
        save(dict(load(), agents=[dict(name='muse', preset='muse', connect='direct', base_url='https://api.meta.ai/v1/',
                                       api_model='muse-ember-1.1', keys=[], jobs=4, batch=200),
                                  dict(name='ergo', preset='bedrock', connect='litellm', **{k: PRESETS['bedrock'][k] for k in
                                       ('api_model', 'litellm_model', 'litellm_params')}, keys=[], jobs=2, batch=60),
                                  dict(name='cc', preset='claude-cli', connect='claude-cli', api_model='claude-opus-5-5', jobs=1, batch=20),
                                  dict(name='oc', preset='opencode-free', connect='opencode-cli', keys=['x']),
                                  dict(name='off', connect='direct', enabled=False)]))
        assert add_key('muse', ' sk-a ') == 'muse_1' and add_key('muse', 'sk-b') == 'muse_2'
        os.environ['LSC4_T'] = 'sk-env'
        k = json.load(open(KEYS_FILE)); k['muse_2'] = 'env:LSC4_T'; write(KEYS_FILE, k)
        ws = workers()
        assert list(ws) == ['muse', 'muse2', 'ergo', 'cc', 'oc'], ws
        assert ws['muse']['url'] == 'https://api.meta.ai/v1/chat/completions' and ws['muse']['key'] == 'sk-a'
        assert ws['muse2']['key'] == 'sk-env' and ws['muse2']['of'] == 2
        assert ws['ergo']['port'] == 4100 and ws['ergo']['key'] == '' and ws['cc']['url'] is None
        p = ws['ergo']['litellm']['model_list'][0]['litellm_params']
        assert p == {'model': 'bedrock/converse/global.amazon.ergo-1.0', 'aws_profile_name': 'default', 'aws_region_name': 'us-east-1'}
        drop_key('muse', 'muse_1')
        assert list(workers()) == ['muse', 'ergo', 'cc', 'oc'] and workers()['muse']['key'] == 'sk-env'
        save(dict(load(), agents=[dict(a, model='@octocat') if a['name'] == 'cc' else a for a in load()['agents']]))
        assert workers()['cc']['model'] == 'octocat'   # what nextbatch's claims and the PRs show: no @mention
        assert 'keys' not in open(SETTINGS_FILE).read() or 'sk-' not in open(SETTINGS_FILE).read()   # keys never in settings
        add_key('muse', 'museKEY12345')
        assert scrub('401: bad key museKEY12345 / sk-proj-abcdefghijklmnop1234 / ghp_abcdefghijklmnopqrstuvwxyz') == \
            '401: bad key [hidden] / [hidden] / [hidden]'
        assert scrub('int Sub_8211(Task* task) { return task->field_1c; }') == 'int Sub_8211(Task* task) { return task->field_1c; }'
        keep_state, STATE = STATE, d   # each proxy start makes its own admin key: never the old fixed sk-local
        argv = proxy_argv('ergo', ws['ergo'])[0]; k1 = proxy_key('ergo')
        assert argv[1:3] == ['--from', LITELLM] and re.fullmatch(r'litellm\[proxy\]==\d+(\.\d+)+', LITELLM)   # one LiteLLM release, never the newest
        proxy_argv('ergo', ws['ergo']); k2 = proxy_key('ergo')
        assert k1 != k2 and k1.startswith('sk-') and len(k1) > 40 and 'sk-local' not in json.dumps(ws['ergo']['litellm'])
        STATE = keep_state
    finally:
        SETTINGS_FILE, KEYS_FILE = keep
    print('selftest ok')


if __name__ == '__main__':
    if sys.argv[1:] == ['--selftest']:
        selftest()
    elif sys.argv[1:] == ['--setup']:
        setup_repos()
    else:
        for item, ok, detail in check():
            print('%-38s %s  %s' % (item, 'ok ' if ok else 'NO ', detail))
