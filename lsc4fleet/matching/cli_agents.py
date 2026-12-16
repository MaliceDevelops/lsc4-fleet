"""Noninteractive runs of the installed CLIs, with tools restricted and authentication left to the CLI."""
import datetime, json, os, shutil, subprocess, tempfile, threading
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import cli_limits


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


def agy_env(home):
    return dict(os.environ, **own_home(home), AGY_CLI_DISABLE_AUTO_UPDATE='1')   # (its sign-in is in Windows' own credential store)


def cli_cmd(b, work, home):
    """(argv, stdin prefix, env) for one CLI run in the empty folder `work`, with its config in the throwaway folder `home`."""
    if b['connect'] == 'agy-cli':
        return ([pinning.exe('agy'), '--disable-slash-commands', '--sandbox', '--settings', AGY_SETTINGS, '--output-format', 'json',
                 *(['--model=' + b['api_model']] if b['api_model'] else [])],
                'Answer in text only. Do not use any tools or subagents, search the web, run commands, or read or write files.\n\n', agy_env(home))
    if b['connect'] == 'opencode-cli':
        # OpenCode serves its free models only to its stock agent, which has tools: denied, and its config is an empty folder
        # (each model goes as --model=VALUE: one that starts with '-' is a value, never a switch such as --share). Its home,
        # data, cache, state and temp folders are throwaway ones too: it reads ~/.opencode as config, opencode.json merged
        # in and plugin/*.js run as code, and other accounts may write there. --pure: no plugin, so none is installed
        return ([pinning.exe('opencode'), 'run', '--pure', '--format', 'json', '--model=' + (b['api_model'] or 'opencode/muse-ember-1.1-free')],
                'Answer in text only. Do not use any tools, run commands, or read or write files.\n\n',
                dict(os.environ, OPENCODE_PERMISSION=opencode_permission(work), OPENCODE_DISABLE_PROJECT_CONFIG='1', OPENCODE_DISABLE_CLAUDE_CODE='1',
                     OPENCODE_DISABLE_AUTOUPDATE='1',   # (it runs from its copy: pinning.copy_in, which an update would change)
                     XDG_CONFIG_HOME=home, OPENCODE_CONFIG_DIR=home + '/opencode', **own_home(home)))
    if b['connect'] == 'claude-cli':   # --safe-mode: no CLAUDE.md, skills, plugins, hooks, MCP servers or custom agents
        return ([pinning.exe('claude'), '-p', '--safe-mode', '--setting-sources', '', '--output-format', 'json', '--tools', '',
                 '--no-session-persistence', '--strict-mcp-config', '--system-prompt', 'You write the next assistant reply of the conversation you are given.',
                 *(['--model=' + b['api_model']] if b['api_model'] else []), *(['--effort', b['effort']] if b.get('effort') else [])],
                '', dict(os.environ, DISABLE_AUTOUPDATER='1'))
    return ([pinning.exe('codex'), 'exec', '--skip-git-repo-check', '--ephemeral', '--strict-config', '--ignore-rules',
             '--ignore-user-config', *[x for setting in CODEX_CFG for x in ('-c', setting)],
             '-s', 'read-only', *[x for f in CODEX_OFF for x in ('--disable', f)], '-C', work,
             *(['-c', 'model_reasoning_effort="%s"' % {'max': 'xhigh'}.get(b['effort'], b['effort'])] if b.get('effort') else []),
             '--json', '-o', work + '/reply.txt', *(['--model=' + b['api_model']] if b['api_model'] else []), '-'],
            '', dict(os.environ, **own_home(home), CODEX_HOME=codex_home()))


def codex_check(env):
    """Codex starts only if its code-mode host is off with these flags (`codex features list`)."""
    if not CODEX_FEATURES:
        r = subprocess.run([pinning.exe('codex'), *[x for f in CODEX_OFF for x in ('--disable', f)], 'features', 'list'],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120,
                           creationflags=config.NOWIN, cwd=env['CODEX_HOME'], env=env)
        CODEX_FEATURES.update({l.split()[0]: l.split()[-1] for l in r.stdout.splitlines() if len(l.split()) >= 3})
    if CODEX_FEATURES.get('code_mode_host') != 'false':
        raise RuntimeError('codex: its code-mode host is not off (codex features list), so it could run code here: not started')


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


def quota(b):
    """What's left of a subscription, from its CLI, without a model call: {'five': % of the 5-hour limit, 'week': % of the weekly
    one, 'resets': when the 5-hour one starts over, 'week_resets'} (a limit the plan doesn't have: 100, 0). None for a
    connection that can't say."""
    if b['connect'] not in ('agy-cli', 'codex-cli'):
        return None
    with cli_limits.request(b):
        return read_quota(b)


