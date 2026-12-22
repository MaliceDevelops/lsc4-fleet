"""Noninteractive runs of the installed CLIs, with tools restricted and authentication left to the CLI."""
import contextlib, datetime, hashlib, json, os, stat, subprocess, tempfile, threading, time
from pathlib import Path
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import agy_acp, claude_accounts, claude_sessions, cli_capabilities, cli_limits, cli_process


# Restrict tools and personal settings using the CLI's own flags and temporary directories (cli_cmd).
# Codex with these features off; OpenCode with these permissions denied
# and read allowed only inside its own empty work folder (OpenCode 1.19 hangs if read is denied outright).
CODEX_OFF = ('shell_tool', 'unified_exec', 'code_mode_host', 'apps', 'plugins', 'browser_use', 'browser_use_external', 'computer_use',
             'image_generation', 'view_image', 'in_app_browser', 'multi_agent', 'hooks', 'goals', 'tool_suggest', 'sleep_tool', 'memories',
             'skill_mcp_dependency_install')
OPENCODE_DENY = ('bash', 'edit', 'glob', 'grep', 'list', 'webfetch', 'websearch', 'task', 'external_directory', 'todowrite', 'lsp', 'skill',
                 'question', 'doom_loop')
# The Antigravity CLI has no switch for no tools, so each kind of action they ask leave for is denied by name (a deny goes over
# every other rule, for its subagents too; tried on 1.5.30: files, commands, web pages and MCP all refused). Its web search
# asks no leave: it sees the prompt alone
AGY_SETTINGS = json.dumps({'toolPermission': 'strict', 'allowNonWorkspaceAccess': False, 'permissions': {'deny': [
    x + '(*)' for x in ('command', 'read_file', 'write_file', 'read_url', 'execute_url', 'mcp')]}})
CODEX_FEATURES = {}   # `codex features list` with CODEX_OFF, read once: code_mode_host must be off


def opencode_permission(work):
    """Every OpenCode tool denied; read allowed only inside the run's own empty work folder."""
    return json.dumps(dict({k: 'deny' for k in OPENCODE_DENY}, read={'*': 'deny', work.replace('\\', '/') + '/*': 'allow'}))


def opencode_permissions():
    """OpenCode 2's ordered rules: all actions denied, except read inside the run's own empty work folder. Its location is
    that folder (the run's cwd), and the wildcard deny also denies external_directory."""
    return json.dumps({'permissions': [
        {'action': '*', 'resource': '*', 'effect': 'deny'},
        {'action': 'read', 'resource': '*', 'effect': 'allow'}]})


# Keep the CLI's native authentication store. Ignore personal configuration and project instructions.
CODEX_CFG = ('project_root_markers=[]', 'project_doc_max_bytes=0', 'skills.include_instructions=false',
             'skills.bundled.enabled=false', 'web_search="disabled"')


