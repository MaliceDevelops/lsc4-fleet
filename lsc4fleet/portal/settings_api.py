"""The settings page's API: settings.json and keys.json read and saved (keys never sent back), warnings you
hide, program and map OKs, the long jobs (set up, check, test an agent, dry run), and starting or stopping
the fleet."""
import hashlib, json, os, re, subprocess, threading, time
from lsc4fleet.core import acls, browsers, config, function_sizes, pinning, runner
from lsc4fleet.matching import claude_accounts, cli_limits, litellm_proxies, stack_search
from lsc4fleet.batches import tools_hold
from lsc4fleet.portal import page_state, sessions
from lsc4fleet.map import board_payload, map_commands, map_keylock, map_pairing


def check_line(r):
    """One row of config.check (item, ok or None, detail) as the job's log has it; settings.js reads these lines."""
    return '\u2026 ' + r[0] if r[1] is None else '%s %s  %s' % ('ok' if r[1] else 'NO', r[0], r[2])


HELP = {'close': (1, 50, 'close misses only'), 'close_pct': (0, 99, 'or at least matched'),
        'group': (1, 10, 'functions per conversation'), 'turns': (1, 30, 'replies per conversation'),
        'keep': (0, 95, 'keep of the 5-hour limit'), 'keep_week': (0, 95, 'keep of the weekly limit'),
        'keep_month': (0, 95, 'keep of the monthly limit')}   # an agent that `helps` another: helper.py
NAME = re.compile(r'^[a-z][a-z0-9]{0,15}$')   # agent names go into worker names, folder names and branch names
STOP = config.STATE + '/fleet.stop'   # fleet.py's: finish the batches in hand and claim no more
JOBS = {}   # long settings-page jobs (setup, check, dry run): name -> {'running', 'log', 'result'}


HIDDEN = config.STATE + '/hidden.json'   # warning boxes at the settings page's top you hid: box -> box_key of what it said


def box_key(x):
    return hashlib.sha256(json.dumps(x).encode()).hexdigest()[:16]


def hidden_now():
    try:
        with open(HIDDEN, encoding='utf-8') as f:
            h = json.load(f)
    except (OSError, ValueError):
        return {}
    return h if isinstance(h, dict) else {}


def hide(box, key, on):
    """Hide (on) a warning box at the settings page's top, or show it again, on this PC (any browser): kept with what it
    said (box_key), so it shows again by itself once that changes."""
    h = {k: v for k, v in hidden_now().items() if k != box}
    config.write(HIDDEN, dict(h, **{box: key}) if on else h)


def acl_view(s):
    """The folder advisory, pending approvals, and policy blocks for CLIs used by enabled agents."""
    used = {a.get('connect', '')[:-4] for a in s['agents'] if a.get('enabled', True) and a.get('connect', '').endswith('-cli')}
    programs, settings = pinning.pending()
    v = {'open': (o := acls.acl_open()), 'programs': programs, 'policy_changes': settings,
         'policy': {n: w for n in pinning.SETTINGS if n in used and pinning.find(n) and (w := acls.policy(n))}}
    v['keys'] = {n: box_key(w) for n, w in v['policy'].items()}
    if o:
        v['keys']['acl'] = box_key(o)
    h = hidden_now()
    v['hidden'] = sorted(b for b, k in v['keys'].items() if h.get(b) == k)
    return v


