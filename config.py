"""Everything one person's fleet needs to know, in two local files beside this one (both gitignored):

  settings.json  paths, repos, agents (written by the settings page, http://127.0.0.1:8787/settings.html)
  keys.json      API keys, by name. Never sent anywhere but the agent's own provider, never shown back by the portal.

state/ holds the fleet's own clones (state/cpp, state/rust), each worker's harness logs and the fleet's batch files.

  python -I config.py --selftest
"""
import csv, hashlib, hmac, io, json, os, re, secrets, shutil, subprocess, sys, tempfile, time

# Windows runs a program named without a folder (git, gh, ...) from the working folder first, before PATH, unless this is
# set; nextbatch.py and match.py are run with a clone as theirs, so a git.exe the team merged there would run. Their
# children (and ours) inherit it.
os.environ['NoDefaultCurrentDirectoryInExePath'] = '1'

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


def hello(t, n):
    """The portal's answer to /api/hello?n=: proof that it holds pass t, which tells nothing of t."""
    return hmac.new(t.encode(), b'lsc4-portal-hello:' + n.encode(), 'sha256').hexdigest()


def ours(port):
    """True when what answers on 127.0.0.1:port is this app's portal as this user started it: it proves it holds that
    start's pass (in token_file, which only this user can read) and nobody sends the pass for it. Another program, maybe
    another account's, could hold the port, and the pass, a page with it or your keys must never go there."""
    import http.client
    t, n = portal_token(port), secrets.token_hex(16)
    if not t:
        return False
    c = http.client.HTTPConnection('127.0.0.1', int(port), timeout=5)   # (no proxy from the environment, as urllib would)
    try:
        c.request('GET', '/api/hello?n=' + n)
        r = c.getresponse()
        got = json.loads(r.read(4096)).get('proof') if r.status == 200 else None
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        c.close()
    return isinstance(got, str) and hmac.compare_digest(got, hello(t, n))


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
TOKEN = re.compile(r'\b(sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|A[KS]IA[0-9A-Z]{16}|xox[abpr]-[\w-]{10,}|AIza[\w-]{30,}|hf_[A-Za-z0-9]{30,})'
                   # an AWS secret access key: 40 of A-Z a-z 0-9 / +, with upper, lower and a digit (so never a git commit id)
                   r'|(?<![A-Za-z0-9/+])(?=[A-Za-z0-9/+]{0,39}[A-Z])(?=[A-Za-z0-9/+]{0,39}[a-z])(?=[A-Za-z0-9/+]{0,39}\d)[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])')
# A path on this PC (C:\..., \\server\..., /Users/..., file:/...), to the end of the text around it: a path may hold spaces
# (a drive path even right after a letter, as "x" __FILE__ makes it; X:// is a link's scheme, not a path)
PATH = re.compile(r'(?:[A-Za-z]:(?:\\|/(?!/))|(?<![\w/.])(?:\\\\|/(?:Users|home|mnt|tmp|[A-Za-z])/)|(?i:\bfile:/))[^"\'<>|\r\n]*')


def paths(text):
    """text with every path on this PC blanked: they name your Windows user, and the places the fleet keeps things."""
    return PATH.sub('[path]', str(text))


def local(text):
    """Whether text names a place on this PC: your home folder or \\Users\\<you> on any drive, the temp folder, this app's
    folder, the XDK or the game image's folder (in either slash, any case, and with C's doubled backslashes)."""
    norm = lambda t: re.sub(r'\\+', r'\\', str(t).replace('/', '\\')).lower().rstrip('\\')
    t, home = norm(text), os.path.expanduser('~')
    s = load()
    roots = [home, tempfile.gettempdir(), HERE, xdk(s), os.path.dirname(s.get('image') or '')]
    pats = [re.escape(norm(r)) for r in roots if len(norm(r)) > 3] + [r'\\(?:users|home)\\' + re.escape(os.path.basename(home).lower())]
    return bool(re.search(r'(?:%s)(?![\w.-])' % '|'.join(pats), t))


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
        r = subprocess.run([exe('gh'), 'api', 'user', '-q', '.login'], capture_output=True, text=True, creationflags=NOWIN)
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
    s = re.sub(r'[/\\]{2,}[\w-]+(?:\.[\w-]+)+\S*', 'link', s)   # //example.com, a link a page opens as https: too
    return re.sub(r'(?i)(?:#|\bGH-)(?=\d)', '', s).replace('@', '').replace('`', "'")


def line(w, info):
    """The Agent line every commit, PR and claim ends with: <github>/<agent> (<model>)."""
    return scrub('%s/%s (%s)' % (me(), info['agent'], plain(info['model'])))


SECRET_REF = re.compile(r'(?i)os\.environ|(?:^|/)oidc/')   # LiteLLM reads os.environ/NAME and oidc/env|file/... as secrets


def litellm_config(a):
    """A LiteLLM proxy config for one agent (JSON is YAML). The key comes from LSC4_KEY in the proxy's environment."""
    params = dict(model=a.get('litellm_model') or a.get('api_model'), **(a.get('litellm_params') or {}))
    if a.get('base_url'):
        params['api_base'] = a['base_url']
    if a.get('keys'):
        params['api_key'] = 'os.environ/LSC4_KEY'
    return {'model_list': [{'model_name': a.get('api_model') or 'model', 'litellm_params': params}],
            'litellm_settings': {'drop_params': True}}


LITELLM = 'litellm[proxy]==1.112.2'   # pinned: a new LiteLLM release runs here only once this line and the file below name it
LITELLM_REQ = HERE + '/litellm-requirements.txt'   # it and every package it pulls in (botocore[crt] too), each by hash
LITELLM_VENV = STATE + '/litellm'


def litellm_exe(install=False):
    """LiteLLM as LITELLM_REQ pins it, in its own venv. With install (Start fleet, one process for all the fleets): made
    again when that file changed, with uv pip install --require-hashes, so a package that isn't the one pinned stops it."""
    lx, mark = LITELLM_VENV + '/Scripts/litellm.exe', LITELLM_VENV + '/pinned.sha256'
    h = hashlib.sha256(open(LITELLM_REQ, 'rb').read()).hexdigest()
    try:
        if os.path.exists(lx) and open(mark, encoding='ascii').read() == h:
            return lx
    except OSError:
        pass
    if not install:
        raise OSError("LiteLLM isn't installed as litellm-requirements.txt pins it: press Start fleet")
    shutil.rmtree(LITELLM_VENV, ignore_errors=True)
    # no uv.toml (a parent folder's, yours or C:\ProgramData's) and no UV_ variable steers it: wheels only, from PyPI, each
    # by its hash, into a venv of this app's own Python, run from this folder
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('UV_')}
    for a in (['venv', '-q', '--no-config', '--python', getattr(sys, '_base_executable', sys.executable), LITELLM_VENV],
              ['pip', 'install', '-q', '--no-config', '--no-build', '--index-url', 'https://pypi.org/simple', '--require-hashes',
               '-r', LITELLM_REQ, '--python', LITELLM_VENV + '/Scripts/python.exe']):
        r = subprocess.run([exe('uv'), *a], cwd=HERE, env=env, capture_output=True, text=True, errors='replace', timeout=900, creationflags=NOWIN)
        if r.returncode:
            raise OSError('uv %s: %s' % (a[0], (r.stdout + r.stderr).strip()[-300:]))
    with open(mark, 'w', encoding='ascii') as f:
        f.write(h)
    return lx


