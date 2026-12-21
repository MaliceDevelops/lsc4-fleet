"""Starting, stopping and watching the fleet's processes: one per agent, the LiteLLM proxies and the portal
(fleet.py --up, --stop, --quit, --restart, --status, --portal), and start.cmd's window (--portal --open)."""
import collections, contextlib, glob, json, os, re, socket, subprocess, sys, time
from lsc4fleet.core import browsers, config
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
            if down[name] == 1 or down[name] >= 14 and (down[name] - 14) % 12 == 0:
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


def running(name=None, strict=False):
    """PIDs of fleet.py runs, of one fleet when name is given (the venv launcher and its python both count).
    strict: raise when the processes can't be listed, rather than find none."""
    def listed(cmd, **k):
        r = subprocess.run(cmd, capture_output=True, text=True, **k)
        if strict and r.returncode:
            raise RuntimeError('could not list the running processes')
        return r.stdout.splitlines()

    if os.name != 'nt':   # macOS/Linux: ps, from the system's own folder
        ps = listed(['/bin/ps', '-axww', '-o', 'pid=,command='])
        out = [l.strip() for l in ps if '%s/fleet.py' % config.HERE in l and re.search(r'--fleet\b', l)]
        return [int(l.split()[0]) for l in out if l and int(l.split()[0]) != os.getpid()
                and (not name or re.search(r'--fleet\s+"?%s=' % re.escape(name), l))]
    out = listed([pinning.exe('powershell'), '-NoProfile', '-Command',
                  "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                          "? { $_.CommandLine -like '*%s/fleet.py*' -and $_.CommandLine -match '--fleet' } | "
                          "ForEach-Object { '' + $_.ProcessId + ' ' + $_.CommandLine }" % config.HERE.replace("'", "''")],
                 creationflags=config.NOWIN, env=pinning.ps_env())
    return [int(l.split()[0]) for l in out if l.strip() and (not name or re.search(r'--fleet\s+"?%s=' % name, l))]


def release_idle(retry=False):
    """Opening the app gives back claims left 48 hours (batches/idle_release.py), in a process of its own: it writes the
    fleets' state files."""
    return launch([common.PY, '-I', config.HERE + '/fleet.py', '--release-idle', *(['retry'] if retry else [])],
                  config.HERE, common.STATE_DIR + '/idle.log')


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
    release_idle()   # for agents with no fleet: a portal already up doesn't look again
    print('each starts its proxies that are down within 30 s (the first also the portal); python -I fleet.py --status to look')


BANNER = """
██╗     ███████╗ ██████╗██╗  ██╗    ███████╗██╗     ███████╗███████╗████████╗
██║     ██╔════╝██╔════╝██║  ██║    ██╔════╝██║     ██╔════╝██╔════╝╚══██╔══╝
██║     ███████╗██║     ███████║    █████╗  ██║     █████╗  █████╗     ██║
██║     ╚════██║██║     ╚════██║    ██╔══╝  ██║     ██╔══╝  ██╔══╝     ██║
███████╗███████║╚██████╗     ██║    ██║     ███████╗███████╗███████╗   ██║
╚══════╝╚══════╝ ╚═════╝     ╚═╝    ╚═╝     ╚══════╝╚══════╝╚══════╝   ╚═╝
"""


def osc_links(env):
    """True in a terminal whose links (OSC 8) can carry a page's name: Windows Terminal (on Windows 11 also when a
    double-click hands start.cmd to it without WT_SESSION), Apple's Terminal from macOS 13, iTerm2, VS Code, WezTerm,
    Ghostty, kitty, Alacritty, foot, Konsole and GNOME's (VTE 0.50 on: GNOME Terminal, Tilix, Terminator, Xfce's).
    ponytail: a list, as terminals go; one not on it just shows whole addresses."""
    term, prog = env.get('TERM', ''), env.get('TERM_PROGRAM', '')
    if os.name == 'nt':
        return bool(env.get('WT_SESSION')) or prog == 'vscode' or sys.getwindowsversion().build >= 22000
    if prog == 'Apple_Terminal':
        import platform
        return int((platform.mac_ver()[0] or '0').split('.')[0]) >= 13
    return (prog in ('iTerm.app', 'vscode', 'WezTerm', 'ghostty') or bool(env.get('KONSOLE_VERSION'))
            or term in ('xterm-kitty', 'xterm-ghostty', 'alacritty', 'foot', 'foot-extra')
            or int(env.get('VTE_VERSION', '0') or 0) >= 5000)


