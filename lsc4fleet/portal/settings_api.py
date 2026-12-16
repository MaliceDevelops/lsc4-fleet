"""The settings page's API: settings.json and keys.json read and saved (keys never sent back), warnings you
hide, folder-permission and map OKs, the long jobs (set up, check, test an agent, dry run), and starting or stopping
the fleet."""
import hashlib, json, os, re, subprocess, threading, time
from lsc4fleet.core import acls, config, pinning, runner
from lsc4fleet.matching import litellm_proxies
from lsc4fleet.batches import tools_hold
from lsc4fleet.portal import page_state, sessions
from lsc4fleet.map import board_payload, map_commands, map_keylock, map_pairing


def check_line(r):
    """One row of config.check (item, ok or None, detail) as the job's log has it; settings.js reads these lines."""
    return '\u2026 ' + r[0] if r[1] is None else '%s %s  %s' % ('ok' if r[1] else 'NO', r[0], r[2])


HELP = {'close': (1, 50, 'close misses only'), 'close_pct': (0, 99, 'or at least matched'), 'group': (1, 10, 'functions per conversation'),
        'turns': (1, 30, 'replies per conversation'),
        'keep': (0, 95, 'keep of the 5-hour limit'), 'keep_week': (0, 95, 'keep of the weekly limit')}   # an agent that `helps` another: helper.py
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
    """The warning boxes at the settings page's top: this app's folder, code or keys that other accounts on this PC can
    change (said plainly, with the fix), and what Codex and OpenCode each wait for (an admin's step or your OK), each
    only while an enabled agent uses it. keys: each box's box_key; hidden: the ones you hid, as they say now (the folders
    box: while your OK covers what it lists, so a file this app makes in a folder you OK'd doesn't open it again)."""
    used = {a.get('connect', '')[:-4] for a in s['agents'] if a.get('enabled', True) and a.get('connect', '').endswith('-cli')}
    v = {'open': (o := acls.acl_open()), 'ok': acls.acl_ok(o), 'home': os.path.expanduser('~'),
         'policy': {n: w for n in pinning.SETTINGS if n in used and pinning.find(n) and (w := acls.policy(n))}}
    v['keys'] = dict({n: box_key(w) for n, w in v['policy'].items()}, **({'acl': box_key(o)} if o else {}))
    h = hidden_now()
    v['hidden'] = sorted(b for b, k in v['keys'].items() if (h.get(b) == k if b != 'acl' else b in h and v['ok']))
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
        a['keys'] = [{'name': k, 'set': bool(ks.get(k))} for k in a.get('keys', [])]
    names, kn = {a['name'] for a in s['agents']}, {k['name'] for a in s['agents'] for k in a['keys']}
    return {'settings': s, 'presets': config.PRESETS, 'me': me, 'push': push, 'jobs': JOBS, 'running': fleet_running(),
            # the map's asks: OK them here (an agent's that is gone, nothing)
            'wait': {k: map_commands.shown(x) for k, x in map_commands.waits().items() if k in names or k[4:] in names and k.startswith('cli_')
                     or k[3:] in names and k.startswith('lm_') or k[6:] in names and k.startswith('model_')
                     or k.startswith(('add_', 'pair_')) or k.startswith('addkey_') and x.get('agent') in names
                     or k[5:] in kn and k.startswith('drop_') or k in ('cpp_repo', 'rust_repo', 'portal_port', 'path_xdk', 'path_image')},
            'tools': tools,   # the team's tools/ changed since you OK'd it: the fleet waits for your OK here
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
        config.drop_key(x['agent'], x['key'])
    elif x and ok and name.startswith('add_'):   # an AI app on this PC, added as the map asked
        save_settings({'agents': map_commands.add_agent(s['agents'], config.PRESETS, x['preset'])[0]})
    elif x and ok and name.startswith('addkey_'):   # a key typed on the map, locked to this PC: opened and saved only now
        a = next((a for a in s['agents'] if a['name'] == x['agent']), None)
        if not a or board_payload.dest(a) != x['to'] or board_payload.model(a) != x['model']:
            raise ValueError("%s's address or model changed since the map sent that key: press No, and type it again" % x['agent'])
        o = map_keylock.unseal(x['kid'], x['ct'])
        if not isinstance(o, dict) or o.get('agent') != a['name'] or o.get('to') != x['to'] or not isinstance(o.get('key'), str):
            raise ValueError('that key did not open: press No, and type it again')
        config.add_key(a['name'], o['key'])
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


def save_settings(new):
    """Paths and agents from the page; each agent keeps the key names stored for it (keys change only through /api/key)."""
    s, old = config.load(), {a['name']: a for a in config.load()['agents']}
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
    if 'agents' in new:
        agents, seen = [], set()
        for a in new['agents']:
            name = str(a.get('name', '')).strip().lower()
            if not NAME.match(name) or name in seen:
                raise ValueError('agent name "%s": use 1-16 lowercase letters and digits, starting with a letter, each name once' % name)
            if a.get('connect') not in ('direct', 'litellm', 'claude-cli', 'codex-cli', 'opencode-cli', 'agy-cli'):
                raise ValueError('agent %s: unknown connection %r' % (name, a.get('connect')))
            seen.add(name)
            b = {k: a[k] for k in ('preset', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'litellm_params',
                                   'max_tokens', 'jobs', 'batch', 'enabled', 'helps', 'loop', 'runs', 'early_stop', 'max_bytes', 'pr_rows',
                                   'ramp', 'rolling', 'share_near', 'near_pct', 'overnight', 'adaptive', 'stream', 'effort', 'usd_per_hour',
                                   *HELP) if k in a}
            if b.get('loop') != 'search':
                b.pop('loop', None)   # harness.py's own loop
            if b.get('adaptive') is not True or b['connect'].endswith('-cli'):
                b.pop('adaptive', None)   # `jobs` rows at once
            if b.get('rolling') is not True:
                b.pop('rolling', None)   # one claim and one PR per batch
            if b.get('share_near') is not True:
                b.pop('share_near', None)   # misses stay on this PC
            if b.get('overnight') is not True or name != 'muse':
                b.pop('overnight', None)   # the fleet's own loop, no Claude
            if b.get('stream') is not True:
                b.pop('stream', None)
            if b.get('effort') not in ('low', 'medium', 'high', 'max'):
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
            agents.append(b)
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
    reply = model_calls.ask(w, [{'role': 'user', 'content': 'Reply with the single word: ok'}], usage)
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
        say('git fetch of the Rust repo, then nextbatch reads every open C++ issue (about a minute)')
        config.git('fetch', '-q', 'origin', 'main', cwd=config.RUST_CLONE)
        if held := tools_hold.tools_held():   # the team changed tools/: none of it runs until you OK it on this page
            say("not run: the %s tools/, HOW-TO-MATCH.md or matches.csv flags changed since you OK'd them. "
                "OK them at the top of this page first." % ' and '.join(
                {'cpp': "C++ repo's", 'rust': "Rust repo's"}[w] for w in held))
            return False
        config.git('checkout', '-q', '--detach', 'origin/main', cwd=config.RUST_CLONE)
        r = subprocess.run([config.PY, '-I', config.RUST_CLONE + '/tools/nextbatch.py', '--cpp', '--count', '20', '--agent', name, '--model=' + i['model'],
                            '--dry-run'], cwd=config.HERE, capture_output=True, text=True, encoding='utf-8', errors='replace',
                           timeout=1200, creationflags=page_state.NOWIN, env=pinning.tool_env())   # (gh and git by name: see claiming.claim_rows)
    for l in (r.stdout + r.stderr).strip().splitlines()[-40:]:
        say(l)
    return r.returncode == 0


def acl_held(what):
    """Raises when others on this PC can change this app's folder, code, keys or state and this page hasn't OK'd that:
    every job (Check setup's test compile runs the clone's tools/match.py), Start and restart, from here or the map."""
    if (o := acls.acl_open()) and not acls.acl_ok(o):
        raise ValueError("%s: other accounts on this PC can change this app's folder, code, keys or state. "
                         "Fix that (the top of this PC's settings page says how), or press OK there once." % what)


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