def settings_view():
    """The settings for the page: key names only, never a key."""
    s = config.load()
    try:
        me = config.me()
    except Exception:
        me = None
    try:   # where the fleet pushes batch branches (common.fork): '' the C++ repo, else your fork; None: gh didn't say
        push = '' if config.can_push(s['cpp_repo']) else '%s/%s' % (me, s['cpp_repo'].split('/')[-1])
    except Exception:
        push = None
    try:   # git changed since you OK'd it (pinning.exe): the page still shows, with that OK at its top
        tools = board_payload.tools_change(s)
    except RuntimeError:
        tools = {}
    ks = config.keys()
    for a in s['agents']:
        a['routing_before'] = function_sizes.rules(a)
        if config.usage_url(a):
            a['metered'] = True
        a['keys'] = [{'name': k, 'set': bool(ks.get(k))} for k in a.get('keys', [])]
    names, kn = {a['name'] for a in s['agents']}, {k['name'] for a in s['agents'] for k in a['keys']}
    with page_state.LOCK:
        sizes = page_state.LATEST.get('sizes', [])
    return {'bands': function_sizes.BANDS, 'sizes': sizes, 'settings': s, 'presets': config.PRESETS,
            'stack_cores': {'have': os.cpu_count() or 4, **{c: stack_search.cores(c) for c in stack_search.CPU}},
            'registers_off': stack_search.registers_off(s),   # why a register search can't run on this PC, or ''
            'me': me, 'push': push, 'jobs': JOBS, 'running': fleet_running(),
            # the map's asks: OK them here (an agent's that is gone, nothing)
            'wait': {k: map_commands.shown(x) for k, x in map_commands.waits().items() if k in names or k[4:] in names and k.startswith('cli_')
                     or k[3:] in names and k.startswith('lm_') or k[6:] in names and k.startswith('model_')
                     or k.startswith(('add_', 'pair_')) or k.startswith('addkey_') and x.get('agent') in names
                     or k[5:] in kn and k.startswith('drop_') or k in ('cpp_repo', 'rust_repo', 'portal_port', 'path_xdk', 'path_image')},
            'tools': tools,   # the team's tools/ changed since you OK'd it: the fleet waits for your OK here
            'browsers': browsers.found(),   # what "Open pages in" offers: the popular ones installed here
            # (the folder check, acl_view, is /api/acl: it takes seconds the first time, and nothing else waits for it)
            'map': map_pairing.map_state()}   # this PC's sign-in to the map (never its token), and its lock's fingerprint


def map_wait(name, ok, seen=None):
    """OK (or No) on this page for one of the map's asks (map_commands.waits): it is done only now, as asked then. An OK
    carries the ask as the page showed it; one the map changed since is refused, so the OK can't approve what wasn't shown."""
    w, s = map_commands.waits(), config.load()
    x = w.pop(name, None)
    if x and ok and map_commands.shown(x) != seen:
        raise ValueError('that ask changed since this page showed it: look at it again')
    if x and name.startswith('pair_'):   # a PC paired as you after this one: OK or No goes to the map, both ways
        try:
            map_pairing.pair_ok(x['id'], ok)
        except RuntimeError as e:   # the ask stays; try again
            raise ValueError(str(e)) from None
        return map_commands.waits(w)
    if x and ok and name in ('cpp_repo', 'rust_repo', 'portal_port'):
        save_settings({name: x['value']})
    elif x and ok and name in ('path_xdk', 'path_image'):
        save_settings({name[5:]: x['value']})
    elif x and ok and name.startswith('drop_'):   # a key removed, as the map asked
        drop_key(x['agent'], x['key'])
    elif x and ok and name.startswith('add_'):   # an AI app on this PC, added as the map asked
        save_settings({'agents': map_commands.add_agent(s['agents'], config.PRESETS, x['preset'])[0]})
    elif x and ok and name.startswith('addkey_'):   # a key typed on the map, locked to this PC: opened and saved only now
        a = next((a for a in s['agents'] if a['name'] == x['agent']), None)
        if not a or board_payload.dest(a) != x['to'] or board_payload.model(a) != x['model']:
            raise ValueError("%s's address or model changed since the map sent that key: press No, and type it again" % x['agent'])
        o = map_keylock.unseal(x['kid'], x['ct'])
        if not isinstance(o, dict) or o.get('agent') != a['name'] or o.get('to') != x['to'] or not isinstance(o.get('key'), str):
            raise ValueError('that key did not open: press No, and type it again')
        save_key(a['name'], o['key'])
    elif x and ok and name.startswith('model_'):   # an agent with keys: its new model, as the map asked
        a = next((a for a in s['agents'] if a['name'] == name[6:]), None)
        if not a:
            raise ValueError('%s is gone' % name[6:])
        if board_payload.dest(dict(a, api_model=x['api_model'])) != board_payload.dest(a):   # where its keys go: only its card here changes that
            raise ValueError("that model would send %s's keys elsewhere now: change it in its card here" % a['name'])
        save_settings({'agents': [dict(b, api_model=x['api_model']) if b is a else b for b in s['agents']]})
    elif x and ok:   # an agent's new connection (cli_<name>), LiteLLM model (lm_<name>) or address (<name>)
        n = name.removeprefix('cli_') if name.startswith('cli_') else name.removeprefix('lm_')
        a = next((a for a in s['agents'] if a['name'] == n), None)
        if not a:
            raise ValueError('%s is gone' % n)
        if a.get('keys'):
            raise ValueError('%s has keys now: change it in its card here' % a['name'])
        new = {'connect': x['connect']} if name.startswith('cli_') else {k: x[k] for k in ('connect', 'litellm_model', 'api_model') if k in x} \
            if name.startswith('lm_') else {'base_url': x['base_url']}
        if name.startswith('lm_') and 'route' in x and board_payload.route(dict(a, **new)) != x['route']:   # its card changed since
            raise ValueError("%s's LiteLLM route would not be %s now: look at it again" % (n, x['route'] or '(none)'))
        save_settings({'agents': [dict(b, **new) if b is a else b for b in s['agents']]})
    map_commands.waits(w)


