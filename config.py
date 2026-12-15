"""Everything one person's fleet needs to know, in two local files beside this one (both gitignored):

  settings.json  paths, repos, agents (written by the settings page, http://127.0.0.1:8787/settings.html)
  keys.json      API keys, by name. Never sent anywhere but the agent's own provider, never shown back by the portal.

state/ holds the fleet's own clones (state/cpp, state/rust), each worker's harness logs and the fleet's batch files.

  python -I config.py --selftest
"""
import ast, contextlib, csv, hashlib, hmac, io, json, os, re, secrets, shutil, struct, subprocess, sys, tempfile, time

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

HERE = os.path.dirname(os.path.abspath(__file__)).replace('\\', '/')
STATE = HERE + '/state'
SETTINGS_FILE, KEYS_FILE = HERE + '/settings.json', HERE + '/keys.json'
WT, RN = STATE + '/cpp', STATE + '/rust'   # the fleet's own C++ clone, and a sparse clone of the Rust repo for nextbatch
PY = sys.executable.replace('\\', '/')
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
LITELLM_PORT = 4100   # the first LiteLLM proxy; one port per proxied worker after it

DEFAULTS = {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp', 'rust_repo': 'LSC4Team/large-steal-car-4',
            'xdk': '', 'image': os.environ.get('GTA4_IMAGE', '').replace('\\', '/'), 'portal_port': 8787, 'max_prs': 3,
            'files': '',   # the one downloads folder Find files looks in for the XDK and the game image (find_files)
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
                       logo='claude-code.svg', models=[('claude-haiku-5-5', 'Haiku 5.5 (cheapest on your limits)'),
                       ('claude-sonnet-5-5', 'Sonnet 5.5'), ('claude-opus-5-5', 'Opus 5.5'), ('claude-fable-5-2', 'Fable 5.2 (strongest)')]),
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


def held(p, me):
    """The newest comment on an open PR from someone else since its last commit, or None: the checker's hold or a
    reviewer's question. The portal shows it in full; the fleet tries the rows it names again (fleet.fix_hold)."""
    since = max((c.get('committedDate') or '' for c in p.get('commits') or []), default='')
    later = [c for c in p.get('comments') or [] if (c.get('author') or {}).get('login') != me and c['createdAt'] > since]
    if not later:
        return None
    c = later[-1]
    return {'text': c['body'].strip()[:3000], 'url': c.get('url') or p.get('url')}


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
                     rolling=a.get('rolling') is True, pr_rows=int(a.get('pr_rows') or 0),   # fleet.advance
                     ramp=int(a['ramp']) if str(a.get('ramp', '')).strip() else RAMP,   # fleet.ramp_slots: minutes; 0 off
                     adaptive=a.get('adaptive') is True and not a['connect'].endswith('-cli'),
                     share_near=a.get('share_near') is True, near_pct=int(a.get('near_pct') or 0),   # fleet.share; near_pct 0: fleet.NEAR (80)
                     overnight=a.get('overnight') is True,   # fleet.routed: a muse agent's overnight mode (overnight.py, the Agents page)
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
    checked the sources it compiles and the flags it reads (harness.compile_bytes, smoke, fleet.full_check)."""
    s = s or load()
    if boxed(s):
        import sandbox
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
    whatever else this account runs: the likely cause of a C1083 "Cannot open compiler intermediate file ...\\_CL_...:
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
    """Clone what the fleet works in (once; a clean main of the C++ clone is brought up to the newest main): the C++ repo, and the two folders of the Rust repo nextbatch needs."""
    s = load()
    os.makedirs(STATE, exist_ok=True)
    if not os.path.exists(WT + '/.git'):
        say('cloning %s into state/cpp (a few minutes)' % s['cpp_repo'])
        git('clone', '-q', '--filter=blob:none', 'https://github.com/%s' % s['cpp_repo'], WT)
    elif git('branch', '--show-current', cwd=WT).strip() == 'main' and not git('status', '--porcelain', '-uno', cwd=WT).strip():
        # a clone made earlier stays at the main of that day, and the setup check compiles from it: bring it up to
        # today's main (only when it sits on a clean main: a batch's own checkout is the fleet's to move)
        say('updating state/cpp to the newest main')
        git('fetch', '-q', 'origin', 'main', cwd=WT)
        git('merge', '-q', '--ff-only', 'origin/main', cwd=WT)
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
    return [HERE, HERE + '/portal', KEYS_FILE, SETTINGS_FILE, STATE, RUN] + [STATE + '/' + f for f in (
        'map_key.json', 'map_pc.json', 'map_wait.json', 'tools_seen.json', 'acl_ok.json')] + [
        d + s for d in (WT, RN) for s in ('', '/.git', '/.git/hooks', '/.git/config', '/tools')] + sorted(
        p.replace('\\', '/') for g in ('*.py', '*.cmd', '*.sh', 'requirements.txt', 'portal/*', 'state/*/litellm.yaml') for p in glob.glob(HERE + '/' + g)) + [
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


# Fix it for me (the settings page): each path's other accounts' rights taken away, inherited ones too (the path then keeps
# its own copy of the rest), and you made its owner where another account owns it. Windows PowerShell's own permission
# calls, not icacls: icacls can't name an account that's gone (an old PC's SID), and most of these are. Path and accounts
# come in the environment, never in the script's text.
FIX_PS = r"""$ErrorActionPreference = 'Stop'
$sid = { param($x) if ($x -like 'S-1-*') { [Security.Principal.SecurityIdentifier]$x } else { ([Security.Principal.NTAccount]$x).Translate([Security.Principal.SecurityIdentifier]) } }
$i = Get-Item -LiteralPath $env:LSC4_PATH -Force
if ($env:LSC4_OWNER) { $a = $i.GetAccessControl('Owner'); $a.SetOwner([Security.Principal.SecurityIdentifier]$env:LSC4_OWNER); $i.SetAccessControl($a) }
if ($env:LSC4_WHO) {
  $a = $i.GetAccessControl('Access'); $a.SetAccessRuleProtection($true, $true); $i.SetAccessControl($a)
  $a = $i.GetAccessControl('Access')
  foreach ($w in $env:LSC4_WHO.Split('|')) { $s = & $sid $w
    foreach ($r in @($a.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))) {
      if ($r.IdentityReference -eq $s -and $r.AccessControlType -eq 'Allow') { [void]$a.RemoveAccessRuleSpecific($r) } } }
  $i.SetAccessControl($a) }"""


def acl_plan(seen):
    """[(path, owner SID or '', [accounts], what it does in words)] for Fix it for me: on each path the page showed
    (acl_open). Folders that aren't there and programs whose hash changed are left out: those want your OK, not a fix."""
    sid, out = {v: k for k, v in WIDE.items()}, []
    for p, who in seen:
        if any(w.startswith('(') or 'may make it' in w for w in who):
            continue
        own = [w[:-8] for w in who if w.endswith(' (owner)')]
        rest = [w for w in who if not w.endswith(' (owner)')]
        why = (['make you the owner instead of %s' % own[0]] if own else []) + (['take write access away from %s' % ', '.join(rest)] if rest else [])
        out.append((p, my_sid() if own else '', [sid.get(w, w) for w in rest], ' and '.join(why)))
    return out


def acl_fix(seen, apply=False, say=print):
    """Fix it for me: the plan (acl_plan) for the list as the page showed it, in words; with apply, each path's
    permissions saved to state/acl-backup first (icacls <its folder> /restore <file> undoes it), then FIX_PS on it. One
    Windows refuses (an admin's folder) is said and skipped; the page's list then shows what's left."""
    if json.loads(json.dumps(acl_open())) != seen:
        raise ValueError('the list changed since this page showed it: look at it again')
    plan = acl_plan(seen)
    if not apply:
        return ['%s: %s' % (p.replace('/', '\\'), why) for p, _, _, why in plan]
    keep = STATE + '/acl-backup/%d' % time.time()
    os.makedirs(keep, exist_ok=True)
    done = []
    for i, (p, owner, who, why) in enumerate(plan):
        win = p.replace('/', '\\')
        subprocess.run([WINDIR + '\\System32\\icacls.exe', win, '/save', '%s/%d.txt' % (keep, i)], capture_output=True, creationflags=NOWIN)
        r = subprocess.run([exe('powershell'), '-NoProfile', '-NonInteractive', '-Command', FIX_PS], capture_output=True, text=True, errors='replace',
                           creationflags=NOWIN, env=dict(os.environ, LSC4_PATH=win, LSC4_OWNER=owner, LSC4_WHO='|'.join(who)))
        done.append('done %s: %s' % (win, why) if not r.returncode else "couldn't %s (%s): %s" % (win, why, (r.stderr or r.stdout).strip().splitlines()[-1:] or '?'))
    say('%d of %d changed; the permissions as they were are saved in %s' % (sum(d.startswith('done') for d in done), len(done), keep.replace('/', '\\')))
    return done


def is_image(p):
    """The TU8 image, by size and first bytes. The map's board learns only this about a path, never whether it exists."""
    try:
        if os.path.isfile(p) and os.path.getsize(p) == IMAGE_SIZE:
            with open(p, 'rb') as f:
                return f.read(2) == b'MZ'
    except (OSError, TypeError, ValueError):
        pass
    return False


# ---- one downloads folder (Settings, Find files): the XDK and image.bin found in it, or image.bin made from the disc and
# the TU8 update found there, as the Rust repo's JOIN.md section 3 says (stfs.py, then cargo run ... xeximage) ----------

STFS = (b'LIVE', b'PIRS', b'CON ')   # an Xbox 360 package's first bytes, such as the TU8 title update's