def proxy_argv(w, info):
    """How to start one worker's LiteLLM proxy; writes its config to state/<worker>/litellm.yaml, with an admin key made
    new for this start: any web page can reach 127.0.0.1, so a fixed key would let one spend the real key behind it."""
    m = info['litellm']['model_list'][0]
    if any(SECRET_REF.search(str(v)) for v in (m['model_name'], m['litellm_params'].get('model'), m['litellm_params'].get('api_base'))):
        raise ValueError("%s: its model or address names os.environ/ or oidc/, which LiteLLM would read as a secret of this "
                         "PC's (and quote in its errors): not started" % w)
    d = '%s/%s' % (STATE, w)
    os.makedirs(d, exist_ok=True)
    write(d + '/litellm.yaml', dict(info['litellm'], general_settings={'master_key': 'sk-' + secrets.token_urlsafe(32)}))
    return ([litellm_exe(), '--config', d + '/litellm.yaml', '--host', '127.0.0.1', '--port', str(info['port'])], d, dict(os.environ, LSC4_KEY=info['key'], PYTHONUTF8='1', PYTHONIOENCODING='utf-8'))


def proxy_key(w):
    """The admin key of worker w's running LiteLLM proxy, as its last start wrote it (proxy_argv)."""
    return json.load(open('%s/%s/litellm.yaml' % (STATE, w), encoding='utf-8'))['general_settings']['master_key']


COMPILE_SECS = 120   # one compile's limit: a template that doubles at each step can run on for hours


def run_tree(argv, secs, **kw):
    """subprocess.run with text output that, past secs, ends argv's whole process tree (cl.exe under match.py too),
    then returns what it printed, with a line saying so; returncode is then not 0."""
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors='replace', creationflags=NOWIN, **kw) as p:
        try:
            out, err = p.communicate(timeout=secs)
        except subprocess.TimeoutExpired:
            try:
                subprocess.run([exe('taskkill'), '/PID', str(p.pid), '/T', '/F'], capture_output=True, timeout=60, creationflags=NOWIN)
            finally:
                p.kill()
            out, err = p.communicate()
            err += '\nerror: stopped after %d s: it ran too long\n' % secs
        return subprocess.CompletedProcess(argv, p.returncode, out, err)


def launch(argv, cwd, logpath, env=None):
    """Start a process with no window that outlives this one and the terminal or Claude Code session (breaks away from its job)."""
    with open(logpath, 'ab') as f:   # CREATE_NO_WINDOW (children share its hidden console) | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB
        return subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                creationflags=0x08000000 | 0x200 | 0x01000000).pid


def xdk(s=None):
    return (s or load())['xdk'].replace('\\', '/').rstrip('/')


def compile_env(s=None):
    """match.py's environment. INCLUDE is the XDK's headers only, as the C++ repo's SETUP.md has it: with src/ on it too, an
    XDK header that asks for one the XDK doesn't ship (xbcrash.h for <xboxdbg.h>) would read a src/ file no check saw."""
    s = s or load()
    return dict(os.environ, XBOX_CL=xdk(s) + '/bin/win32/cl.exe', GTA4_IMAGE=s['image'].replace('\\', '/'), INCLUDE=xdk(s) + '/include/xbox')


# ---- the programs it runs: by full path, each checked against its hash as you OK'd it, before every run ------------

PINS = STATE + '/pins.json'   # {'exe': name -> full path, 'sha': path -> sha256}: as first used, or as you last OK'd them
EXES = ('git', 'gh', 'uv', 'powershell', 'taskkill')
CL_FILES = ('cl.exe', 'cl.exe.manifest', 'c1.dll', 'c1xx.dll', 'c2.dll', 'mspdb80.dll', 'mspdbcore.dll', 'msobj80.dll', 'tlbref.dll',
            '1033/clui.dll', 'Microsoft.VC80.CRT.manifest', 'msvcr80.dll', 'msvcp80.dll')   # (as a compile loads them; the
# manifests say how Windows starts cl.exe and where it may take its C runtime from: this folder's copy among them)


def sha(p):
    try:
        with open(p, 'rb') as f:
            return hashlib.file_digest(f, 'sha256').hexdigest()
    except OSError:
        return ''


def pins():
    try:
        p = json.load(open(PINS, encoding='utf-8'))
        return {'exe': dict(p['exe']), 'sha': dict(p['sha'])}
    except (OSError, ValueError, KeyError, TypeError):
        return {'exe': {}, 'sha': {}}


def cl_files(s=None):
    """The XDK compiler's files that a compile loads (cl.exe and its manifest, its front and back ends, their DLLs and messages)."""
    x = xdk(s)
    return [x + '/bin/win32/' + f for f in CL_FILES if x and os.path.isfile(x + '/bin/win32/' + f)]


def pin(names=EXES, files=None, fresh=True):
    """Record each named program's full path where Windows finds it now (never in the working folder: see the top), and the
    hash of it and of the compiler's files: once at first use (fresh False: only what isn't recorded yet), and again on
    the settings page's OK."""
    p = {'exe': {}, 'sha': {}} if fresh else pins()
    for n in names:
        if fresh or not p['exe'].get(n):
            p['exe'][n] = (shutil.which(n) or '').replace('\\', '/')
    for f in [x for x in p['exe'].values() if x] + (cl_files() if files is None else files):
        if fresh or f not in p['sha']:
            p['sha'][f] = sha(f)
    write(PINS, p)
    return p


def exe(name):
    """name's full path as recorded (pin), once its file still has the hash it had then; else it isn't run."""
    p = pins()
    if not p['exe'].get(name) or p['exe'][name] not in p['sha']:
        p = pin([name], [], fresh=False)
    path = p['exe'][name]
    if not path:
        raise RuntimeError('%s: not found on PATH' % name)
    if sha(path) != p['sha'][path]:
        raise RuntimeError("%s (%s) changed since you OK'd it, so the fleet won't run it: if you updated it yourself, press "
                           "OK at the top of this PC's settings page" % (name, path))
    return path


