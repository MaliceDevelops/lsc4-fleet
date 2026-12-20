"""Running programs: with a time limit that ends the whole process tree (run_tree, stop_tree, a Windows job),
with no window and outliving this one (launch), and match.py's compiles (match: on this PC, under wine, or in the
Docker sandbox; each run with a temp folder of its own)."""
import os, shutil, subprocess, tempfile, threading, time
from lsc4fleet.core import config, pinning


COMPILE_SECS = 120   # one compile's limit: a template that doubles at each step can run on for hours


def run_tree(argv, secs, low=False, **kw):
    """subprocess.run with text output that, past secs, ends argv's whole process tree (cl.exe under match.py too),
    then returns what it printed, with a line saying so; returncode is then not 0. low: at low priority, all of it."""
    flags = config.NOWIN | (getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0) if low else 0)
    if os.name != 'nt':
        kw.setdefault('start_new_session', True)   # (its own process group: stop_tree ends all of it)
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors='replace', creationflags=flags, **kw) as p:
        if low and os.name != 'nt':   # (what it starts from here on inherits it)
            try:
                os.setpriority(os.PRIO_PROCESS, p.pid, 10)
            except OSError:
                pass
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
        subprocess.run([pinning.exe('taskkill'), '/PID', str(p.pid), '/T', '/F'], capture_output=True, timeout=60, creationflags=config.NOWIN)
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
    return '' if NOBOX else (s or config.load()).get('sandbox') or ''


def match(wt, args, secs, cwd=config.HERE, s=None):
    """wt's tools/match.py with args, ended past secs: on this PC, or inside the sandbox (sandbox.py). Whoever calls it has
    checked the sources it compiles and the flags it reads (compile_compare.compile_bytes, smoke, checks.full_check)."""
    s = s or config.load()
    if boxed(s):
        from lsc4fleet.matching import sandbox
        return sandbox.match(s, wt, args, secs)
    env = compile_env(s)
    try:
        return run_tree([config.PY, wt + '/tools/match.py', *args], secs, cwd=cwd, env=env)
    finally:   # its own temp folder goes with it: kept, 92,000 of them held ~220 rows back in cl_tmp's scan (12-15)
        shutil.rmtree(env['TMP'], ignore_errors=True)


def stack(wt, addr, src, args, cores, secs, s=None):
    """wt's tools/stack.py on src at low priority, where match() runs match.py. Whoever calls it has checked src, the flags
    and the compiler, as for match()."""
    s = s or config.load()
    d = tempfile.mkdtemp(prefix='lsc4-stack-')
    path = '%s/%s.cpp' % (d.replace('\\', '/'), addr)
    args = ['--json', '--file', addr, path, '-j', str(cores), *args]
    env = None
    try:
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(src)
        if boxed(s):
            from lsc4fleet.matching import sandbox
            return sandbox.fresh(s, wt, args, secs, tool='stack.py', cores=cores)
        env = compile_env(s)
        return run_tree([config.PY, wt + '/tools/stack.py', *args], secs, low=True, cwd=d, env=env)
    finally:
        shutil.rmtree(d, ignore_errors=True)
        if env:
            shutil.rmtree(env['TMP'], ignore_errors=True)