RUNNING = [0, [], {}]   # when read, what, and since when each runs: the settings page polls every 2 s, PowerShell takes about one


def fleet_running():
    """Agents whose fleet process runs (fleet.py --status's view, from this portal's process list)."""
    if time.time() - RUNNING[0] < 5:
        return RUNNING[1]
    try:
        procs = sessions.processes()
    except Exception:
        return []
    out, since = [], {}
    for r in procs:
        c = (r.get('CommandLine') or '').replace('\\', '/')
        m = re.search(r'--fleet\s+"?(\w+)=', c)
        if m and config.HERE + '/fleet.py' in c:
            out.append(m.group(1))
            since[m.group(1)] = max(since.get(m.group(1), 0), sessions.created_at(r))
    RUNNING[:] = [time.time(), sorted(set(out)), since]
    return RUNNING[1]


SETTINGS_LOCK = threading.Lock()


def save_routing(body):
    with SETTINGS_LOCK:
        s = config.load()
        agent = next((a for a in s['agents'] if a['name'] == body.get('agent') and not a.get('helps')), None)
        if not agent:
            raise ValueError('Choose an existing claiming agent.')
        if body.get('previous') != function_sizes.rules(agent):
            raise ValueError('Routing changed in another window. Press Reset to review the latest rules.')
        function_sizes.apply(agent, body, s['agents'], agent)
        config.save(s)
        return function_sizes.rules(agent)


def save_settings(new):
    with SETTINGS_LOCK:
        _save_settings(new)


def save_cutoffs(cutoffs):
    """Save the Agents page's remaining-usage stop thresholds (settings.json usage_cutoffs)."""
    cleaned = cli_limits.clean_cutoffs(cutoffs)
    with SETTINGS_LOCK:
        s = config.load()
        s['usage_cutoffs'] = cleaned
        config.save(s)
    return cli_limits.cutoffs({'usage_cutoffs': cleaned})


def save_key(agent, value):
    """Add a key and record it on the agent in one locked step. config.add_key reads and writes both
    keys.json and settings.json; without this lock, two concurrent /api/key calls (double-click, two tabs,
    retry-in-flight) can lose a key value or desync the two files."""
    with SETTINGS_LOCK:
        return config.add_key(agent, value)


def drop_key(agent, name):
    """Remove a key and update the agent in one locked step. Same race as save_key without the lock."""
    with SETTINGS_LOCK:
        config.drop_key(agent, name)


AGENT_FIELDS = ('preset', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'litellm_params',
                'max_tokens', 'jobs', 'batch', 'enabled', 'helps', 'loop', 'harness_profile', 'runs', 'early_stop', 'max_bytes', 'pr_rows',
                'ramp', 'rolling', 'cpu_preflight', 'stack_search', 'cli_session', 'claude_alias',
                'share_near', 'near_pct', 'near_priority', 'adaptive', 'stream', 'effort',
                'register_search', 'usd_per_hour', *HELP)