def argv(cmd):
    """cmd with a program of EXES named by its checked full path (exe)."""
    return [exe(cmd[0]), *cmd[1:]] if cmd and cmd[0] in EXES else list(cmd)


def compiler_changed(s=None):
    """'' when each of the XDK compiler's files has the hash it had when first used or OK'd, else why not to compile."""
    files, p = cl_files(s), pins()
    if new := [f for f in files if f not in p['sha']]:
        p = pin([], new, fresh=False)
    bad = [f for f in files if sha(f) != p['sha'][f]]
    return ("the XDK compiler's %s changed since you OK'd it: if you changed it yourself, press OK at the top of this PC's "
            "settings page" % ', '.join(os.path.basename(f) for f in bad)) if bad else ''


def changed():
    """[(path, why)]: each recorded program or compiler file whose hash isn't what you OK'd."""
    return [(f, ["(changed since you OK'd it)" if os.path.exists(f) else "(gone since you OK'd it)"]) for f, h in pins()['sha'].items() if sha(f) != h]


# ---- setup ---------------------------------------------------------------------------------------------------------

CRED = ['-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential']   # git through your gh sign-in


def git(*a, cwd=None, timeout=1800):
    r = subprocess.run([exe('git'), *CRED, *a], cwd=cwd, capture_output=True, text=True, timeout=timeout, creationflags=NOWIN)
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
        git('config', 'core.symlinks', 'false', cwd=d)   # a link in the team's files is checked out as a plain file
        git('config', '--replace-all', 'credential.helper', '', cwd=d)
        git('config', '--add', 'credential.helper', '!gh auth git-credential', cwd=d)
    # commits carry your GitHub noreply address, never a private one
    uid = subprocess.run([exe('gh'), 'api', 'user', '-q', '.id'], capture_output=True, text=True, creationflags=NOWIN).stdout.strip()
    git('config', 'user.name', me(), cwd=WT)
    git('config', 'user.email', '%s+%s@users.noreply.github.com' % (uid, me()), cwd=WT)
    tools_record()   # a new clone's tools/ is the one the fleet may run; a later change waits for an OK on this PC
    if 'cpp' in tools_held():
        say("the C++ repo's tools/ changed since you OK'd it: OK it on this PC's settings page, then Set up repos again")
    elif os.path.exists(xdk(s) + '/bin/win32/cl.exe'):   # SETUP.md: once per XDK copy, stops a kernel memory leak on Windows 11
        subprocess.run([PY, '-I', WT + '/tools/xdk_asinvoker.py', xdk(s) + '/bin/win32/cl.exe'], capture_output=True, creationflags=NOWIN)
        p = pins(); p['sha'].update({f: sha(f) for f in cl_files(s)}); write(PINS, p)   # (it may change cl.exe.manifest: as it is now, OK'd)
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
HEADER = ['address', 'symbol', 'flags']   # matches.csv's first line, exactly
ADDR = re.compile(r'[0-9A-F]{8}', re.I)
SWITCH = re.compile(r'[/-][A-Za-z0-9_+=-]+')   # one cl switch: no file name, path, @file or quote can be in it
NEVER = re.compile(r'[/-](?:F|I|AI|B|T|Y|P|doc|link|d\d)', re.I)   # switches that name files to write or read, or other compiler parts
ODD = {}   # a matches.csv's git blob id -> its rows with other flags, and those no OK can pass
ODD_AT = {}   # (clone, rev) -> those, as tools_tree last saw them (for the settings page)


def csv_rows(raw):
    """matches.csv (bytes) as match.py reads it (universal newlines; delimiters are ASCII in any encoding), as dicts.
    ValueError unless its header is exactly HEADER: a quoted field could hide rows in it otherwise."""
    r = csv.DictReader(io.StringIO(raw.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '\n')))
    try:
        if r.fieldnames != HEADER:
            raise ValueError('its header is not exactly address,symbol,flags')
        return list(r)
    except csv.Error as e:
        raise ValueError('it does not read as CSV: %s' % e)


def never(r):
    """Why no OK can pass this matches.csv row, or ''."""
    if None in r or None in r.values():
        return 'it has more or fewer than 3 fields'
    if not ADDR.fullmatch(r['address']):
        return 'its address is not 8 hex digits'
    bad = [f for f in r['flags'].split() if not SWITCH.fullmatch(f) or NEVER.match(f)]
    return 'cl switches that name files, @files or other compiler parts: %s' % ' '.join(bad) if bad else ''


def odd_rows(raw, blob=None):
    """matches.csv (bytes) as {'odd': [[address, flags]] of rows whose flags aren't FLAGS, 'never': [[address, flags,
    why]] of rows no OK can pass}. match.py puts a row's flags on cl's command line, where /Fa or /FI could write or read
    any file: odd ones wait for an OK like tools/, those in never() (and a file not read as match.py reads it) never run."""
    blob = blob or hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()
    if blob not in ODD:
        out = {'odd': [], 'never': []}
        try:
            for r in csv_rows(raw):
                if why := never(r):
                    out['never'].append([str(r.get('address')), str(r.get('flags')), why])
                elif not FLAGS.fullmatch(r['flags']):
                    out['odd'].append([r['address'], r['flags']])
        except ValueError as e:
            out = {'odd': [], 'never': [['', '', 'matches.csv: %s' % e]]}
        ODD[blob] = out
    return ODD[blob]


def odd_id(rows):
    """What tools_tree adds for odd or never-OK rows: the hash of the odd rows exactly as the page lists them."""
    return (' odd-' + hashlib.sha256(json.dumps(rows['odd']).encode('utf-8')).hexdigest()[:16] if rows['odd'] else '') + \
        (' never' if rows['never'] else '')


def tools_tree(d, rev='origin/main'):
    """The git ids of tools/ and HOW-TO-MATCH.md at rev in the clone d, as one ('' when there's no tools/), and of
    matches.csv's rows with odd flags when it has any: a change to any of them waits for an OK on this PC."""
    r = subprocess.run([exe('git'), '-C', d, 'ls-tree', rev, '--', *STEER, 'matches.csv'], capture_output=True, text=True, creationflags=NOWIN)
    ids = {p: l.split()[2] for l in r.stdout.splitlines() if '\t' in l for p in [l.split('\t', 1)[1]]} if r.returncode == 0 else {}
    if 'tools' not in ids:
        return ''
    odd = {'odd': [], 'never': []}
    if 'matches.csv' in ids:
        b = subprocess.run([exe('git'), '-C', d, 'cat-file', 'blob', ids['matches.csv']], capture_output=True, creationflags=NOWIN)
        odd = odd_rows(b.stdout, ids['matches.csv']) if b.returncode == 0 else {'odd': [], 'never': [['', '', 'matches.csv could not be read']]}
    ODD_AT[d, rev] = odd
    return ' '.join(ids.get(p, '-') for p in STEER) + odd_id(odd)


