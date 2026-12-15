"""Starting, stopping and watching the fleet's processes: one per agent, the LiteLLM proxies and the portal
(fleet.py --up, --stop, --restart, --status, --portal)."""
import collections, glob, json, os, re, socket, subprocess, sys, time
from lsc4fleet.core import config
from lsc4fleet.matching import harness, helper
from lsc4fleet.core import pinning, runner
from lsc4fleet.matching import litellm_proxies
from lsc4fleet.core import common


def port_up(port):
    try:
        socket.create_connection(('127.0.0.1', port), 2).close()
        return True
    except OSError:
        return False


def proxy_up(key):
    port = harness.BACKENDS[key]['port']   # only LiteLLM workers have a proxy; direct and CLI workers are always "up"
    return not port or port_up(port)


def fleets():
    """What --up starts: {agent: its fleet.py arguments}, one process per enabled agent; the first keeps the portal up."""
    ws, out = harness.BACKENDS, {}
    for a in common.SETTINGS['agents']:
        mine = [w for w, i in ws.items() if i['agent'] == a['name']]
        if mine and not a.get('helps'):   # a helper claims nothing: it runs inside the fleet it helps
            out[a['name']] = ['--wt', config.CPP_CLONE, '--fleet', '%s=%s:%d:%d' % (a['name'], ','.join(mine), int(a.get('batch', 100)),
                                                                             int(a.get('jobs', 2)))] + (['--keep-portal'] if not out else [])
    return out


KEEP_PORTAL = False
PORTAL = (config.HERE + '/scripts/server.py', int(common.SETTINGS['portal_port']))


launch = runner.launch


def start_portal():
    return launch([common.PY, '-I', PORTAL[0]], config.HERE, common.STATE_DIR + '/portal.log')


def revive_portal():
    """The portal, started by a process of its own that ends: as this fleet's child it would go with it when stop() ends
    the fleet's whole process tree, and the Stop button runs in the portal: the fleets after this one then kept running."""
    return launch([common.PY, '-I', config.HERE + '/fleet.py', '--portal'], config.HERE, common.STATE_DIR + '/portal-start.log')


def start_proxy(k):
    argv, d, env = litellm_proxies.proxy_argv(k, harness.BACKENDS[k])
    return launch(argv, d, d + '/proxy.log', env)


def services():
    """name -> (port, how to start it): every LiteLLM proxy this fleet's keys use, and the portal."""
    out = {k: (harness.BACKENDS[k]['port'], lambda k=k: start_proxy(k)) for ag in common.AGENTS for k in [*ag.keys, *helper.helpers(ag.name)]
           if harness.BACKENDS[k]['port']}
    if KEEP_PORTAL:
        out['portal'] = (PORTAL[1], revive_portal)
    return out


def keepup():
    """Restart a proxy or the portal that has been down for 30 s; again every 3 minutes while it stays down."""
    down = collections.Counter()
    while True:
        for name, (port, start) in services().items():
            down[name] = 0 if port_up(port) else down[name] + 1
            if down[name] in (1, 14, 26, 38):
                ag = next((g for g in common.AGENTS if name in g.keys), None)
                note = '%s on :%d was down; started it again (about 30 s to answer)' % (name, port)
                common.doing(ag, note) if ag else common.log(note)
                try:
                    start()
                except OSError as e:   # its log still held by the dying copy, or uv missing: try again at the next mark
                    common.log('%s: could not start it: %s' % (name, e))
            elif down[name] == 0 and ag_note(name):
                common.doing(ag_note(name), None)
        time.sleep(15)


def ag_note(name):
    """The agent whose card says this proxy was restarted, while it still says so."""
    ag = next((g for g in common.AGENTS if name in g.keys), None)
    return ag if ag and common.ACTIVITY.get(ag.name, [''])[0].startswith(name + ' on :') else None


def running(name=None):
    """PIDs of fleet.py runs, of one fleet when name is given (the venv launcher and its python both count)."""
    if os.name != 'nt':   # macOS/Linux: ps, from the system's own folder
        ps = subprocess.run(['/bin/ps', '-axww', '-o', 'pid=,command='], capture_output=True, text=True).stdout.splitlines()
        out = [l.strip() for l in ps if '%s/fleet.py' % config.HERE in l and re.search(r'--fleet\b', l)]
        return [int(l.split()[0]) for l in out if l and int(l.split()[0]) != os.getpid()
                and (not name or re.search(r'--fleet\s+"?%s=' % re.escape(name), l))]
    out = subprocess.run([pinning.exe('powershell'), '-NoProfile', '-Command', "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                          "? { $_.CommandLine -like '*%s/fleet.py*' -and $_.CommandLine -match '--fleet' } | "
                          "ForEach-Object { '' + $_.ProcessId + ' ' + $_.CommandLine }" % config.HERE.replace("'", "''")],
                         capture_output=True, text=True, creationflags=config.NOWIN, env=pinning.ps_env()).stdout.splitlines()
    return [int(l.split()[0]) for l in out if l.strip() and (not name or re.search(r'--fleet\s+"?%s=' % name, l))]


