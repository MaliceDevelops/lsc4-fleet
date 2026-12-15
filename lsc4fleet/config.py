"""Everything one person's fleet needs to know, in two local files beside this one (both gitignored):

  settings.json  paths, repos, agents (written by the settings page, http://127.0.0.1:8787/settings.html)
  keys.json      API keys, by name. Never sent anywhere but the agent's own provider, never shown back by the portal.

state/ holds the fleet's own clones (state/cpp, state/rust), each worker's harness logs and the fleet's batch files.

  python -I tests/config_checks.py      its checks (python -m unittest discover -s tests runs them with the rest)
"""
import ast, contextlib, csv, hashlib, hmac, io, json, os, re, secrets, shutil, subprocess, sys, tempfile, time

# Windows runs a program named without a folder (git, gh, ...) from the working folder first, before PATH, unless this is
# set; nextbatch.py and match.py are run with a clone as theirs, so a git.exe the team merged there would run. Their
# children (and ours) inherit it.
os.environ['NoDefaultCurrentDirectoryInExePath'] = '1'
# What this runs by name, and what it starts runs so, comes only from Windows' own folders and those of the programs you
# OK'd (safe_path, PATH from when the record of them loads, below): a folder early on PATH may be one another account on
# this PC can swap (Downloads\OpenSSH-Win64 here). The PATH it started with is kept apart, only to find a program the first
# time (find).
FIND_PATH = os.environ.setdefault('LSC4_FIND_PATH', os.environ.get('PATH', ''))
WINDIR = os.environ.get('SystemRoot') or 'C:\\Windows'
SYS_PATH = ([WINDIR + '\\System32', WINDIR, WINDIR + '\\System32\\Wbem', WINDIR + '\\System32\\WindowsPowerShell\\v1.0']
            if os.name == 'nt' else ['/usr/bin', '/bin', '/usr/sbin', '/sbin'])   # (macOS/Linux: the system's own, root's only)
VBIN, EXT = ('Scripts', '.exe') if os.name == 'nt' else ('bin', '')   # a venv's programs folder, and a program's suffix
if os.name != 'nt':   # macOS starts a process with room for 256 open files: a fleet of hundreds of workers (each with its
    import resource   # pipes, logs and sockets) runs out at once ("Too many open files"). Raise it as far as we may.
    _soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    for _n in (65536, 24576, 10240, 4096):
        if _n > _soft and (_hard == resource.RLIM_INFINITY or _n <= _hard):
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (_n, _hard))
                break
            except (ValueError, OSError):
                continue

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))).replace('\\', '/')   # the app's folder (this is in lsc4fleet/)
STATE = HERE + '/state'
SETTINGS_FILE, KEYS_FILE = HERE + '/settings.json', HERE + '/keys.json'
WT, RN = STATE + '/cpp', STATE + '/rust'   # the fleet's own C++ clone, and a sparse clone of the Rust repo for nextbatch
PY = sys.executable.replace('\\', '/')
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LITELLM_PORT = 4100   # the first LiteLLM proxy; one port per proxied worker after it

DEFAULTS = {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp', 'rust_repo': 'LSC4Team/large-steal-car-4',
            'xdk': '', 'image': os.environ.get('GTA4_IMAGE', '').replace('\\', '/'), 'portal_port': 8787, 'max_prs': 3,
            'sandbox': '', 'sandbox_volume': 'xdk-work', 'sandbox_warm': 0,   # compile inside Docker: docs/DOCKER.md
            'agents': [], 'report_to_map': False,   # report_to_map: report.py sends your board to the map's sign-in mailbox
            'map_url': 'https://pvcpc-org.github.io/lsc4-lb-5280d8db0d/'}   # the map whose Fleet tab shows that board (start.cmd opens it)
# (on for a new install, see load(); an older settings.json without it keeps it off)
# The project's repos before they moved to LSC4Team. GitHub forwards most calls, but not its search, so with the old name
# `gh pr list --author` finds none of your PRs: the PR limit and the conflict merge saw none. load() reads them as the new.
MOVED = {'supersloppers/large-steal-car-4-cpp': DEFAULTS['cpp_repo'], 'supersloppers/large-steal-car-4': DEFAULTS['rust_repo']}

# What the settings page offers. connect: direct (OpenAI-format chat completions, key sent to base_url), litellm (a local
# LiteLLM proxy translates; for providers that don't speak that format), claude-cli / codex-cli (your subscription),
# opencode-cli (OpenCode's free models, through the OpenCode app), agy-cli (your Google AI subscription).
PRESETS = {
    'muse': dict(label='Meta Muse', connect='direct', base_url='https://api.meta.ai/v1', api_model='muse-ember-1.1', logo='meta.svg'),
    'deepseek': dict(label='DeepSeek', connect='direct', base_url='https://api.deepseek.com/v1', api_model='deepseek-chat'),
    # Mikus's proxy, for who has an invite code from him: docs/MIKUS-PROXY.md. defaults: the new agent's other settings.
    'mikus': dict(label='Mikus proxy (DeepSeek V4.1 Flash)', connect='direct', base_url='https://llm.cappu.ch/v1',
                  api_model='deepseek-v4-1-flash-1017', usage_url='https://llm.cappu.ch/api/usage',
                  defaults=dict(loop='search', adaptive=True, jobs=10, batch=60, max_tokens=48000, stream=True, effort='high', usd_per_hour=13)),
    'openai': dict(label='OpenAI API', connect='direct', base_url='https://api.openai.com/v1', api_model='', logo='openai.svg'),
    'gemini': dict(label='Google Gemini', connect='direct', base_url='https://generativelanguage.googleapis.com/v1beta/openai', api_model=''),
    'openrouter': dict(label='OpenRouter', connect='direct', base_url='https://openrouter.ai/api/v1', api_model=''),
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
    'agy-cli': dict(label='Google AI subscription (Antigravity CLI)', connect='agy-cli', api_model='gemini-4-neon-high', nokey=True),
}


def load():
    s = dict(DEFAULTS)
    if os.path.exists(SETTINGS_FILE):
        s.update(json.load(open(SETTINGS_FILE, encoding='utf-8')))
        for k in ('cpp_repo', 'rust_repo'):
            s[k] = MOVED.get(str(s[k]).lower(), s[k])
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
    """obj as JSON at path, whole or not at all: by a temp file of its own beside it (two writers never share one). Windows
    refuses a replace while another is replacing or reading the file: tried again for up to a second."""
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.tmp', dir=os.path.dirname(path) or '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f, indent=1)
        for i in range(50):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if i == 49:
                    raise
                time.sleep(0.02)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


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


PUSH = {}


def can_push(repo):
    """Whether your gh account may push branches to repo (Triage may not: the fleet then pushes to your fork). Asked once."""
    if repo not in PUSH:
        r = subprocess.run([exe('gh'), 'api', 'repos/' + repo, '--jq', '.permissions.push'], capture_output=True, text=True, creationflags=NOWIN)
        if r.returncode:
            raise RuntimeError('gh api repos/%s: %s' % (repo, (r.stderr or r.stdout).strip()[-200:]))
        PUSH[repo] = r.stdout.strip() == 'true'
    return PUSH[repo]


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
                     key=ks.get(kn, '') if kn else '', max_tokens=int(a.get('max_tokens', 24000)), helps=a.get('helps', ''), loop=a.get('loop', ''),
                     runs=int(a.get('runs') or 0), early_stop=int(a.get('early_stop') or 0), local_tries=int(a.get('local_tries', 0)),
                     rolling=a.get('rolling') is True, pr_rows=int(a.get('pr_rows') or 0),   # rolling_claims.advance
                     ramp=int(a['ramp']) if str(a.get('ramp', '')).strip() else RAMP,   # fleet.ramp_slots: minutes; 0 off
                     adaptive=a.get('adaptive') is True and not a['connect'].endswith('-cli'),
                     share_near=a.get('share_near') is True, near_pct=int(a.get('near_pct') or 0),   # near_share.share; near_pct 0: near_share.NEAR (80)
                     overnight=a.get('overnight') is True,   # common.routed: a muse agent's overnight mode (overnight.py, the Agents page)
                     close=int(a.get('close') or 0), close_pct=int(a.get('close_pct', 95)), group=int(a.get('group') or 5), turns=int(a.get('turns') or 10),   # helper.py (PCT)
                     keep=int(a.get('keep', 20)), keep_week=int(a.get('keep_week', 10)),
                     stream=a.get('stream') is True, effort=a.get('effort', ''), usd_per_hour=float(a.get('usd_per_hour') or 0),
                     # (asked with the key, so only while the calls go to the preset's own address)
                     usage_url=p.get('usage_url') if a.get('base_url', '').rstrip('/') == p.get('base_url') else None, line=None, logo=p.get('logo'), litellm=None, n=i + 1, of=len(names))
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


RAMP = 5   # minutes a fleet takes after it starts to reach its full rows at once, unless the agent's `ramp` says otherwise

LITELLM = 'litellm[proxy]==1.112.2'   # pinned: a new LiteLLM release runs here only once this line and the file below name it
LITELLM_REQ = HERE + '/litellm-requirements.txt'   # it and every package it pulls in (botocore[crt] too), each by hash
LITELLM_VENV = STATE + '/litellm'
UV = os.path.dirname(PY) + '/uv' + EXT   # uv as requirements.txt pins it, by its hash, in this app's .venv (start.cmd): Astral
# doesn't sign uv.exe, so the one on your PATH can't be checked as claude, codex and opencode are (SIGNERS)