def _updated_agent(agent, patch):
    """Merge named edits while holding SETTINGS_LOCK. A route replaces just one size's first/miss pair."""
    allowed = (set(AGENT_FIELDS) - {'max_bytes'}) | {'size_bands', 'routes'}
    if not isinstance(patch, dict) or set(patch) - allowed:
        raise ValueError('Use editable agent fields only for %s. Names and keys are separate.' % agent['name'])
    for key in ('enabled', 'rolling', 'adaptive', 'share_near', 'stream', 'cpu_preflight', 'cli_session', 'register_search'):
        if key in patch and not isinstance(patch[key], bool):
            raise ValueError('%s: %s must be true or false.' % (agent['name'], key))
    for key in ('api_model', 'model', 'litellm_model', 'base_url', 'preset', 'connect', 'helps', 'claude_alias'):
        if key in patch and not isinstance(patch[key], str):
            raise ValueError('%s: %s must be text.' % (agent['name'], key))
    result = {**agent, **patch}
    if 'size_bands' in patch or 'routes' in patch:
        bands = function_sizes.selected(result)
        result['size_bands'] = bands
        routes = {k: v for k, v in agent.get('routes', {}).items() if k in bands}
        if 'routes' in patch:
            if not isinstance(patch['routes'], dict) or set(patch['routes']) - set(bands):
                raise ValueError('Routes must refer to selected sizes.')
            if not patch['routes']:
                routes.clear()
            for k, route in patch['routes'].items():
                if route is None:
                    routes.pop(k, None)
                else:
                    routes[k] = route
        result['routes'] = routes
    return result