def codex_home():
    return os.path.abspath(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'))


def own_home(home):
    """The environment that gives a CLI a home, data and temp folders of its own in `home`, so none of the user's settings,
    rules, plugins, MCP servers or conversations load, and what it writes goes with the folder."""
    u = os.path.join(home, 'profile')
    os.makedirs(os.path.join(u, 'tmp'), exist_ok=True)
    return dict(USERPROFILE=u, HOME=u, APPDATA=os.path.join(u, 'AppData', 'Roaming'), LOCALAPPDATA=os.path.join(u, 'AppData', 'Local'),
                XDG_DATA_HOME=os.path.join(u, 'data'), XDG_CACHE_HOME=os.path.join(u, 'cache'), XDG_STATE_HOME=os.path.join(u, 'state'),
                TMP=os.path.join(u, 'tmp'), TEMP=os.path.join(u, 'tmp'))


def agy_session_file():
    return Path.home() / '.gemini' / 'antigravity-unified-session'


@contextlib.contextmanager
def cli_home(connect):
    """Share only Antigravity's native sign-in, never its settings, MCP servers or history."""
    session = agy_session_file() if connect == 'agy-cli' else None
    if session is not None:
        try:
            mode = session.lstat().st_mode
        except FileNotFoundError:
            session = None   # Older installations can authenticate from the OS keyring alone.
        else:
            if not stat.S_ISREG(mode):
                raise RuntimeError('Antigravity session must be a regular file')
    # Stay on the same private volume. Windows hard links need no developer-mode privilege.
    parent = session.parent if session is not None else None
    with tempfile.TemporaryDirectory(prefix='lsc4-cfg-', dir=parent, ignore_cleanup_errors=True) as home:
        if session is None:
            yield home
            return
        link = Path(home, 'profile', '.gemini', session.name)
        link.parent.mkdir(parents=True)
        if os.name == 'nt':
            os.link(session, link)
        else:
            link.symlink_to(session)
        try:
            yield home
        finally:
            link.unlink(missing_ok=True)


def agy_env(home):
    # agy checks for the literal 'true'. With '1' it can replace the approved copy in state/run.
    return dict(os.environ, **own_home(home), AGY_CLI_DISABLE_AUTO_UPDATE='true')


def cli_cmd(b, work, home, caps=None, exe=None):
    """(argv, stdin prefix, env) for one CLI run in the empty folder `work`, with its config in the throwaway folder `home`."""
    if b['connect'] == 'agy-cli':
        model, effort = agy_acp.selection(b['api_model'], b.get('effort'))
        return ([exe or pinning.exe('agy'), '--disable-slash-commands', '--sandbox', '--settings', AGY_SETTINGS, '--output-format', 'json',
                 *(['--model=' + model] if model else []),
                 *(['--effort', effort] if effort else [])],
                'Answer in text only. Do not use any tools or subagents, search the web, run commands, or read or write files.\n\n', agy_env(home))
    if b['connect'] == 'opencode-cli':
        # OpenCode serves its free models only to its stock agent, which has tools: denied, and its config is an empty folder
        # (each model goes as --model=VALUE: one that starts with '-' is a value, never a switch such as --share). Its home,
        # data, cache, state and temp folders are throwaway ones too: it reads ~/.opencode as config, opencode.json merged
        # in and plugin/*.js run as code, and other accounts may write there.
        exe, model = exe or pinning.exe('opencode'), '--model=' + (b['api_model'] or 'opencode/muse-ember-1.1-free')
        env = dict(os.environ, OPENCODE_DISABLE_PROJECT_CONFIG='1', OPENCODE_DISABLE_CLAUDE_CODE='1',
                   OPENCODE_DISABLE_AUTOUPDATE='1',   # (it runs from its copy: pinning.copy_in, which an update would change)
                   XDG_CONFIG_HOME=home, OPENCODE_CONFIG_DIR=home + '/opencode', **own_home(home))
        prompt = 'Answer in text only. Do not use any tools, run commands, or read or write files.\n\n'
        if caps and '--standalone' in caps:
            # OpenCode 2 dropped --pure, and run otherwise hands off to a shared background service with its own env and
            # config. --standalone starts a private server that inherits this environment; its permissions are an ordered
            # list set in OPENCODE_CONFIG_CONTENT (the v1 OPENCODE_PERMISSION variable is not read in v2).
            env.pop('OPENCODE_PERMISSION', None)
            env['OPENCODE_CONFIG_CONTENT'] = opencode_permissions()
            return [exe, 'run', '--standalone', '--format', 'json', model], prompt, env
        # --pure: no plugin, so none is installed
        env['OPENCODE_PERMISSION'] = opencode_permission(work)
        return [exe, 'run', '--pure', '--format', 'json', model], prompt, env
    if b['connect'] == 'claude-cli':   # --safe-mode: no CLAUDE.md, skills, plugins, hooks, MCP servers or custom agents
        return ([exe or pinning.exe('claude'), '-p', '--safe-mode', '--setting-sources', '', '--output-format', 'json', '--tools', '',
                 '--no-session-persistence', '--strict-mcp-config', '--system-prompt', 'You write the next assistant reply of the conversation you are given.',
                 *(['--model=' + b['api_model']] if b['api_model'] else []), *(['--effort', b['effort']] if b.get('effort') else [])],
                '', claude_accounts.env(b.get('claude_dir')))
    return ([exe or pinning.exe('codex'), 'exec', '--skip-git-repo-check', '--ephemeral', '--strict-config', '--ignore-rules',
             '--ignore-user-config', *[x for setting in CODEX_CFG for x in ('-c', setting)],
             '-s', 'read-only', *[x for f in CODEX_OFF for x in ('--disable', f)], '-C', work,
             *(['-c', 'model_reasoning_effort="%s"' % {'max': 'xhigh'}.get(b['effort'], b['effort'])] if b.get('effort') else []),
             '--json', '-o', work + '/reply.txt', *(['--model=' + b['api_model']] if b['api_model'] else []), '-'],
            '', dict(os.environ, **own_home(home), CODEX_HOME=codex_home()))


def codex_check(env, exe):
    """Codex starts only if its code-mode host is off with these flags (`codex features list`)."""
    if exe not in CODEX_FEATURES:
        r = subprocess.run([exe, *[x for f in CODEX_OFF for x in ('--disable', f)], 'features', 'list'],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120,
                           creationflags=config.NOWIN, cwd=env['CODEX_HOME'], env=env)
        features = {l.split()[0]: l.split()[-1] for l in r.stdout.splitlines() if len(l.split()) >= 3}
        if r.returncode or features.get('code_mode_host') != 'false':
            raise RuntimeError('codex: its code-mode host is not off (codex features list), so it could run code here: not started')
        CODEX_FEATURES[exe] = True


def transcript(messages):
    """The conversation as one prompt, for a CLI that takes a single message."""
    return ('Below is a conversation. Write only the assistant\'s next reply.\n\n' +
            '\n\n'.join('=== %s ===\n%s' % (m['role'].upper(), m['content']) for m in messages) + '\n\n=== ASSISTANT ===\n')


def opencode_reply(out, usage):
    """The reply in opencode run --format json output (one event per line)."""
    text, err = [], ''
    for l in out.splitlines():
        try:
            e = json.loads(l)
        except ValueError:
            continue
        p = e.get('part') or {}
        if e.get('type') == 'text':
            text.append(p.get('text') or '')
        elif e.get('type') == 'step_finish':
            t = p.get('tokens') or {}
            usage[0] += t.get('input', 0) + (t.get('cache') or {}).get('read', 0); usage[1] += t.get('output', 0)
        elif e.get('type') == 'error':
            err = (e.get('error') or {}).get('message') or str(e.get('error'))
    reply = '\n'.join(text)
    if err or not reply.strip():   # e.g. the free daily limit: the fleet pauses this worker and retries later
        raise RuntimeError('opencode: %s' % (err or out)[-300:])
    return reply


def agy_reply(out, err, usage):
    """The reply in the Antigravity CLI's --output-format json answer."""
    try:
        o = json.loads(out[out.index('{'):])
    except ValueError:
        raise RuntimeError('agy: %s' % (out or err)[-300:]) from None
    u = o.get('usage') or {}
    usage[0] += u.get('input_tokens', 0) + u.get('cache_read_tokens', 0); usage[1] += u.get('output_tokens', 0)
    if o.get('status') != 'SUCCESS' or not (o.get('response') or '').strip():
        raise RuntimeError('agy: %s' % (o.get('error') or o.get('response') or err or out)[-300:])
    return o['response']


def quota(b, wait=True):
    """What's left of a subscription, from its CLI or local status reading: {'five': remaining % of the 5-hour limit,
    'week': remaining % of the weekly one, 'month': remaining % of the monthly one (OpenCode), 'resets',
    'week_resets', 'month_resets' (epoch seconds)}. A window the account doesn't have is None. None for a connection
    that can't say. agy's Claude and GPT budgets are ignored: only its Gemini Models limits count. wait=False: while a call
    holds the CLI, the last reading taken, never a wait for that call to end."""
    if b['connect'] not in ('claude-cli', 'codex-cli', 'agy-cli', 'opencode-cli'):
        return None
    try:
        with cli_limits.request(b, secs=2000 if wait else 0):
            return read_quota(b)
    except pinning.LockBusy:
        if not wait and (last := last_reading(b['connect'])):
            return last
        raise


def reading_file(connect):
    return os.path.join(config.STATE, connect + '-usage.json')


def last_reading(connect):
    """The last quota() of Antigravity or OpenCode that any process of this fleet took ('at': when), or None."""
    try:
        with open(reading_file(connect), encoding='utf-8') as f:
            last = json.load(f)
        return last if isinstance(last, dict) and last.get('at') else None
    except (OSError, ValueError):
        return None


def read_quota(b):
    """quota() without the CLI's lock or its pause."""
    q = _read_quota(b)
    if q and b['connect'] in ('agy-cli', 'opencode-cli'):
        q = dict(q, at=time.time())
        with contextlib.suppress(OSError):   # only the card's copy
            config.write(reading_file(b['connect']), q)
    return q


def _read_quota(b):
    if b['connect'] == 'agy-cli':
        with cli_home('agy-cli') as home, tempfile.TemporaryDirectory(prefix='lsc4-usage-') as work:
            r = subprocess.run([pinning.exe('agy'), 'usage'], stdin=subprocess.DEVNULL, cwd=work,
                               capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=120, creationflags=config.NOWIN, env=agy_env(home))
        if r.returncode:
            cli_failure(b['connect'], r.stdout, r.stderr)
        return agy_quota(r.stdout, b['api_model'])
    if b['connect'] == 'claude-cli':
        claude_usage.refresh(b.get('claude_dir'))
        return claude_quota(b.get('claude_dir'))
    if b['connect'] == 'opencode-cli':
        return opencode_quota()
    return codex_quota(codex_home())


def agy_quota(out, model=''):
    """quota() from `agy usage`: only the Gemini Models tabs. Its Claude and GPT budgets are ignored; a plan
    without a five-hour window has five None."""
    group = 'Gemini Models'
    got = {c[1].strip(): c[2:] for c in (l.split('\t') for l in out.splitlines())
           if len(c) >= 2 and c[0].strip() == group}
    def one(name):
        c = got.get(name)
        if not c or not c[0].strip():
            return None, 0
        at = c[1].strip() if len(c) > 1 else ''
        when = datetime.datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp() if at else 0
        return float(c[0].strip().rstrip('%')), when
    try:
        (five, resets), (week, wr) = one('Five Hour Limit Remaining'), one('Weekly Limit Remaining')
    except ValueError:
        raise RuntimeError('agy usage: no limits in its answer') from None
    if five is None and week is None:
        raise RuntimeError('agy usage: no Gemini Models limits in its answer')
    return dict(five=five, week=week, resets=resets, week_resets=wr)


CLAUDE_DIR = os.path.expanduser('~/.claude').replace('\\', '/')
CLAUDE_CONFIG = os.path.expanduser('~/.claude.json').replace('\\', '/')


def epoch_seconds(value):
    """An epoch timestamp from seconds, milliseconds or an ISO date; 0 when missing."""
    if value is None or value == '':
        return 0
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e12 else value
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        try:
            return epoch_seconds(float(value))
        except ValueError:
            return 0


CLAUDE_OWN = '/portal-cli-usage.json'   # in the Claude home: what the fleet's own Claude CLI calls last reported


def account_id(d):
    """Which account a .claude.json (its contents) is signed in to, as a short hash; '' when it doesn't say."""
    uuid = (d.get('oauthAccount') or {}).get('accountUuid') if isinstance(d, dict) else ''
    return hashlib.sha256(str(uuid).encode()).hexdigest()[:16] if uuid else ''


def signed_in(folder=''):
    """account_id of the sign-in in use now. folder: an extra account's config folder."""
    try:
        with open(folder + '/.claude.json' if folder else CLAUDE_CONFIG, encoding='utf-8') as f:
            return account_id(json.load(f))
    except (OSError, ValueError):
        return ''


def save_claude_usage(windows, folder=''):
    """Keep a reading Claude CLI gave the fleet, with the account it is of: a later sign-in to another one drops it."""
    config.write((folder or CLAUDE_DIR) + CLAUDE_OWN,
                 {'at': time.time(), 'account': signed_in(folder), 'windows': windows})


def claude_saved_at(folder=''):
    """When save_claude_usage last kept a reading of the account signed in now; 0 for none."""
    try:
        with open((folder or CLAUDE_DIR) + CLAUDE_OWN, encoding='utf-8') as f:
            own = json.load(f)
        return float(own['at']) if own.get('account', '') == signed_in(folder) else 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0


def claude_rate_event(event, home=None):
    """Save the 5-hour and weekly use that Claude CLI reports in a stream-json rate_limit_event. It comes with every
    reply, from the account the fleet uses, so it is the reading the cutoffs trust most."""
    info = event.get('rate_limit_info')
    windows = info.get('unifiedWindows') if isinstance(info, dict) else None
    if not isinstance(windows, dict):
        return
    out = {}
    for key, name in (('five_hour', 'five'), ('seven_day', 'week')):
        w = windows.get(key)
        if not isinstance(w, dict) or w.get('utilization') is None:
            continue
        try:
            used = max(0.0, min(100.0, float(w['utilization']) * 100))   # a fraction of the limit
        except (TypeError, ValueError):
            continue
        out[name] = {'used': round(used, 1), 'resets': epoch_seconds(w.get('resetsAt'))}
    if out:
        try:
            save_claude_usage(out, home or '')
        except Exception:
            pass   # a reading lost is only a reading lost: never the reply


def claude_own(home, out, now=None, account=''):
    """Lay the fleet's own Claude CLI reading over Claude Code's (cache or status line). A Claude Code reading wins a
    window only when it is the same window (same reset) and shows more use, so read later on this account: an idle
    session's old figures, or a session signed in to another account, can't hide the fleet's own. Once the fleet's
    reading of a window has reset, Claude Code's is all there is. account: the one signed in now; a reading of another is
    ignored."""
    try:
        own = json.load(open(home + CLAUDE_OWN, encoding='utf-8'))
        mine = own['windows']
        at = float(own['at'])
    except (OSError, ValueError, KeyError, TypeError):
        return out
    if account and own.get('account') and own['account'] != account:
        return out
    now = time.time() if now is None else now
    took = []
    for name in ('five', 'week'):
        w = mine.get(name)
        if not isinstance(w, dict) or w.get('used') is None or w.get('resets') and w['resets'] <= now:
            continue
        other = out['windows'].get(name)
        if (other and other.get('resets') and w.get('resets') and abs(other['resets'] - w['resets']) < 120
                and other['used'] >= w['used']):
            continue
        out['windows'][name] = {'used': float(w['used']), 'resets': w.get('resets') or 0}
        took.append(name)
    if took:
        rest = [n for n in ('five', 'week') if n not in took and out['windows'].get(n)]
        out['src'] = 'Claude CLI, ' + out['src'] if rest else 'Claude CLI'
        out['read'] = max(out['read'] or 0, at)
    return out


def claude_account(home, cfg):
    """Claude's latest 5-hour and weekly usage (percent used, reset epochs): what the fleet's own Claude CLI calls last
    reported, over Claude Code's cache or status line, whichever of those two is newer."""
    d = json.load(open(cfg, encoding='utf-8'))
    acct = d.get('oauthAccount')
    if not acct:
        raise FileNotFoundError(cfg)
    c, ut = d.get('cachedUsageUtilization') or {}, (d.get('cachedUsageUtilization') or {}).get('utilization') or {}
    def win(w, pct_key):
        if not isinstance(w, dict) or w.get(pct_key) is None:
            return None
        try:
            return {'used': max(0.0, min(100.0, float(w[pct_key]))), 'resets': epoch_seconds(w.get('resets_at'))}
        except (TypeError, ValueError):
            return None
    out = {'plan': (acct.get('organizationType') or '').replace('claude_', '').capitalize(), 'src': 'cache',
           'windows': {'five': win(ut.get('five_hour'), 'utilization'),
                       'week': win(ut.get('seven_day'), 'utilization')},
           'read': (c.get('fetchedAtMs') or 0) / 1000}
    sl = home + '/portal-statusline.json'
    if os.path.exists(sl) and os.path.getmtime(sl) > out['read']:
        st = json.load(open(sl, encoding='utf-8-sig'))   # Windows PowerShell 5 writes a byte-order mark
        rl = st.get('rate_limits') or {}
        out.update(src='status line', read=os.path.getmtime(sl),
                   windows={'five': win(rl.get('five_hour'), 'used_percentage'),
                            'week': win(rl.get('seven_day'), 'used_percentage')},
                   model=(st.get('model') or {}).get('display_name'), cost=(st.get('cost') or {}).get('total_cost_usd'))
    return claude_own(home, out, account=account_id(d))


def claude_quota(folder=None):
    """quota() for Claude Code: claude_account's reading, as percent left. folder: an extra account's config folder, which
    holds its .claude.json too."""
    a = claude_account(folder, folder + '/.claude.json') if folder else claude_account(CLAUDE_DIR, CLAUDE_CONFIG)
    left = lambda w: None if w is None else max(0.0, min(100.0, 100.0 - w['used']))
    five, week = a['windows']['five'], a['windows']['week']
    return dict(five=left(five), week=left(week), resets=five['resets'] if five else 0,
                week_resets=week['resets'] if week else 0, plan=a['plan'], src=a['src'], at=a['read'] or time.time())


def opencode_usage(payload):
    """OpenCode Go's rolling, weekly and monthly usage from GET /api/experimental/usage/limits, or None when signed
    out. Percent is used (as its API says), converted to remaining here."""
    if isinstance(payload, dict) and 'data' in payload and (
            'location' in payload or set(payload) <= {'location', 'data'}):
        payload = payload.get('data')
    if not payload:
        return None
    go = payload.get('go') or {}
    windows = {}
    for key, name in (('rolling', 'five'), ('weekly', 'week'), ('monthly', 'month')):
        m = go.get(key)
        if not isinstance(m, dict) or m.get('percent') is None:
            continue
        try:
            used = max(0.0, min(100.0, float(m['percent'])))
        except (TypeError, ValueError):
            continue
        windows[name] = {'used': used, 'resets': epoch_seconds(m.get('resetsAt')),
                         'limited': bool(m.get('limited')) or m.get('status') == 'rate-limited'}
    ws = payload.get('workspace') or {}
    return {'plan': ws.get('name'), 'workspace': ws, 'src': 'OpenCode CLI', 'windows': windows, 'at': time.time()}


def opencode_account():
    """Read OpenCode Go usage through the installed CLI's own API, keeping the user's sign-in store but isolating
    config from plugins and project settings."""
    with tempfile.TemporaryDirectory(prefix='lsc4-oc-cfg-', ignore_cleanup_errors=True) as home, \
            tempfile.TemporaryDirectory(prefix='lsc4-usage-') as work:
        env = dict(os.environ, OPENCODE_DISABLE_PROJECT_CONFIG='1', OPENCODE_DISABLE_AUTOUPDATE='1',
                   XDG_CONFIG_HOME=home, OPENCODE_CONFIG_DIR=home + '/opencode')
        env.pop('OPENCODE_PERMISSION', None)
        env.pop('OPENCODE_CONFIG_CONTENT', None)
        r = subprocess.run([pinning.exe('opencode'), '--standalone', 'api', 'GET', '/api/experimental/usage/limits'],
                           cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=90, creationflags=config.NOWIN)
    if r.returncode:
        cli_failure('opencode-cli', r.stdout, r.stderr)
    text = r.stdout.strip()
    try:
        payload = json.loads(text)
    except ValueError:
        try:
            payload = json.loads(text[text.rindex('\n{') + 1:]) if '\n{' in text else json.loads(text[text.index('{'):])
        except ValueError:
            cli_failure('opencode-cli', r.stdout, r.stderr)
    return opencode_usage(payload)


def opencode_quota():
    """quota() for OpenCode Go: rolling (5-hour), weekly and monthly windows."""
    a = opencode_account()
    if a is None:
        return None
    ws = a.get('windows') or {}
    out = {}
    for key, reset_key in (('five', 'resets'), ('week', 'week_resets'), ('month', 'month_resets')):
        w = ws.get(key)
        out[key] = None if w is None else max(0.0, min(100.0, 100.0 - w['used']))
        out[reset_key] = w['resets'] if w else 0
    limited = {k: bool(w.get('limited')) for k, w in ws.items()}
    return dict(out, limited=limited, plan=a.get('plan'), src=a.get('src'), at=a.get('at'))


def codex_quota(home):
    """quota() from `codex app-server` (JSON-RPC account/rateLimits/read)."""
    p = subprocess.Popen([pinning.exe('codex'), 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         encoding='utf-8', cwd=home, env=dict(os.environ, CODEX_HOME=home), creationflags=config.NOWIN)
    timer = threading.Timer(60, p.kill)
    timer.start()
    try:
        for o in ({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'lsc4-fleet', 'version': '1'}}},
                  {'method': 'initialized'}, {'id': 2, 'method': 'account/rateLimits/read'}):
            p.stdin.write(json.dumps(dict(o, jsonrpc='2.0')) + '\n')
        p.stdin.flush()
        for line in p.stdout:
            o = json.loads(line)
            if o.get('id') == 2:
                if o.get('error'):
                    cli_failure('codex-cli', o['error'])
                return codex_windows((o.get('result') or {}).get('rateLimits') or {})
        raise RuntimeError('codex app-server gave no answer')
    finally:
        timer.cancel()
        p.kill()
        p.wait()