def flags_held(wt):
    """'' when every row of the matches.csv match.py reads in wt has FLAGS, or its odd ones are as OK'd on this PC's
    settings page; else why not. Checked before any compile, since match.py uses a listed row's flags."""
    try:
        rows = odd_rows(open(wt + '/matches.csv', 'rb').read())
    except FileNotFoundError:
        return ''
    if rows['never']:
        a, f, why = rows['never'][0]
        return 'matches.csv has %d row(s) no OK can pass (%s: %s): the team has to fix it' % (len(rows['never']), a or 'the file', why)
    if not rows['odd'] or (tools_seen().get('cpp') or {}).get('tree', '').endswith(odd_id(rows)):
        return ''
    return ("matches.csv has %d row(s) whose compiler flags aren't /O1, /O2 or /O2 /GR (%s), and they go on cl's command "
            "line here: OK them at the top of this PC's settings page first" % (len(rows['odd']), ' '.join(rows['odd'][0])[:60]))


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
        if trees is not None and t.endswith(' never'):
            raise ValueError("the C++ repo's matches.csv has rows no OK can pass: the team has to fix them first")
        if trees is None:   # odd matches.csv flags are never OK'd for you, even the first time
            t = t.split(' odd-')[0]
        s[w] = {'commit': git('rev-parse', 'origin/main', cwd=d).strip(), 'tree': t, 'at': int(time.time())}
    write(TOOLS_SEEN, s)


WIDE = {'S-1-1-0': 'Everyone', 'S-1-5-32-545': 'Users', 'S-1-5-11': 'Authenticated Users', 'S-1-5-4': 'INTERACTIVE',
        'S-1-2-0': 'LOCAL'}   # by SID: any language
TRUST = {'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-3-4'}   # SYSTEM, Administrators, CREATOR OWNER and OWNER RIGHTS (the
# owner, who is checked as such: acl_open)
CHANGE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000   # write, add, delete, ACL, owner, generic
# A folder above one of them: who can rename or delete it (or a folder in it), or change its permissions or owner, can put
# a folder of their own in its place, with their own copy of everything under it. (A drive's root can't be renamed.)
ABOVE = 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000
ACL_OK = STATE + '/acl_ok.json'   # you OK'd running the fleet from a folder others can change (once)


def programs():
    """Each program the fleet starts by name (uv, git, gh, claude, codex, opencode) where Windows finds it, with every PATH
    folder searched before it: whoever can write one of those can put a program of their own in its place."""
    dirs, out = [d for d in os.environ.get('PATH', '').split(os.pathsep) if d], []
    key = lambda p: os.path.normcase(os.path.abspath(p))
    for p in [shutil.which(n) for n in ('uv', 'git', 'gh', 'claude', 'codex', 'powershell', 'taskkill')] + [opencode_exe()]:
        if p and os.path.exists(p):
            k = next((i for i, d in enumerate(dirs) if key(d) == key(os.path.dirname(p))), 0)
            out += dirs[:k] + [os.path.dirname(p), p]
    return out


def guarded():
    """What the fleet runs, keeps secret or goes by here: the app's folder and code, keys.json, settings.json, state/ (the
    map's lock and sign-in, the OKs, the clones whose tools/ run here, each LiteLLM config and LiteLLM itself), the Python
    it runs on, the XDK's compiler and headers, the game image, and the programs it starts from PATH."""
    import glob, sysconfig
    py = [sys.prefix, sys.prefix + '/pyvenv.cfg', os.path.dirname(PY), PY, sysconfig.get_paths()['purelib'], sys.base_prefix]
    s = load()
    x = (s.get('xdk') or '').replace('\\', '/').rstrip('/')
    py += [x + d for d in ('', '/bin', '/bin/win32', '/include', '/include/xbox')] + sorted(
        glob.glob(x + '/bin/win32/*.exe') + glob.glob(x + '/bin/win32/*.dll')) if x else []
    py += [s['image']] if s.get('image') else []
    py += [LITELLM_VENV + d for d in ('', '/Scripts', '/Scripts/litellm.exe', '/Scripts/python.exe', '/Lib/site-packages')] + programs()
    return [HERE, HERE + '/portal', KEYS_FILE, SETTINGS_FILE, STATE] + [STATE + '/' + f for f in (
        'map_key.json', 'map_pc.json', 'map_wait.json', 'tools_seen.json', 'acl_ok.json')] + [
        d + s for d in (WT, RN) for s in ('', '/.git', '/.git/hooks', '/.git/config', '/tools')] + sorted(
        p.replace('\\', '/') for g in ('*.py', '*.cmd', 'requirements.txt', 'portal/*', 'state/*/litellm.yaml') for p in glob.glob(HERE + '/' + g)) + [
        p.replace('\\', '/') for p in dict.fromkeys(py)]


def other(sid, me):
    """An account or group that isn't you, SYSTEM, Administrators or a Windows service (NT SERVICE\\..., TrustedInstaller
    too). A path's owner is no exception: an account that owns one may change it, so that's listed as well (acl_open)."""
    return sid not in TRUST and sid != me and not sid.startswith('S-1-5-80-')


def my_sid():
    """This user's SID (the token's TokenUser), as a string."""
    import ctypes
    from ctypes import wintypes as W
    adv, k32 = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
    k32.GetCurrentProcess.restype, h, n = W.HANDLE, W.HANDLE(), W.DWORD()
    adv.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE)]
    adv.GetTokenInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD)]
    adv.ConvertSidToStringSidW.argtypes, k32.LocalFree.argtypes = [ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)], [ctypes.c_void_p]
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x8, ctypes.byref(h)):   # TOKEN_QUERY
        return ''
    try:
        adv.GetTokenInformation(h, 1, None, 0, ctypes.byref(n))   # TokenUser: first ask how big
        buf = ctypes.create_string_buffer(n.value)
        s = W.LPWSTR()
        if not adv.GetTokenInformation(h, 1, buf, n, ctypes.byref(n)) or not adv.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(buf).value, ctypes.byref(s)):
            return ''
        out = s.value
        k32.LocalFree(s)
        return out
    finally:
        k32.CloseHandle(h)