def litellm_exe(install=False):
    """LiteLLM as LITELLM_REQ pins it, in its own venv. With install (Start fleet, one process for all the fleets): made
    again when that file changed, with uv (UV) pip install --require-hashes, so a package that isn't the one pinned stops it."""
    lx, mark = LITELLM_VENV + '/%s/litellm%s' % (VBIN, EXT), LITELLM_VENV + '/pinned.sha256'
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
    if not os.path.isfile(UV):
        raise OSError("uv isn't in this app's .venv: run start.cmd again (it installs uv from requirements.txt)")
    for a in (['venv', '-q', '--no-config', '--python', getattr(sys, '_base_executable', sys.executable), LITELLM_VENV],
              ['pip', 'install', '-q', '--no-config', '--no-build', '--index-url', 'https://pypi.org/simple', '--require-hashes',
               '-r', LITELLM_REQ, '--python', LITELLM_VENV + '/%s/python%s' % (VBIN, EXT)]):
        r = subprocess.run([UV, *a], cwd=HERE, env=env, capture_output=True, text=True, errors='replace', timeout=900, creationflags=NOWIN)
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
    if os.name != 'nt':
        kw.setdefault('start_new_session', True)   # (its own process group: stop_tree ends all of it)
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors='replace', creationflags=NOWIN, **kw) as p:
        job = job_of(p)
        try:
            out, err = p.communicate(timeout=secs)
        except subprocess.TimeoutExpired:
            stop_tree(p, job)
            out, err = p.communicate()
            err += '\nerror: stopped after %d s: it ran too long\n' % secs
        finally:
            if job:
                import ctypes
                ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(job))
        return subprocess.CompletedProcess(argv, p.returncode, out, err)


def job_of(p):
    """A Windows job holding p, so all it starts from then on can be ended with it (stop_tree); None if there's none."""
    if os.name != 'nt':
        return None
    import ctypes
    k32 = ctypes.WinDLL('kernel32')
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    job = k32.CreateJobObjectW(None, None)
    if job and k32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(p._handle))):
        return job
    if job:
        k32.CloseHandle(ctypes.c_void_p(job))
    return None


def stop_tree(p, job=None):
    """End p and all it started: taskkill /T, and its job as well (job_of), so that a taskkill that can't run (changed
    since you OK'd it, or gone) still leaves nothing of it running; p itself last. (macOS/Linux: its process group.)"""
    if os.name != 'nt':
        import signal
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except OSError:
            pass
        p.kill()
        return
    try:
        subprocess.run([exe('taskkill'), '/PID', str(p.pid), '/T', '/F'], capture_output=True, timeout=60, creationflags=NOWIN)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        pass
    finally:
        if job:
            import ctypes
            ctypes.WinDLL('kernel32').TerminateJobObject(ctypes.c_void_p(job), 1)
        p.kill()


def launch(argv, cwd, logpath, env=None):
    """Start a process with no window that outlives this one and the terminal or Claude Code session (breaks away from its job)."""
    with open(logpath, 'ab') as f:   # CREATE_NO_WINDOW (children share its hidden console) | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB
        if os.name != 'nt':   # (macOS/Linux: a session of its own, so closing the terminal doesn't end it)
            return subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                    start_new_session=True).pid
        return subprocess.Popen(argv, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                creationflags=0x08000000 | 0x200 | 0x01000000).pid


NOBOX = []   # the self-tests put something here (scratch): they test this PC's own compiles, whatever its settings say


def boxed(s=None):
    """The Docker image every compile runs in (settings: sandbox), or '' when they run on this PC."""
    return '' if NOBOX else (s or load()).get('sandbox') or ''


def match(wt, args, secs, cwd=HERE, s=None):
    """wt's tools/match.py with args, ended past secs: on this PC, or inside the sandbox (sandbox.py). Whoever calls it has
    checked the sources it compiles and the flags it reads (harness.compile_bytes, smoke, checks.full_check)."""
    s = s or load()
    if boxed(s):
        from lsc4fleet import sandbox
        return sandbox.match(s, wt, args, secs)
    return run_tree([PY, wt + '/tools/match.py', *args], secs, cwd=cwd, env=compile_env(s))


def xdk(s=None):
    return (s or load())['xdk'].replace('\\', '/').rstrip('/')


def compile_env(s=None):
    """match.py's environment: the compiler and headers from their copy (copy_in 'cl', checked by compiler_changed first),
    INCLUDE the headers only, as the C++ repo's SETUP.md has it (with src/ on it too, an XDK header that asks for one the
    XDK doesn't ship, xbcrash.h for <xboxdbg.h>, would read a src/ file no check saw), and PATH safe_path."""
    s, c = s or load(), pins()['cl']
    e = dict(os.environ, XBOX_CL=c + '/bin/win32/cl.exe', GTA4_IMAGE=s['image'].replace('\\', '/'), INCLUDE=c + '/include/xbox',
             PATH=safe_path(), **dict.fromkeys(('TMP', 'TEMP'), cl_tmp()))
    if os.name != 'nt':   # macOS/Linux: cl.exe is a Windows program: xbox-cl.sh runs that same copy under Wine
        w, bottle = wine()
        e.update(XBOX_CL=HERE + '/xbox-cl.sh', LSC4_CL=c + '/bin/win32/cl.exe', LSC4_WINE=w, LSC4_BOTTLE=bottle)
    return e


CROSSOVER = '/Applications/CrossOver.app/Contents/SharedSupport/CrossOver/bin/'   # CrossOver's Wine (macOS)
BOTTLE = 'lsc4-xdk'   # CrossOver's bottle that runs the XDK's compiler, made at first use, nothing else in it


def wine():
    """macOS/Linux: (the wine that runs cl.exe, the CrossOver bottle for it or ''): LSC4_WINE if set, else CrossOver's,
    else a wine found on your PATH. CrossOver's bottle is made the first time (about 15 s)."""
    w = os.environ.get('LSC4_WINE') or (CROSSOVER + 'wine' if os.path.isfile(CROSSOVER + 'wine') else find('wine'))
    if not w:
        raise RuntimeError("cl.exe is a Windows program: on this Mac it runs under Wine. Install CrossOver, or Wine "
                           "(brew install --cask wine-stable), or set the sandbox (docs/DOCKER.md)")
    if not w.startswith(CROSSOVER):
        return w, ''
    with locked(STATE + '/bottle'):
        if not os.path.isdir(os.path.expanduser('~/Library/Application Support/CrossOver/Bottles/' + BOTTLE)):
            subprocess.run([CROSSOVER + 'cxbottle', '--bottle', BOTTLE, '--create', '--template', 'win10_64',
                            '--description', 'LSC4 fleet: runs the XDK compiler'], capture_output=True, timeout=300)
    return w, BOTTLE


def cl_tmp():
    """A temp folder of its own for one match.py run's compiles: cl 14.00 names its intermediate files _CL_<8 hex> in TMP,
    so compiles at once in one TMP (the fleet's workers, the setup check) share that folder with each other and with
    whatever else this account runs: the likely cause of a C1083 "Cannot open compiler intermediate file ...\_CL_...:
    Permission denied" seen in a setup check. Folders from runs over a day old are taken away here."""
    top = os.path.dirname(RUN) + '/cltmp'   # state/cltmp (the self-tests' own folder in them)
    os.makedirs(top, exist_ok=True)
    for e in os.scandir(top):
        try:
            if time.time() - e.stat().st_mtime > 86400:
                shutil.rmtree(e.path, onexc=force)
        except OSError:
            pass
    return tempfile.mkdtemp(dir=top).replace('\\', '/')


# ---- the programs it runs: by full path, each checked against its hash as you OK'd it, before every run ------------

PINS = STATE + '/pins.json'   # what you OK'd (or what was first used): each program's path and where it came from, every
# file's hash, and the XDK the compiler's copy came from
RUN = STATE + '/run'   # the copies it runs: made at your OK (or first use), where only this app's folder's accounts may write
EXES = ('git', 'gh', 'powershell', 'taskkill') if os.name == 'nt' else ('git', 'gh')   # run where they're installed (Program Files, Windows: admins only there)
DOCKER = ('docker',)   # one of EXES while compiles run in the sandbox (exes)
COPY = ('claude', 'codex', 'opencode', 'agy')   # run from a copy (copy_in): where these are installed (.local\bin, ...)
SIGNERS = {'claude': 'Anthropic, PBC', 'codex': 'OpenAI OpCo, LLC', 'opencode': 'Anomaly Innovations, Inc https://anoma.ly/',
           'agy': 'Google LLC'}   # (each
# .exe of theirs: whom Windows names as its signer, a signature it checks out; another, or none, isn't run)
if sys.platform == 'darwin':   # macOS: the Developer ID team each one's binaries are signed by (codesign checks them)
    SIGNERS = {'claude': 'Anthropic PBC (Q6L2SF6YDW)', 'codex': 'OpenAI OpCo, LLC (2DC432GLL2)', 'opencode': 'Anomaly Innovations, Inc. (5NZ4Q7NXJ4)'}
SIGNED = {}   # a file's sha256 -> its signer's name ('' for none that checks out): signers
SETTINGS = {'codex': 'codex settings', 'opencode': 'opencode settings', 'agy': 'agy settings'}   # the record's names for the files in each one's
SETTING_OF = {v: k for k, v in SETTINGS.items()}   # machine-wide settings folder, as you OK'd them (policy)
# others may write, and a program loads a DLL from its own folder first, so the program's own hash would not be enough
CL_FILES = ('cl.exe', 'cl.exe.manifest', 'c1.dll', 'c1xx.dll', 'c2.dll', 'mspdb80.dll', 'mspdbcore.dll', 'msobj80.dll', 'tlbref.dll',
            '1033/clui.dll', 'Microsoft.VC80.CRT.manifest', 'msvcr80.dll', 'msvcp80.dll', 'atl80.dll', 'Microsoft.VC80.ATL.manifest',
            'msdisXXX.dll', 'msdis150.dll', 'pgodb80.dll')   # the XDK's compiler as a compile loads it: only these go in its