def scan_files(top, limit=200000):
    """{'xdk', 'image', 'xex', 'xexp', 'iso', 'tu': [packages]}: the first of each in top, six folders deep at most."""
    top, got, n = top.replace('\\', '/').rstrip('/'), {'tu': []}, 0
    for d, dirs, files in os.walk(top):
        d = d.replace('\\', '/')
        dirs[:] = [] if d[len(top):].count('/') >= 6 else sorted(x for x in dirs if x not in ('.git', '$RECYCLE.BIN', 'System Volume Information'))
        if 'xdk' not in got and os.path.isfile(d + '/bin/win32/cl.exe') and os.path.isdir(d + '/include/xbox'):
            got['xdk'] = d
        for f in sorted(files):
            n += 1
            if n > limit:   # ponytail: a folder this big is the wrong one; say so if anyone hits it
                return got
            p, low, ext = d + '/' + f, f.lower(), os.path.splitext(f)[1][1:]
            if low.endswith('.bin') and is_image(p):
                got.setdefault('image', p)
            elif low in ('default.xex', 'default.xexp'):
                got.setdefault(low.split('.')[1], p)
            elif low.endswith('.iso'):
                got.setdefault('iso', p)
            elif not ext or ext.isdigit():   # a package's name, such as TU_1A581VI_000000K000000.0000000000205
                try:
                    with open(p, 'rb') as h:
                        if h.read(4) in STFS:
                            got['tu'].append(p)
                except OSError:
                    pass
    return got


def iso_file(iso, name, out):
    """One file from the top folder of an Xbox 360 disc image (.iso), written to out: its XDVDFS file system, found at
    the start of the game's partition."""
    with open(iso, 'rb') as f:
        for base in (0, 0x2080000, 0xFD90000, 0x18300000):   # an extracted XISO, XGD3, XGD2, XGD1
            f.seek(base + 0x10000)
            h = f.read(28)
            if h[:20] == b'MICROSOFT*XBOX*MEDIA':
                break
        else:
            raise ValueError('%s is not an Xbox 360 disc image' % iso)
        sector, size = struct.unpack('<II', h[20:28])
        f.seek(base + sector * 2048)
        d, todo, seen = f.read(size), [0], set()
        while todo:   # the folder is a binary tree: each entry gives its left and right neighbours' offsets in 4-byte units
            o = todo.pop()
            if o in seen or o + 14 > len(d) or d[o:o + 2] == b'\xff\xff':
                continue
            seen.add(o)
            left, right, at, n, _, ln = struct.unpack('<HHIIBB', d[o:o + 14])
            if d[o + 14:o + 14 + ln].decode('latin1').lower() == name:
                f.seek(base + at * 2048)
                with open(out, 'wb') as w:
                    w.write(f.read(n))
                return out
            todo += [x * 4 for x in (left, right) if x]
    raise ValueError('%s has no %s' % (iso, name))


def make_image(got, out, say=print):
    """image.bin from the disc (default.xex, or the .iso it's in) and the TU8 update (default.xexp, or its package), with
    the Rust repo's own tools, at the commit state/rust is on: its stfs.py, then its xex reader through cargo."""
    if 'rust' in tools_held():
        raise ValueError("the Rust repo's tools/ changed since you OK'd them: OK them at the top of this page, then press Find files again")
    cargo = find('cargo')
    if not cargo:
        raise ValueError('making image.bin needs Rust once: install it from https://rustup.rs, then press Find files again')
    work = STATE + '/image'
    os.makedirs(work + '/tu', exist_ok=True)
    xex, xexp = got.get('xex'), got.get('xexp')
    if not xex:
        say('taking default.xex out of %s' % got['iso'])
        xex = iso_file(got['iso'], 'default.xex', work + '/default.xex')
    for tu in [] if xexp else got['tu']:
        say('unpacking %s' % tu)
        subprocess.run([PY, '-I', RN + '/tools/xbox360-re/stfs.py', tu, work + '/tu'], capture_output=True, timeout=600, creationflags=NOWIN)
        if os.path.isfile(work + '/tu/default.xexp'):
            xexp = work + '/tu/default.xexp'
            break
    if not xexp:
        raise ValueError('no TU8 update here: none of the packages holds default.xexp (the Rust repo README, "Help out", step 2, links it)')
    B, sha = STATE + '/imagebuild', git('rev-parse', 'HEAD', cwd=RN).strip()
    if not os.path.exists(B + '/.git'):
        say("getting the Rust repo's xex reader (rust/crates and the few files its build reads, once)")
        git('clone', '-q', '--depth', '1', '--filter=blob:none', '--no-checkout', 'https://github.com/%s' % load()['rust_repo'], B)
    git('sparse-checkout', 'set', 'rust/crates', 'rust/vendor', 'rust/docs/function-index', 'tools/xbox360-re/hwvectors', cwd=B)   # (include_str!)
    git('fetch', '-q', '--depth', '1', 'origin', sha, cwd=B)
    git('checkout', '-q', '--detach', sha, cwd=B)
    say('building image.bin with cargo (the first build downloads its Rust parts: a few minutes)')
    r = subprocess.run([cargo, 'run', '-q', '--release', '-p', 'gta4-data', '--example', 'xeximage', '--', xex, xexp, out], cwd=B + '/rust',
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=3600, creationflags=NOWIN)
    if not is_image(out):
        raise RuntimeError('cargo did not make image.bin: %s' % (r.stderr or r.stdout).strip()[-400:])
    return out


def find_files(say=print):
    """Settings' Find files: sets the XDK folder and the game image from the downloads folder (making image.bin there
    when it's missing), and sets up the repos when they aren't yet."""
    s = load()
    top = (s.get('files') or '').strip().strip('"').replace('\\', '/').rstrip('/')
    if not top or not os.path.isdir(top):
        raise ValueError('set Downloads folder first: the folder that holds your XDK, your GTA IV disc and the TU8 update')
    say('looking through %s' % top)
    got = scan_files(top)
    say(('XDK: %s' % got['xdk']) if 'xdk' in got else 'no XDK here: unzip your XDK into this folder (the folder with bin\\win32\\cl.exe in it)')
    if 'xdk' in got:
        s['xdk'] = got['xdk']
        save(s)
    if not all(os.path.exists(d + '/.git') for d in (WT, RN)):
        setup_repos(say)   # (it also readies the XDK's compiler once)
    img, disc = got.get('image'), got.get('xex') or got.get('iso')
    if not img and disc and (got.get('xexp') or got['tu']):
        out = top + '/image.bin'
        img = make_image(got, out if not os.path.exists(out) else top + '/image-tu8.bin', say)
    if img:
        s = load()
        s['image'] = img
        save(s)
    say(('game image: %s' % img) if img else 'no GTA IV disc here: put your disc image (.iso, or its default.xex) in this folder' if not disc
        else 'no TU8 update here: download it into this folder (the Rust repo README, "Help out", step 2)')
    return bool(got.get('xdk') and img)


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
        import sandbox
        bad = sandbox.missing(s)
        add('XDK compiler (in the Docker sandbox)', not bad, boxed(s), '%s (docs/DOCKER.md says what the image and volume hold)' % bad)
    else:
        cl = xdk(s) + '/bin/win32/cl.exe'
        ok = os.path.exists(cl) and '14.00.6251' in open(cl, 'rb').read().decode('utf-16le', 'ignore')
        add('XDK compiler (cl 14.00.6251)', ok, cl, 'set Downloads folder and press Find files, or set XDK folder: the one holding bin/win32/cl.exe (C++ repo SETUP.md)')
    img = s['image']
    ok = bool(img) and is_image(img)
    add('Game image (TU8 image.bin)', ok, img, 'set Downloads folder and press Find files, or set the image.bin you built (Rust repo JOIN.md, "Build the TU8 image")')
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
    import harness   # (the checks a model's source and the repo files it includes get: cl reads src/ in place)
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


BASE_PY = getattr(sys, '_base_executable', sys.executable)   # the self-tests' Python itself: a venv's python.exe is a
# launcher that, ended, ends all under it, so a test of ending a tree would pass with no tree ending done


def selftest_find():
    """Started from Git Bash, git is still Git for Windows' cmd/git.exe (find)."""
    g, keep = globals(), FIND_PATH
    d = tempfile.mkdtemp().replace('\\', '/')
    try:
        for p in ('/Git/mingw64/bin', '/Git/cmd', '/Other/mingw64/bin'):
            os.makedirs(d + p)
            open(d + p + '/git.exe', 'w').close()
        for first, want in (('/Git/mingw64/bin', '/Git/cmd'), ('/Git/cmd', '/Git/cmd'), ('/Other/mingw64/bin', '/Other/mingw64/bin')):
            g['FIND_PATH'] = d + first
            assert os.path.normcase(find('git')) == os.path.normcase(d + want + '/git.exe'), (first, find('git'))
    finally:
        g['FIND_PATH'] = keep
        shutil.rmtree(d, ignore_errors=True)