def codex_windows(rl):
    """Codex's limits as quota gives them: a window of up to a day is the short one, a longer one the week's, and one that
    doesn't say its length counts as both. The fuller one counts when two are of a kind."""
    w = [x for x in (rl.get('primary'), rl.get('secondary')) if x]
    if not w:
        raise RuntimeError('codex app-server: no limits in its answer')
    used = lambda x: x.get('usedPercent') or 0
    five, week = (max([x for x in w if not x.get('windowDurationMins') or (x['windowDurationMins'] <= 1440) == day], key=used, default={})
                  for day in (True, False))
    return dict(five=100 - (five.get('usedPercent') or 0), week=100 - (week.get('usedPercent') or 0),
                resets=epoch_seconds(five.get('resetsAt') or 0), week_resets=epoch_seconds(week.get('resetsAt') or 0))


def cli_failure(connect, *parts):
    """Recognize refusals before truncation. Keep unrelated diagnostics short and scrubbed."""
    message = '\n'.join(str(p) for p in parts if p)
    if state := cli_limits.pause_for(message):
        raise cli_limits.Refused(state)
    raise RuntimeError('%s: %s' % (connect, config.scrub(config.paths(message))[-300:]))


def stream_event(connect, line, first, schema, folder=None):
    """Reject tool activity as soon as it appears. Only assistant text counts toward first output. folder: the config folder
    of an extra Claude account, where its usage is kept."""
    try:
        event = json.loads(line)
    except ValueError:
        return None   # diagnostics are retained for the refusal parser
    if not isinstance(event, dict):
        return None
    kind = event.get('type')
    if connect == 'codex-cli':
        item = event.get('item') or {}
        if item.get('type') in ('command_execution', 'file_change', 'mcp_tool_call', 'web_search',
                                'collab_tool_call', 'dynamic_tool_call', 'tool_call'):
            raise RuntimeError('codex attempted tool use')
        if item.get('type') == 'agent_message' and item.get('text'):
            first()
    elif connect == 'claude-cli':
        if kind == 'rate_limit_event':
            claude_rate_event(event, folder)
        partial = event.get('event')
        if not isinstance(partial, dict):   # a system event has a name there (ui.render, since 2.1.352)
            partial = {}
        blocks = (event.get('message') or {}).get('content', []) if kind == 'assistant' else []
        for block in [*blocks, partial.get('content_block') or {}, partial.get('delta') or {}]:
            if not isinstance(block, dict):
                continue
            if block.get('type') in ('tool_use', 'server_tool_use', 'mcp_tool_use'):
                if schema is None or block.get('name') != 'StructuredOutput':
                    raise RuntimeError('claude attempted tool use')
            if block.get('type') in ('text', 'text_delta') and block.get('text'):
                first()
        if kind == 'result':
            return event
    elif connect == 'agy-cli':
        step = event.get('step_update') or {}
        if step.get('tool_info') or step.get('tool_name') or step.get('step_type') == 'tool':
            raise RuntimeError('agy attempted tool use')
        if step.get('step_type') == 'agent_response' and step.get('text_delta'):
            first()
        if event.get('event') == 'result':
            return event['result']
    elif connect == 'opencode-cli':
        if kind == 'tool_use' or (event.get('part') or {}).get('type') == 'tool':
            raise RuntimeError('opencode attempted tool use')
        if kind == 'text':
            first()
    return None


