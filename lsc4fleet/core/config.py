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

# the app's folder (this file is in lsc4fleet/core/)
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))).replace('\\', '/')
STATE = HERE + '/state'
SETTINGS_FILE, KEYS_FILE = HERE + '/settings.json', HERE + '/keys.json'
CPP_CLONE, RUST_CLONE = STATE + '/cpp', STATE + '/rust'   # the fleet's own C++ clone, and a sparse clone of the Rust repo for nextbatch
PY = sys.executable.replace('\\', '/')
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
RAMP = 5   # minutes a fleet takes after it starts to reach its full rows at once, unless the agent's `ramp` says otherwise
LITELLM_PORT = 4100   # the first LiteLLM proxy; one port per proxied worker after it

DEFAULTS = {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp', 'rust_repo': 'LSC4Team/large-steal-car-4',
            'xdk': '', 'image': os.environ.get('GTA4_IMAGE', '').replace('\\', '/'), 'portal_port': 8787, 'max_prs': 3,
            'files': '',   # the one downloads folder Find files looks in for the XDK and the game image (game_files)
            'sandbox': '', 'sandbox_volume': 'xdk-work', 'sandbox_warm': 0,   # compile inside Docker: docs/DOCKER.md
            'stack_cpu': 'auto',   # the share of this PC's cores a deep search uses (stack_search.CPU)
            'agents': [], 'report_to_map': False, 'held_popups': False,   # report_to_map: report.py sends your board to the map's sign-in mailbox
            'usage_cutoffs': {},   # remaining % at which subscription CLIs stop (cli_limits.WINDOWS)
            'browser': '',   # where start.cmd's window opens a page (browsers.NAMES); '': the default browser
            'moonshot_trials': [],   # additional split trial for named Moonshot agents
            'moonshot_agents': [],   # opt in by agent name, only on the moonshot branch
            'update_channel': 'stable',   # Settings > Update follows: stable (the latest release) or beta (main) or moonshot
            'map_url': 'https://pvcpc-org.github.io/lsc4-lb-5280d8db0d/'}   # the map whose Fleet tab shows that board (start.cmd opens it)
# (on for a new install, see load(); an older settings.json without it keeps it off)
# The project's repos before they moved to LSC4Team. GitHub forwards most calls, but not its search, so with the old name
# `gh pr list --author` finds none of your PRs: the PR limit and the conflict merge saw none. load() reads them as the new.
MOVED = {'supersloppers/large-steal-car-4-cpp': DEFAULTS['cpp_repo'], 'supersloppers/large-steal-car-4': DEFAULTS['rust_repo']}