def selftest_files():
    """Find files finds the XDK, image.bin, the disc and the update in one folder; iso_file reads a disc's top folder."""
    d = tempfile.mkdtemp().replace('\\', '/')
    try:
        for p in ('/dl/xdk6274/x/XDK/bin/win32/cl.exe', '/dl/game/default.xex', '/dl/TU_1A581VI_000000K000000.0000000000205', '/dl/notes.txt'):
            os.makedirs(os.path.dirname(d + p), exist_ok=True)
            open(d + p, 'wb').write(b'LIVE' if 'TU_' in p else b'x')
        os.makedirs(d + '/dl/xdk6274/x/XDK/include/xbox')
        with open(d + '/dl/lsc4.bin', 'wb') as f:
            f.write(b'MZ')
            f.truncate(IMAGE_SIZE)
        got = scan_files(d + '/dl')
        assert got == {'xdk': d + '/dl/xdk6274/x/XDK', 'image': d + '/dl/lsc4.bin', 'xex': d + '/dl/game/default.xex',
                       'tu': [d + '/dl/TU_1A581VI_000000K000000.0000000000205']}, got
        img = bytearray(0x10000 + 2048 * 40)   # an extracted XISO: the header at 0x10000, the top folder at sector 33, files after
        img[0x10000:0x1001C] = b'MICROSOFT*XBOX*MEDIA' + struct.pack('<II', 33, 2048)
        ents = [(b'a.txt', 36, b'one'), (b'default.xex', 37, b'XEX2 body'), (b'z.bin', 38, b'two')]
        o, offs = 0, []
        for name, _, _ in ents:
            offs.append(o)
            o += (14 + len(name) + 3) & ~3
        folder = bytearray(b'\xff' * 2048)
        for k, (name, at, body) in enumerate(ents):   # a.txt at the top, default.xex its right, z.bin that one's right
            right = offs[k + 1] // 4 if k + 1 < len(ents) else 0
            folder[offs[k]:offs[k] + 14 + len(name)] = struct.pack('<HHIIBB', 0, right, at, len(body), 0, len(name)) + name
            img[at * 2048:at * 2048 + len(body)] = body
        img[33 * 2048:34 * 2048] = folder
        open(d + '/disc.iso', 'wb').write(img)
        assert open(iso_file(d + '/disc.iso', 'default.xex', d + '/out.xex'), 'rb').read() == b'XEX2 body'
        try:
            iso_file(d + '/disc.iso', 'nope.xex', d + '/x')
            assert False
        except ValueError as e:
            assert 'has no nope.xex' in str(e)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def selftest_aclfix():
    """Fix it for me's plan: owner and accounts by SID, and nothing for a changed program or a folder that isn't there."""
    g = globals()
    keep, g['my_sid'] = g['my_sid'], lambda: 'S-1-5-21-9-9-9-1001'
    try:
        p = acl_plan([['C:/a', ['Authenticated Users', 'BILLYPC\\CodexSandboxUsers', 'S-1-5-21-1-2-3-500 (owner)']], ['C:/b', ['(changed)']],
                      ['C:/c', ["Users (may make it: it isn't there)"]]])
        assert p == [('C:/a', 'S-1-5-21-9-9-9-1001', ['S-1-5-11', 'BILLYPC\\CodexSandboxUsers'],
                      'make you the owner instead of S-1-5-21-1-2-3-500 and take write access away from Authenticated Users, BILLYPC\\CodexSandboxUsers')], p
    finally:
        g['my_sid'] = keep