# copy (copy_in 'cl'), so a DLL put beside cl.exe in the XDK (VERSION.dll) is never copied, and Windows loads its own
SEEN = {}   # (path, size, times) -> hash, for the settings page only (changed)


@contextlib.contextmanager
def locked(path, secs=300):
    """One process at a time through this, by a lock file beside path, waiting up to secs for another to finish."""
    if os.name == 'nt':
        import msvcrt
        lock, unlock = (lambda f: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)), (lambda f: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1))
    else:
        import fcntl
        lock, unlock = (lambda f: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)), (lambda f: fcntl.flock(f, fcntl.LOCK_UN))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'a') as f:
        end = time.time() + secs
        while True:
            try:
                lock(f)
                break
            except OSError:
                if time.time() > end:
                    raise RuntimeError('%s: another fleet process kept it busy for %d s' % (path, secs)) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            f.seek(0)
            unlock(f)


def sha(p, seen=None):
    """p's sha256, '' when it can't be read. With seen (a dict), a hash taken before of p with the same size and times is
    reused: the settings page asks every 10 s. What runs is always hashed in full."""
    try:
        st = os.stat(p)
        k = (p, st.st_size, st.st_mtime_ns, st.st_ctime_ns, usn(p) if seen is not None else '')   # (times can be set back: usn can't)
        if seen is not None and k in seen:
            return seen[k]
        with open(p, 'rb') as f:
            h = hashlib.file_digest(f, 'sha256').hexdigest()
        if seen is not None:
            seen[k] = h
        return h
    except OSError:
        return ''


def blank():
    """A record with nothing in it: no program recorded yet, and no OK yet."""
    return {'exe': {}, 'src': {}, 'sha': {}, 'set': {}, 'usn': {}, 'xdk': '', 'cl': '', 'ok': False}


def pins():
    """The record as pin last wrote it; empty at first use (no file yet). A file that's there but can't be read stops
    whatever asked, as a changed program would, until your OK writes it again."""
    try:
        with open(PINS, encoding='utf-8') as f:
            p = json.load(f)
        return {'exe': dict(p['exe']), 'src': dict(p.get('src') or {}), 'sha': dict(p['sha']), 'set': dict(p.get('set') or {}),
                'usn': dict(p.get('usn') or {}), 'xdk': str(p.get('xdk') or ''), 'cl': str(p.get('cl') or ''), 'ok': p.get('ok') is True}
    except FileNotFoundError:
        return blank()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise RuntimeError("%s, the record of the programs you OK'd, can't be read (%s), so the fleet runs none of them: press "
                           "OK at the top of this PC's settings page" % (PINS, type(e).__name__)) from None


def exes(s=None):
    """EXES, and docker while compiles run in the sandbox: without it the fleet never starts docker, nor asks you to OK it."""
    return EXES + (DOCKER if boxed(s) else ())


def copies(s=None):
    """COPY, and the Antigravity CLI (agy) only while an agent uses it: a PC that merely has it installed is asked nothing."""
    uses = any(a.get('connect') == 'agy-cli' and a.get('enabled', True) for a in (s or load()).get('agents') or [])
    return tuple(n for n in COPY if n != 'agy' or uses)


def find(name):
    """Where Windows finds name on the PATH this started with (never in the working folder: see the top); opencode, else
    as the OpenCode desktop app ships it. Git for Windows' own mingw64/bin/git.exe, first on PATH in Git Bash, gives way to
    its cmd/git.exe: only that one finds Git's shell with PATH as safe_path has it, and every sign-in through gh needs it."""
    p = shutil.which(name, path=FIND_PATH)
    if name == 'git' and p and (m := re.fullmatch(r'(.+)[\\/](?:mingw64|clangarm64|usr)[\\/]bin[\\/]git\.exe', p, re.I)) and os.path.isfile(m[1] + '/cmd/git.exe'):
        p = m[1] + '/cmd/git.exe'
    # npm's .cmd uses a relative node_modules path. Pin the signed native
    # binary instead, since the launcher cannot work in an isolated copy.
    if name == 'claude' and p and p.lower().endswith(('.cmd', '.bat')):
        native = os.path.join(os.path.dirname(p), 'node_modules', '@anthropic-ai', 'claude-code', 'bin', 'claude.exe')
        return native.replace('\\', '/') if os.path.isfile(native) else ''
    oc = os.path.expandvars(r'%LOCALAPPDATA%\Programs\ai.opencode.desktop\resources\opencode-cli.exe')
    ag = os.path.expandvars(r'%LOCALAPPDATA%\agy\bin\agy.exe')   # (where its installer puts it, on PATH or not)
    return (p or next((f for n, f in (('opencode', oc), ('agy', ag)) if n == name and os.path.isfile(f)), '')).replace('\\', '/')


def files(w):
    """w if it's a file (or gone), else every file in the folder w."""
    return [os.path.join(r, f).replace('\\', '/') for r, _, fs in os.walk(w) for f in fs] if os.path.isdir(w) else [w]


def source(n, s=None):
    """(folder, [names of files in it]) that a copy of n is made from, as installed now: for 'cl' the XDK's compiler
    (CL_FILES from bin/win32) and headers (include/xbox); for a program, it (find), and for codex its helpers beside it
    (codex-*.exe): nothing else a program there could load from its own folder. ('', []) when it isn't there."""
    if n == 'cl':
        x = xdk(s)
        if not os.path.isfile(x + '/bin/win32/cl.exe'):
            return '', []
        return x, ['bin/win32/' + f for f in CL_FILES if os.path.isfile(x + '/bin/win32/' + f)] + sorted(
            f[len(x) + 1:] for f in (files(x + '/include/xbox') if os.path.isdir(x + '/include/xbox') else []))
    p = find(n)
    if not p:
        return '', []
    base = os.path.dirname(p)
    return base, [os.path.basename(p)] + (sorted(f for f in os.listdir(base) if re.fullmatch(re.escape(n) + r'-[\w.-]+' + re.escape(EXT), f, re.I))
                                          if n in COPY else [])


def set_of(pairs):
    """One sha256 for files given as (name, hash): what the settings page shows for a program, and its OK takes."""
    return hashlib.sha256(''.join('%s\t%s\n' % (n.lower(), h) for n, h in sorted(pairs, key=lambda x: x[0].lower())).encode()).hexdigest()


def set_sha(base, names, seen=None):
    return set_of((n, sha(base + '/' + n, seen)) for n in names) if names else ''


def signers(fs, known=None):
    """{file: its signer's name} for each of fs whose signature Windows checks out (Get-AuthenticodeSignature: Valid, a
    chain to a root it trusts), '' for any other; by Windows' own PowerShell, and cached by each file's hash (known: hashes
    taken already). A file that changed while it was checked counts as unsigned."""
    hs = {f: (known or {}).get(f) or sha(f) for f in fs}
    todo = [f for f in fs if hs[f] not in SIGNED]
    if todo and os.name != 'nt':   # macOS: codesign, a Developer ID chain to Apple's root; '' anywhere it can't check
        for f in todo:
            name = ''
            if sys.platform == 'darwin':
                try:
                    ok = subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '-R=anchor apple generic', f],
                                        capture_output=True, timeout=120).returncode == 0
                    d = subprocess.run(['/usr/bin/codesign', '-dvv', f], capture_output=True, text=True, timeout=120).stderr
                    m = re.search(r'^Authority=Developer ID Application: (.+)$', d, re.M)
                    name = m[1].strip() if ok and m else ''
                except (OSError, subprocess.SubprocessError):
                    name = ''
            if sha(f) == hs[f]:
                SIGNED[hs[f]] = name
        todo = []
    if todo:
        try:
            r = subprocess.run([WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                                "foreach ($f in $env:LSC4_SIGN -split \"`n\") { $s = Get-AuthenticodeSignature -LiteralPath $f; "
                                "if ($s.Status -eq 'Valid') { 'ok ' + $s.SignerCertificate.GetNameInfo('SimpleName', $false) } else { 'no' } }"],
                               env=ps_env(LSC4_SIGN='\n'.join(f.replace('/', '\\') for f in todo)), capture_output=True, text=True,
                               timeout=120, creationflags=NOWIN)
            out = r.stdout.splitlines()
        except (OSError, subprocess.SubprocessError):
            out = []
        if len(out) == len(todo):
            for f, l in zip(todo, out):
                if sha(f) == hs[f]:
                    SIGNED[hs[f]] = l[3:].strip() if l.startswith('ok ') else ''
    return {f: SIGNED.get(hs[f], '') for f in fs}


def unsigned(n, base, names, known=None):
    """'' when n isn't one of SIGNERS, or each .exe of names in base is signed by its publisher; else why not."""
    if n not in SIGNERS:
        return ''
    got = signers([base + '/' + f for f in names if os.name != 'nt' or f.lower().endswith('.exe')], known)
    bad = ['%s: %s' % (os.path.basename(f), 'signed by ' + s if s else 'no signature %s accepts' % ('Windows' if os.name == 'nt' else 'this OS'))
           for f, s in got.items() if s != SIGNERS[n]]
    return 'not signed by %s (%s)' % (SIGNERS[n], ', '.join(bad)) if bad else ''


ASINVOKER = (b'\n <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">\n  <security>\n   <requestedPrivileges>\n'
             b'    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>\n   </requestedPrivileges>\n  </security>\n </trustInfo>\n')