def _save_settings(new):
    """Paths and agents from the page; each agent keeps the key names stored for it (keys change only through /api/key)."""
    s = config.load()
    old = {a['name']: a for a in s['agents']}
    updates = new.get('agent_updates')
    if 'agent_updates' in new:
        if 'agents' in new or not isinstance(updates, dict) or set(updates) - set(old):
            raise ValueError('Use agent_updates with existing agent names only, separately from agents.')
        new = dict(new, agents=[_updated_agent(a, updates[a['name']]) if a['name'] in updates else a for a in s['agents']])
    for k in ('cpp_repo', 'rust_repo', 'xdk', 'image', 'files'):
        if k in new:
            s[k] = str(new[k]).strip().strip('"').replace('\\', '/')
    for k in ('portal_port', 'max_prs'):
        if str(new.get(k, '')).strip():
            s[k] = int(new[k])
    if 'report_to_map' in new:   # report.py reads it every 3 s: no restart
        s['report_to_map'] = new['report_to_map'] is True
    if 'held_popups' in new:   # pr_alerts reads it each minute: no restart
        s['held_popups'] = new['held_popups'] is True
    if 'record_fixes' in new:   # fix_record reads it at each match: no restart
        if not isinstance(new['record_fixes'], bool):
            raise ValueError('Record what closed each match: must be true or false')
        s['record_fixes'] = new['record_fixes']
    if 'browser' in new:   # start.cmd's window reads it at each page-number key: no restart
        name = str(new['browser'] or '').strip().lower()
        if name and name not in browsers.NAMES:
            raise ValueError('Open pages in: choose a browser from the list, or the default browser.')
        s['browser'] = name
    if 'stack_cpu' in new:   # stack_search reads it before each search: no restart
        if new['stack_cpu'] not in stack_search.CPU:
            raise ValueError('CPU for deep search: choose auto, 25, 50 or 75')
        s['stack_cpu'] = new['stack_cpu']
    if 'usage_cutoffs' in new:
        s['usage_cutoffs'] = cli_limits.clean_cutoffs(new['usage_cutoffs'])
    if 'update_channel' in new:   # Settings > Update (updater.py) reads it when it checks
        if new['update_channel'] not in ('stable', 'beta'):
            raise ValueError('the update channel is stable or beta')
        s['update_channel'] = new['update_channel']
    if 'agents' in new:
        agents, seen = [], set()
        for a in new['agents']:
            name = str(a.get('name', '')).strip().lower()
            if not NAME.match(name) or name in seen:
                raise ValueError('agent name "%s": use 1-16 lowercase letters and digits, starting with a letter, each name once' % name)
            if a.get('connect') not in ('direct', 'litellm', 'claude-cli', 'codex-cli', 'opencode-cli', 'agy-cli'):
                raise ValueError('agent %s: unknown connection %r' % (name, a.get('connect')))
            seen.add(name)
            if updates is not None and name not in updates:
                agents.append(a)
                continue
            b = {k: a[k] for k in AGENT_FIELDS if k in a}
            if b.get('harness_profile', 'auto') not in config.HARNESS_PROFILES:
                raise ValueError('agent %s: unknown harness profile' % name)
            if b.get('harness_profile') == 'auto':
                del b['harness_profile']
            if b.get('loop') != 'search':
                b.pop('loop', None)   # harness.py's own loop
            for key in ('cpu_preflight', 'cli_session', 'register_search'):
                if key in b and not isinstance(b[key], bool):
                    raise ValueError('agent %s: %s must be true or false' % (name, key))
            if b.get('stack_search', stack_search.DEFAULT) not in stack_search.LEVELS:
                raise ValueError('agent %s: stack_search must be one of %s' % (name, ', '.join(stack_search.LEVELS)))
            for key in ('stack_search', 'register_search'):
                if key in old.get(name, {}):
                    b.setdefault(key, old[name][key])   # keep a choice when a client omits it
            if b.get('adaptive') is not True or b['connect'].endswith('-cli'):
                b.pop('adaptive', None)   # `jobs` rows at once
            if b.get('rolling') is not True:
                b.pop('rolling', None)   # one claim and one PR per batch
            if 'share_near' in b and not isinstance(b['share_near'], bool):
                raise ValueError('agent %s: share_near must be true or false' % name)
            if old.get(name, {}).get('share_near') is False:
                b.setdefault('share_near', False)   # keep an opt-out when a client omits the switch
            if 'near_priority' in b and b['near_priority'] not in function_sizes.NEAR_PRIORITY:
                raise ValueError('agent %s: near_priority must be one of %s' % (name, ', '.join(function_sizes.NEAR_PRIORITY)))
            if (old.get(name, {}).get('near_priority') in function_sizes.NEAR_PRIORITY
                    and old[name]['near_priority'] != 'near'):
                b.setdefault('near_priority', old[name]['near_priority'])   # keep a choice when a client omits it
            if b.get('stream') is not True:
                b.pop('stream', None)
            claude_extra = b['connect'] == 'claude-cli' and b.get('effort') == 'xhigh'
            agy_extra = b['connect'] == 'agy-cli' and b.get('effort') in ('none', 'xhigh')
            if b.get('effort') not in ('low', 'medium', 'high', 'max') and not (claude_extra or agy_extra):
                b.pop('effort', None)   # not sent
            if str(b.get('usd_per_hour', '')).strip():
                b['usd_per_hour'] = float(b['usd_per_hour'])
                if not 0 <= b['usd_per_hour'] < 1e6:
                    raise ValueError('agent %s: dollars an hour takes a number, 0 for no limit' % name)
            else:
                b.pop('usd_per_hour', None)
            b['helps'] = str(b.get('helps') or '').strip().lower()
            if b['helps'] and (b['helps'] == name or not NAME.match(b['helps'])):
                raise ValueError('agent %s: "helps" takes another agent\'s name, or nothing' % name)
            if not b['helps']:
                del b['helps']
            for k in ('jobs', 'batch', 'max_tokens', 'runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', *HELP):
                if str(b.get(k, '')).strip():
                    b[k] = int(b[k])
                else:
                    b.pop(k, None)   # an empty box means the default
            if not 0 <= b.get('runs', 0) <= 1000:
                raise ValueError('agent %s: tries per function takes a number up to 1000, or nothing' % name)
            if not 0 <= b.get('early_stop', 0) <= 1000:
                raise ValueError('agent %s: stop early takes a number of tries up to 1000, or nothing' % name)
            if not 0 <= b.get('max_bytes', 0) <= 100000:
                raise ValueError('agent %s: biggest function takes a number of bytes up to 100000, or nothing' % name)
            if not 0 <= b.get('pr_rows', 0) <= 200:
                raise ValueError('agent %s: matches per PR takes a number up to 200, or nothing' % name)
            if not 0 <= b.get('ramp', 0) <= 60:
                raise ValueError('agent %s: ramp up on start takes a number of minutes up to 60 (0: off), or nothing for %d' % (name, config.RAMP))
            if str(b.get('near_pct', '')).strip():   # a whole percent, 1 to 100; empty: 80
                if isinstance(b['near_pct'], bool) or not re.fullmatch(r'\d{1,3}', str(b['near_pct']).strip()) or not 1 <= int(b['near_pct']) <= 100:
                    raise ValueError('agent %s: share near misses at or above takes a whole percent from 1 to 100, or nothing' % name)
                b['near_pct'] = int(b['near_pct'])
            else:
                b.pop('near_pct', None)
            for k, (lo, hi, what) in HELP.items():
                if not lo <= b.get(k, lo) <= hi:
                    raise ValueError('agent %s: %s takes a number from %d to %d, or nothing' % (name, what, lo, hi))
            b.update(name=name, keys=old.get(name, {}).get('keys', []))
            # set by hand (fleet.py past_stop, search.py), or a page from before `runs` and the ones after it: keep them
            for k in ('stop_at', 'runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', 'near_pct', 'local_tries', *HELP):
                if k in old.get(name, {}) and not (k in ('runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', 'near_pct', *HELP) and k in a):
                    b[k] = old[name][k]
            if updates is not None:
                # Preserve unmentioned settings, including hand-edited options and key references.
                fields = set(updates[name])
                b = {**{k: v for k, v in old[name].items() if k not in fields}, **{k: v for k, v in b.items() if k in fields}}
            claude_accounts.apply(b, old.get(name, {}))
            agents.append(b)
        for a, b in zip(new['agents'], agents):
            before = old.get(b['name'], {})
            if updates is not None and b['name'] not in updates:
                b = b.copy()   # validate incoming routes against the new destinations without changing this entry
            # A separate Agents tab can save just this route while the Settings form is open.
            if before and 'routing_before' in a and a['routing_before'] != function_sizes.rules(before):
                if a['routing_before'] != function_sizes.rules(a):
                    raise ValueError('Routing for %s changed elsewhere. Reload Settings to review it.' % b['name'])
                a = before
            if not before and not a.get('helps') and not {'size_bands', 'min_bytes', 'max_bytes'}.intersection(a):
                initial = function_sizes.suggested(a)
                if initial is not None:
                    a = dict(a, size_bands=initial)
            if 'size_bands' in a or 'size_bands' in before:
                function_sizes.apply(b, a if 'size_bands' in a else before, agents, before)
            elif 'routes' in a:
                raise ValueError('Select function sizes before routing work.')
            elif 'min_bytes' in before:
                b['min_bytes'] = before['min_bytes']
        s['agents'] = agents
    config.save(s)