def show_links(url, t, s):
    """start.cmd's window: the banner in a border, then each page as a link (no browser opens by itself). A terminal that
    has links (OSC 8) shows a page's name as the link: osc_links(); any other gets the whole address to Ctrl+click
    (Cmd+click on a Mac). Each of this PC's links carries the pass after '#' (never logged). Each row has a number:
    pressing it opens that page too (watch()), since a terminal opens a link only on Ctrl+click. Returns the links, in
    that order."""
    if os.name == 'nt':
        os.system('')   # the old Windows console: turn colour codes on
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(errors='replace')
    osc = osc_links(os.environ)
    red, blue, dim, bold, off = '\x1b[38;2;224;72;62m', '\x1b[38;2;88;166;255m\x1b[4m', '\x1b[2m', '\x1b[1m', '\x1b[0m'
    link = lambda href, text: '\x1b]8;;%s\x1b\\%s\x1b]8;;\x1b\\' % (href, text) if osc else text
    art = BANNER.strip('\n').splitlines()
    w = max(len(l) for l in art)
    print('\n' + dim + '\u256d' + '\u2500' * (w + 6) + '\u256e' + off)
    for l, c in [('', '')] + [(l, red + bold) for l in art] + [('', ''), ('agent fleet  \u00b7  running on this PC'.center(w), dim), ('', '')]:
        print(dim + '\u2502   ' + off + c + l.ljust(w) + off + dim + '   \u2502' + off)
    print(dim + '\u2570' + '\u2500' * (w + 6) + '\u256f' + off)
    host = url.split('//', 1)[-1]
    groups = [('This PC', [(n, '%s/%s#%s' % (url, page, t), '%s/%s' % (host, page)) for n, page in
                           (('Agents', 'agents.html'), ('Settings', 'settings.html'))])]
    if s.get('report_to_map') and s.get('map_url'):
        groups.append(('Team', [('LSC4 map fleet', s['map_url'] + '#fleet', s['map_url'].split('//', 1)[-1] + '#fleet')]))
    hrefs = []
    for head, rows in groups:
        print('\n  ' + bold + head + off)
        for name, href, short in rows:
            hrefs.append(href)
            print('   %s%d%s  %s%s%s  %s' % (red + bold, len(hrefs), off, bold, name.ljust(16), off,   # (the link is the blue part)
                                       blue + (link(href, short) if osc else href) + off))
    print('\n  ' + dim + "Press a page's number on your keyboard to open it, or %s its blue link." % (
          'Cmd+click' if sys.platform == 'darwin' else 'Ctrl+click') +
          '\n  Ctrl+C or closing this window stops the fleet program (every agent and these pages). What it does shows below.'
          + off + '\n')
    return hrefs


def portal(open_page=False):
    url = 'http://127.0.0.1:%d' % PORTAL[1]
    if already := port_up(PORTAL[1]):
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
    if already:   # opened again: a portal that is starting does this itself
        release_idle()
    if open_page:   # the links, in the window start.cmd leaves open: never a browser opened by itself
        return show_links(url, config.portal_token(PORTAL[1]), config.load())


def feed(seen):
    """The whole lines added to state/*.log since seen (file -> bytes read, updated), as (name, line): fleet-ed.log is ed's
    fleet, portal.log the page."""
    out = []
    for f in sorted(glob.glob(common.STATE_DIR + '/*.log')):
        try:
            with open(f, 'rb') as h:
                end = h.seek(0, 2)
                at = seen.get(f, 0) if seen.get(f, 0) <= end else 0   # (a log started over: from its top)
                h.seek(at)
                got = h.read(end - at)
        except OSError:
            continue
        cut = got.rfind(b'\n') + 1   # a line still being written waits for its end
        seen[f] = at + cut
        name = os.path.basename(f)[:-4]
        name = 'page' if name.startswith('portal') else name.removeprefix('fleet-')
        out += [(name, l) for l in got[:cut].decode('utf-8', 'replace').splitlines() if l.strip()]
    return out