# What the settings page offers. connect: direct (OpenAI-format chat completions, key sent to base_url), litellm (a local
# LiteLLM proxy translates; for providers that don't speak that format), claude-cli / codex-cli (your subscription),
# opencode-cli (OpenCode's free models, through the OpenCode app), agy-cli (your Google AI subscription).
# The first matching model name fragment wins. The last entry covers custom IDs and the CLI's own default.
# These are initial selections, never limits on which bands a user may choose.
_SMALL = ['1-32', '33-64', '65-128', '129-192', '193-256', '257-512']
_MEDIUM = ['513-1024']
_LARGE = ['1025-2048']
_LARGEST = ['2049-4096', '4097+']
PRESETS = {
    'muse': dict(label='Meta Muse', connect='direct', base_url='https://api.meta.ai/v1', api_model='muse-ember-1.1', logo='meta.svg'),
    'deepseek': dict(label='DeepSeek', connect='direct', base_url='https://api.deepseek.com/v1', api_model='deepseek-chat'),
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
    'claude-cli': dict(label='Claude CLI', connect='claude-cli', api_model='claude-opus-5-5', nokey=True, logo='claude-code.svg',
                       models=[('claude-haiku-5-5', 'Haiku 5.5'), ('claude-sonnet-5-5', 'Sonnet 5.5'),
                               ('claude-opus-5-5', 'Opus 5.5'), ('claude-fable-5-2', 'Fable 5.2')],
                       size_defaults=[('haiku', _SMALL), ('sonnet', _MEDIUM), ('opus', _LARGE), ('fable', _LARGEST), ('', _MEDIUM)]),
    'codex-cli': dict(label='Codex CLI', connect='codex-cli', api_model='', nokey=True, logo='openai.svg',
                      models=[('gpt-' + v, 'GPT-' + v.replace('-', ' ').title()) for v in (
                          '6.3-astra', '6.2-astra', '6.2-sol', '6.1-terra', '6.1-sol', '6-astra', '6-sol', '6-luna', '5.6-luna')],
                      size_defaults=[('luna', _SMALL), ('terra', _SMALL), ('sol', _MEDIUM), ('6-astra', _LARGE),
                                     ('6.2-astra', _LARGE), ('astra', _LARGEST), ('', _MEDIUM)]),
    'agy-cli': dict(label='Antigravity CLI', connect='agy-cli', api_model='gemini-4-neon-high', nokey=True, logo='antigravity.svg',
                    models=[('gemini-4-neon-high', 'Gemini 4 Neon High')],
                    size_defaults=[('lite', _SMALL), ('low', _SMALL), ('flash', _SMALL), ('high', _LARGEST),
                                   ('pro', _LARGE), ('neon', _LARGE), ('', _MEDIUM)]),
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
    except (OSError, ValueError):   # (none, or a file that isn't a pass: as none)
        return ''


def portal_pass(port):
    """The pass a portal start uses: the one already in token_file(), so open tabs and bookmarks keep working over a
    restart (PVCPC's #29), else a new one. shortcut: it never rotates by itself; delete token_file(port) for a new
    one."""
    t = portal_token(port)
    return t if len(t) >= 40 else new_token(port)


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
    roots = [home, tempfile.gettempdir(), HERE, runner.xdk(s), os.path.dirname(s.get('image') or '')]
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
        r = subprocess.run([pinning.exe('gh'), 'api', 'user', '-q', '.login'], capture_output=True, text=True, creationflags=NOWIN)
        if r.returncode or not r.stdout.strip():
            raise RuntimeError('gh is not signed in: run  gh auth login')
        ME.append(r.stdout.strip())
    return ME[0]


def held(p, me):
    """The newest comment on an open PR from someone else since its last commit, or None: the checker's hold or a
    reviewer's question. The Agents page shows it in full; the fleet tries the rows it names again
    (pull_requests.fix_hold)."""
    since = max((c.get('committedDate') or '' for c in p.get('commits') or []), default='')
    later = [c for c in p.get('comments') or []
             if (c.get('author') or {}).get('login') != me and c['createdAt'] > since]
    if not later:
        return None
    c = later[-1]
    return {'text': c['body'].strip()[:3000], 'url': c.get('url') or p.get('url')}


PUSH = {}


def can_push(repo):
    """Whether your gh account may push branches to repo (Triage may not: the fleet then pushes to your fork). Asked once."""
    if repo not in PUSH:
        r = subprocess.run([pinning.exe('gh'), 'api', 'repos/' + repo, '--jq', '.permissions.push'], capture_output=True, text=True, creationflags=NOWIN)
        if r.returncode:
            raise RuntimeError('gh api repos/%s: %s' % (repo, (r.stderr or r.stdout).strip()[-200:]))
        PUSH[repo] = r.stdout.strip() == 'true'
    return PUSH[repo]


COMBINED_BETA_PROFILE = 'combined-beta'
FRONTIER_PROFILES = ('frontier', 'frontier-rust', COMBINED_BETA_PROFILE)
RUST_PROFILES = ('standard-rust', 'frontier-rust')
HARNESS_PROFILES = ('auto', 'standard', 'frontier', *RUST_PROFILES, COMBINED_BETA_PROFILE)


def combined_beta(profile):
    """The explicit beta profile needs no flag; the old flag remains a Frontier-only override."""
    return profile == COMBINED_BETA_PROFILE or (
        profile in FRONTIER_PROFILES and os.environ.get('LSC4_COMBINED_BETA') == '1')


def harness_profile(agent):
    """The profile the agent chose. With none, or the older `auto`, Standard for every model: the alpha profiles
    (the Frontier and combined beta ids) cost more, so only an explicit choice selects one."""
    choice = agent.get('harness_profile')
    return choice if choice in HARNESS_PROFILES and choice != 'auto' else 'standard'


def usage_url(agent):
    """Keep existing spend limits working only at the original provider address."""
    if agent.get('connect') != 'direct':
        return None
    base = agent.get('base_url', '').rstrip('/')
    if agent.get('preset') == 'mikus' and base == 'https://llm.cappu.ch/v1':
        return 'https://llm.cappu.ch/api/usage'
    preset = PRESETS.get(agent.get('preset'), {})
    return preset.get('usage_url') if base == preset.get('base_url') else None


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
                     harness_profile=harness_profile(a), litellm_model=a.get('litellm_model', ''),
                     runs=int(a.get('runs') or 0), early_stop=int(a.get('early_stop') or 0), local_tries=int(a.get('local_tries', 0)),
                     cpu_preflight=a.get('cpu_preflight', True) is True,
                     stack_search=a.get('stack_search', ''),   # stack_search.level: '' its default
                     cli_session=a.get('cli_session') is True,   # claude_sessions.py
                     rolling=a.get('rolling') is True, pr_rows=int(a.get('pr_rows') or 0),   # rolling_claims.advance
                     ramp=int(a['ramp']) if str(a.get('ramp', '')).strip() else RAMP,   # fleet.ramp_slots: minutes; 0 off
                     adaptive=a.get('adaptive') is True and not a['connect'].endswith('-cli'),
                     share_near=a.get('share_near', True) is True, near_pct=int(a.get('near_pct') or 0),   # near_share.share; near_pct 0: near_share.NEAR (80)
                     close=int(a.get('close') or 0), close_pct=int(a.get('close_pct', 95)),   # helper.py (PCT)
                     group=int(a.get('group') or 5), turns=int(a.get('turns') or 10),
                     keep=int(a.get('keep', 20)), keep_week=int(a.get('keep_week', 10)),
                     keep_month=int(a.get('keep_month', 10)),
                     stream=a.get('stream') is True, effort=a.get('effort', ''), usd_per_hour=float(a.get('usd_per_hour') or 0),
                     coverage_feedback=a.get('coverage_feedback') is True,
                     adaptive_budget=a['adaptive_budget'] if a.get('adaptive_budget') is True or (   # M12, opt-in: true, or most extra compiles
                         type(a.get('adaptive_budget')) is int and a['adaptive_budget'] > 0) else (False if "adaptive_budget" in a else None),
                     edit_protocol=a.get('edit_protocol') is True,
                     inverse_draft=a.get('inverse_draft') is True,
                     one_shot_initial=a.get('one_shot_initial') is True,
                     usage_url=usage_url(a),
                     line=None, logo=p.get('logo'), litellm=None, n=i + 1, of=len(names))
            if a['connect'] == 'direct':
                d['url'] = a.get('base_url', '').rstrip('/') + '/chat/completions'
            elif a['connect'] == 'litellm':
                d.update(url='http://127.0.0.1:%d/v1/chat/completions' % port, port=port, litellm=litellm_proxies.litellm_config(a))
                port += 1
            else:
                d['url'] = None
            if a['name'] in (s.get('moonshot_agents') or []):
                d['moonshot'] = True
                if a['name'] in (s.get('moonshot_trials') or []):
                    d['moonshot_trial'] = True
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