def read_quota(b):
    if b['connect'] == 'agy-cli':
        home = tempfile.mkdtemp(prefix='lsc4-cfg-')
        try:
            r = subprocess.run([pinning.exe('agy'), 'usage'], stdin=subprocess.DEVNULL, cwd=home, capture_output=True, text=True, encoding='utf-8',
                               errors='replace', timeout=120, creationflags=config.NOWIN, env=agy_env(home))
        finally:
            shutil.rmtree(home, ignore_errors=True)
        if r.returncode:
            cli_failure(b['connect'], r.stdout, r.stderr)
        return agy_quota(r.stdout, b['api_model'])
    return codex_quota(codex_home())


def agy_quota(out, model):
    """quota() from `agy usage`: lines of group, limit, % left and reset time, by tabs; Gemini's models have limits of their own."""
    group = 'Gemini Models' if model.startswith('gemini') or not model else 'Claude and GPT models'
    got = {c[1].strip(): c[2:] for c in (l.split('\t') for l in out.splitlines()) if len(c) >= 3 and c[0].strip() == group}
    def one(name):
        c = got[name]
        at = c[1].strip() if len(c) > 1 else ''
        return float(c[0].strip().rstrip('%')), datetime.datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp() if at else 0
    try:
        (five, resets), (week, wr) = one('Five Hour Limit Remaining'), one('Weekly Limit Remaining')
    except (KeyError, ValueError, IndexError):
        raise RuntimeError('agy usage: no limits in its answer') from None
    return dict(five=five, week=week, resets=resets, week_resets=wr)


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
    return dict(five=100 - (five.get('usedPercent') or 0), week=100 - (week.get('usedPercent') or 0), resets=five.get('resetsAt') or 0,
                week_resets=week.get('resetsAt') or 0)


def cli_failure(connect, *parts):
    """Recognize refusals before truncation. Keep unrelated diagnostics short and scrubbed."""
    message = '\n'.join(str(p) for p in parts if p)
    if state := cli_limits.pause_for(message):
        raise cli_limits.Refused(state)
    raise RuntimeError('%s: %s' % (connect, config.scrub(config.paths(message))[-300:]))


def ask_cli(b, messages, usage):
    """One reply from your Claude, ChatGPT or Google AI subscription, or OpenCode's free models, through its CLI, run in an empty folder."""
    tmp = tempfile.mkdtemp(prefix='lsc4-')
    home = tempfile.mkdtemp(prefix='lsc4-cfg-')
    try:
        cmd, pre, env = cli_cmd(b, tmp, home)
        connect = b['connect']
        if connect == 'codex-cli':
            codex_check(dict(env, CODEX_HOME=home))   # features list needs no login
        r = subprocess.run(cmd, input=pre + transcript(messages), cwd=tmp, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=1800, creationflags=config.NOWIN, env=env)
        if r.returncode:
            cli_failure(connect, r.stdout, r.stderr)
        if connect in ('opencode-cli', 'agy-cli'):
            try:
                return opencode_reply(r.stdout, usage) if connect == 'opencode-cli' else agy_reply(r.stdout, r.stderr, usage)
            except RuntimeError as e:
                cli_failure(connect, r.stdout, r.stderr, e)
        if connect == 'claude-cli':
            try:
                o = json.loads(r.stdout)
            except ValueError:
                cli_failure(connect, r.stderr, r.stdout)
            if not isinstance(o, dict) or o.get('is_error') or not (o.get('result') or '').strip():
                cli_failure(connect, r.stderr, r.stdout)
            u = o.get('usage') or {}
            usage[0] += u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
            usage[1] += u.get('output_tokens', 0)
            return o['result']
        for l in r.stdout.splitlines():   # JSONL events; the turn's usage comes on turn.completed
            try:
                event = json.loads(l)
                if event.get('type') == 'turn.failed':
                    cli_failure(connect, l, r.stderr)
                u = event.get('usage') or {}
            except (ValueError, AttributeError):
                continue
            usage[0] += u.get('input_tokens', 0); usage[1] += u.get('output_tokens', 0)
        if not os.path.exists(tmp + '/reply.txt'):
            cli_failure(connect, r.stderr, r.stdout)
        with open(tmp + '/reply.txt', encoding='utf-8', errors='replace') as f:
            reply = f.read()
        if not reply.strip():
            cli_failure(connect, r.stderr, r.stdout)
        return reply
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