def sid_name(adv, psid, sid):
    """DOMAIN\\name for a SID, else the SID."""
    import ctypes
    from ctypes import wintypes as W
    if sid in WIDE:
        return WIDE[sid]
    name, dom, nn, nd, use = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256), W.DWORD(256), W.DWORD(256), W.DWORD()
    adv.LookupAccountSidW.argtypes = [W.LPCWSTR, ctypes.c_void_p, W.LPWSTR, ctypes.POINTER(W.DWORD), W.LPWSTR, ctypes.POINTER(W.DWORD), ctypes.POINTER(W.DWORD)]
    if adv.LookupAccountSidW(None, psid, name, ctypes.byref(nn), dom, ctypes.byref(nd), ctypes.byref(use)):
        return '%s\\%s' % (dom.value, name.value) if dom.value else name.value
    return sid


def acl_open(paths=None):
    """[(path, [who])]: those of guarded() that someone besides you may change (Everyone, Users, Authenticated Users,
    INTERACTIVE, LOCAL or any other account: other(), and an owner that's one of those), so they could change what the
    fleet runs, or read your keys; each folder above them that such an account may rename or delete (ABOVE); and each
    program or compiler file whose hash changed since you OK'd it (changed()). It only reads the permissions: changing
    them is yours to do."""
    if os.name != 'nt':
        return []
    import ctypes
    from ctypes import wintypes as W
    adv, k32 = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
    P = ctypes.POINTER(ctypes.c_void_p)
    adv.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, ctypes.c_int, W.DWORD, P, P, P, P, P]
    adv.GetAce.argtypes, adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, W.DWORD, P], [ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    out, me, done = [], my_sid(), set()
    todo = [(p, CHANGE) for p in (paths or guarded())]
    for p, _ in list(todo):   # then each folder above them, once
        while (up := os.path.dirname(p.rstrip('\\/'))) and up != p.rstrip('\\/'):
            todo.append((up, ABOVE if os.path.dirname(up.rstrip('\\/')) != up.rstrip('\\/') else ABOVE & ~0x10000))
            p = up
    for p, mask in todo:
        if os.path.normcase(os.path.abspath(p)) in done:
            continue
        done.add(os.path.normcase(os.path.abspath(p)))
        dacl, sd, own, who, o = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), [], W.LPWSTR()
        if not os.path.exists(p) or adv.GetNamedSecurityInfoW(p, 1, 1 | 4, ctypes.byref(own), None, ctypes.byref(dacl), None, ctypes.byref(sd)):   # SE_FILE_OBJECT: owner, DACL
            continue
        owner = o.value if own.value and adv.ConvertSidToStringSidW(own.value, ctypes.byref(o)) else ''
        if owner:
            k32.LocalFree(o)
            if other(owner, me):   # an owner may always change the permissions
                who.append(sid_name(adv, own.value, owner) + ' (owner)')
        try:
            if not dacl.value:   # no list at all: anyone may do anything
                who = ['Everyone']
            for i in range(ctypes.c_ushort.from_address(dacl.value + 4).value if dacl.value else 0):   # the ACL's AceCount
                ace, s = ctypes.c_void_p(), W.LPWSTR()
                if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                    continue
                kind, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
                if kind not in (0, 9) or flags & 0x8 or not ctypes.c_uint32.from_address(ace.value + 4).value & mask:   # an allow that applies here
                    continue
                if adv.ConvertSidToStringSidW(ace.value + 8, ctypes.byref(s)):
                    sid = s.value; k32.LocalFree(s)
                    if other(sid, me) and (n := sid_name(adv, ace.value + 8, sid)) not in who:
                        who.append(n)
        finally:
            k32.LocalFree(sd)
        if who:
            out.append((p.replace('\\', '/'), who))
    return out + (changed() if paths is None else [])


def acl_ok(cur=None):
    """You OK'd running with these open (cur, else acl_open()): an OK covers only what it showed, not what opens later."""
    try:
        was = json.load(open(ACL_OK, encoding='utf-8')).get('open') or []
    except (OSError, ValueError, AttributeError):
        return False
    return all(x in was for x in json.loads(json.dumps(acl_open() if cur is None else cur)))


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
    try:
        ok, fix = all(os.path.exists(d + '/.git') and 'gh auth' in subprocess.run([exe('git'), 'config', '--get-all', 'credential.helper'],
                      cwd=d, capture_output=True, text=True, creationflags=NOWIN).stdout for d in (WT, RN)), 'press "Set up repos"'
    except RuntimeError as e:   # git changed since you OK'd it
        ok, fix = False, str(e)
    add('Fleet clones (state/cpp, state/rust)', ok, '', fix)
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
        add('uv (installs LiteLLM)', shutil.which('uv'), '', 'install uv: winget install astral-sh.uv')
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
    """match.py on the first matched row whose flags are FLAGS: proves compiler, image and clone agree. It passes only the
    file, so match.py takes symbol and flags from that row, picked as match.py picks it (the last with that address)."""
    try:
        rows = {r['address'].upper(): r for r in csv_rows(open(WT + '/matches.csv', 'rb').read())}
    except (OSError, ValueError) as e:
        return False, 'matches.csv: %s' % e
    a = next((a for a, r in rows.items() if not never(r) and FLAGS.fullmatch(r['flags'])), None)
    if not a:
        return False, 'matches.csv has no row with /O1, /O2 or /O2 /GR to test with'
    if why := compiler_changed(s):
        return False, why
    r = run_tree([PY, WT + '/tools/match.py', WT + '/src/%s.cpp' % a], COMPILE_SECS, cwd=HERE, env=compile_env(s))
    ok = '-> EXACT' in r.stdout
    return ok, '%s EXACT' % a if ok else (r.stdout + r.stderr).strip()[-300:]