def gh_login():
    """start.cmd: gh, found and checked (exe), signed in to GitHub, or its sign-in run now; 1 when it can't be, 2 when
    the fix is an OK on the settings page (gh changed, or wasn't there at your last OK), so start.cmd opens it anyway."""
    try:
        pinning.exe('git')   # (gh's sign-in sets git up to use it, when git is there)
    except RuntimeError:
        pass
    try:
        g = pinning.exe('gh')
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
    r = subprocess.run([pinning.exe('git'), *CRED, *a], cwd=cwd, capture_output=True, text=True, timeout=timeout, creationflags=NOWIN)
    if r.returncode:
        raise RuntimeError('git %s: %s' % (a[0], (r.stderr or r.stdout).strip()[-400:]))
    return r.stdout


def cpp_to_main(say=print):
    """A C++ clone made on an earlier day stays at that day's main, and the setup check compiles from it: bring it up to
    the newest main (PVCPC's #35). Only when it sits on a clean main: the fleet keeps it detached at a batch's commit
    (checks.fresh_checkout), and that checkout is the fleet's to move. A failed update is said; setup goes on."""
    on = git('branch', '--show-current', cwd=CPP_CLONE).strip()
    if on != 'main' or git('status', '--porcelain', '-uno', cwd=CPP_CLONE).strip():
        return
    say('updating state/cpp to the newest main')
    try:
        git('fetch', '-q', 'origin', 'main', cwd=CPP_CLONE)
        git('merge', '-q', '--ff-only', 'origin/main', cwd=CPP_CLONE)
    except RuntimeError as e:
        say('state/cpp stays where it was: %s' % e)