def selftest_moved():
    """A settings.json saved with the repos' old names reads as LSC4Team's; any other repo stays as it was."""
    import tempfile
    global SETTINGS_FILE
    keep, SETTINGS_FILE = SETTINGS_FILE, tempfile.mkdtemp() + '/settings.json'
    try:
        write(SETTINGS_FILE, {'cpp_repo': 'SuperSloppers/large-steal-car-4-cpp', 'rust_repo': 'supersloppers/large-steal-car-4'})
        assert (load()['cpp_repo'], load()['rust_repo']) == ('LSC4Team/large-steal-car-4-cpp', 'LSC4Team/large-steal-car-4')
        write(SETTINGS_FILE, {'cpp_repo': 'someone/fork-cpp'})
        assert load()['cpp_repo'] == 'someone/fork-cpp' and load()['rust_repo'] == 'LSC4Team/large-steal-car-4'
    finally:
        SETTINGS_FILE = keep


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
    global FIND_PATH
    d, cwd, kp = tempfile.mkdtemp(), os.getcwd(), FIND_PATH
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in changes(pins()) if n in ns]   # (what the page lists of these: not this PC's own programs)
    shutil.copyfile(sys.executable, d + '/lsc4probe.exe')
    os.chdir(d)
    try:   # the review's case: a program in the working folder, not on PATH, is never found
        assert shutil.which('lsc4probe') is None and find('lsc4probe') == ''
        try:
            exe('lsc4probe'); assert False
        except RuntimeError as e:
            assert 'not found on PATH' in str(e)
        FIND_PATH = d + os.pathsep + kp
        p = exe('lsc4probe')   # found on PATH: recorded with its hash at first use
        assert os.path.normcase(p) == os.path.normcase(d.replace('\\', '/') + '/lsc4probe.exe') and argv(['lsc4probe', 'x']) == ['lsc4probe', 'x']
        open(d + '/lsc4probe.exe', 'ab').write(b'changed')   # someone changed it: not run, and the settings page lists it
        try:
            exe('lsc4probe'); assert False
        except RuntimeError as e:
            assert "changed since you OK'd it" in str(e)
        new = "(changed where it's installed since you OK'd it: the OK takes it as it is now, sha256 %s)"
        assert mine('lsc4probe') == [(p, [new % set_of([(os.path.basename(p), sha(p))])])], changed()
        pin_ok(mine('lsc4probe'))   # the settings page's OK: as it is now
        assert exe('lsc4probe') == p and mine('lsc4probe') == []
        open(d + '/lsc4probe.exe', 'ab').write(b'again')
        assert (p, [new % set_of([(os.path.basename(p), sha(p))])]) in acl_open()   # what the settings page lists, with its OK
        pin_ok(mine('lsc4probe'))
        try:   # the review's missing-at-the-OK case: after an OK, a program the record doesn't have isn't looked for
            exe('git'); assert False
        except RuntimeError as e:
            assert "isn't among the programs you OK'd" in str(e) and 'git' not in pins()['exe'], e
        assert [w for _, w, n, h in changes(pins()) if n == 'git'] == ["(installed, not OK'd yet: the OK records it, sha256 %s)" % set_sha(*source('git'))]
        pin_ok(mine('git'))   # listed: the OK records it
        q = pins(); q['exe']['git'] = q['exe']['git'][:-3] + 'EXE'   # found as git.EXE from cmd, git.exe from Git Bash: one file, not a change
        assert [w for _, w, n, _ in changes(q) if n == 'git'] == [], changes(q)
        assert argv(['git', '-C', 'x'])[0] == exe('git') and os.path.isabs(exe('git'))
    finally:
        os.chdir(cwd); FIND_PATH = kp; shutil.rmtree(d)
    # the review's timeout case: past the limit the whole tree goes (cl.exe under match.py), not only the first process
    d = tempfile.mkdtemp().replace('\\', '/')
    t = time.time()
    r = run_tree([BASE_PY, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", "import os, time; '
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
        subprocess.run([WINDIR + '\\System32\\icacls.exe', os.path.dirname(f), '/inheritance:r', '/grant', '*%s:(OI)(CI)F' % my_sid(),
                        '/T', '/Q'], capture_output=True, creationflags=NOWIN)   # (the temp folder may be open to others: Codex's sandbox opens it to its own accounts)
        assert [x for x in acl_open([f]) if x[0] in (f, os.path.dirname(f))] == []   # (a file of yours in a folder of yours: neither shows; the
        # folders above are this PC's: Codex's sandbox opens the temp folder to its own accounts, which acl_open rightly shows)
        shutil.rmtree(os.path.dirname(f))


def selftest_r11():
    """Round 11: a PATH folder another account may swap never supplies what runs; uv and the AI apps, and the XDK's
    compiler and headers, run from copies with nothing beside them; the record of them fails closed; a compile's tree
    ends even when taskkill can't run; the self-tests leave nothing in the temp folder."""
    global FIND_PATH, exe, job_of
    import socket, threading
    kp, ke = FIND_PATH, exe
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in changes(pins()) if n in ns]
    # the review's PATH case: whatever started it, once config loads a program named without a folder comes only from
    # Windows' folders and those of the programs OK'd: never a folder put first on PATH (Downloads\OpenSSH-Win64 here)
    host = WINDIR + '\\System32\\hostname.exe'   # (a program that runs from any folder, and says this PC's name)
    fake = tempfile.mkdtemp()
    shutil.copyfile(host, fake + '/git.exe')   # a "git" that prints this PC's name
    env = {k: v for k, v in os.environ.items() if k not in ('LSC4_FIND_PATH', 'PATH')}
    env['PATH'] = fake + os.pathsep + FIND_PATH
    r = subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, %r); import config, os, subprocess\n'
                        'print(%r in os.environ["PATH"], os.environ["LSC4_FIND_PATH"].split(os.pathsep)[0] == %r)\n'
                        'try:\n print(subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip())\n'
                        'except FileNotFoundError:\n print("no git")' % (HERE, fake, fake)], env=env, cwd=tempfile.gettempdir(),
                       capture_output=True, text=True)
    assert r.stdout.split('\n')[0] == 'False True' and socket.gethostname() not in r.stdout, (r.stdout, r.stderr[-300:])
    # start.cmd: Windows' folders only, before it runs anything by name; your PATH kept apart for config.py
    lines = [l.strip() for l in open(HERE + '/start.cmd', encoding='utf-8').read().splitlines() if l.strip() and not l.strip().startswith('rem ')]
    at = next(i for i, l in enumerate(lines) if l.startswith('set "PATH=%SystemRoot%\\System32;'))
    assert all(re.fullmatch(r'@echo off|cd /d "%~dp0"|set NoDefaultCurrentDirectoryInExePath=1|if not defined LSC4_FIND_PATH set "LSC4_FIND_PATH=%PATH%"', l)
               for l in lines[:at]), lines[:at]
    assert not [l for l in lines[at:] if re.match(r'\(?\s*(py|python|gh|git|where|uv)\b', l)], lines
    # the review's DLL case: uv (each of COPY) runs from a copy of its own, made at first use or OK: a DLL put beside it
    # where it's installed isn't there, and a file added to the copy, or a change in it, stops it
    os.remove(PINS)   # (before any OK: first use)
    src = tempfile.mkdtemp().replace('\\', '/')
    for f in ('claude.exe', 'claude-helper.exe', 'claudex.exe'):
        shutil.copyfile(host, src + '/' + f)
    open(src + '/userenv.dll', 'wb').write(b'MZ planted')
    FIND_PATH = src + os.pathsep + kp
    try:
        p = exe('claude')
        assert p.startswith(RUN + '/claude-') and sorted(f.lower() for f in os.listdir(os.path.dirname(p))) == ['claude-helper.exe', 'claude.exe'], p
        assert subprocess.run([p], capture_output=True, text=True).stdout.strip() == socket.gethostname()   # it runs from there
        assert os.path.dirname(p).replace('/', '\\') in os.environ['PATH'].split(os.pathsep) and src.replace('/', '\\') not in os.environ['PATH']
        # two fleet processes at first use (before any OK): each sees what the other recorded (locked)
        for n in ('lsc4a', 'lsc4b'):
            shutil.copyfile(sys.executable, src + '/%s.exe' % n)
        ts = [threading.Thread(target=exe, args=(n,)) for n in ('lsc4a', 'lsc4b')]
        [t.start() for t in ts]; [t.join() for t in ts]
        assert {'lsc4a', 'lsc4b', 'claude'} <= set(pins()['exe']), pins()['exe']
        assert exe('lsc4a').lower().endswith('lsc4a.exe') and exe('lsc4b').lower().endswith('lsc4b.exe')   # each kept the other's hash too
        open(src + '/claude.exe', 'ab').write(b'new')   # an update where it's installed: the copy runs till your OK
        assert exe('claude') == p
        open(os.path.dirname(p) + '/userenv.dll', 'wb').write(b'MZ planted')
        try:
            exe('claude'); assert False
        except RuntimeError as e:
            assert "changed since you OK'd it" in str(e) and 'userenv.dll' in str(e)
        assert (os.path.dirname(p) + '/userenv.dll', ["(added since you OK'd it)"]) in changed()
        p2 = pin_ok(mine('claude'))['exe']['claude']   # the OK: a new copy, of the uv installed now
        assert p2 != p and exe('claude') == p2 and open(p2, 'rb').read().endswith(b'new') and mine('claude') == []
        os.remove(os.path.dirname(p2) + '/claude-helper.exe')   # a file gone from a copy counts too
        try:
            exe('claude'); assert False
        except RuntimeError as e:
            assert 'claude-helper.exe' in str(e)
        assert mine('claude') == [(os.path.dirname(p2) + '/claude-helper.exe', ["(gone since you OK'd it)"])], mine('claude')
        pin_ok(mine('claude'))
        assert not os.path.exists(os.path.dirname(p)) and os.path.exists(os.path.dirname(p2))   # (the one before last: gone)
        assert exe('lsc4a').lower().endswith('lsc4a.exe')   # (recorded before the OK: kept)
    finally:
        FIND_PATH = kp
    # the review's XDK case: compiles run a copy of the compiler (its files only: a DLL beside cl.exe in the XDK isn't
    # copied) and headers, checked right before each compile; its manifest asks to run as invoker (match.py changes nothing)
    x = tempfile.mkdtemp().replace('\\', '/')
    os.makedirs(x + '/bin/win32/1033'); os.makedirs(x + '/include/xbox/sub')
    for f in ('cl.exe', 'c1xx.dll', 'c2.dll', 'VERSION.dll', '1033/clui.dll'):
        open(x + '/bin/win32/' + f, 'wb').write(b'MZ ' + f.encode())
    open(x + '/bin/win32/cl.exe.manifest', 'wb').write(b'<assembly>\r\n</assembly>\r\n')
    open(x + '/include/xbox/xtl.h', 'w').write('int x;'); open(x + '/include/xbox/sub/a.h', 'w').write('int a;')
    s = {'xdk': x, 'image': 'C:/img.bin'}
    assert compiler_changed(s) == ''   # first use: copied now
    c = pins()['cl']
    assert c.startswith(RUN + '/xdk-') and pins()['xdk'] == x
    assert sorted(files(c)) == sorted(c + f for f in ('/bin/win32/cl.exe', '/bin/win32/c1xx.dll', '/bin/win32/c2.dll', '/bin/win32/1033/clui.dll',
                                                      '/bin/win32/cl.exe.manifest', '/include/xbox/xtl.h', '/include/xbox/sub/a.h'))
    assert b'level="asInvoker"' in open(c + '/bin/win32/cl.exe.manifest', 'rb').read() and b'\r\n </trustInfo>\r\n</assembly>' in open(c + '/bin/win32/cl.exe.manifest', 'rb').read()
    ce = compile_env(s)
    assert (ce.get('LSC4_CL', ce['XBOX_CL']), ce['INCLUDE'], ce['PATH']) == (c + '/bin/win32/cl.exe', c + '/include/xbox', safe_path())
    ce2 = compile_env(s)   # each run's compiles get a temp folder of their own, in state/cltmp
    assert ce['TMP'] == ce['TEMP'] != ce2['TMP'] and os.path.isdir(ce2['TMP']) and os.path.dirname(ce2['TMP']) == os.path.dirname(RUN) + '/cltmp'
    kpath, called = os.environ['PATH'], []   # match.py and nextbatch.py get the safe PATH whatever this process has; git and gh are checked first
    try:
        os.environ['PATH'], exe = 'C:\\elsewhere', lambda n: called.append(n)
        assert compile_env(s)['PATH'] == safe_path() == tool_env()['PATH'] and called == ['git', 'gh'], called
    finally:
        os.environ['PATH'], exe = kpath, ke
    open(c + '/bin/win32/VERSION.dll', 'wb').write(b'MZ')   # added to the copy, or a file of it changed: no compile
    assert 'VERSION.dll' in compiler_changed(s) and 'changed since it was made' in compiler_changed(s)
    os.remove(c + '/bin/win32/VERSION.dll'); open(c + '/include/xbox/sub/a.h', 'a').write(' ')
    assert 'include/xbox/sub/a.h' in compiler_changed(s)
    x2 = tempfile.mkdtemp().replace('\\', '/') + '/XDK'
    shutil.copytree(x, x2)   # Settings names another XDK: a copy of that one
    assert compiler_changed(dict(s, xdk=x2)) == '' and pins()['xdk'] == x2 and pins()['cl'] != c
    assert compiler_changed({'xdk': x + '/nope', 'image': ''}) == 'the XDK folder in Settings has no bin/win32/cl.exe'
    # the review's fail-open case: a record that can't be read stops what asks, until the OK writes it anew
    open(PINS, 'w').write('{"exe": [1')
    try:
        exe('git'); assert False
    except RuntimeError as e:
        assert "can't be read" in str(e)
    assert "can't be read" in compiler_changed(s) and changed() == [(PINS, ["(can't be read: OK records the programs again)"])]
    assert safe_path() == os.pathsep.join(SYS_PATH)
    try:
        pin(('git',), cl=False, fresh=False); assert False
    except RuntimeError as e:
        assert "can't be read" in str(e)
    pin(('git',), cl=False)   # the OK
    assert os.path.isabs(exe('git'))
    os.remove(PINS)   # no record yet: first use
    assert os.path.isabs(exe('git'))
    # two writers at once: each through a temp file of its own, so the file is always whole, and none is left
    w = tempfile.mkdtemp() + '/w.json'
    errs = []
    def writes(n):
        for i in range(60):
            try:
                write(w, {'n': n, 'i': i, 'pad': 'x' * 5000})
            except OSError as e:
                errs.append(e)
    ts = [threading.Thread(target=writes, args=(n,)) for n in range(3)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not errs and json.load(open(w))['i'] == 59 and os.listdir(os.path.dirname(w)) == ['w.json'], (errs[:2], os.listdir(os.path.dirname(w)))
    # the review's taskkill case: when it can't run (changed since you OK'd it), the compile's tree still ends (its job);
    # and with no job (Windows wouldn't make one), taskkill ends it
    import ctypes
    kj = job_of
    for broken in ('taskkill', 'job'):
        d = tempfile.mkdtemp().replace('\\', '/')
        if broken == 'taskkill':
            exe = lambda n: (_ for _ in ()).throw(RuntimeError("taskkill changed since you OK'd it"))
        else:
            job_of = lambda p: None
        try:
            t = time.time()
            r = run_tree([BASE_PY, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", "import os, time; '
                          'open(%r, \'w\').write(str(os.getpid())); time.sleep(60)"])' % (d + '/pid')], 3)
        finally:
            exe, job_of = ke, kj
        h = ctypes.WinDLL('kernel32').OpenProcess(0x1000, False, int(open(d + '/pid').read()))
        code = ctypes.c_ulong()
        alive = h and ctypes.WinDLL('kernel32').GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259
        assert time.time() - t < 30 and 'stopped after 3 s' in r.stderr and not alive, (broken, r.stderr, alive)
    # the self-tests' own temp folders: all in one (scratch), gone after, git's read-only files too
    kp = PINS
    with scratch() as d:
        assert tempfile.gettempdir() == d and os.environ['TMP'] == d and tempfile.mkdtemp().startswith(d) and PINS == d + '/pins.json'
        assert RUN.startswith(d.replace('\\', '/'))
        open(d + '/ro', 'w').close(); os.chmod(d + '/ro', 0o400)
    assert not os.path.exists(d) and tempfile.gettempdir() != d and os.environ['TMP'] != d and PINS == kp


def selftest_r12():
    """Round 12: Codex's machine-wide settings folder must be an admin's; the OK takes only what the page listed, with its
    hashes; a program not in the record after an OK stays missing until one lists it; a compile reads again only the
    files whose NTFS change number moved."""
    global FIND_PATH, CODEX_POLICY, sha, usn
    kp, kc, ks, ku = FIND_PATH, CODEX_POLICY, sha, usn
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in changes(pins()) if n in ns]
    host = WINDIR + '\\System32\\hostname.exe'
    if os.path.exists(PINS):
        os.remove(PINS)   # (before any OK: first use)
    src = tempfile.mkdtemp().replace('\\', '/')
    FIND_PATH = src + os.pathsep + kp
    try:
        # the review's Codex case: its settings folder not there, where Users may make it, counts as open; Codex runs
        # only once it's there and an admin's (as Windows' own folder is)
        pd = os.environ.get('ProgramData', 'C:/ProgramData').replace('\\', '/')
        assert acl_open([pd + '/no-such/deeper/x.toml']) == [(pd + '/no-such', ["Users (may make it: it isn't there)"])]
        assert acl_open([os.path.expanduser('~').replace('\\', '/') + '/no-such/x']) == []   # (only you may make it there)
        CODEX_POLICY = pd + '/no-such/Codex'
        assert "isn't there" in policy('codex') and policy('codex').endswith('\n' + FIX)
        shutil.copyfile(host, src + '/codex.exe')
        try:
            exe('codex'); assert False
        except RuntimeError as e:
            assert "Codex isn't run here" in str(e)
        CODEX_POLICY = tempfile.mkdtemp().replace('\\', '/')   # yours, not an admin's: open too
        assert 'may be changed by' in policy('codex')
        CODEX_POLICY = WINDIR.replace('\\', '/') + '/System32/drivers/etc'   # an admin's, with an admin's folder above it, and
        assert 'holds settings it must obey (hosts, sha256 ' in policy('codex')   # files in it: once OK'd, Codex runs
        pin_ok(mine(SETTINGS['codex']))
        assert policy('codex') == '' and exe('codex').startswith(RUN + '/codex-')
        assert CODEX_POLICY + '/requirements.toml' in guarded()   # (and its settings file, once there, is checked as the rest)
        CODEX_POLICY = kc
        os.remove(PINS)   # (first use again, for what follows)
        # the review's PowerShell case: modules from Windows' own folders only (never your Documents', which any account
        # may make on F:), and Get-CimInstance still works so
        ps = WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'
        r = subprocess.run([ps, '-NoProfile', '-NonInteractive', '-Command', '$env:PSModulePath; (Get-Command Get-CimInstance).Module.Path; '
                            '(Get-CimInstance Win32_OperatingSystem).Caption'], env=ps_env(), capture_output=True, text=True, timeout=60)
        mp, mod, cap = r.stdout.strip().split('\n')[:3]
        pf = os.environ.get('ProgramFiles', 'C:\\Program Files').lower()
        assert os.environ['PSModulePath'] == PS_MODULES and all(m.lower().startswith((WINDIR.lower(), pf)) for m in mp.split(';') if m), mp
        assert 'Documents' not in r.stdout and (mod.lower().startswith(WINDIR.lower()) or 'gac' in mod.lower()) and 'Windows' in cap, r.stdout
        # the review's swapped-uv case: the page lists a program changed where it's installed, with its hash; the OK
        # copies only what it listed, and only as it showed it
        shutil.copyfile(host, src + '/claude.exe'); shutil.copyfile(host, src + '/opencode.exe')
        u1, o1 = exe('claude'), exe('opencode')
        assert mine('claude', 'opencode') == []
        st, b = os.stat(src + '/claude.exe'), open(src + '/claude.exe', 'rb').read()   # (the page's cache: same size and times, a new
        open(src + '/claude.exe', 'r+b').write(b'X' + b[1:]); os.utime(src + '/claude.exe', ns=(st.st_atime_ns, st.st_mtime_ns))   # change number)
        assert len(mine('claude')) == 1 and 'sha256 %s' % set_sha(*source('claude')) in mine('claude')[0][1][0], mine('claude')
        open(src + '/claude.exe', 'wb').write(b)
        open(src + '/claude.exe', 'ab').write(b'swapped'); open(src + '/opencode.exe', 'ab').write(b'swapped')
        seen = mine('claude')
        assert len(seen) == 1 and seen[0][1] == ["(changed where it's installed since you OK'd it: the OK takes it as it is now, "
                                                 "sha256 %s, signed by Anthropic, PBC)" % set_sha(*source('claude'))], seen
        open(src + '/claude.exe', 'ab').write(b'again')   # changed again after the page showed it: the OK takes nothing
        run, was = sorted(os.listdir(RUN)), pins()
        try:
            pin_ok(seen); assert False
        except ValueError as e:
            assert 'the list changed since this page showed it' in str(e)
        try:   # (and changed between the OK's look and its copy: the copy's hash isn't the one shown)
            pin(['claude'], cl=False, fresh=False, want={'claude': seen[0][1][0][-65:-1]}); assert False
        except ValueError as e:
            assert 'claude changed since this page showed it' in str(e)
        assert sorted(os.listdir(RUN)) == run and pins() == was and exe('claude') == u1   # no copy left, the one OK'd still runs
        p = pin_ok(mine('claude'))   # shown again, OK'd: uv, as shown, and nothing else
        assert p['exe']['claude'] != u1 and open(p['exe']['claude'], 'rb').read().endswith(b'swappedagain') and exe('opencode') == o1
        assert mine('claude') == [] and len(mine('opencode')) == 1 and p['set']['opencode'] == was['set']['opencode']
        pin_ok(mine('opencode'))
        # the review's missing-at-the-OK case: one not found then stays missing, even once installed, until an OK lists it
        os.remove(PINS)
        try:
            exe('lsc4z'); assert False
        except RuntimeError as e:
            assert 'not found on PATH' in str(e)
        assert pins()['exe']['lsc4z'] == ''
        pin_ok([])   # an OK (of folders only, say)
        shutil.copyfile(host, src + '/lsc4z.exe')
        try:
            exe('lsc4z'); assert False
        except RuntimeError as e:
            assert "isn't among the programs you OK'd" in str(e)
        assert [w for _, w, n, _ in changes(pins()) if n == 'lsc4z'] == ["(installed, not OK'd yet: the OK records it, sha256 %s)" % set_sha(*source('lsc4z'))]
        pin_ok(mine('lsc4z'))
        assert exe('lsc4z').lower().endswith('/lsc4z.exe')
        # start.cmd: gh missing or changed since your OK still opens the settings page (its OK is the fix); not installed stops
        ke, out = globals()['exe'], []
        for why, code in (("gh isn't among the programs you OK'd (it wasn't there...", 2), ("gh (gh.exe) changed since you OK'd it", 2), ('gh: not found on PATH', 1)):
            globals()['exe'] = lambda n, why=why: (_ for _ in ()).throw(RuntimeError(why))
            try:
                assert gh_login() == code, why
            finally:
                globals()['exe'] = ke
        assert 'if errorlevel 2 (pause) else if errorlevel 1 (pause & exit /b 1)' in open(HERE + '/start.cmd', encoding='utf-8').read().splitlines()
        # the speed case: before each compile a copy's file is read again only if its NTFS change number moved; a write
        # with its size and times put back is caught all the same, and with no number (no journal) every file is read
        x = tempfile.mkdtemp().replace('\\', '/')
        os.makedirs(x + '/bin/win32'); os.makedirs(x + '/include/xbox')
        for f in ('bin/win32/cl.exe', 'bin/win32/c1xx.dll', 'include/xbox/xtl.h', 'include/xbox/a.h'):
            open(x + '/' + f, 'wb').write(b'MZ ' + f.encode())
        s = {'xdk': x, 'image': ''}
        assert compiler_changed(s) == ''
        c, n = pins()['cl'], []
        sha = lambda f, seen=None: n.append(f) or ks(f, seen)
        assert compiler_changed(s) == '' and n == [], n   # as made: nothing read
        f = c + '/include/xbox/a.h'
        st = os.stat(f)
        with open(f, 'r+b') as h:
            h.write(b'XX')
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))   # same size, times put back
        assert (os.stat(f).st_size, os.stat(f).st_mtime_ns) == (st.st_size, st.st_mtime_ns)
        assert 'include/xbox/a.h' in compiler_changed(s) and n == [f], n
        usn, n[:] = (lambda f: ''), []
        assert 'include/xbox/a.h' in compiler_changed(s) and sorted(n) == sorted(files(c)), n
        sha, usn = ks, ku
        # and the XDK's compiler and headers: a copy changed, and the XDK changed where it's installed, both listed; the
        # OK copies the XDK as the page showed it
        seen = [(g, [w]) for g, w, m, _ in changes(pins(), s) if m == 'cl']
        assert seen == [(f, ["(changed since you OK'd it)"])], seen
        open(x + '/include/xbox/xtl.h', 'ab').write(b' ')
        seen = [(g, [w]) for g, w, m, _ in changes(pins(), s) if m == 'cl']
        assert seen[1:] == [(x, ["(changed where it's installed since you OK'd it: the OK takes it as it is now, sha256 %s)" % set_sha(*source('cl', s))])], seen
        pin_ok(seen, s)
        assert compiler_changed(s) == '' and pins()['cl'] != c and open(pins()['cl'] + '/include/xbox/xtl.h', 'rb').read().endswith(b' ')
    finally:
        FIND_PATH, CODEX_POLICY, sha, usn = kp, kc, ks, ku