def learn(wt, addr, src, draft, args, secs, s=None):
    """wt's tools/learn.py on a match and the draft before it (None: it looks for a near miss), on one core at low priority."""
    s = s or config.load()
    d = tempfile.mkdtemp(prefix='lsc4-learn-')
    path = '%s/%s.cpp' % (d.replace('\\', '/'), addr)
    args = ['--json', '--file', addr, path, *args]
    env = None
    try:
        for p, text in ((path, src), (path[:-4] + '.draft.cpp', draft)):
            if text is not None:
                with open(p, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(text)
        if boxed(s):
            from lsc4fleet.matching import sandbox
            return sandbox.fresh(s, wt, args, secs, tool='learn.py', cores=1)
        env = compile_env(s)
        return run_tree([config.PY, wt + '/tools/learn.py', *args], secs, low=True, cwd=d, env=env)
    finally:
        shutil.rmtree(d, ignore_errors=True)
        if env:
            shutil.rmtree(env['TMP'], ignore_errors=True)


def xdk(s=None):
    return (s or config.load())['xdk'].replace('\\', '/').rstrip('/')


def image(s=None):
    """The game image match.py reads (compile_env's GTA4_IMAGE), without making a temp folder for compiles."""
    return (s or config.load())['image'].replace('\\', '/')


def compile_env(s=None):
    """match.py's environment: the compiler and headers from their copy (copy_in 'cl', checked by compiler_changed first),
    INCLUDE the headers only, as the C++ repo's SETUP.md has it (with src/ on it too, an XDK header that asks for one the
    XDK doesn't ship, xbcrash.h for <xboxdbg.h>, would read a src/ file no check saw), and PATH safe_path."""
    s, c = s or config.load(), pinning.pins()['cl']
    e = dict(os.environ, XBOX_CL=c + '/bin/win32/cl.exe', GTA4_IMAGE=image(s), INCLUDE=c + '/include/xbox',
             PATH=pinning.safe_path(), **dict.fromkeys(('TMP', 'TEMP'), cl_tmp()))
    if os.name != 'nt':   # macOS/Linux: cl.exe is a Windows program: xbox-cl.sh runs that same copy under Wine
        w, bottle = wine()
        e.update(XBOX_CL=config.HERE + '/scripts/xbox-cl.sh', LSC4_CL=c + '/bin/win32/cl.exe', LSC4_WINE=w,
                 LSC4_BOTTLE=bottle)
    return e


CROSSOVER = '/Applications/CrossOver.app/Contents/SharedSupport/CrossOver/bin/'   # CrossOver's Wine (macOS)
BOTTLE = 'lsc4-xdk'   # CrossOver's bottle that runs the XDK's compiler, made at first use, nothing else in it


def wine():
    """macOS/Linux: (the wine that runs cl.exe, the CrossOver bottle for it or ''): LSC4_WINE if set, else CrossOver's,
    else a wine found on your PATH. CrossOver's bottle is made the first time (about 15 s)."""
    w = os.environ.get('LSC4_WINE') or (CROSSOVER + 'wine' if os.path.isfile(CROSSOVER + 'wine') else pinning.find('wine'))
    if not w:
        raise RuntimeError("cl.exe is a Windows program: on this Mac it runs under Wine. Install CrossOver, or Wine "
                           "(brew install --cask wine-stable), or set the sandbox (docs/DOCKER.md)")
    if not w.startswith(CROSSOVER):
        return w, ''
    with pinning.locked(config.STATE + '/bottle'):
        if not os.path.isdir(os.path.expanduser('~/Library/Application Support/CrossOver/Bottles/' + BOTTLE)):
            subprocess.run([CROSSOVER + 'cxbottle', '--bottle', BOTTLE, '--create', '--template', 'win10_64',
                            '--description', 'LSC4 fleet: runs the XDK compiler'], capture_output=True, timeout=300)
    return w, BOTTLE


def cl_tmp():
    """A temp folder of its own for one match.py run's compiles: cl 14.00 names its intermediate files _CL_<8 hex> in TMP,
    so compiles at once in one TMP (the fleet's workers, the setup check) share that folder with each other and with
    whatever else this account runs: the likely cause of a C1083 "Cannot open compiler intermediate file ...\\_CL_...:
    Permission denied" seen in a setup check. match() removes its folder when its run ends; folders left over a day old
    (a process ended mid-compile) are taken away here, by one thread at most once an hour: with every compile scanning
    them under the GIL, 222 of Muse's 280 rows waited here at once (alliebyte's #28)."""
    top = os.path.dirname(pinning.RUN) + '/cltmp'   # state/cltmp (the self-tests' own folder in them)
    os.makedirs(top, exist_ok=True)
    if time.time() - SWEPT[0] > 3600 and SWEEP.acquire(blocking=False):
        try:
            SWEPT[0] = time.time()
            for e in os.scandir(top):
                try:
                    if time.time() - e.stat().st_mtime > 86400:
                        shutil.rmtree(e.path, onexc=config.force)
                except OSError:
                    pass
        finally:
            SWEEP.release()
    return tempfile.mkdtemp(dir=top).replace('\\', '/')


SWEPT, SWEEP = [0.0], threading.Lock()   # cl_tmp: when this process last swept state/cltmp, and one sweep at a time