def copy_in(n, s=None):
    """A new folder in RUN with what n is made from as installed now (source). For 'cl', cl.exe's manifest there asks to
    run as invoker, as the C++ repo's tools/xdk_asinvoker.py makes it, so match.py changes nothing in it. Returns (the
    folder, the set_sha of the files as copied, before that)."""
    base, names = source(n, s)
    d = tempfile.mkdtemp(prefix=('xdk' if n == 'cl' else n) + '-', dir=RUN).replace('\\', '/')
    for f in names:
        os.makedirs(os.path.dirname(d + '/' + f), exist_ok=True)
        shutil.copyfile(base + '/' + f, d + '/' + f)
        if os.name != 'nt':
            os.chmod(d + '/' + f, os.stat(base + '/' + f).st_mode & 0o755)
    h = set_sha(d, names)
    m = d + '/bin/win32/cl.exe.manifest'
    if n == 'cl' and os.path.isfile(m) and b'requestedExecutionLevel' not in (b := open(m, 'rb').read()) and b'</assembly>' in b:
        i = b.rindex(b'</assembly>')
        open(m, 'wb').write(b[:i] + ASINVOKER.replace(b'\n', b'\r\n' if b'\r\n' in b else b'\n') + b[i:])
    return d, h


def wheres(p):
    """What the record p runs, each as its hash check covers it: a program where it's installed (its file), a copy (its
    whole folder: a file added there counts too), the compiler's copy (its folder)."""
    return [os.path.dirname(e) if n in COPY else e for n, e in p['exe'].items() if e] + ([p['cl']] if p['cl'] else [])