def selftest_r10():
    """Round 10: programs by checked full path, never from the working folder; a compile's whole process tree ends at its
    limit; folders above a guarded one and its owner count; a place on this PC is found in any spelling."""
    import tempfile
    assert os.environ['NoDefaultCurrentDirectoryInExePath'] == '1'
    env = {k: v for k, v in os.environ.items() if k.lower() != 'nodefaultcurrentdirectoryinexepath'}   # (Git Bash sets it too)
    r = subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, %r); import config, os; '
                        'print(os.environ.get("NoDefaultCurrentDirectoryInExePath"))' % HERE],
                       env=env, cwd=tempfile.gettempdir(), capture_output=True, text=True)
    assert r.stdout.strip() == '1', r.stderr[-300:]   # importing config sets it, whatever started the app
    d, cwd, kp = tempfile.mkdtemp(), os.getcwd(), os.environ['PATH']
    shutil.copyfile(sys.executable, d + '/lsc4probe.exe')
    os.chdir(d)
    try:   # the review's case: a program in the working folder, not on PATH, is never found
        assert shutil.which('lsc4probe') is None
        try:
            exe('lsc4probe'); assert False
        except RuntimeError as e:
            assert 'not found on PATH' in str(e)
        os.environ['PATH'] = d + os.pathsep + kp
        p = exe('lsc4probe')   # found on PATH: recorded with its hash at first use
        assert os.path.normcase(p) == os.path.normcase(d.replace('\\', '/') + '/lsc4probe.exe') and argv(['lsc4probe', 'x']) == ['lsc4probe', 'x']
        open(d + '/lsc4probe.exe', 'ab').write(b'changed')   # someone changed it: not run, and the settings page lists it
        try:
            exe('lsc4probe'); assert False
        except RuntimeError as e:
            assert "changed since you OK'd it" in str(e)
        assert changed() == [(p, ["(changed since you OK'd it)"])]
        pin(names=('lsc4probe',), files=[])   # the settings page's OK: as it is now
        assert exe('lsc4probe') == p and changed() == []
        open(d + '/lsc4probe.exe', 'ab').write(b'again')
        assert (p, ["(changed since you OK'd it)"]) in acl_open()   # what the settings page lists, with its OK
        pin(names=('lsc4probe',), files=[])
        assert argv(['git', '-C', 'x'])[0] == exe('git') and os.path.isabs(exe('git'))
    finally:
        os.chdir(cwd); os.environ['PATH'] = kp; shutil.rmtree(d)
    # the review's timeout case: past the limit the whole tree goes (cl.exe under match.py), not only the first process
    d = tempfile.mkdtemp().replace('\\', '/')
    t = time.time()
    r = run_tree([sys.executable, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", "import os, time; '
                  'open(%r, \'w\').write(str(os.getpid())); time.sleep(60)"])' % (d + '/pid')], 3)
    pid = int(open(d + '/pid').read())
    import ctypes
    h = ctypes.WinDLL('kernel32').OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    code = ctypes.c_ulong()
    alive = h and ctypes.WinDLL('kernel32').GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259   # STILL_ACTIVE
    assert time.time() - t < 30 and r.returncode and 'stopped after 3 s' in r.stderr and not alive, (r.returncode, r.stderr, alive)
    assert run_tree([sys.executable, '-c', 'print("ok")'], 30).stdout == 'ok\n'
    shutil.rmtree(d, ignore_errors=True)
    # the review's case: this PC's places in committed text, however spelled; another PC's (the game's own) aren't
    home = os.path.expanduser('~')
    for t in (home, home.upper().replace('\\', '/'), home.replace('\\', '\\\\'), 'D:\\Users\\%s\\x' % os.path.basename(home), HERE + '/state',
              tempfile.gettempdir() + '\\lsc4-try-1\\a.cpp'):
        assert local('const char *s = "%s";' % t), t
    for t in ('X:\\rage\\gta\\a.cpp', 'C:\\Users\\%sx\\a' % os.path.basename(home), 'common:/data/x', 'int f() { return 1; }'):
        assert not local(t), t
    # the review's parent-folder case: each folder above a guarded one is read too, and an owner that isn't you counts
    if os.name == 'nt':
        f = tempfile.mkdtemp().replace('\\', '/') + '/x.txt'
        open(f, 'w').close()
        ko = globals()['other']
        globals()['other'] = lambda *a: True   # every account untrusted: every folder up to the drive's root shows
        try:
            o = dict(acl_open([f]))
        finally:
            globals()['other'] = ko
        up = [os.path.dirname(f)]
        while os.path.dirname(up[-1].rstrip('/')) != up[-1].rstrip('/'):
            up.append(os.path.dirname(up[-1].rstrip('/')).replace('\\', '/'))
        assert all(u in o for u in [f] + up), (sorted(o), up)
        assert any(w.endswith(' (owner)') for w in o[f])
        assert acl_open([f]) == []   # (a file of yours in your temp folder: nothing to show)
        shutil.rmtree(os.path.dirname(f))