def quit_app(wait=True):
    """The whole fleet program off: every fleet, then the portal. The portal does both (/api/quit), so closing start.cmd's
    window can't cut it short; with no portal of this app's up, the fleets alone, from here."""
    from lsc4fleet.map import board_payload
    try:
        board_payload.portal('/api/quit', {})
    except (RuntimeError, OSError):
        return stop()
    while wait and port_up(PORTAL[1]):   # the page stops the fleets, then itself
        time.sleep(0.25)
    print('stopped every agent and the dashboard: start.cmd starts the fleet program again')


def updating():
    """Settings > Update now restarted the page in the last minute (portal/updater.py): its window waits for it."""
    try:
        return time.time() - os.path.getmtime(common.STATE_DIR + '/update.json') < 60
    except OSError:
        return False


def watch(links=()):
    """start.cmd's window is the fleet program's: it shows what each fleet and the page log, a number key opens that row
    of links in the browser, and Ctrl+C or closing it stops the whole program (quit_app), as the Settings page's KILL FLEET
    PROGRAM button and stop.bat do."""
    seen = {f: os.path.getsize(f) for f in glob.glob(common.STATE_DIR + '/*.log')}   # only what happens from now on
    dim, off, cols = '\x1b[2m', '\x1b[0m', 120
    with contextlib.suppress(OSError):
        cols = os.get_terminal_size().columns
    key, undo = (lambda: ''), (lambda: None)
    if os.name == 'nt':
        import ctypes, msvcrt
        k32 = ctypes.windll.kernel32

        @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
        def closed(ev):   # the window's X (2): Windows ends this process a few seconds later, so the page does the stopping
            if ev == 2:
                quit_app(wait=False)
            return int(ev == 2)
        k32.SetConsoleCtrlHandler(closed, 1)
        h, mode = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno())), ctypes.c_uint()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):   # Ctrl+C comes in as a key, not a signal: cmd.exe would ask
            k32.SetConsoleMode(h, mode.value & ~1)      # "Terminate batch job (Y/N)?" after it
            undo = lambda: k32.SetConsoleMode(h, mode.value)
        key = lambda: msvcrt.getwch() if msvcrt.kbhit() else ''
    else:
        import select, signal, termios, tty
        signal.signal(signal.SIGHUP, lambda *_: (quit_app(wait=False), os._exit(0)))   # the terminal window closed
        if sys.stdin.isatty():   # keys one at a time, not after Enter (Ctrl+C stays a signal)
            fd, old = sys.stdin.fileno(), termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(fd)
            undo = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)
            key = lambda: sys.stdin.read(1) if select.select([sys.stdin], [], [], 0)[0] else ''
    down = 0
    try:
        while (k := key()) != '\x03':
            if k.isdigit() and 0 < int(k) <= len(links):
                browsers.open_page(links[int(k) - 1])   # settings' "Open pages in", else the default
            for name, line in feed(seen):
                print(dim + name[:8].rjust(8) + ' │ ' + off + line[:max(cols - 12, 20)], flush=True)
            if port_up(PORTAL[1]):
                down = 0
            elif not down:
                down = time.time()
            elif down > 0 and time.time() - down > 5 and not updating():   # (a fleet brings the page back up)
                if not running():
                    return print("\nThe fleet program stopped (the Settings page's KILL FLEET PROGRAM, or stop.bat): start.cmd starts it again.")
                down = -1   # (asked once, till the page is back)
            time.sleep(0.25)
    except KeyboardInterrupt:   # Ctrl+C on macOS and Linux
        pass
    finally:
        undo()
    print('\nstopping every agent, then the dashboard ...', flush=True)
    quit_app()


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
    from lsc4fleet.matching import sandbox
    if why := sandbox.no_parser(config.load()):
        print('deep search: NOT running: ' + why)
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