def up():
    if not fleets():
        print('no agent is set up: add one on the settings page'); return
    if any(i.get('connect') == 'litellm' for i in harness.BACKENDS.values()):   # here, once, before the fleets start their proxies
        try:
            litellm_proxies.litellm_exe(install=True)
            print('LiteLLM is installed as litellm-requirements.txt pins it (every package checked by its hash)')
        except (OSError, subprocess.SubprocessError) as e:
            print('LiteLLM could not be installed, so its agents will not start: %s' % e)
    for name, args in fleets().items():
        pids = running(name)
        if pids:
            print('%s fleet already running (pids %s)' % (name, ' '.join(map(str, pids))))
        else:
            print('starting the %s fleet: pid %d; log state/fleet-%s.log' % (
                name, launch([common.PY, '-I', config.HERE + '/fleet.py', *args], config.HERE, '%s/fleet-%s.log' % (common.STATE_DIR, name)), name))
    print('each starts its proxies that are down within 30 s (the first also the portal); python -I fleet.py --status to look')


def portal(open_page=False):
    url = 'http://127.0.0.1:%d' % PORTAL[1]
    if port_up(PORTAL[1]):
        print('portal already up on ' + url)
    else:
        print('portal started (pid %d) on %s' % (start_portal(), url))
        for _ in range(40):   # about 10 s for it to listen
            if port_up(PORTAL[1]):
                break
            time.sleep(0.25)
    # what listens there must prove it is this app's own, started by you, before its page gets the pass: another program,
    # maybe another account's on this PC, could hold the port
    if (open_page or port_up(PORTAL[1])) and not config.ours(PORTAL[1]):
        sys.exit("port %d on this PC doesn't answer as this app's own settings page: another program (maybe another account's) "
                 "has it, or the page didn't start (state/portal.log). Nothing was opened. Stop that program, or set another "
                 "portal_port in settings.json, then run start.cmd again." % PORTAL[1])
    if open_page:   # this PC's own settings page, with this start's pass after '#' (the page keeps it; it's never logged),
        import webbrowser   # and the map's Fleet tab, where you set it all up and drive it
        s = config.load()
        webbrowser.open(url + '/settings.html#' + config.portal_token(PORTAL[1]))
        if s.get('report_to_map'):
            webbrowser.open(s['map_url'] + '#fleet')


def restart(name):
    stop(name)
    time.sleep(2)
    up()


def stop(name=None):
    """Stop one fleet, or every fleet (each whole process tree: workers' compiles and a running full check too), and free
    the locks it held. Its running rows go back in its queue when it starts again."""
    pids = running(name)
    if os.name != 'nt' and pids:   # macOS/Linux: every process under it, each with its process group (a compile, the full
        import signal              # check: run_tree starts each in a group of its own, which the fleet's group doesn't reach)
        kids = collections.defaultdict(list)
        for l in subprocess.run(['/bin/ps', '-axo', 'pid=,ppid='], capture_output=True, text=True).stdout.splitlines():
            p, pp = map(int, l.split())
            kids[pp].append(p)
        tree, todo = [], list(pids)
        while todo:
            p = todo.pop()
            tree.append(p)
            todo += kids[p]
        for p in reversed(tree):   # (children first, so none is left with no parent to end it)
            for kill in (lambda: os.killpg(os.getpgid(p), signal.SIGTERM), lambda: os.kill(p, signal.SIGTERM)):
                try:
                    kill()
                except OSError:
                    pass
    for pid in pids:
        if os.name != 'nt':
            continue
        subprocess.run([pinning.exe('taskkill'), '/PID', str(pid), '/T', '/F'], capture_output=True)
    for f in glob.glob(common.STATE_DIR + '/*.lock'):
        try:
            if int((open(f).read().split() or ['0'])[0]) in pids:
                os.remove(f)
                print('freed %s' % os.path.basename(f))
        except (OSError, ValueError):
            pass
    print('stopped the %s fleet (pids %s)' % (name or 'every', ' '.join(map(str, pids)) or 'none'))


def status():
    for name in fleets():
        pids = running(name)
        print('%s fleet: %s' % (name, 'running (pids %s)' % ' '.join(map(str, pids)) if pids else 'NOT running: python -I fleet.py --up'))
    st = {}
    for f in glob.glob(common.STATE_DIR + '/fleet-state-*.json'):
        one = json.load(open(f, encoding='utf-8'))
        st.update((k, v) for k, v in one.items() if not k.startswith('_'))
        st.setdefault('_activity', {}).update(one.get('_activity', {}))
    ports = {k: v['port'] for k, v in harness.BACKENDS.items() if v['port']}
    if ports:
        print('proxies: ' + '  '.join('%s :%d %s' % (k, p, 'up' if port_up(p) else 'DOWN') for k, p in ports.items()))
    print('portal :%d %s' % (PORTAL[1], 'up' if port_up(PORTAL[1]) else 'DOWN'))
    for name, batches in st.items():
        if name.startswith('_'):
            continue
        for b in batches[-3:]:
            res = b['results'].values()
            print('%s batch %d: %d rows, %d done, %d exact, %d running, %d queued%s%s' % (
                name, b['num'], len(b['rows']), len(res), sum(r['exact'] for r in res), len(b['running']), len(b['queue']),
                ', PR #%s' % b['pr'] if b['pr'] else '', '' if not b['final'] else ' (settled)' if b.get('settled') else ' (PR open, tail running)'))
        act = st.get('_activity', {}).get(name)
        if act:
            print('  %s: %s (for %d min)' % (name, act[0], (time.time() - act[1]) // 60))
    for name in fleets():
        f = '%s/fleet-%s.log' % (common.STATE_DIR, name)
        tail = open(f, encoding='utf-8', errors='replace').read().splitlines()[-200:] if os.path.exists(f) else []
        errs = [l for l in tail if re.search(r'Traceback|Error|error', l)][-3:]
        print('recent errors in fleet-%s.log:' % name if errs else 'no errors in the last 200 lines of fleet-%s.log' % name,
              *errs, sep='\n  ')