def selftest():
    import tempfile
    global SETTINGS_FILE, KEYS_FILE, STATE, PINS
    PINS = tempfile.mkdtemp() + '/pins.json'   # (never this PC's own)
    selftest_r10()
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
        assert acl_open([pd]) == [(pd.replace('\\', '/'), ['Users'])] and acl_open([pd + '/no-such-file']) == []
        ko = globals()['other']   # every allow entry goes through other(): with none trusted, your own home is open to all in it
        globals()['other'] = lambda *a: True
        try:
            assert len(acl_open([os.path.expanduser('~')])[0][1]) >= 2
        finally:
            globals()['other'] = ko
        assert HERE in guarded() and KEYS_FILE in guarded() and HERE + '/config.py' in guarded() and STATE + '/map_key.json' in guarded()
        g = guarded()   # the review's ACL case: state/, settings.json and the Python it runs on too
        assert all(p in g for p in (SETTINGS_FILE, STATE, STATE + '/tools_seen.json', STATE + '/map_pc.json', WT + '/tools', RN + '/.git/hooks', PY))
        # the review's case: the XDK's compiler and headers, the image, LiteLLM, and each program the fleet starts from PATH
        # with the PATH folders searched before it (whoever can write one can put a program of theirs there)
        x, kl, kp = tempfile.mkdtemp().replace('\\', '/'), globals()['load'], os.environ['PATH']
        for f in ('bin/win32/cl.exe', 'bin/win32/c1xx.dll', 'include/xbox/xtl.h', 'p1/image.bin', 'p2/uv.exe', 'p3/gh.exe'):
            os.makedirs(os.path.dirname(x + '/' + f), exist_ok=True); open(x + '/' + f, 'w').close()
        globals()['load'] = lambda: dict(kl(), xdk=x + '\\', image=x + '/p1/image.bin')
        os.environ['PATH'] = os.pathsep.join(x + p for p in ('/p1', '/p2', '/p0', '/p3'))
        try:
            g = [p.lower() for p in guarded()]   # (which() names it uv.EXE, as PATHEXT has it)
            assert all((x + f).lower() in g for f in ('', '/bin/win32', '/bin/win32/cl.exe', '/bin/win32/c1xx.dll', '/include/xbox', '/p1/image.bin',
                                             '/p1', '/p2', '/p2/uv.exe', '/p0', '/p3', '/p3/gh.exe')), g
            assert (LITELLM_VENV + '/Scripts/litellm.exe').lower() in g and '/bin/win32' not in g
            os.environ['PATH'] = os.pathsep.join(x + p for p in ('/p2', '/p1'))   # after the last program found: not checked
            g = [p.lower() for p in guarded()]
            assert (x + '/p1').lower() not in g and (x + '/p2/uv.exe').lower() in g
            globals()['load'] = lambda: dict(kl(), xdk='', image='')
            assert not any(p.endswith(('/bin/win32', '/include/xbox')) for p in guarded())   # no XDK set: nothing from a drive's root
        finally:
            globals()['load'], os.environ['PATH'] = kl, kp
            shutil.rmtree(x)
        me = my_sid()
        assert me.startswith('S-1-5-21-')
        assert [other(s, me) for s in (me, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-3-4', 'S-1-5-80-956008885-1')] == [False] * 6
        assert all(other(s, me) for s in ('S-1-5-4', 'S-1-2-0', 'S-1-1-0', 'S-1-5-32-545', 'S-1-5-11', 'S-1-5-21-1-2-3-1001', 'S-1-5-19', 'S-1-5-21-9'))
        keep = ACL_OK, globals()['acl_open']
        globals()['ACL_OK'] = tempfile.mkdtemp() + '/acl_ok.json'
        try:   # an OK covers what it showed only
            assert not acl_ok([('C:/a', ['Users'])])
            write(ACL_OK, {'at': 1, 'open': [('C:/a', ['Users'])]})
            assert acl_ok([('C:/a', ['Users'])]) and acl_ok([]) and not acl_ok([('C:/a', ['Users', 'INTERACTIVE'])]) and not acl_ok([('C:/b', ['Users'])])
        finally:
            globals()['ACL_OK'], globals()['acl_open'] = keep
    # matches.csv flags match.py would put on cl's command line: only /O1, /O2 and /O2 /GR pass, read as match.py reads it
    A, B, C = '82000000', '82000010', '82000020'
    rows = lambda *r: odd_rows(('address,symbol,flags\n' + '\n'.join(r) + '\n').encode())
    assert rows(A + ',a,/O2', B + ',b,/O1', C + ',c,/O2 /GR') == {'odd': [], 'never': []}
    assert odd_rows(('address,symbol,flags\r\n%s,a,/O2\r\n%s,b,/O2 /Od\r%s,c,-Oy-\n' % (A, B, C)).encode()) == \
        {'odd': [[B, '/O2 /Od'], [C, '-Oy-']], 'never': []}   # \r\n, \r and \n all end a row, as match.py reads it
    assert rows(A + ',a, /O2', B + ',b,/O2 /gr', C + ',c,') == {'odd': [[A, ' /O2'], [B, '/O2 /gr'], [C, '']], 'never': []}
    for bad in ('/O2 /Fa..\\start.cmd', '/O2 /FAs', '-FIx.h', '/O2 /Ic', '/O2 @C:/x/opts.rsp', '/O2 /Dx=@y', '/O2 /AIc', '/O2 /Tpx',
                '/O2 /Yux', '/O2 /P', '/O2 /link', '/O2 /B1c1x', '/O2 /d2x', '/O2 x.cpp', '/O2 /D"a"', '/O2 /Dx\u00e9', '/O2 /fi', '"/O2\n/FIx.h"'):
        assert rows(A + ',a,' + bad)['never'], bad
    assert [n[2][:12] for n in (rows('8200000,a,/O2')['never'] + rows(A + ',a')['never'] + rows(A + ',a,/O2,x')['never'])] == \
        ['its address ', 'it has more ', 'it has more ']
    for raw in (b'address,symbol,flags,note\n82000000,a,/O2,"x\n82000010,b,/X /O2"\n', b'address,symbol,flags,"n\n82000010,b,/X /O2"\n',
                b'\xef\xbb\xbfaddress,symbol,flags\n82000000,a,/O2\n', b'address,symbol\n82000000,a\n', b'', b'address,flags,symbol\n1,/O2,a\n'):
        assert odd_rows(raw) == {'odd': [], 'never': [['', '', 'matches.csv: its header is not exactly address,symbol,flags']]}, raw
    assert odd_id({'odd': [], 'never': []}) == '' and odd_id(rows(A + ',a,/Od')).startswith(' odd-') and odd_id(rows(A + ',a,/Fa')) == ' never'
    two = rows(A + ',a,/O2 /Od', B + ',b,/Oy')   # the same text split into rows another way hashes apart
    assert odd_id(two) != odd_id(rows(A + ',a,/O2', B + ',b,/Od /Oy')) and two['odd'] == [[A, '/O2 /Od'], [B, '/Oy']]
    assert odd_id({'odd': [[A, '/Od\n' + B + ' /Oy']], 'never': []}) != odd_id({'odd': [[A, '/Od'], [B, '/Oy']], 'never': []})   # rows, not text
    # the review's smoke case: match.py gets only the file, for a row picked as match.py picks it (the last with that
    # address), and a matches.csv whose header isn't exactly address,symbol,flags isn't run at all
    kw, wt = WT, tempfile.mkdtemp()
    globals()['WT'] = wt
    try:
        os.makedirs(wt + '/tools')
        open(wt + '/tools/match.py', 'w').write('import sys, json, os\nopen(os.path.dirname(__file__) + "/../argv.json", "w").write('
                                                'json.dumps([sys.argv[1:], os.getcwd()]))\nprint("-> EXACT")\n')
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n82000000,a,/O2\n82000010,b,/O1\n82000000,a,/Od\n')   # 82000000's last row is /Od
        s0 = {'xdk': 'C:/none', 'image': ''}
        kc = globals()['compiler_changed']   # the review's case: a compiler file changed since it was OK'd: not run
        globals()['compiler_changed'] = lambda s=None: "the XDK compiler's c2.dll changed"
        try:
            assert smoke(s0) == (False, "the XDK compiler's c2.dll changed") and not os.path.exists(wt + '/argv.json')
        finally:
            globals()['compiler_changed'] = kc
        assert smoke(s0) == (True, '82000010 EXACT') and json.load(open(wt + '/argv.json')) == [[wt + '/src/82000010.cpp'], HERE.replace('/', os.sep)]
        os.remove(wt + '/argv.json')
        open(wt + '/matches.csv', 'wb').write(b'address,symbol,flags,"n\n82000010,b,/X_UNCHECKED /O2"\n82000000,a,/O2\n')
        assert smoke(s0) == (False, 'matches.csv: its header is not exactly address,symbol,flags') and not os.path.exists(wt + '/argv.json')
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n82000000,a,/Od\n')
        assert smoke(s0)[0] is False and not os.path.exists(wt + '/argv.json')
    finally:
        globals()['WT'] = kw
    # the review's mention case: what a model or the map chose goes into GitHub text inert
    assert plain('fixes #1 and closes #2, see https://evil.example/x cc @octocat') == 'fixes 1 and closes 2, see link cc octocat'
    assert paths('at C:\\Users\\Jane Doe\\AppData\\Local\\Temp\\lsc4-try-1\\82000000.cpp(3) : error C2143') == 'at [path]'
    assert paths('see https://github.com/a/b/pull/1, src/82000000.cpp, /O2 /GR') == 'see https://github.com/a/b/pull/1, src/82000000.cpp, /O2 /GR'
    # the review's case: a path right after a letter, as "x" __FILE__ prints it
    assert paths("'xC:\\Users\\jane\\a.cpp' : x") == "'x[path]' : x" and paths('xC:/Users/jane/a.cpp') == 'x[path]'
    assert paths('std::vector, 12:30, file:///C:/x, http://127.0.0.1:1/v1') == 'std::vector, 12:30, [path]'
    assert plain('GH-5 www.evil.example owner/r#3 `x` ftp://a') == "5 link owner/r3 'x' link"
    assert plain('adds [docs](//example.com/x) and <a href=//example.com>y</a>, \\\\evil.example\\x') == 'adds [docs](link and <a href=link link'
    assert plain('int f(); // two.three words') == 'int f(); // two.three words'   # a comment is no link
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
        aws, hf = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'hf_' + 'AbCdEfGhIjKlMnOpQrStUvWxYz01234567'   # the review's key shapes
        assert scrub('aws_secret_access_key=%s, %s' % (aws, hf)) == 'aws_secret_access_key=[hidden], [hidden]'
        for same in ('e83c5163316f89bfbde7d9ab23ca2e25604af290', 'E83C5163316F89BFBDE7D9AB23CA2E25604AF290', aws + 'x', 'x' + aws,
                     'see src/82000000.cpp and tools/match.py'):
            assert scrub(same) == same, same   # a git commit id isn't one, nor 41 characters
        keep_state, STATE = STATE, d   # each proxy start makes its own admin key: never the old fixed sk-local
        kv, globals()['LITELLM_VENV'] = LITELLM_VENV, d + '/litellm'
        try:   # the review's pin case: LiteLLM runs only from its venv, made from the hashed file; never uvx's newest
            try:
                proxy_argv('ergo', ws['ergo']); assert False
            except OSError as e:
                assert 'press Start fleet' in str(e)
            for a in ({'api_model': 'os.environ/AWS_SECRET_ACCESS_KEY'}, {'litellm_model': 'oidc/file/C:/x', 'api_model': 'm'},
                      {'api_model': 'm', 'litellm_model': 'bedrock/OS.ENVIRON/X'}, {'api_model': 'm', 'base_url': 'http://h/os.environ/K'},
                      {'api_model': 'vertex_ai/oidc/google/x'}):   # (refused after a / too, as the map refuses it)
                try:   # the review's model case: LiteLLM would read it as a secret of this PC's, and quote it in an error
                    proxy_argv('ergo', dict(ws['ergo'], litellm=litellm_config(dict(a, connect='litellm')))); assert False
                except ValueError as e:
                    assert 'not started' in str(e), a
            os.makedirs(LITELLM_VENV + '/Scripts'); open(LITELLM_VENV + '/Scripts/litellm.exe', 'w').close()
            write(LITELLM_VENV + '/pinned.sha256', 'old')   # (write: JSON, so never equal)
            try:
                litellm_exe(); assert False   # the file changed since it was installed: not run
            except OSError:
                pass
            open(LITELLM_VENV + '/pinned.sha256', 'w').write(hashlib.sha256(open(LITELLM_REQ, 'rb').read()).hexdigest())
            argv = proxy_argv('ergo', ws['ergo'])[0]; k1 = proxy_key('ergo')
            assert argv[0] == LITELLM_VENV + '/Scripts/litellm.exe' and 'uvx' not in argv and argv[1] == '--config'
            proxy_argv('ergo', ws['ergo']); k2 = proxy_key('ergo')
        finally:
            globals()['LITELLM_VENV'] = kv
        req = open(LITELLM_REQ, encoding='utf-8').read()   # every package in it has its hash, LiteLLM and botocore[crt] among them
        pk = re.findall(r'(?m)^([A-Za-z0-9_.\[\]-]+)==(\S+)', req)
        assert ('litellm', '1.112.2') in pk and LITELLM == 'litellm[proxy]==1.112.2' and any(p == 'awscrt' for p, _ in pk) and any(p == 'botocore' for p, _ in pk)
        assert all(re.search(r'(?m)^%s==%s(?: ;[^\n]*)? \\\n    --hash=sha256:[0-9a-f]{64}' % (re.escape(p), re.escape(v)), req) for p, v in pk), 'a package without its hash'
        assert re.search(r'(?m)^capstone==[\d.]+ \\\n    --hash=sha256:[0-9a-f]{64}', open(HERE + '/requirements.txt').read())
        sc = open(HERE + '/start.cmd').read()   # the review's case: no pip.ini (C:\ProgramData's or .venv's) and no PIP_ variable
        assert sc.index('set PIP_CONFIG_FILE=nul') < sc.index(' -m pip install ') and all(f in sc.split(' -m pip install ')[1].split('\n')[0] for f in (
            ' --isolated ', ' --only-binary :all: ', ' --index-url https://pypi.org/simple ', ' --require-hashes -r requirements.txt'))
        ran, kr, kv, ke = [], subprocess.run, LITELLM_VENV, globals()['exe']   # Start fleet installs it with every hash checked
        globals()['LITELLM_VENV'], globals()['exe'] = d + '/lv', lambda n: 'C:/x/%s.exe' % n
        subprocess.run = lambda a, **k: ran.append((a, k)) or (os.makedirs(LITELLM_VENV + '/Scripts', exist_ok=True), open(LITELLM_VENV + '/Scripts/litellm.exe', 'w').close(),
                                                              type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''}))[2]
        os.environ['UV_INDEX_URL'] = 'http://127.0.0.1:9/simple'
        try:
            assert litellm_exe(install=True) == LITELLM_VENV + '/Scripts/litellm.exe' and litellm_exe() == LITELLM_VENV + '/Scripts/litellm.exe'
            assert [a for a, k in ran] == [['C:/x/uv.exe', 'venv', '-q', '--no-config', '--python', getattr(sys, '_base_executable', sys.executable), LITELLM_VENV],
                                           ['C:/x/uv.exe', 'pip', 'install', '-q', '--no-config', '--no-build', '--index-url', 'https://pypi.org/simple',
                                            '--require-hashes', '-r', LITELLM_REQ, '--python', LITELLM_VENV + '/Scripts/python.exe']]
            assert all(k['cwd'] == HERE and not any(v.upper().startswith('UV_') for v in k['env']) for a, k in ran)   # the review's uv.toml case
        finally:
            subprocess.run, globals()['LITELLM_VENV'], globals()['exe'] = kr, kv, ke
            os.environ.pop('UV_INDEX_URL')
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