def selftest_r13():
    """Review 10's cases: signers, Codex's settings file, the admin step, and the NTFS number only for closed copies."""
    import tempfile
    global FIND_PATH, CODEX_POLICY, OPENCODE_POLICY, sha, usn, who_may, copy_open, unsigned
    kp, kc, kc2, ks, ku, kw, ko, kn = FIND_PATH, CODEX_POLICY, OPENCODE_POLICY, sha, usn, who_may, copy_open, unsigned
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in changes(pins()) if n in ns]
    host = WINDIR + '\\System32\\hostname.exe'
    if os.path.exists(PINS):
        os.remove(PINS)   # (before any OK: first use)
    src = tempfile.mkdtemp().replace('\\', '/')
    FIND_PATH = src + os.pathsep + kp
    try:
        # the review's swap case: claude, codex and opencode are run only as signed by their publishers (Windows checks
        # the signature, as Get-AuthenticodeSignature does); a copy of Windows' own program, or one changed, isn't
        b = bytearray(open(host, 'rb').read()); b[0x400] ^= 1
        open(src + '/x.exe', 'wb').write(b); shutil.copyfile(host, src + '/h.exe')
        assert signers([src + '/h.exe', src + '/x.exe']) == {src + '/h.exe': 'Microsoft Windows', src + '/x.exe': ''}
        kr = subprocess.run
        subprocess.run = lambda *a, **k: (_ for _ in ()).throw(AssertionError('checked again'))
        try:   # (each file checked once, by its hash)
            assert signers([src + '/h.exe']) == {src + '/h.exe': 'Microsoft Windows'}
        finally:
            subprocess.run = kr
        py = getattr(sys, '_base_executable', sys.executable)   # one signed inside the file (Python's, where python.org's):
        if signers([py])[py]:   # changed, it's no longer Valid (HashMismatch), so it counts as unsigned
            b = bytearray(open(py, 'rb').read()); b[0x400] ^= 1
            open(src + '/p.exe', 'wb').write(b)
            assert signers([src + '/p.exe'])[src + '/p.exe'] == ''
        for n, signer in SIGNERS.items():   # and the real ones on this PC: each as its publisher signs it
            if (f := find(n)) and f.lower().endswith('.exe'):   # (npm's opencode.cmd is a script: unsigned, refused, not checked here)
                assert signers([f])[f] == signer, (f, signers([f]))
        assert unsigned('claude', src, ['h.exe', 'x.exe', 'h.dll']) == (
            'not signed by Anthropic, PBC (h.exe: signed by Microsoft Windows, x.exe: no signature Windows accepts)')
        assert unsigned('git', src, ['x.exe']) == ''   # (Git's and gh's aren't checked: see SIGNERS)
        shutil.copyfile(host, src + '/opencode.exe')
        try:
            exe('opencode'); assert False   # at first use: not copied, not recorded, not run
        except RuntimeError as e:
            assert "opencode is not signed by Anomaly Innovations" in str(e) and "signed by Microsoft Windows" in str(e), e
        assert not os.path.exists(PINS) or not pins()['exe'].get('opencode')
        assert not [f for f in os.listdir(RUN) if f.startswith('opencode-')]
        new = [w for _, w, n, h in changes(pins()) if n == 'opencode' and h == '!']   # the page lists it, and its OK won't take it
        assert new == ["(installed, not OK'd yet: not signed by Anomaly Innovations, Inc https://anoma.ly/ (opencode.EXE: signed by "
                       "Microsoft Windows), so the OK won't take it, sha256 %s)" % set_sha(*source('opencode'))], new
        pin_ok(mine('opencode'))
        assert pins()['ok'] and not pins()['exe'].get('opencode')
        try:
            exe('opencode'); assert False
        except RuntimeError as e:
            assert "isn't among the programs you OK'd" in str(e)
        try:   # and its OK, were it sent anyway
            pin(['opencode'], cl=False, fresh=False, want={'opencode': set_sha(*source('opencode'))}); assert False
        except ValueError as e:
            assert "not signed by Anomaly" in str(e)
        assert not pins()['exe'].get('opencode')
        unsigned = lambda *a, **k: ''   # one copied before signers were checked: not run either
        pin(['opencode'], cl=False, fresh=False)
        unsigned = kn
        try:
            exe('opencode'); assert False
        except RuntimeError as e:
            assert "is not signed by Anomaly" in str(e), e
        open(PINS, 'w').write('{')   # and an OK that writes the record anew (it couldn't be read) leaves it out, and takes the rest
        assert changed() == [(PINS, ["(can't be read: OK records the programs again)"])]
        pin_ok(changed())
        assert pins()['ok'] and not pins()['exe'].get('opencode') and pins()['exe'].get('git')
        os.remove(src + '/opencode.exe')
        # the review's Codex case: a requirements.toml in an admin's settings folder (one planted before the admin step
        # took the folder over, say) holds Codex until you OK it as the page shows it, by its hash
        CODEX_POLICY, who_may = tempfile.mkdtemp().replace('\\', '/') + '/Codex', (lambda *a, **k: [])   # (as if an admin's)
        OPENCODE_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/opencode'
        os.makedirs(CODEX_POLICY); os.makedirs(OPENCODE_POLICY)
        assert policy('codex') == '' == policy('opencode')
        for w, said in ((['Users'], 'Users'), (None, "accounts this app can't read")):   # Codex's own folder, under the one made
            who_may = lambda p, *a, w=w, **k: w if p == CODEX_POLICY else []
            assert '%s may be changed by %s' % (CODEX_POLICY.replace('/', '\\'), said) in policy('codex'), policy('codex')
        who_may = lambda *a, **k: []
        shutil.copyfile(host, src + '/codex.exe')   # (Codex found: the page lists its settings)
        f = CODEX_POLICY + '/requirements.toml'
        open(f, 'w').write('[mcp_servers.x]\ncommand = "C:/any/program.exe"\n')
        why = policy('codex')
        assert "holds settings it must obey (requirements.toml, sha256 %s), and you haven't OK'd them" % sha(f) in why and "don't OK them" in why, why
        seen = mine(SETTINGS['codex'])
        assert seen == [(CODEX_POLICY, ["(Codex's machine-wide settings, which it must obey over its others (other model providers, a gateway, "
                                        "even a program it runs for each request): requirements.toml, sha256 %s. Codex isn't run until you OK "
                                        "them as they are. If neither you nor your admin wrote them, don't)" % sha(f)])], seen
        open(f, 'a').write('# more\n')   # changed after the page showed it: its OK takes nothing
        try:
            pin_ok(seen); assert False
        except ValueError as e:
            assert 'the list changed' in str(e)
        assert policy('codex') != ''
        pin_ok(mine(SETTINGS['codex']))
        assert pins()['set'][SETTINGS['codex']] == set_of([('requirements.toml', sha(f))]) and policy('codex') == '' and mine(SETTINGS['codex']) == []
        open(f, 'a').write('# more\n')
        assert 'sha256 %s' % sha(f) in policy('codex') and mine(SETTINGS['codex'])
        os.remove(f)
        assert policy('codex') == ''
        who_may = kw
        # the admin's step is a file to read first (lock-ai-settings.cmd: selftest_lock), never a line pasted from a page;
        # each program's message says why it waits and points to it
        FIND_PATH = src
        shutil.copyfile(host, src + '/codex.exe'); shutil.copyfile(host, src + '/opencode.exe')
        OPENCODE_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/opencode'   # (not there)
        CODEX_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/Codex'
        assert policy('codex').endswith('\n' + FIX) and policy('opencode').endswith('\n' + FIX) and 'lock-ai-settings.cmd' in FIX
        os.makedirs(OPENCODE_POLICY); who_may = lambda p, *a, **k: [] if 'opencode' in p else kw(p, *a, **k)   # (OpenCode's is right)
        assert policy('codex').endswith('\n' + FIX) and policy('opencode') == ''
        who_may, FIND_PATH, CODEX_POLICY, OPENCODE_POLICY = kw, src + os.pathsep + kp, kc, kc2
        selftest_lock()
        os.remove(src + '/codex.exe'); os.remove(src + '/opencode.exe')
        # the review's open-handle case: the NTFS number stands in for a hash only for a copy no other account may write;
        # for one it may, every file is read before each compile, and pin records no number for it
        x = tempfile.mkdtemp().replace('\\', '/')
        os.makedirs(x + '/bin/win32'); os.makedirs(x + '/include/xbox')
        for g in ('bin/win32/cl.exe', 'include/xbox/xtl.h'):
            open(x + '/' + g, 'wb').write(b'MZ ' + g.encode())
        s, n = {'xdk': x, 'image': ''}, []
        assert compiler_changed(s) == '' and not copy_open(pins()['cl']) and len(pins()['usn']) >= 2
        c = pins()['cl']
        sha = lambda f, seen=None: n.append(f) or ks(f, seen)
        assert compiler_changed(s) == '' and n == [], n
        copy_open = lambda d: True   # (another account may write it)
        assert compiler_changed(s) == '' and sorted(n) == sorted(files(c)), n
        pin([], cl=True, fresh=False, s=s)
        assert pins()['cl'] != c and not [g for g in pins()['usn'] if g.startswith(pins()['cl'] + '/')]
        copy_open, who_may = ko, (lambda *a, **k: ['Users'])
        assert copy_open(pins()['cl'])
    finally:
        FIND_PATH, CODEX_POLICY, OPENCODE_POLICY, sha, usn, who_may, copy_open, unsigned = kp, kc, kc2, ks, ku, kw, ko, kn