def generation_flags(cmd, connect, caps, schema, home):
    if connect == 'claude-cli' and '--disable-slash-commands' in caps:
        cmd.append('--disable-slash-commands')
    if connect in ('claude-cli', 'agy-cli') and 'stream-json' in caps:
        cmd[cmd.index('--output-format') + 1] = 'stream-json'
        if connect == 'claude-cli':
            cmd.append('--verbose')
            if '--include-partial-messages' in caps:
                cmd.append('--include-partial-messages')
    if schema is not None:
        if not isinstance(schema, dict):
            raise ValueError('Expected a JSON schema object')
        data = json.dumps(schema, allow_nan=False)
        if connect == 'codex-cli' and '--output-schema' in caps:
            path = Path(home, 'schema.json')
            path.write_text(data, encoding='utf8')
            cmd[-1:-1] = ['--output-schema', str(path)]
        elif connect in ('claude-cli', 'agy-cli') and '--json-schema' in caps:
            cmd.extend(['--json-schema', data])
        else:
            raise ValueError('This CLI does not support native JSON schema output')


def headless(b, cmd, prompt, tmp, env, usage, first):
    connect, schema = b['connect'], b.get('schema')
    final = None

    def observe(line):
        nonlocal final
        obj = stream_event(connect, line, first, schema, b.get('claude_dir'))
        if obj is not None:
            final = obj

    r = cli_process.run(cmd, input=prompt, cwd=tmp, env=env, options=b, observe=observe)
    if r.returncode:
        cli_failure(connect, r.stdout, r.stderr)
    if connect in ('agy-cli', 'claude-cli') and 'stream-json' in cmd:
        if final is None:
            cli_failure(connect, r.stdout, r.stderr, 'missing final CLI event')
        r.stdout = json.dumps(final)
    if connect in ('opencode-cli', 'agy-cli'):
        if connect == 'agy-cli' and os.listdir(tmp):
            raise RuntimeError('agy wrote files during text generation')
        try:
            return opencode_reply(r.stdout, usage) if connect == 'opencode-cli' else agy_reply(r.stdout, r.stderr, usage)
        except RuntimeError as e:
            cli_failure(connect, r.stdout, r.stderr, e)
    if connect == 'claude-cli':
        try:
            o = json.loads(r.stdout)
        except ValueError:
            cli_failure(connect, r.stderr, r.stdout)
        if not isinstance(o, dict) or o.get('is_error'):
            cli_failure(connect, r.stderr, r.stdout)
        u = o.get('usage') or {}
        usage[0] += u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
        b.setdefault('metrics', {}).update(   # priced apart: in calls.jsonl, each one's tokens
            input_new=u.get('input_tokens', 0), cache_read=u.get('cache_read_input_tokens', 0),
            cache_write=u.get('cache_creation_input_tokens', 0),
            cache_write_1h=(u.get('cache_creation') or {}).get('ephemeral_1h_input_tokens', 0))
        usage[1] += u.get('output_tokens', 0)
        if schema is not None:
            if 'structured_output' not in o:
                raise RuntimeError('claude returned no structured output')
            return json.dumps(o['structured_output'])
        if not (o.get('result') or '').strip():
            cli_failure(connect, r.stderr, r.stdout)
        return o['result']
    for line in r.stdout.splitlines():
        try:
            event = json.loads(line)
            if event.get('type') == 'turn.failed':
                cli_failure(connect, line, r.stderr)
            u = event.get('usage') or {}
        except (ValueError, AttributeError):
            continue
        usage[0] += u.get('input_tokens', 0)
        usage[1] += u.get('output_tokens', 0)
    path = Path(tmp, 'reply.txt')
    if not path.is_file() or path.is_symlink():
        cli_failure(connect, r.stderr, r.stdout)
    size = cli_process.limit()
    with path.open('rb') as f:
        data = f.read(size + 1)
    if len(data) > size:
        raise RuntimeError('codex reply exceeded LSC4_CLI_MAX_BYTES')
    if not data.strip():
        cli_failure(connect, r.stderr, r.stdout)
    return data.decode('utf8', 'replace')