def setup_repos(say=print):
    """Clone what the fleet works in (once; a clean main of the C++ clone is brought up to the newest main): the C++
    repo, and the two folders of the Rust repo nextbatch needs."""
    s = load()
    os.makedirs(STATE, exist_ok=True)
    if not os.path.exists(CPP_CLONE + '/.git'):
        say('cloning %s into state/cpp (a few minutes)' % s['cpp_repo'])
        git('clone', '-q', '--filter=blob:none', 'https://github.com/%s' % s['cpp_repo'], CPP_CLONE)
    else:
        cpp_to_main(say)
    if not os.path.exists(RUST_CLONE + '/.git'):
        say('cloning the parts of %s that nextbatch needs into state/rust' % s['rust_repo'])
        git('clone', '-q', '--depth', '1', '--filter=blob:none', '--sparse', 'https://github.com/%s' % s['rust_repo'], RUST_CLONE)
        git('sparse-checkout', 'set', 'tools', 'rust/docs/function-index', cwd=RUST_CLONE)
    for d in (CPP_CLONE, RUST_CLONE):   # file contents download on demand, and plain git can't sign in to a private repo: use gh in both
        git('config', 'core.symlinks', 'false', cwd=d)   # a link in the team's files is checked out as a plain file
        git('config', '--replace-all', 'credential.helper', '', cwd=d)
        git('config', '--add', 'credential.helper', '!gh auth git-credential', cwd=d)
    # commits carry your GitHub noreply address, never a private one
    uid = subprocess.run([pinning.exe('gh'), 'api', 'user', '-q', '.id'], capture_output=True, text=True, creationflags=NOWIN).stdout.strip()
    git('config', 'user.name', me(), cwd=CPP_CLONE)
    git('config', 'user.email', '%s+%s@users.noreply.github.com' % (uid, me()), cwd=CPP_CLONE)
    tools_hold.tools_record()   # a new clone's tools/ is the one the fleet may run; a later change waits for an OK on this PC
    if 'cpp' in tools_hold.tools_held():
        say("the C++ repo's tools/ changed since you OK'd it: OK it on this PC's settings page, then Set up repos again")
    elif os.path.exists(runner.xdk(s) + '/bin/win32/cl.exe'):   # SETUP.md: once per XDK copy, stops a kernel memory leak on Windows 11
        subprocess.run([PY, '-I', CPP_CLONE + '/tools/xdk_asinvoker.py', runner.xdk(s) + '/bin/win32/cl.exe'], capture_output=True, creationflags=NOWIN)
    say('repos ready')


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
    add('git', pinning.find('git'), '', 'install Git for Windows')
    now('GitHub sign-in (gh)')
    try:
        add('GitHub sign-in (gh)', True, me())
    except Exception as e:
        add('GitHub sign-in (gh)', False, '', str(e) if pinning.find('gh') else 'install the GitHub CLI, then gh auth login')
    now('Fleet clones (state/cpp, state/rust)')
    try:
        ok, fix = all(os.path.exists(d + '/.git') and 'gh auth' in subprocess.run([pinning.exe('git'), 'config', '--get-all', 'credential.helper'],
                      cwd=d, capture_output=True, text=True, creationflags=NOWIN).stdout for d in (CPP_CLONE, RUST_CLONE)), 'press "Set up repos"'
    except RuntimeError as e:   # git changed since you OK'd it
        ok, fix = False, str(e)
    add('Fleet clones (state/cpp, state/rust)', ok, '', fix)
    if runner.boxed(s):
        from lsc4fleet.matching import sandbox
        bad = sandbox.missing(s)
        add('XDK compiler (in the Docker sandbox)', not bad, runner.boxed(s), '%s (docs/DOCKER.md says what the image and volume hold)' % bad)
    else:
        cl = runner.xdk(s) + '/bin/win32/cl.exe'
        ok = os.path.exists(cl) and '14.00.6251' in open(cl, 'rb').read().decode('utf-16le', 'ignore')
        add('XDK compiler (cl 14.00.6251)', ok, cl, 'set Downloads folder and press Find files, or set XDK folder: the one holding bin/win32/cl.exe '
            '(C++ repo SETUP.md)')
    img = s['image']
    ok = bool(img) and is_image(img)
    add('Game image (TU8 image.bin)', ok, img, 'set Downloads folder and press Find files, or set the image.bin you '
        'built (Rust repo JOIN.md, "Build the TU8 image")')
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
        add('uv (installs LiteLLM)', os.path.isfile(litellm_proxies.UV), litellm_proxies.UV,
            'run start.cmd again: it installs uv into .venv from requirements.txt')
    if 'claude-cli' in conns:
        add('claude CLI', pinning.find('claude'), '', 'install Claude Code and sign in')
    if 'codex-cli' in conns:
        add('codex CLI', pinning.find('codex'), '', 'install Codex and sign in: codex login')
    if 'opencode-cli' in conns:
        add('OpenCode CLI', pinning.find('opencode'), pinning.find('opencode'), 'install the OpenCode app (opencode.ai/download)')
    if 'agy-cli' in conns:
        add('Antigravity CLI', pinning.find('agy'), '', 'install the Antigravity CLI (antigravity.google) and sign in: agy login')
    return out