def run_job(name, fn):
    """Run fn(say) in the background; the page polls /api/settings and shows its log lines as they come."""
    if JOBS.get(name, {}).get('running'):
        return
    j = JOBS[name] = {'running': True, 'log': [], 'result': None, 'started': time.time()}

    def go():
        try:
            j['result'] = fn(lambda line: j['log'].append(config.scrub(line)))
        except Exception as e:
            j['log'].append(config.scrub('error: %s' % e))
        j['running'] = False
    threading.Thread(target=go, daemon=True).start()


def test_agent(name, say):
    """One tiny request to the agent's first worker, through the same code the fleet uses."""
    from lsc4fleet.matching import harness, model_calls
    harness.BACKENDS.clear()
    harness.BACKENDS.update(config.workers())
    w = next((w for w, i in harness.BACKENDS.items() if i['agent'] == name), None)
    if not w:
        raise RuntimeError('%s is not enabled or has no key yet' % name)
    i = harness.BACKENDS[w]
    if i['port'] and not sessions.port_open(i['port']):
        argv, d, env = litellm_proxies.proxy_argv(w, i)
        say('starting its LiteLLM proxy on :%d (the first start downloads LiteLLM, up to a few minutes)' % i['port'])
        runner.launch(argv, d, d + '/proxy.log', env)
        for _ in range(120):
            if sessions.port_open(i['port']):
                break
            time.sleep(2)
        else:
            raise RuntimeError('the proxy did not answer; read state/%s/proxy.log' % w)
    say('asking %s (%s) for one word' % (w, i['model']))
    t0, usage = time.time(), [0, 0]
    reply = model_calls.ask(w, [{'role': 'user', 'content': 'Reply with the single word: ok'}], usage, test_cli=True)
    say('answered in %.1f s: %r (%d tokens in, %d out)' % (time.time() - t0, reply.strip()[:80], *usage))
    return True