def ask_cli(b, messages, usage):
    """One stateless reply. Each call owns its options and metrics, never the shared worker configuration."""
    b = dict(b)
    metrics = b.setdefault('metrics', {})
    start = time.monotonic()
    b['end'] = start + b.get('timeout', 1800)
    cli_process.check(b)

    def first():
        metrics.setdefault('first_output_secs', round(time.monotonic() - start, 3))

    with tempfile.TemporaryDirectory(prefix='lsc4-', ignore_cleanup_errors=True) as tmp, \
            contextlib.ExitStack() as homes:
        home = homes.enter_context(cli_home(b['connect']))
        cmd, pre, env = cli_cmd(b, tmp, home)
        connect = b['connect']
        version, caps = cli_capabilities.probe(connect.removesuffix('-cli'), cmd[0])
        if connect == 'opencode-cli' and '--standalone' in caps:   # OpenCode 2: private server, ordered permissions
            cmd, pre, env = cli_cmd(b, tmp, home, caps, cmd[0])
        prompt = pre + transcript(messages)
        metrics.update(cli_version=version, transport='headless')
        schema = b.get('schema')
        if connect == 'codex-cli':
            b['reply_path'] = Path(tmp, 'reply.txt')
            codex_check(dict(env, CODEX_HOME=home), cmd[0])
        if connect == 'agy-cli':
            mode = os.getenv('LSC4_AGY_TRANSPORT', 'auto')
            if mode not in ('auto', 'acp', 'headless'):
                raise ValueError('LSC4_AGY_TRANSPORT must be auto, acp or headless')
            if mode == 'acp' and ('acp' not in caps or schema is not None):
                raise RuntimeError('agy ACP unavailable or incompatible with native schema output')
            if mode != 'headless' and 'acp' in caps and schema is None:
                metrics['transport'] = 'acp'
                try:
                    return agy_acp.run(cmd[0], tmp, env, AGY_SETTINGS, prompt, b, usage, first, cli_failure)
                except agy_acp.Unavailable as exc:
                    if mode == 'acp' or os.listdir(tmp):
                        raise
                    metrics.update(transport='headless', acp_unavailable=str(exc))
                    env = agy_env(homes.enter_context(cli_home(connect)))  # no ACP settings or history
            if b.get('effort') and '--effort' not in caps:
                raise RuntimeError('This agy CLI does not support --effort')
        session = None
        if connect == 'claude-cli' and claude_sessions.usable(b, caps, messages):
            cmd, prompt, session, resumed = claude_sessions.start(cmd, messages, transcript, b.get('claude_dir') or '')
            metrics['session'] = 'resumed' if resumed else 'new'
        generation_flags(cmd, connect, caps, schema, home)
        try:
            reply = headless(b, cmd, prompt, session.cwd if session else tmp, env, usage, first)
        except BaseException:
            claude_sessions.end()   # it may hold half a turn
            raise
        if session:
            claude_sessions.replied(session, messages, reply)
        first()
        if schema is not None:
            json.loads(reply)   # schema enforced by the CLI, never accepted as free-form prose
        return reply


# Last: it uses this module's names, and this one uses it only when called
from lsc4fleet.matching import claude_usage