def test_compile(s, ready):
    """(ok, detail) for the checklist's test compile, or None when the clones, compiler or image aren't there yet."""
    if 'cpp' in tools_hold.tools_held():   # it runs the C++ repo's tools/match.py: never a copy that waits for your OK
        return False, ("the C++ repo's tools/, HOW-TO-MATCH.md, REGALLOC-STUDY.md or matches.csv flags changed since you OK'd them: "
                       "OK them at the top of this page first")
    if why := tools_hold.flags_held(CPP_CLONE):
        return False, why
    return smoke(s) if ready else None


def smoke(s):
    """match.py on the first matched row whose flags are FLAGS: proves compiler, image and clone agree. It passes only the
    file, so match.py takes symbol and flags from that row, picked as match.py picks it (the last with that address)."""
    try:
        rows = {r['address'].upper(): r for r in tools_hold.csv_rows(open(CPP_CLONE + '/matches.csv', 'rb').read())}
    except (OSError, ValueError) as e:
        return False, 'matches.csv: %s' % e
    a = next((a for a, r in rows.items() if not tools_hold.never(r) and tools_hold.FLAGS.fullmatch(r['flags'])), None)
    if not a:
        return False, 'matches.csv has no row with /O1, /O2 or /O2 /GR to test with'
    # (the checks a model's source and the repo files it includes get: cl reads src/ in place)
    from lsc4fleet.core import source_rules
    if bad := source_rules.src_ok(CPP_CLONE, [r + '.cpp' for r in rows]):
        return False, '%s %s: not compiled' % (bad, source_rules.REPO_BAD)
    if why := pinning.compiler_changed(s):
        return False, why
    try:
        r = runner.match(CPP_CLONE, [CPP_CLONE + '/src/%s.cpp' % a], runner.COMPILE_SECS, s=s)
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
    d = tempfile.mkdtemp(prefix='lsc4-selftest-')
    keep = tempfile.tempdir, {k: os.environ.get(k) for k in ('TMP', 'TEMP')}, pinning.PINS, pinning.RUN
    tempfile.tempdir = os.environ['TMP'] = os.environ['TEMP'] = d
    runner.NOBOX.append(1)
    pinning.PINS, pinning.RUN = d + '/pins.json', d.replace('\\', '/') + '/run'   # (and never this PC's own record and copies)
    try:
        yield d
    finally:
        runner.NOBOX.pop()
        tempfile.tempdir, pinning.PINS, pinning.RUN = keep[0], keep[2], keep[3]
        for k, v in keep[1].items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(d, onexc=force)


def cli():
    """The command line: scripts/config.py runs this."""
    if sys.argv[1:] == ['--gh-login']:   # start.cmd
        sys.exit(gh_login())
    elif sys.argv[1:] == ['--build-portal']:   # start.cmd: the portal's pages, when their TypeScript changed
        from lsc4fleet.portal import portal_build
        sys.exit(portal_build.main())
    elif sys.argv[1:] == ['--setup']:
        setup_repos()
    else:
        for item, ok, detail in check():
            print('%-38s %s  %s' % (item, 'ok ' if ok else 'NO ', detail))


# Last, not at the top: these modules use this one's names as they load, and it uses theirs only when called
from lsc4fleet.core import pinning, runner
from lsc4fleet.matching import litellm_proxies
from lsc4fleet.batches import tools_hold