def dry_run(name, say):
    """nextbatch's own pick for this agent, posting nothing: shows the rows it would claim, or why it refuses."""
    i = next((i for i in config.workers().values() if i['agent'] == name), None)
    if not i:
        raise RuntimeError('%s is not enabled' % name)
    # the Rust clone is the fleets' too: a claim's fetch and checkout never run while this one does
    from lsc4fleet.core import common
    from lsc4fleet.batches import claiming
    if os.path.exists(common.STATE_DIR + '/fleet-rn.lock'):
        say("waiting for the fleet's claim to finish (it holds the Rust repo's clone)")
    with common.RUST_CLONE_LOCK, common.flock('fleet-rn', claiming.CLAIM_STALE):
        say('git fetch of the Rust repo, then nextbatch reads every open C++ issue (under a minute)')
        config.git('fetch', '-q', 'origin', 'main', cwd=config.RUST_CLONE)
        if held := tools_hold.tools_held():   # the team changed tools/: none of it runs until you OK it on this page
            say("not run: the %s tools/, HOW-TO-MATCH.md or matches.csv flags changed since you OK'd them. "
                "OK them at the top of this page first." % ' and '.join(
                {'cpp': "C++ repo's", 'rust': "Rust repo's"}[w] for w in held))
            return False
        agent = function_sizes.for_agent(name)
        ranges = function_sizes.ranges(agent)
        if not ranges:
            say('No sizes selected. New claims are off.')
            return True
        with tools_hold.rust_stage() as (root, env, _):
            with open(root + '/tools/nextbatch.py', encoding='utf-8') as f:
                src, applied = claiming.picker_source(f.read(), ranges=ranges,
                                                      near_priority=function_sizes.near_priority(agent))
            if not applied:
                raise RuntimeError('Upstream picker changed. Review the size filters.')
            tool = root + '/tools/.nextbatch-fleet.py'
            with open(tool, 'x', encoding='utf-8', newline='\n') as f:
                f.write(src)
            r = subprocess.run([config.PY, '-I', tool, '--cpp', '--count', '20', '--agent', name, '--model=' + i['model'],
                                '--dry-run'], cwd=config.HERE, capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=1200, creationflags=page_state.NOWIN, env=env)
    for l in (r.stdout + r.stderr).strip().splitlines()[-40:]:
        say(l)
    return r.returncode == 0


def programs_held(what):
    """Windows start and setup jobs wait for program approval."""
    if os.name == 'nt' and pinning.pending()[0]:
        raise ValueError("%s: review the program changes on this PC's settings page." % what)


def fleet_cmd(*args):
    r = subprocess.run([config.PY, '-I', config.HERE + '/fleet.py', *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=120, creationflags=page_state.NOWIN)
    return (r.stdout + r.stderr).strip()


def quit_all():
    """KILL FLEET PROGRAM (also Ctrl+C or closing start.cmd's window, and stop.bat): every fleet, then this page. A fleet
    would start the page again, so the fleets go first; the page goes whatever --stop did."""
    try:
        fleet_cmd('--stop')
    finally:
        os._exit(0)