def usn(f):
    """f's NTFS file id and change-journal number, as text; '' where they can't be read (a drive with no journal). NTFS
    gives a file a new number when a change to it (its data, times or permissions) is first made through a handle, and
    none can be set back: only an admin can delete a drive's journal. A second write through a handle still open, or
    through a memory map, may not move it again: so the number stands in for a hash only for a copy no other account may
    open for writing, since it was made (copy_open)."""
    if os.name != 'nt':
        return ''
    import ctypes
    from ctypes import wintypes as W
    k32 = ctypes.WinDLL('kernel32')
    k32.CreateFileW.restype, k32.CreateFileW.argtypes = W.HANDLE, [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k32.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [W.HANDLE]
    h = k32.CreateFileW(f, 0x80, 7, None, 3, 0x02000000, None)   # read attributes only, any sharing, open what's there
    if not h or h == W.HANDLE(-1).value:
        return ''
    try:
        buf, n = ctypes.create_string_buffer(512), W.DWORD()
        if not k32.DeviceIoControl(h, 0x900EB, (ctypes.c_ushort * 2)(2, 3), 4, buf, 512, ctypes.byref(n), None):   # FSCTL_READ_FILE_USN_DATA
            return ''
        v3 = ctypes.c_ushort.from_buffer(buf, 4).value == 3   # USN_RECORD_V3: a 128-bit id at 8, the number at 40 (V2: 64-bit, 24)
        u = ctypes.c_int64.from_buffer(buf, 40 if v3 else 24).value
        return '%s:%d' % (bytes(buf[8:24 if v3 else 16]).hex(), u) if u else ''
    finally:
        k32.CloseHandle(h)


def copy_open(d):
    """Whether an account besides you may write the copy d, or the files in it (its folder's permissions, and its first
    file's, which inherit them); True when they can't be read."""
    if os.name != 'nt':   # macOS/Linux: owned by you, and no group or other write bit
        try:
            return any((st := os.stat(q)).st_uid != os.getuid() or st.st_mode & 0o022
                       for q in dict.fromkeys([d, *sorted(files(d))[:1]]))
        except OSError:
            return True
    me = my_sid()
    fine = lambda sid: not other(sid, me)
    return any(who_may(q, CHANGE, fine) != [] for q in dict.fromkeys([d, *sorted(files(d))[:1]]))


def unlike(p, w, seen=None, fast=False):
    """The files at w (one of wheres) whose hash isn't the one p has for it: changed, gone, or added to a copy since. With
    fast (before each compile, while copy_open is False), a file whose NTFS id and change number are those it had when
    hashed (usn: recorded only for a copy no other account could write) isn't read again; any other file is."""
    fs = set(files(w)) | {f for f in p['sha'] if f == w or f.startswith(w + '/')}
    return sorted(f for f in fs if not (fast and f in p['sha'] and (u := usn(f)) and u == p['usn'].get(f))
                  and sha(f, seen) != p['sha'].get(f))


def pin(names=EXES + tuple(n for n in COPY if n != 'agy'), cl=True, fresh=True, s=None, want=None):
    """Record where each named program is (find), copying those of COPY and with cl the XDK's compiler and headers
    (copy_in), with every file's hash and NTFS change number (usn): all of it anew when the record can't be read and you
    OK (fresh), else only what's named, keeping the rest as it was. At first use that's each as found then; at your OK
    (pin_ok) it's want, {name: the set_sha the settings page showed}: if what's found or copied now isn't that, or a copy
    of SIGNERS isn't signed by its publisher, nothing changes (ValueError). Each of SETTINGS records the files in that
    program's machine-wide settings folder, by their hash (settings_sha). Returns the record; PATH is safe_path of it from
    then on."""
    with locked(PINS):   # (two fleet processes at first use: each sees what the other recorded)
        try:
            old = pins()
        except RuntimeError:   # can't be read: only an OK writes it anew
            if not fresh:
                raise
            old = blank()
        p = blank() if fresh else json.loads(json.dumps(old))
        os.makedirs(RUN, exist_ok=True)
        made, new, fh = [], [], {}   # what this found or copied now (the rest keeps its hashes), the copies it made, EXES' hashes
        try:
            for n in list(names) + (['cl'] if cl else []):
                base, fs = source(n, s) if n not in SETTING_OF else ('', [])
                if n in SETTING_OF:   # a settings folder's files, as the page showed them (policy): their hashes only
                    h = settings_sha(SETTING_OF[n])[1]
                elif n == 'cl':
                    if not fs:
                        continue
                    p['xdk'], (p['cl'], h) = xdk(s), copy_in('cl', s)
                    new.append(p['cl'])
                elif n in COPY and fs:
                    d, h = copy_in(n, s)
                    new.append(d)
                    p['exe'][n], p['src'][n] = d + '/' + fs[0], base + '/' + fs[0]
                else:   # where it's installed (or nowhere: then it stays missing until your OK finds it)
                    p['exe'][n] = p['src'][n] = base + '/' + fs[0] if fs else ''
                    fh[n] = sha(p['exe'][n]) if fs else ''
                    h = set_of([(fs[0], fh[n])]) if fs else ''
                if want is not None and h != want.get(n):
                    raise ValueError("%s changed since this page showed it: look at it again" % ('the XDK' if n == 'cl' else n))
                if n in COPY and fs and (why := unsigned(n, os.path.dirname(p['exe'][n]), fs)):   # (its copy: what would run)
                    raise ValueError("%s is %s, so the fleet won't run it" % (n, why))
                p['set'][n] = h or ''
                if n not in SETTING_OF:
                    made += new[-1:] if n == 'cl' or n in COPY and fs else [p['exe'][n]] if fs else []
        except BaseException:
            for d in new:
                shutil.rmtree(d, ignore_errors=True)
            raise
        live = [w for w in wheres(p) if w not in made]
        keep = lambda f: any(f == w or f.startswith(w + '/') for w in live)
        p['sha'], p['usn'] = {f: v for f, v in p['sha'].items() if keep(f)}, {f: v for f, v in p['usn'].items() if keep(f)}
        u = {f: usn(f) for w in made if not copy_open(w) for f in files(w)}   # (taken before the hashes: a change after either
        # shows; none for a copy another account could write: a handle it opened could write again unseen, usn)
        byexe = {p['exe'][k]: v for k, v in fh.items() if v}   # (one of EXES: the hash checked against want, not one read again)
        p['sha'].update({f: byexe.get(f) or sha(f) for w in made for f in files(w)})
        p['usn'].update(u)
        p['ok'] = p['ok'] or fresh or want is not None
        write(PINS, p)
        os.environ['PATH'] = safe_path(p)
        keep = {os.path.normcase(w) for q in (p, old) for w in wheres(q)}   # (the copies just replaced go next time: one may run now)
        for e in os.scandir(RUN):
            if os.path.normcase(e.path) not in keep:
                shutil.rmtree(e.path, ignore_errors=True)
        return p


def exe(name):
    """name's full path as recorded (pin): the program, or its copy, once its files (all of the copy's folder) have the
    hashes they had then; else it isn't run. Once you've OK'd the programs, one the record doesn't have (not found then, or
    never run before) isn't looked for again: changes() lists it, when it's there, for your next OK."""
    p = pins()
    if not p['ok'] and not p['exe'].get(name):   # first use, before your first OK: as found now
        try:
            p = pin([name], cl=False, fresh=False)
        except ValueError as e:   # (not signed by its publisher)
            raise RuntimeError(str(e)) from None
    path = p['exe'].get(name, '')
    if not path:
        raise RuntimeError(("%s isn't among the programs you OK'd (it wasn't there, or hadn't run yet, at your last OK), so the "
                            "fleet won't run it without your OK: if you installed it, press OK at the top of this PC's settings page"
                            if p['ok'] else '%s: not found on PATH') % name)
    if bad := unlike(p, os.path.dirname(path) if name in COPY else path):
        raise RuntimeError("%s (%s) changed since you OK'd it, so the fleet won't run it: if you updated it yourself, press "
                           "OK at the top of this PC's settings page" % (name, ', '.join(bad)))
    d = os.path.dirname(path)
    if name in COPY and (why := unsigned(name, d, os.listdir(d), p['sha'])):   # (a copy made before signers were checked, too)
        raise RuntimeError("%s (%s) is %s, so the fleet won't run it" % (name, path, why))
    if name in SETTINGS and (why := policy(name)):
        raise RuntimeError(why)
    return path


def argv(cmd):
    """cmd with a program of EXES or COPY named by its checked full path (exe)."""
    return [exe(cmd[0]), *cmd[1:]] if cmd and cmd[0] in EXES + COPY else list(cmd)


def safe_path(p=None):
    """PATH for this and all it starts: the folders of the programs it runs (their copies' for COPY), then Windows' own."""
    if p is None:
        try:
            p = pins()
        except RuntimeError:
            p = {'exe': {}}
    git, sh = (p['exe'].get('git') or '').replace('/', '\\'), []
    for up in (os.path.dirname(git), os.path.dirname(os.path.dirname(git)), os.path.dirname(os.path.dirname(os.path.dirname(git)))):
        if git and os.path.isfile(up + '\\usr\\bin\\sh.exe'):   # Git's own sh, for its `!gh auth git-credential` sign-in
            sh = [up + '\\usr\\bin']
            break
    return os.pathsep.join(dict.fromkeys([os.path.dirname(e).replace('/', os.sep) for e in p['exe'].values() if e] + SYS_PATH + sh))


os.environ['PATH'] = safe_path()   # (as this loads, before it runs anything)


def tool_env():
    """nextbatch.py's environment: it runs git and gh by name, so they're checked first (exe), and PATH is safe_path."""
    exe('git'), exe('gh')
    return dict(os.environ, PATH=safe_path())


PS_MODULES = WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\Modules'
os.environ['PSModulePath'] = PS_MODULES   # (as this loads: for every PowerShell anything it starts may start, too)


def ps_env(**kw):
    """PowerShell's environment: modules from Windows' own folder only (PowerShell adds Program Files', admins only, by
    itself). Otherwise a command such as Get-CimInstance loads its module from the first folder on PSModulePath that has
    one, your Documents' first: on a drive other than C:, a folder any account there may make."""
    return dict(os.environ, PSModulePath=PS_MODULES, **kw)


def compiler_changed(s=None):
    """'' when the copy of the XDK's compiler and headers that compiles run (copy_in 'cl') is as it was made, else why not
    to compile. It's made from the XDK in Settings at your OK, or at first use, or when Settings names another XDK. While no
    other account may write the copy, a file is read only if its NTFS change number moved since it was hashed (unlike fast).
    In the sandbox nothing of that copy runs: its compiler is the one in the volume, which containers only read."""
    if boxed(s):
        return ''
    try:
        p, x = pins(), xdk(s)
        if p['xdk'] != x or not p['cl']:
            if not os.path.isfile(x + '/bin/win32/cl.exe'):
                return 'the XDK folder in Settings has no bin/win32/cl.exe'
            p = pin([], cl=True, fresh=False, s=s)
    except RuntimeError as e:
        return str(e)
    bad = unlike(p, p['cl'], fast=not copy_open(p['cl']))
    return ("the copy of the XDK compiler the fleet runs (%s) changed since it was made: %s. If you didn't change it, find out "
            "who did; to copy it again, press OK at the top of this PC's settings page" % (
                p['cl'], ', '.join(f[len(p['cl']) + 1:] for f in bad))) if bad else ''


def changes(p, s=None):
    """[(path, why, name, set_sha)]: what the settings page lists of the programs (changed) and its OK takes (pin_ok). Each
    file of a copy whose hash isn't as it was made (set_sha None: the OK makes the copy again from what's installed, as it
    was when you OK'd it); each program whose installed files aren't what you OK'd (set_sha: what the OK takes), one
    that's there but not in the record (missing at your OK, or never run yet), or gone since, included; the XDK's
    compiler and headers likewise; and the files in Codex's and OpenCode's settings folders (policy) until you OK them."""
    out = []
    for n, w in [(n, os.path.dirname(e)) for n, e in p['exe'].items() if e and n in COPY] + ([('cl', p['cl'])] if p['cl'] else []):
        out += [(f, "(gone since you OK'd it)" if not os.path.exists(f) else "(added since you OK'd it)" if f not in p['sha']
                 else "(changed since you OK'd it)", n, None) for f in unlike(p, w, SEEN)]
    for n in list(dict.fromkeys([*(n for n in p['exe'] if n not in COPY or n in copies(s)), *exes(s), *copies(s)])) + (['cl'] if p['cl'] and p['xdk'] == xdk(s) else []):
        base, fs = source(n, s)
        inst = n not in COPY and n != 'cl'   # (run where it's installed, as EXES)
        if not fs:
            if inst and p['exe'].get(n):
                out.append((p['exe'][n], "(gone since you OK'd it: the OK records it as missing)", n, ''))
            continue
        here = base if n == 'cl' else base + '/' + fs[0]
        if (h := set_sha(base, fs, SEEN)) != p['set'].get(n) or inst and os.path.normcase(here) != os.path.normcase(p['exe'].get(n) or ''):   # (git.EXE from cmd, git.exe from Git Bash: one file)
            new, why = n != 'cl' and not p['exe'].get(n), unsigned(n, base, fs)   # (one not signed by its publisher: h '!', never OK'd)
            out.append((here, "(%s: %s, sha256 %s%s)" % (
                "installed, not OK'd yet" if new else "changed where it's installed since you OK'd it",
                why + ", so the OK won't take it" if why else 'the OK records it' if new else 'the OK takes it as it is now',
                h, ', signed by ' + SIGNERS[n] if n in SIGNERS and not why else ''), n, '!' if why else h))
    for n, k in ((n, k) for n, k in SETTINGS.items() if n in copies(s)):   # (one that can't be read isn't listed: it can't be OK'd as it is; policy says so)
        if find(n) and (h := settings_sha(n, SEEN))[1] and h[1] != p['set'].get(k):
            out.append((pdir(n)[0], "(%s's machine-wide settings, which it must obey over its others (%s): %s. %s isn't run until "
                                    "you OK them as they are. If neither you nor your admin wrote them, don't)" % (
                NAMES[n], OBEYS[n], ', '.join('%s, sha256 %s' % f for f in h[0]), NAMES[n]), k, h[1]))
    return out


def changed():
    """[(path, why)] for the settings page: changes(), and the record itself when it can't be read."""
    try:
        p = pins()
    except RuntimeError:
        return [(PINS, ["(can't be read: OK records the programs again)"])]
    return [(f, [why]) for f, why, _, _ in changes(p)]


def pin_ok(seen, s=None):
    """Your OK on the settings page, for the list it showed (seen, as acl_open gave it): each program in it recorded, or
    copied again, as the page showed it (pin's want), and nothing else; a record that can't be read, written anew. From
    then on a program the record doesn't have stays missing until an OK that lists it (exe)."""
    shown = {(x[0], w) for x in seen or [] for w in x[1]}
    try:
        p = pins()
    except RuntimeError:
        return pin([n for n in exes(s) + copies(s) if not unsigned(n, *source(n, s))], s=s) if (
            PINS, "(can't be read: OK records the programs again)") in shown else None
    want, cur = {}, changes(p, s)
    if {(f, w) for f, w in shown if w.startswith('(')} - {(f, why) for f, why, _, _ in cur}:
        raise ValueError('the list changed since this page showed it: look at it again')
    for f, why, n, h in cur:
        if (f, why) in shown and h != '!':   # (not signed by its publisher: listed, never taken)
            if h is None:
                want.setdefault(n, p['set'].get(n, ''))
            else:
                want[n] = h
    return pin([n for n in want if n != 'cl'], cl='cl' in want, fresh=False, s=s, want=want)


def gh_login():
    """start.cmd: gh, found and checked (exe), signed in to GitHub, or its sign-in run now; 1 when it can't be, 2 when
    the fix is an OK on the settings page (gh changed, or wasn't there at your last OK), so start.cmd opens it anyway."""
    try:
        exe('git')   # (gh's sign-in sets git up to use it, when git is there)
    except RuntimeError:
        pass
    try:
        g = exe('gh')
    except RuntimeError as e:
        if ' OK' in str(e):
            print(e)
            return 2
        print('Install the GitHub CLI first: %s  then run this again.' % ('winget install GitHub.cli' if os.name == 'nt' else 'brew install gh'))
        return 1
    if subprocess.run([g, 'auth', 'status'], capture_output=True).returncode == 0:
        return 0
    print('Sign in to GitHub:')
    if subprocess.run([g, 'auth', 'login', '--web', '--git-protocol', 'https', '--hostname', 'github.com']).returncode:
        print('gh could not sign in')
        return 1
    return 0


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


RUST_RUNS = ('tools/nextbatch.py', 'tools/xbox360-re/vmx128dis.py')
RUST_PATH = ('tools', 'tools/xbox360-re')
INDEX_PATH = 'rust/docs/function-index/'
# Imports added by tier_picker(), in addition to the upstream import graph.
PICKER_MODULES = {'capstone', 'functools', 'sqlite3', 'os', 'json'}
CODE_AT = {}


def _git_bytes(d, *args, data=None):
    p = subprocess.run([exe('git'), '-C', d, *args], input=data, capture_output=True,
                       timeout=120, creationflags=NOWIN)
    if p.returncode:
        raise RuntimeError('Cannot verify Rust tools: git '+args[0]+' failed')
    return p.stdout


def _commit(d, rev):
    sha = _git_bytes(d,'rev-parse','--verify',rev+'^{commit}').strip().decode('ascii')
    if not re.fullmatch('[0-9a-f]{40}',sha):
        raise RuntimeError('Invalid Git commit for tool approval')
    return sha


def _tree_files(d, sha, *paths):
    files = {}
    for item in _git_bytes(d,'ls-tree','-rz',sha,'--',*paths).split(b'\0'):
        if not item:
            continue
        meta, name = item.split(b'\t',1)
        mode, kind, oid = meta.decode('ascii').split()
        path = name.decode('utf-8')
        if (mode not in ('100644','100755') or kind!='blob' or not re.fullmatch('[0-9a-f]{40}',oid)
                or any(part in ('','.','..') or part.casefold()=='.git' or part.endswith((' ','.'))
                       for part in path.split('/')) or '\\' in path or ':' in path or path in files):
            raise RuntimeError('Unsupported Rust tool tree entry')
        files[path]=oid
    return files


def _check_blob(oid, raw):
    if hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=oid:
        raise RuntimeError('Rust snapshot content does not match its pinned Git blob')
    return raw


def _blobs(d, files):
    if not files:
        return
    data=''.join(oid+'\n' for oid in files.values()).encode('ascii')
    stream=io.BytesIO(_git_bytes(d,'cat-file','--batch',data=data))
    for path,oid in files.items():
        header=stream.readline().split()
        if len(header)!=3 or header[:2]!=[oid.encode('ascii'),b'blob']:
            raise RuntimeError('Unreadable Git object in Rust tools')
        raw=stream.read(int(header[2]))
        if stream.read(1)!=b'\n':
            raise RuntimeError('Incomplete Git response for Rust tools')
        yield path,_check_blob(oid,raw)


def _imports(raw, path):
    """Unknown loaders or paths require whole-tree approval. No code is run here."""
    tree=ast.parse(raw)
    names=set()
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom)):
            if isinstance(node,ast.ImportFrom) and node.level:
                return None
            modules=[node.module] if isinstance(node,ast.ImportFrom) else [a.name for a in node.names]
            for name in modules:
                base=name.split('.')[0]
                if base in {'importlib','runpy','ctypes','zipimport','marshal','pkgutil'}:
                    return None
                names.add(base)
        if isinstance(node,ast.Name) and node.id in {'exec','eval','__import__','compile','__loader__'}:
            return None
        if isinstance(node,ast.Attribute) and (node.attr in {'exec_module','load_module','startfile','Popen','execv'} or
                node.attr in {'executable','system','popen','spawn'} and ast.unparse(node.value) in ('os','sys','subprocess')):   # not argparse's a.system
            return None
        if isinstance(node,ast.Call):
            func=ast.unparse(node.func)
            if re.fullmatch(r'sys\.path\.\w+',func):   # its own call: subprocess.run(...).stdout.strip() is no loader
                if func!='sys.path.insert' or len(node.args)!=2 or ast.unparse(node.args[1]) not in (
                        "'tools'", "os.path.join(ROOT, 'tools')", "os.path.join(HERE, 'xbox360-re')",
                        "os.path.join(os.path.dirname(os.path.abspath(__file__)), 'xbox360-re')"):
                    return None
            if re.fullmatch(r'subprocess\.\w+',func):
                if func!='subprocess.run' or not node.args or any(k.arg in ('shell','executable',None) for k in node.keywords):
                    return None
                cmd=node.args[0]
                if isinstance(cmd,ast.List) and cmd.elts and isinstance(cmd.elts[0],ast.Constant) and cmd.elts[0].value in ('git','gh'):
                    continue
                if not (path=='tools/nextbatch.py' and isinstance(cmd,ast.Name) and cmd.id=='a'):
                    return None
            if func=='run' and path=='tools/nextbatch.py' and (not node.args or
                    not isinstance(node.args[0],ast.Constant) or node.args[0].value not in ('git','gh')):
                return None
    return names