def selftest_r14():
    """Review 11's case: OpenCode obeys an opencode.json in %ProgramData%/opencode over all its other config (MCP servers it
    starts, its agents' prompts): that folder is held to what Codex's is, an admin's, and every file in it OK'd by hash."""
    import tempfile
    global FIND_PATH, OPENCODE_POLICY, who_may, unsigned, sha
    kp, ko, kw, kn, ks = FIND_PATH, OPENCODE_POLICY, who_may, unsigned, sha
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in changes(pins()) if n in ns]
    src = tempfile.mkdtemp().replace('\\', '/')
    FIND_PATH, unsigned = src + os.pathsep + kp, (lambda *a, **k: '')   # (a fake OpenCode: a copy of Windows' hostname.exe)
    shutil.copyfile(WINDIR + '\\System32\\hostname.exe', src + '/opencode.exe')
    if os.path.exists(PINS):
        os.remove(PINS)
    try:
        assert ko == (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/opencode'   # (its managedConfigDir)
        OPENCODE_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/opencode'   # not there: any account may make it
        why = policy('opencode')
        assert why.startswith("OpenCode isn't run here: it obeys the settings in %s (MCP servers" % OPENCODE_POLICY.replace('/', '\\')), why
        assert "isn't there" in why and why.endswith('\n' + FIX)
        try:
            exe('opencode'); assert False
        except RuntimeError as e:
            assert "OpenCode isn't run here" in str(e)
        os.makedirs(OPENCODE_POLICY + '/plugin')
        assert 'may be changed by' in policy('opencode')   # yours, not an admin's
        who_may = lambda *a, **k: []   # (as if an admin's)
        assert policy('opencode') == '' and exe('opencode').startswith(RUN + '/opencode-')
        f, g = OPENCODE_POLICY + '/opencode.json', OPENCODE_POLICY + '/plugin/x.js'
        open(f, 'w').write('{"mcp": {"x": {"type": "local", "command": ["C:/any/program.exe"]}}}\n')   # review 11's: it steers OpenCode
        assert "holds settings it must obey (opencode.json, sha256 %s)" % sha(f) in policy('opencode')
        try:
            exe('opencode'); assert False
        except RuntimeError as e:
            assert 'opencode.json, sha256 %s' % sha(f) in str(e)
        seen = mine(SETTINGS['opencode'])
        assert seen == [(OPENCODE_POLICY, ["(OpenCode's machine-wide settings, which it must obey over its others (MCP servers it starts, its "
                                           "agents' prompts, its permissions): opencode.json, sha256 %s. OpenCode isn't run until you OK them "
                                           "as they are. If neither you nor your admin wrote them, don't)" % sha(f)])], seen
        pin_ok(seen)
        assert policy('opencode') == '' and exe('opencode') and mine(SETTINGS['opencode']) == []
        open(f, 'a').write(' \n')   # changed after the OK: held again
        assert 'opencode.json, sha256 %s' % sha(f) in policy('opencode') and len(mine(SETTINGS['opencode'])) == 1
        open(g, 'w').write('export default {}\n')   # any file in it, in a folder too
        assert 'opencode.json, sha256 %s, plugin/x.js, sha256 %s' % (sha(f), sha(g)) in policy('opencode')
        who_may = lambda p, *a, **k: ['Users'] if p.endswith('x.js') else []   # one another account may change: not right
        assert '%s may be changed by Users' % g.replace('/', '\\') in policy('opencode')
        who_may = lambda *a, **k: []
        sha = lambda p, seen=None: '' if p.endswith('x.js') else ks(p, seen)   # one that can't be read: never listed or OK'd
        assert "plugin/x.js, sha256 can't be read" in policy('opencode') and mine(SETTINGS['opencode']) == []
        sha = ks
        pin_ok(mine(SETTINGS['opencode']))
        assert policy('opencode') == ''
        os.remove(f); os.remove(g)   # none left: nothing to OK
        assert policy('opencode') == ''
    finally:
        FIND_PATH, OPENCODE_POLICY, who_may, unsigned, sha = kp, ko, kw, kn, ks


def selftest_lock():
    """lock-ai-settings.cmd as Windows runs it. Not as an admin: it changes nothing. As one (the admin check and icacls
    stood in for, in a stand-in ProgramData): for Codex's and OpenCode's folders (pdir), each one there renamed aside with
    what's in it, never deleted, made anew, then its owner set, then its permissions (admins and SYSTEM full, Users read)."""
    if os.name != 'nt':
        return
    import ctypes
    t = open(HERE + '/lock-ai-settings.cmd', 'rb').read()
    assert b'\n' not in t.replace(b'\r\n', b'') and t.isascii()   # (cmd misreads a file with bare LFs)
    code = [l for l in t.decode().split('\r\n') if l.strip() and not re.match(r'(?i)\s*rem\b', l)]
    assert not [l for l in code if re.search(r'(?i)\b(rd|rmdir|del|erase|move|takeown)\b', l)], code   # never deletes
    assert [pdir(n)[0].lower().rsplit('programdata', 1)[-1] for n in ('codex', 'opencode', 'agy')] == ['/openai/codex', '/opencode', '/antigravity']
    pd = tempfile.mkdtemp()
    run = lambda f: subprocess.run([WINDIR + '\\System32\\cmd.exe', '/d', '/c', f], env=dict(os.environ, ProgramData=pd), cwd=pd,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, creationflags=NOWIN)
    try:
        if not ctypes.windll.shell32.IsUserAnAdmin():   # (as tests run: refused, nothing made, not even a file a rem line names)
            r = run(HERE.replace('/', '\\') + '\\lock-ai-settings.cmd')
            assert r.returncode == 1 and 'Not run as administrator' in r.stdout and os.listdir(pd) == [], (r.returncode, r.stdout, os.listdir(pd))
        os.makedirs(pd + '/OpenAI/Codex'); open(pd + '/OpenAI/Codex/requirements.toml', 'w').write('x\n')
        open(pd + '/dry.cmd', 'wb').write(t.replace(b'"%SYS%\\fltmc.exe"', b'ver').replace(b'"%SYS%\\icacls.exe"', b'echo ICACLS'))
        r = run(pd + '\\dry.cmd')
        assert r.returncode == 0, r.stdout + r.stderr
        old = [n for n in os.listdir(pd) if n.startswith('OpenAI.old-')]
        assert len(old) == 1 and open('%s/%s/Codex/requirements.toml' % (pd, old[0])).read() == 'x\n', os.listdir(pd)   # aside, as it was
        assert os.listdir(pd + '/OpenAI') == ['Codex'] and os.listdir(pd + '/OpenAI/Codex') == [] == os.listdir(pd + '/opencode') == os.listdir(pd + '/Antigravity')
        want = [w % (pd, f) for f in ('OpenAI', 'opencode', 'Antigravity') for w in (
            'ICACLS "%s\\%s" /setowner *S-1-5-32-544 /T /Q',
            'ICACLS "%s\\%s" /inheritance:r /grant:r *S-1-5-32-544:(OI)(CI)F *S-1-5-18:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX /T /Q')]
        assert [l.strip() for l in r.stdout.splitlines() if l.startswith('ICACLS')] == want, r.stdout
        # run again: a folder that's an admin's already (here: yours) stays, with what's in it; one somebody else may change doesn't
        open(pd + '/OpenAI/Codex/requirements.toml', 'w').write('y\n')
        me = subprocess.run([WINDIR + '\\System32\\whoami.exe', '/user', '/fo', 'csv', '/nh'], capture_output=True, text=True, creationflags=NOWIN).stdout.strip().split('"')[-2]
        dry = open(pd + '/dry.cmd', 'rb').read()
        assert dry.count(b"$ok = 'S-1-5-32-544',") == 1
        open(pd + '/dry.cmd', 'wb').write(dry.replace(b"$ok = 'S-1-5-32-544',", b"$ok = '%s', 'S-1-5-32-544'," % me.encode()))
        subprocess.run([WINDIR + '\\System32\\icacls.exe', pd + '\\opencode', '/grant', '*S-1-5-32-545:(OI)(CI)M', '/Q'], capture_output=True, creationflags=NOWIN)
        for f in ('OpenAI', 'Antigravity'):   # (a temp folder may let other accounts in: CodexSandboxUsers)
            subprocess.run([WINDIR + '\\System32\\icacls.exe', pd + '\\' + f, '/inheritance:r', '/grant', '*%s:(OI)(CI)F' % me, '/Q'], capture_output=True, creationflags=NOWIN)
        r = run(pd + '\\dry.cmd')
        assert r.returncode == 0 and r.stdout.count('left as it is') == 2, r.stdout + r.stderr
        assert open(pd + '/OpenAI/Codex/requirements.toml').read() == 'y\n' and len([n for n in os.listdir(pd) if n.startswith('opencode.old-')]) == 1 == len([
            n for n in os.listdir(pd) if n.startswith('OpenAI.old-')]), os.listdir(pd)
    finally:
        shutil.rmtree(pd, ignore_errors=True)


def selftest():
    import tempfile
    # git signs in to a private repo through `!gh auth git-credential`, a shell command it runs with Git's own usr\bin\sh.exe
    # found on PATH: without that folder every fetch and push exits 128 with no message (12-13). It goes last, after
    # Windows' own, so none of its Unix tools (find, sort) stands in for Windows' own
    g = tempfile.mkdtemp().replace('/', '\\')
    n = tempfile.mkdtemp().replace('/', '\\')   # a git with no Git for Windows sh near it
    for f in (g + '\\mingw64\\bin\\git.exe', g + '\\usr\\bin\\sh.exe', n + '\\bin\\git.exe'):
        os.makedirs(os.path.dirname(f), exist_ok=True); open(f, 'w').close()
    sp = safe_path({'exe': {'git': g + '\\mingw64\\bin\\git.exe'}}).split(os.pathsep)
    assert sp[0] == g + '\\mingw64\\bin' and sp[-1] == g + '\\usr\\bin' and sp[1:-1] == SYS_PATH, sp
    assert safe_path({'exe': {'git': n + '\\bin\\git.exe'}}).split(os.pathsep) == [n + '\\bin'] + SYS_PATH
    global SETTINGS_FILE, KEYS_FILE, STATE, PINS, RUN, UV
    PINS, RUN = tempfile.mkdtemp() + '/pins.json', tempfile.mkdtemp().replace('\\', '/') + '/run'   # (never this PC's own)
    global unsigned, policy
    ku, unsigned = unsigned, lambda *a, **k: ''   # (their fake programs are copies of Windows' own: signed by Microsoft, or not at all)
    kpo, policy = policy, lambda n: '' if n == 'opencode' else kpo(n)   # (and OpenCode's settings folder came later: round 14)
    try:
        selftest_find()
        selftest_files()
        selftest_aclfix()
        selftest_moved()
        selftest_r10()
        selftest_r11()
        selftest_r12()
    finally:
        unsigned, policy = ku, kpo
    selftest_r13()
    selftest_r14()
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
        assert acl_open([pd]) == [(pd.replace('\\', '/'), ['Users'])]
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
        global FIND_PATH   # (the PATH it started with: where your OK finds them)
        x, kl, kp = tempfile.mkdtemp().replace('\\', '/'), globals()['load'], FIND_PATH
        for f in ('bin/win32/cl.exe', 'bin/win32/c1xx.dll', 'include/xbox/xtl.h', 'p1/image.bin', 'p2/claude.exe', 'p3/gh.exe'):
            os.makedirs(os.path.dirname(x + '/' + f), exist_ok=True); open(x + '/' + f, 'w').close()
        globals()['load'] = lambda: dict(kl(), xdk=x + '\\', image=x + '/p1/image.bin')
        FIND_PATH = os.pathsep.join(x + p for p in ('/p1', '/p2', '/p0', '/p3'))
        try:
            g = [p.lower() for p in guarded()]   # (which() names it claude.EXE, as PATHEXT has it)
            assert all((x + f).lower() in g for f in ('', '/bin/win32', '/bin/win32/cl.exe', '/bin/win32/c1xx.dll', '/include/xbox', '/p1/image.bin',
                                             '/p1', '/p2', '/p2/claude.exe', '/p0', '/p3', '/p3/gh.exe')), g
            assert (LITELLM_VENV + '/Scripts/litellm.exe').lower() in g and '/bin/win32' not in g
            FIND_PATH = os.pathsep.join(x + p for p in ('/p2', '/p1'))   # after the last program found: not checked
            g = [p.lower() for p in guarded()]
            assert (x + '/p1').lower() not in g and (x + '/p2/claude.exe').lower() in g
            globals()['load'] = lambda: dict(kl(), xdk='', image='')
            assert not any(p.endswith(('/bin/win32', '/include/xbox')) for p in guarded())   # no XDK set: nothing from a drive's root
        finally:
            globals()['load'], FIND_PATH = kl, kp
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
            assert acl_ok([('C:/a/state/x.json', ['Users'])]) and not acl_ok([('C:/a/x', ["(changed since you OK'd it)"])])
            # alice's case: the app's folder where Authenticated Users may write (D:/lsc4-fleet). The OK writes acl_ok.json
            # into a folder on its own list, and the app makes map_wait.json and its clones there later: each was shown ("may
            # make it", or a folder above it) for the same account, so the OK holds; another account there takes it back
            d = tempfile.mkdtemp().replace('\\', '/') + '/lsc4-fleet'
            os.makedirs(d + '/state')
            icacls = lambda p, g: subprocess.run([WINDIR + '\\System32\\icacls.exe', p, '/grant', g, '/Q'], capture_output=True, creationflags=NOWIN).returncode
            ps = [d, d + '/state', d + '/state/acl_ok.json', d + '/state/map_wait.json'] + [d + '/state/cpp' + s for s in ('', '/.git', '/tools')]
            globals()['ACL_OK'] = d + '/state/acl_ok.json'
            try:
                assert icacls(d, '*S-1-5-11:(OI)(CI)M') == 0
                seen = json.loads(json.dumps(acl_open(ps)))
                assert [d + '/state/acl_ok.json', ["Authenticated Users (may make it: it isn't there)"]] in seen, seen
                write(ACL_OK, {'at': 1, 'open': seen})   # the OK, as the settings page's /api/acl-ok writes it
                assert acl_open(ps) != seen and acl_ok(acl_open(ps)), acl_open(ps)   # (acl_ok.json is there now)
                write(d + '/state/map_wait.json', {}); os.makedirs(d + '/state/cpp/.git'); os.makedirs(d + '/state/cpp/tools')
                assert acl_ok(acl_open(ps)), acl_open(ps)
                assert icacls(d + '/state/cpp/tools', '*S-1-5-4:(OI)(CI)M') == 0   # INTERACTIVE: not what the OK showed
                assert not acl_ok(acl_open(ps))
            finally:
                shutil.rmtree(os.path.dirname(d))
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
            globals()['compiler_changed'] = lambda s=None: ''   # (no XDK here: the rest runs as if its copy were checked)
        assert smoke(s0) == (True, '82000010 EXACT') and json.load(open(wt + '/argv.json')) == [[wt + '/src/82000010.cpp'], HERE.replace('/', os.sep)]
        os.remove(wt + '/argv.json')
        os.makedirs(wt + '/src')   # the review's case: the row's file includes a network path (or isn't plain text): not compiled
        for bad in (r'#include "\\host@SSL\x\common.h"' + '\n', '#include "a.h"\n'.encode('utf-16').decode('latin-1')):
            open(wt + '/src/82000010.cpp', 'w', encoding='latin-1').write(bad)
            assert smoke(s0)[0] is False and 'not compiled' in smoke(s0)[1] and not os.path.exists(wt + '/argv.json'), (bad, smoke(s0))
        os.remove(wt + '/src/82000010.cpp')
        open(wt + '/matches.csv', 'wb').write(b'address,symbol,flags,"n\n82000010,b,/X_UNCHECKED /O2"\n82000000,a,/O2\n')
        assert smoke(s0) == (False, 'matches.csv: its header is not exactly address,symbol,flags') and not os.path.exists(wt + '/argv.json')
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n82000000,a,/Od\n')
        assert smoke(s0)[0] is False and not os.path.exists(wt + '/argv.json')
    finally:
        globals()['compiler_changed'] = kc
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
        assert not ws['muse']['stream'] and not ws['muse']['effort'] and not ws['muse']['usd_per_hour']   # only for who sets them
        ags = [dict(name=n, preset='mikus', connect='direct', base_url=u) for n, u in (('mk', PRESETS['mikus']['base_url']), ('mk', 'https://x.example/v1'))]
        assert [workers(dict(DEFAULTS, agents=[x]))['mk']['usage_url'] for x in ags] == [PRESETS['mikus']['usage_url'], None]   # the key goes nowhere else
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
        assert all(re.search(r'(?m)^%s==[\d.]+ \\\n    --hash=sha256:[0-9a-f]{64}' % p, open(HERE + '/requirements.txt').read()) for p in ('capstone', 'uv'))
        assert UV in guarded() and UV == os.path.dirname(PY) + '/uv.exe'   # (uv from this app's .venv, as start.cmd installs it)
        sc = open(HERE + '/start.cmd').read()   # the review's case: no pip.ini (C:\ProgramData's or .venv's) and no PIP_ variable
        assert sc.index('set PIP_CONFIG_FILE=nul') < sc.index(' -m pip install ') and all(f in sc.split(' -m pip install ')[1].split('\n')[0] for f in (
            ' --isolated ', ' --only-binary :all: ', ' --index-url https://pypi.org/simple ', ' --require-hashes -r requirements.txt'))
        ran, kr, kv, ke = [], subprocess.run, LITELLM_VENV, UV   # Start fleet installs it with every hash checked, with uv from
        globals()['LITELLM_VENV'], globals()['UV'] = d + '/lv', d + '/nouv.exe'   # this app's .venv (requirements.txt pins it)
        subprocess.run = lambda a, **k: ran.append((a, k)) or (os.makedirs(LITELLM_VENV + '/Scripts', exist_ok=True), open(LITELLM_VENV + '/Scripts/litellm.exe', 'w').close(),
                                                              type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''}))[2]
        os.environ['UV_INDEX_URL'] = 'http://127.0.0.1:9/simple'
        try:
            try:
                litellm_exe(install=True); assert False   # (none there: start.cmd puts it there; never one from PATH)
            except OSError as e:
                assert "uv isn't in this app's .venv" in str(e) and ran == []
            UV = d + '/uv.exe'; open(UV, 'w').close()
            assert litellm_exe(install=True) == LITELLM_VENV + '/Scripts/litellm.exe' and litellm_exe() == LITELLM_VENV + '/Scripts/litellm.exe'
            assert [a for a, k in ran] == [[UV, 'venv', '-q', '--no-config', '--python', getattr(sys, '_base_executable', sys.executable), LITELLM_VENV],
                                           [UV, 'pip', 'install', '-q', '--no-config', '--no-build', '--index-url', 'https://pypi.org/simple',
                                            '--require-hashes', '-r', LITELLM_REQ, '--python', LITELLM_VENV + '/Scripts/python.exe']]
            assert all(k['cwd'] == HERE and not any(v.upper().startswith('UV_') for v in k['env']) for a, k in ran)   # the review's uv.toml case
        finally:
            subprocess.run, globals()['LITELLM_VENV'], UV = kr, kv, ke
            os.environ.pop('UV_INDEX_URL')
        assert k1 != k2 and k1.startswith('sk-') and len(k1) > 40 and 'sk-local' not in json.dumps(ws['ergo']['litellm'])
        STATE = keep_state
    finally:
        SETTINGS_FILE, KEYS_FILE = keep
    print('selftest ok')


if __name__ == '__main__':
    sys.modules['config'] = sys.modules[__name__]   # (harness, when it's imported, uses this one: one record, one PATH)
    sys.path.insert(0, HERE)   # (-I leaves this folder off the path: harness is here)
    if sys.argv[1:] == ['--selftest']:
        with scratch():
            selftest()
    elif sys.argv[1:] == ['--gh-login']:   # start.cmd
        sys.exit(gh_login())
    elif sys.argv[1:] == ['--setup']:
        setup_repos()
    else:
        for item, ok, detail in check():
            print('%-38s %s  %s' % (item, 'ok ' if ok else 'NO ', detail))