def rust_code(d, rev):
    """Fingerprint the known dependency graph. A picker always uses approved blobs
    even if a future loader escapes the static analysis."""
    sha=_commit(d,rev)
    if (d,sha) in CODE_AT:
        return CODE_AT[d,sha]
    files=_tree_files(d,sha,'tools')
    if not files:
        raise RuntimeError('Missing Rust tools')
    whole=_git_bytes(d,'rev-parse','--verify',sha+':tools').strip().decode('ascii')
    if not re.fullmatch('[0-9a-f]{40}',whole):
        raise RuntimeError('Invalid Rust tools tree')
    roots=set()
    named={}
    for path in files:
        parts=path.split('/')
        for i in range(1,len(parts)):
            part=parts[i]
            if i==len(parts)-1 and not part.lower().endswith('.py'):
                continue
            module=part[:-3] if i==len(parts)-1 else part
            named.setdefault(module.casefold(),set()).add(path)
        for root in RUST_PATH:
            if path.startswith(root+'/'):
                roots.add((root,path[len(root)+1:].split('/')[0]))
    todo=set(RUST_RUNS)
    for name in sys.stdlib_module_names | PICKER_MODULES:   # only a file on the pickers' path shadows a module
        todo.update(p for p in named.get(name.casefold(),()) if p.rsplit('/',1)[0] in RUST_PATH)
    fallback=(not todo.issubset(files) or any(p.lower().endswith(('.pyd','.pyc','.dll','.so','.pth','.zip'))
                                            or '/__pycache__/' in p for p in files))
    covered=set()
    while todo and not fallback:
        batch={p:files[p] for p in sorted(todo)}
        covered.update(todo)
        todo.clear()
        for path,raw in _blobs(d,batch):
            if not path.lower().endswith('.py'):
                continue
            try:
                deps=_imports(raw,path)
            except (SyntaxError,UnicodeError,ValueError,RecursionError):
                deps=None
            if deps is None:
                fallback=True
                break
            for name in deps:
                todo.update(named.get(name.casefold(),set())-covered)
    result=whole if fallback else hashlib.sha256(repr((sorted(roots),sorted((p,files[p]) for p in covered))).encode()).hexdigest()
    CODE_AT[d,sha]=result
    return result


def tool_hold(w,d,t,was,rev='origin/main'):
    if not t:
        return bool(was) or os.path.isdir(os.path.join(d,'.git'))
    if t==was.get('tree'):
        return False
    if w!='rust' or not was.get('commit'):
        return True
    try:
        old=was['commit']
        before=tools_tree(d,old)
        return (not before or before.split()[1:]!=t.split()[1:] or
                rust_code(d,old)!=rust_code(d,rev))
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError):
        return True


def tools_held():
    seen=tools_seen()
    return [w for w,d in (('cpp',WT),('rust',RN))
            if tool_hold(w,d,tools_tree(d),seen.get(w) or {})]


def approved_rust(rev='origin/main'):
    """Bind the exact commit checked to the data used by this picker."""
    sha=_commit(RN,rev)
    was=tools_seen().get('rust') or {}
    if not was.get('commit') or tool_hold('rust',RN,tools_tree(RN,sha),was,sha):
        raise RuntimeError('Rust tools need approval')
    approved=was['commit']
    if tools_tree(RN,approved)!=was.get('tree'):
        raise RuntimeError('Rust approval record does not match its commit')
    return approved,sha


def _pin_file(oid):
    if not re.fullmatch('[0-9a-f]{40}',oid):
        raise RuntimeError('Invalid Rust snapshot id')
    return os.path.join(STATE,'row-snapshots',oid)


def pinned_bytes(oid):
    with open(_pin_file(oid),'rb') as f:
        return _check_blob(oid,f.read())


def pin_rows(revs=None):
    """Freeze a decoder and function index for one batch. Workers never import from RN."""
    if revs is None:
        try:
            revs=approved_rust('HEAD')
        except RuntimeError:
            # A held checkout can coexist with work that is already claimed.
            revs=approved_rust((tools_seen().get('rust') or {}).get('commit') or 'HEAD')
    approved,sha=revs
    index=INDEX_PATH+'functions.csv'
    files={**_tree_files(RN,approved,RUST_RUNS[1]),**_tree_files(RN,sha,index)}
    if set(files)!={RUST_RUNS[1],index}:
        raise RuntimeError('Missing Rust decoder or function index')
    for path,oid in files.items():
        dest=_pin_file(oid)
        if os.path.exists(dest):
            pinned_bytes(oid)
            continue
        raw=_check_blob(oid,_git_bytes(RN,'cat-file','blob',oid))
        directory=os.path.dirname(dest)
        os.makedirs(directory,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(raw)
            os.replace(tmp,dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return [files[RUST_RUNS[1]],files[index]]


def batch_index(pin):
    return io.StringIO(pinned_bytes(pin[1]).decode('utf-8-sig'),newline='')


@contextlib.contextmanager
def rust_stage():
    """Private execution tree. Only code from the actual approved commit and three
    current CSV inputs are materialized. Git still needs the clone for behind_main."""
    revs=approved_rust()
    approved,sha=revs
    files=_tree_files(RN,approved,'tools')
    inputs=_tree_files(RN,sha,*(INDEX_PATH+n+'.csv' for n in ('functions','attempts','issues')))
    if not set(RUST_RUNS)<=files.keys() or INDEX_PATH+'functions.csv' not in inputs:
        raise RuntimeError('Approved picker snapshot is incomplete')
    with tempfile.TemporaryDirectory(prefix='fleet-picker-') as directory:
        root=directory.replace('\\','/')
        for path,raw in _blobs(RN,{**files,**inputs}):
            dest=os.path.join(root,path)
            os.makedirs(os.path.dirname(dest),exist_ok=True)
            with open(dest,'xb') as f:
                f.write(raw)
        env=dict(tool_env(),GIT_DIR=os.path.join(RN,'.git'),GIT_WORK_TREE=root)
        env.pop('GTA4_INDEX_CACHE',None)
        yield root,env,revs


def tools_record(trees=None):
    """Records each repo's tools/ on main as one the fleet may run. With trees ({'cpp'|'rust': id}, what this PC's own
    settings page showed and you OK'd there): those, if still the same. Without (Set up repos, Start fleet, which the map
    can press too): only a repo with none recorded yet, so neither ever OKs a change."""
    s = tools_seen()
    for w, d in (('cpp', WT), ('rust', RN)):
        if trees is None and (w in s or not os.path.isdir(os.path.join(d,'.git'))) or trees is not None and w not in trees:
            continue
        commit=_commit(d,'origin/main')
        t=tools_tree(d,commit)
        if not t:
            raise RuntimeError('Cannot verify '+w+' tools')
        if trees is not None and trees[w] != t:
            raise ValueError("the %s repo's tools/ changed again since this page showed it: look again" % ('C++' if w == 'cpp' else 'Rust'))
        if trees is not None and t.endswith(' never'):
            raise ValueError("the C++ repo's matches.csv has rows no OK can pass: the team has to fix them first")
        if trees is None:   # odd matches.csv flags are never OK'd for you, even the first time
            t = t.split(' odd-')[0]
        s[w] = {'commit': commit, 'tree': t, 'at': int(time.time())}
    write(TOOLS_SEEN, s)


WIDE = {'S-1-1-0': 'Everyone', 'S-1-5-32-545': 'Users', 'S-1-5-11': 'Authenticated Users', 'S-1-5-4': 'INTERACTIVE',
        'S-1-2-0': 'LOCAL'}   # by SID: any language
TRUST = {'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-3-4'}   # SYSTEM, Administrators, CREATOR OWNER and OWNER RIGHTS (the
# owner, who is checked as such: acl_open)
CHANGE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000   # write, add, delete, ACL, owner, generic
# A folder above one of them: who can rename or delete it (or a folder in it), or change its permissions or owner, can put
# a folder of their own in its place, with their own copy of everything under it. (A drive's root can't be renamed.)
ABOVE = 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000
MAKE = 0x2 | 0x4 | 0x10000000 | 0x40000000   # in a folder: add a file or a folder (one that isn't there yet: acl_open)
ADMIN = {'S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464', 'S-1-3-0', 'S-1-3-4'}
# SYSTEM, Administrators, TrustedInstaller (and CREATOR OWNER, OWNER RIGHTS: the owner, held to these too): policy
CODEX_POLICY = (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/OpenAI/Codex'   # Codex obeys
# requirements.toml here; the folder isn't there on most PCs, and ProgramData lets every account make one
OPENCODE_POLICY = (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/opencode'   # OpenCode's
# managedConfigDir: its opencode.json there goes over every other config of OpenCode's, and any account may make the folder
AGY_POLICY = (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/Antigravity'   # the Antigravity CLI's
# admin_settings.json: over the settings the fleet gives it (harness.cli_cmd), and any account may make the folder
CLAUDE_POLICY = (os.environ.get('ProgramFiles') or 'C:\\Program Files').replace('\\', '/') + '/ClaudeCode/managed-settings.json'
ACL_OK = STATE + '/acl_ok.json'   # you OK'd running the fleet from a folder others can change (once)


def programs():
    """Each program the fleet starts by name (git, gh, claude, codex, opencode) where Windows finds it, with every PATH
    folder searched before it: whoever can write one of those can put a program of their own in its place."""
    dirs, out = [d for d in FIND_PATH.split(os.pathsep) if d], []   # (where your OK finds them: find)
    key = lambda p: os.path.normcase(os.path.abspath(p))
    for p in [find(n) for n in exes() + copies()]:
        if p and os.path.exists(p):
            k = next((i for i, d in enumerate(dirs) if key(d) == key(os.path.dirname(p))), 0)
            out += dirs[:k] + [os.path.dirname(p), p]
    return out


def guarded():
    """What the fleet runs, keeps secret or goes by here: the app's folder and code, keys.json, settings.json, state/ (the
    map's lock and sign-in, the OKs, the clones whose tools/ run here, each LiteLLM config and LiteLLM itself), the Python
    it runs on, the XDK's compiler and headers, the game image, and the programs it starts from PATH."""
    import glob, sysconfig
    py = [sys.prefix, sys.prefix + '/pyvenv.cfg', os.path.dirname(PY), PY, UV, sysconfig.get_paths()['purelib'], sys.base_prefix]
    s = load()
    x = (s.get('xdk') or '').replace('\\', '/').rstrip('/')
    py += [x + d for d in ('', '/bin', '/bin/win32', '/include', '/include/xbox')] + sorted(
        glob.glob(x + '/bin/win32/*.exe') + glob.glob(x + '/bin/win32/*.dll')) if x else []
    py += [s['image']] if s.get('image') else []
    py += [LITELLM_VENV + d for d in ('', '/Scripts', '/Scripts/litellm.exe', '/Scripts/python.exe', '/Lib/site-packages')] + programs()
    py += [CODEX_POLICY + '/requirements.toml'] * bool(find('codex')) + [CLAUDE_POLICY] * bool(find('claude'))   # (settings they
    # obey over their own: one that isn't there counts when other accounts may make it)
    return [HERE, HERE + '/lsc4fleet', HERE + '/portal', KEYS_FILE, SETTINGS_FILE, STATE, RUN] + [STATE + '/' + f for f in (
        'map_key.json', 'map_pc.json', 'map_wait.json', 'tools_seen.json', 'acl_ok.json')] + [
        d + s for d in (WT, RN) for s in ('', '/.git', '/.git/hooks', '/.git/config', '/tools')] + sorted(
        p.replace('\\', '/') for g in ('*.py', 'lsc4fleet/*.py', '*.cmd', '*.sh', 'requirements.txt', 'portal/*', 'state/*/litellm.yaml') for p in glob.glob(HERE + '/' + g)) + [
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


def who_may(p, mask, fine):
    """[name] of each account that may do any of mask to p by its permissions (an allow that applies to p itself), or that
    owns it (an owner may always change those), and isn't fine(sid); ['Everyone'] for no permissions list at all; None when
    they can't be read."""
    import ctypes
    from ctypes import wintypes as W
    adv, k32 = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
    P = ctypes.POINTER(ctypes.c_void_p)
    adv.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, ctypes.c_int, W.DWORD, P, P, P, P, P]
    adv.GetAce.argtypes, adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, W.DWORD, P], [ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    dacl, sd, own, who, o = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), [], W.LPWSTR()
    if adv.GetNamedSecurityInfoW(p, 1, 1 | 4, ctypes.byref(own), None, ctypes.byref(dacl), None, ctypes.byref(sd)):   # SE_FILE_OBJECT: owner, DACL
        return None
    owner = o.value if own.value and adv.ConvertSidToStringSidW(own.value, ctypes.byref(o)) else ''
    if owner:
        k32.LocalFree(o)
        if not fine(owner):
            who.append(sid_name(adv, own.value, owner) + ' (owner)')
    try:
        if not dacl.value:   # no list at all: anyone may do anything
            return ['Everyone']
        for i in range(ctypes.c_ushort.from_address(dacl.value + 4).value):   # the ACL's AceCount
            ace, s = ctypes.c_void_p(), W.LPWSTR()
            if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                continue
            kind, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
            if kind not in (0, 9) or flags & 0x8 or not ctypes.c_uint32.from_address(ace.value + 4).value & mask:   # an allow that applies here
                continue
            if adv.ConvertSidToStringSidW(ace.value + 8, ctypes.byref(s)):
                sid = s.value; k32.LocalFree(s)
                if not fine(sid) and (n := sid_name(adv, ace.value + 8, sid)) not in who:
                    who.append(n)
        return who
    finally:
        k32.LocalFree(sd)


def acl_open(paths=None):
    """[(path, [who])]: those of guarded() that someone besides you may change (Everyone, Users, Authenticated Users,
    INTERACTIVE, LOCAL or any other account: other(), and an owner that's one of those), so they could change what the
    fleet runs, or read your keys; each folder above them that such an account may rename or delete (ABOVE); one that
    isn't there, where such an account may make it (MAKE: then it's theirs); and each program or compiler file whose hash
    changed since you OK'd it (changed()). It only reads the permissions: changing them is yours to do."""
    if os.name != 'nt':
        return []
    out, me, done = [], my_sid(), set()
    fine = lambda sid: not other(sid, me)
    todo = [(p, CHANGE) for p in (paths or guarded())]
    for p, _ in list(todo):   # then each folder above them, once
        while (up := os.path.dirname(p.rstrip('\\/'))) and up != p.rstrip('\\/'):
            todo.append((up, ABOVE if os.path.dirname(up.rstrip('\\/')) != up.rstrip('\\/') else ABOVE & ~0x10000))
            p = up
    for p, mask in todo:
        q, top = p, ''
        while not os.path.exists(q) and os.path.dirname(q) != q:   # not there: the highest folder of it that isn't
            top, q = q, os.path.dirname(q)
        if os.path.normcase(os.path.abspath(top or p)) in done:
            continue
        done.add(os.path.normcase(os.path.abspath(top or p)))
        who = [w + " (may make it: it isn't there)" for w in who_may(q, MAKE, fine) or []] if top else who_may(p, mask, fine) or []
        if who:
            out.append(((top or p).replace('\\', '/'), who))
    return out + (changed() if paths is None else [])


NAMES = {'codex': 'Codex', 'opencode': 'OpenCode', 'agy': 'The Antigravity CLI'}
OBEYS = {'codex': 'other model providers, a gateway, even a program it runs for each request',
         'opencode': "MCP servers it starts, its agents' prompts, its permissions",
         'agy': 'MCP servers it starts, a gateway, its permissions'}
# The admin's step: a file in this folder anyone can read first, never a line to paste from a page (the way scams go)
FIX = ("Only if you use Codex, OpenCode or the Antigravity CLI: an admin runs lock-ai-settings.cmd, in this app's folder, once (right-click it > "
       "Run as administrator). It renames any old folder there aside, never deletes one, and makes each anew, admins only.")


def pdir(n):
    """(n's machine-wide settings folder, the folder an admin makes for it): Codex's in OpenAI's, the others' their own."""
    return {'codex': (CODEX_POLICY, os.path.dirname(CODEX_POLICY)), 'opencode': (OPENCODE_POLICY, OPENCODE_POLICY), 'agy': (AGY_POLICY, AGY_POLICY)}[n]


def settings_sha(n, seen=None):
    """([(name below n's settings folder, its sha256)] for every file in it, one sha256 for them all (set_of): '' when
    there's none, None when one can't be read)."""
    d = pdir(n)[0]
    fs = sorted((f[len(d) + 1:], sha(f, seen)) for f in files(d)) if os.path.isdir(d) else []
    return fs, (None if not all(h for _, h in fs) else set_of(fs) if fs else '')


def folder_why(n):
    """'' when n's settings folder, the folder an admin makes for it, and everything in it are there and owned by an
    admin account, and no other account may change them; else why not."""
    d, top = pdir(n)
    for x in dict.fromkeys([top, d, *(os.path.join(r, e).replace('\\', '/') for r, ds, fs in os.walk(d) for e in ds + fs)]):
        if not os.path.exists(x):
            return "%s isn't there" % x.replace('/', '\\')
        if (who := who_may(x, CHANGE, lambda sid: sid in ADMIN)) is None or who:
            return '%s may be changed by %s' % (x.replace('/', '\\'), ', '.join(who or ["accounts this app can't read"]))
    return ''


def policy(n):
    """'' when n (codex, opencode or agy) may run: its machine-wide settings folder is there, an admin's, and changeable by no
    other account (folder_why), and the files in it, if any, are as you OK'd them, by their hashes (settings_sha: the
    settings page lists them, changes); else why it isn't run, and what fixes it. Each obeys what's there over all its
    other settings (OBEYS: Codex's requirements.toml, OpenCode's opencode.json). The folder isn't there on most PCs and
    any account may make it; a file put there before an admin took it over, or by an admin, still needs your OK."""
    if os.name != 'nt':
        return ''
    d = pdir(n)[0].replace('/', '\\')
    if why := folder_why(n):
        return ("%s isn't run here: it obeys the settings in %s (%s), and %s, so another account on this PC could write them.\n%s"
                % (NAMES[n], d, OBEYS[n], why, FIX))
    fs, h = settings_sha(n)
    try:
        ok = pins()['set'].get(SETTINGS[n])
    except RuntimeError:
        ok = None
    if h != '' and h != ok:
        return ("%s isn't run here: %s holds settings it must obey (%s), and you haven't OK'd them as they are. If you or your "
                "admin wrote them, OK them at the top of this page. If not, someone else did, perhaps before the folder was an "
                "admin's: don't OK them.\n%s" % (NAMES[n], d, ', '.join('%s, sha256 %s' % (f, x or "can't be read") for f, x in fs), FIX))
    return ''


def acl_ok(cur=None):
    """You OK'd running with these open (cur, else acl_open()): an OK covers only what it showed, not what opens later. Each
    account on a path counts as shown when the OK showed it there or on a folder above it, owner or "may make it" alike:
    whoever may change, rename or make a folder can put their own files anywhere in it. So a file this app makes later in a
    folder the OK showed (acl_ok.json itself, map_wait.json, the clones) doesn't take the OK back; another account, or a
    path outside, does. A program or compiler file that changed counts only as the OK showed it."""
    try:
        was = json.load(open(ACL_OK, encoding='utf-8')).get('open') or []
    except (OSError, ValueError, AttributeError):
        return False
    key, who = lambda p: os.path.normcase(os.path.abspath(p)), lambda w: re.sub(r' \((owner|may make it: .*)\)$', '', w)
    ok = {(key(p), who(w)) for p, ws in was for w in ws}

    def shown(p, w):
        p, w = key(p), w if w.startswith('(') else who(w)
        while (p, w) not in ok:
            if w.startswith('(') or os.path.dirname(p) == p:
                return False
            p = os.path.dirname(p)
        return True
    return all(shown(p, w) for p, ws in json.loads(json.dumps(acl_open() if cur is None else cur)) for w in ws)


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


def check(on=None):
    """The setup checklist the settings page shows: [(item, ok, detail)]. on(row), if given, gets each row as it's decided,
    and (item, None, '') as each slow one starts, so the page can show what it's checking."""
    s, out = load(), []
    now = lambda item: on and on((item, None, ''))
    add = lambda item, ok, good='', fix=None: (out.append((item, bool(ok), good if ok or fix is None else fix)), on and on(out[-1]))
    now('Python packages')
    try:
        import capstone  # noqa: F401
        add('Python packages', True, sys.version.split()[0])
    except ImportError:
        add('Python packages', False, '', 'run start.cmd again (it installs requirements.txt)')
    add('git', find('git'), '', 'install Git for Windows')
    now('GitHub sign-in (gh)')
    try:
        add('GitHub sign-in (gh)', True, me())
    except Exception as e:
        add('GitHub sign-in (gh)', False, '', str(e) if find('gh') else 'install the GitHub CLI, then gh auth login')
    now('Fleet clones (state/cpp, state/rust)')
    try:
        ok, fix = all(os.path.exists(d + '/.git') and 'gh auth' in subprocess.run([exe('git'), 'config', '--get-all', 'credential.helper'],
                      cwd=d, capture_output=True, text=True, creationflags=NOWIN).stdout for d in (WT, RN)), 'press "Set up repos"'
    except RuntimeError as e:   # git changed since you OK'd it
        ok, fix = False, str(e)
    add('Fleet clones (state/cpp, state/rust)', ok, '', fix)
    if boxed(s):
        from lsc4fleet import sandbox
        bad = sandbox.missing(s)
        add('XDK compiler (in the Docker sandbox)', not bad, boxed(s), '%s (docs/DOCKER.md says what the image and volume hold)' % bad)
    else:
        cl = xdk(s) + '/bin/win32/cl.exe'
        ok = os.path.exists(cl) and '14.00.6251' in open(cl, 'rb').read().decode('utf-16le', 'ignore')
        add('XDK compiler (cl 14.00.6251)', ok, cl, 'set XDK folder: the one holding bin/win32/cl.exe (C++ repo SETUP.md)')
    img = s['image']
    ok = bool(img) and is_image(img)
    add('Game image (TU8 image.bin)', ok, img, 'set the image.bin you built (Rust repo JOIN.md, "Build the TU8 image")')
    now('Test compile')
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
        add('uv (installs LiteLLM)', os.path.isfile(UV), UV, 'run start.cmd again: it installs uv into .venv from requirements.txt')
    if 'claude-cli' in conns:
        add('claude CLI', find('claude'), '', 'install Claude Code and sign in')
    if 'codex-cli' in conns:
        add('codex CLI', find('codex'), '', 'install Codex and sign in: codex login')
    if 'opencode-cli' in conns:
        add('OpenCode CLI', find('opencode'), find('opencode'), 'install the OpenCode app (opencode.ai/download)')
    if 'agy-cli' in conns:
        add('Antigravity CLI', find('agy'), '', 'install the Antigravity CLI (antigravity.google) and sign in: agy login')
    return out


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
    from lsc4fleet import harness   # (the checks a model's source and the repo files it includes get: cl reads src/ in place)
    if bad := harness.src_ok(WT, [r + '.cpp' for r in rows]):
        return False, '%s %s: not compiled' % (bad, harness.REPO_BAD)
    if why := compiler_changed(s):
        return False, why
    try:
        r = match(WT, [WT + '/src/%s.cpp' % a], COMPILE_SECS, s=s)
    except RuntimeError as e:   # the sandbox did not run
        return False, str(e)
    ok = '-> EXACT' in r.stdout
    return ok, '%s EXACT' % a if ok else (r.stdout + r.stderr).strip()[-300:]


def force(f, p, e):
    """shutil.rmtree's onexc: a read-only file (git's objects) made writable and taken too; one still in use stays."""
    try:
        os.chmod(p, 0o700)
        f(p)
    except OSError:
        pass


@contextlib.contextmanager
def scratch():
    """For the self-tests: every temp file and folder they make, and what they start makes, goes in one folder that's
    deleted after (with git's read-only objects: force)."""
    global PINS, RUN
    d = tempfile.mkdtemp(prefix='lsc4-selftest-')
    keep = tempfile.tempdir, {k: os.environ.get(k) for k in ('TMP', 'TEMP')}, PINS, RUN
    tempfile.tempdir = os.environ['TMP'] = os.environ['TEMP'] = d
    NOBOX.append(1)
    PINS, RUN = d + '/pins.json', d.replace('\\', '/') + '/run'   # (and never this PC's own record and copies)
    try:
        yield d
    finally:
        NOBOX.pop()
        tempfile.tempdir, PINS, RUN = keep[0], keep[2], keep[3]
        for k, v in keep[1].items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(d, onexc=force)


def cli():
    """The command line: the launcher config.py in the app's folder runs this."""
    if sys.argv[1:] == ['--gh-login']:   # start.cmd
        sys.exit(gh_login())
    elif sys.argv[1:] == ['--setup']:
        setup_repos()
    else:
        for item, ok, detail in check():
            print('%-38s %s  %s' % (item, 'ok ' if ok else 'NO ', detail))
