"""Compiles inside a Docker container instead of on this PC (settings: `sandbox`, the image's name; docs/DOCKER.md).
config.match() comes here when one is set. No network, and the clone, the XDK and the game image are read-only.

`sandbox_warm` (how many, 0 = off) keeps that many containers open and gives them one compile after another: about
0.4 s each, where a new container takes 3-5 s. One starts only when the open ones are busy and memory allows, and an
idle one closes. An EXACT from an open container never counts by itself: a new container compiles the source again and
its answer is the one returned. Whatever goes wrong with an open container, a new one does the job.

  python -I sandbox.py --selftest
  python -I sandbox.py --compare <ADDR> [<ADDR> ..]   matched rows of the C++ clone: both ways must print the same"""
import ctypes, itertools, json, os, queue, re, subprocess, sys, tempfile, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config

ON = False   # fleet.py turns it on in the fleet's own process; the portal and the checks keep to new containers
IDLE, START_GB, LOW_GB = 600, 10, 7   # an open container closes after 10 idle minutes, or when memory runs low
BROKEN = ('Cannot open compiler intermediate file', 'No space left on device', 'Read-only file system', 'Permission denied',
          'Traceback (most recent call last)')   # the container's trouble, not the source's
LIMITS = ['--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges']
FLAGS = ('/O1', '/O2', '/GR')


def slashed(p):
    return os.path.abspath(p).replace('\\', '/')


def mounts(s, pairs):
    out = ['-v', '%s:/work:ro' % s['sandbox_volume']]
    for host, inside in pairs:
        out += ['-v', '%s:%s:ro' % (slashed(host), inside)]
    return out


def free_gb():
    """Free memory in GB; plenty where Windows can't be asked."""
    if os.name != 'nt':
        return 1e9
    m = (ctypes.c_ulonglong * 8)()   # MEMORYSTATUSEX: two DWORDs (its length, % used), then total and free bytes, ..
    ctypes.cast(m, ctypes.POINTER(ctypes.c_ulong))[0] = ctypes.sizeof(m)
    return m[2] / 2 ** 30 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) else 0


class Worker:
    """One open container. It dies with this process: its loop ends when stdin closes."""
    def __init__(w, s, wt):
        w.s, w.wt, w.proc, w.fails, w.retry_at, w.last = s, wt, None, 0, 0, 0

    def receive(w, secs):
        try:
            raw = w.lines.get(timeout=secs)
        except queue.Empty:
            raise OSError('timed out') from None
        if not raw:
            raise OSError('closed')
        return json.loads(raw)

    def start(w):
        w.proc = subprocess.Popen(
            ['docker', 'run', '--pull=never', '--rm', '--init', '-i', *LIMITS, '--read-only', '--log-driver', 'none',
             '--memory', '4g', '--memory-swap', '4g', '--pids-limit', '512', '--label', 'lsc4-fleet.warm=1',
             '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777',
             '--tmpfs', '/wine:rw,exec,nosuid,nodev,size=2176m,mode=1777',
             *mounts(w.s, ((w.wt, '/repo'), (w.s['image'], '/game/image.bin'), (config.HERE + '/sandbox_worker.py', '/fleet/worker.py'))),
             '--entrypoint', '/usr/bin/python3', w.s['sandbox'], '-I', '-B', '-u', '/fleet/worker.py'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=config.NOWIN)
        w.lines = queue.Queue()
        threading.Thread(target=w.drain, args=(w.proc.stdout, w.lines), daemon=True).start()
        if w.receive(120).get('ready') != 1:
            raise OSError('not ready')

    @staticmethod
    def drain(out, lines):
        try:
            for line in out:
                lines.put(line)
        finally:
            lines.put(None)

    def close(w):
        p, w.proc = w.proc, None
        if p:
            try:
                p.stdin.close()
                p.wait(timeout=20)
            except (OSError, subprocess.TimeoutExpired):
                p.kill()

    def run(w, job):
        """The container's answer, or None: it is closed then, and rests longer after each failure in a row."""
        try:
            if not w.proc:
                w.start()
            w.proc.stdin.write((json.dumps(job) + '\n').encode('ascii'))
            w.proc.stdin.flush()
            r = w.receive(120)
            if r.get('key') != job['key'] or r['rc'] not in (0, 1) or any(b in r['out'] + r['err'] for b in BROKEN):
                raise OSError('unexpected answer')
            w.fails, w.last = 0, time.time()
            return r
        except (OSError, ValueError, KeyError, TypeError) as e:
            w.close()
            w.fails += 1
            w.retry_at = time.time() + min(900, 30 * 2 ** min(5, w.fails - 1))
            print('%s sandbox: an open container failed (%s); new ones until %s' % (
                time.strftime('%H:%M:%S'), str(e)[:120], time.strftime('%H:%M', time.localtime(w.retry_at))), flush=True)
            return None


class Pool:
    def __init__(p, n, s, wt):
        p.where = (s['sandbox'], s['sandbox_volume'], s['image'], wt)
        p.workers, p.busy, p.cv, p.keys = [Worker(s, wt) for _ in range(n)], set(), threading.Condition(), itertools.count()

    def take(p):
        """An idle open container, else one more when memory allows; waits while all are busy. None when none can run."""
        with p.cv:
            while True:
                able = [w for w in p.workers if w in p.busy or w.proc or (w.retry_at <= time.time() and free_gb() > START_GB)]
                idle = sorted((w for w in able if w not in p.busy), key=lambda w: w.proc is None)
                if idle:
                    p.busy.add(idle[0])
                    return idle[0]
                if not able:
                    return None
                p.cv.wait(5)

    def give(p, w):
        with p.cv:
            p.busy.discard(w)
            p.cv.notify_all()

    def compile(p, **job):
        w = p.take()
        if not w:
            return None
        try:
            return w.run(dict(job, key=next(p.keys)))
        finally:
            p.give(w)

    def reap(p):
        """Close the containers nobody used for a while, and every idle one when memory runs low."""
        low = free_gb() < LOW_GB
        for w in p.workers:
            with p.cv:
                if w in p.busy or not w.proc or not (low or time.time() - w.last > IDLE):
                    continue
                p.busy.add(w)
            try:
                w.close()
            finally:
                p.give(w)


POOL, POOL_LOCK = None, threading.Lock()


def reaper():
    while True:
        time.sleep(30)
        POOL.reap()


def warm(s, wt, path, rest):
    """The answer of an open container for the .cpp at path (rest: symbol, flags), or None: use a new container."""
    global POOL
    n, addr = int(s.get('sandbox_warm') or 0), os.path.basename(path)[:-4]
    if not ON or n <= 0 or not re.fullmatch(r'[0-9A-F]{8}', addr) or not rest or any(f not in FLAGS for f in rest[1:]):
        return None
    with POOL_LOCK:
        if POOL is None:
            POOL = Pool(n, s, wt)
            threading.Thread(target=reaper, daemon=True).start()
    if POOL.where != (s['sandbox'], s['sandbox_volume'], s['image'], wt):   # another clone, or settings changed since
        return None
    try:
        code = open(path, encoding='utf-8', newline='').read()
    except (OSError, ValueError):
        return None
    r = POOL.compile(addr=addr, symbol=rest[0], flags=list(rest[1:]), code=code)
    return r and subprocess.CompletedProcess(['match.py', path, *rest], r['rc'], r['out'].replace('\r\n', '\n'),
                                             r['err'].replace('\r\n', '\n'))


def fresh(s, wt, args, timeout=None):
    """tools/match.py in a new container, which goes when it ends."""
    args, pairs = list(args), [(wt, '/repo'), (s['image'], '/game/image.bin'), (config.HERE + '/sandbox.sh', '/fleet/sandbox.sh')]
    if args and args[0].endswith('.cpp'):
        p = os.path.abspath(os.path.join(wt, args[0]))
        if os.path.normcase(p).startswith(os.path.normcase(os.path.abspath(wt)) + os.sep):
            args[0] = '/repo/' + os.path.relpath(p, wt).replace('\\', '/')
        else:
            pairs.append((os.path.dirname(p), '/in'))
            args[0] = '/in/' + os.path.basename(p)
    return subprocess.run(['docker', 'run', '--pull=never', '--rm', *LIMITS, '--memory', '8g', '--pids-limit', '4096', *mounts(s, pairs),
                           '--entrypoint', 'bash', s['sandbox'], '/fleet/sandbox.sh', *args], capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=timeout, creationflags=config.NOWIN)


def match(s, wt, args, timeout=None, only_fresh=False):
    """match.py with args (a .cpp's path may be anywhere) in the sandbox. Raises when a source could not be compiled at
    all (Docker is down, the XDK is missing): that says nothing about the source, so it must not reach the model."""
    wt = os.path.abspath(wt)
    if not args or not args[0].endswith('.cpp'):
        return fresh(s, wt, args, timeout)
    path = os.path.abspath(os.path.join(wt, args[0]))
    quick = None if only_fresh else warm(s, wt, path, list(args[1:]))
    if quick and '-> EXACT' not in quick.stdout:
        return quick
    for wait in (5, 20, None):
        r = fresh(s, wt, args, timeout)
        if r.returncode in (0, 1) and r.stdout.strip():   # match.py always prints its verdict or cl's errors; docker's own
            break                                          # failures leave stdout empty (its client exits 1 too when the daemon is down)
        if wait is None:
            raise RuntimeError('the sandbox did not run (exit %d): %s' % (r.returncode, (r.stderr or r.stdout).strip()[-200:]))
        time.sleep(wait)
    if quick and '-> EXACT' not in r.stdout:
        print('%s sandbox: %s was EXACT in an open container but not in a new one; the new one counts' % (
            time.strftime('%H:%M:%S'), os.path.basename(path)), flush=True)
    return r


def selftest():
    global ON, POOL
    g, s = globals(), dict(sandbox='img', sandbox_volume='vol', sandbox_warm=2, image='C:/x/image.bin')
    keep = {k: g[k] for k in ('fresh', 'free_gb', 'ON', 'POOL')}
    assert 0 < free_gb()
    done = lambda rc, out: subprocess.CompletedProcess([], rc, out, '')
    d = tempfile.mkdtemp()
    src = d + '/82000000.cpp'
    open(src, 'w').write('int x;')
    runs, replies = [], []

    class Fake(Worker):
        def start(w):
            w.proc = types.SimpleNamespace(stdin=types.SimpleNamespace(write=lambda b: None, flush=lambda: None, close=lambda: None),
                                           wait=lambda timeout=None: None)

        def receive(w, secs):
            r = replies.pop(0)
            return dict(r, key=next(sent)) if 'key' not in r else r
    import types
    try:
        g['fresh'], g['free_gb'], g['ON'] = (lambda *a, **k: runs.append(1) or done(0, 'x -> EXACT')), (lambda: 50), True
        g['POOL'], sent = Pool(2, s, os.path.abspath(d)), itertools.count()
        POOL.workers = [Fake(s, d) for _ in range(2)]
        args = [src, 'f', '/O2']
        replies[:] = [dict(rc=1, out='x -> NOT EXACT', err='')]
        assert match(s, d, args).stdout == 'x -> NOT EXACT' and not runs   # a miss needs no second compile
        assert [w.proc is not None for w in POOL.workers] == [True, False]   # one at a time: one container is enough
        replies[:] = [dict(rc=0, out='x -> EXACT', err='')]
        assert match(s, d, args).stdout == 'x -> EXACT' and len(runs) == 1   # an EXACT is compiled again
        g['fresh'] = lambda *a, **k: runs.append(1) or done(1, 'x -> NOT EXACT')
        replies[:] = [dict(rc=0, out='x -> EXACT', err='')]
        assert '-> EXACT' not in match(s, d, args).stdout   # and the new container's answer counts
        for bad in (dict(rc=1, out='No space left on device', err=''), dict(rc=1, out='', err='', key=-1), dict(rc=137, out='', err='')):
            POOL.workers = [Fake(s, d)]
            n = len(runs)
            replies[:] = [bad]
            assert match(s, d, args).returncode == 1 and len(runs) == n + 1, bad   # a broken answer is never used
            assert POOL.workers[0].proc is None and POOL.workers[0].retry_at > time.time()
            assert match(s, d, args).returncode == 1 and len(runs) == n + 2   # while it rests, new containers do the work
        POOL.workers = [Fake(s, d)]
        g['free_gb'] = lambda: 8
        assert POOL.take() is None   # too little memory to open one
        g['free_gb'] = lambda: 50
        w = POOL.take()
        w.start()
        w.last = time.time()
        POOL.give(w)
        POOL.reap()
        assert w.proc
        g['free_gb'] = lambda: 5
        POOL.reap()
        assert not w.proc and not POOL.busy   # memory ran low: closed
        for other in ([src, 'f', '/Od'], [d + '/x.cpp', 'f', '/O2'], [src]):
            assert warm(s, os.path.abspath(d), other[0], other[1:]) is None   # not a plain compile of one row
        assert warm(dict(s, image='y'), os.path.abspath(d), src, ['f', '/O2']) is None
        keep_sleep, time.sleep = time.sleep, lambda n: None
        try:
            for rc in (1, 125):
                g['fresh'] = lambda *a, **k: subprocess.CompletedProcess([], rc, '', 'error during connect')
                try:
                    match(s, d, args, only_fresh=True)
                    assert False
                except RuntimeError as e:
                    assert 'exit %d' % rc in str(e) and 'during connect' in str(e)
        finally:
            time.sleep = keep_sleep
        assert match(s, d, ['--all']).returncode == 125   # the full check reads the exit code itself
    finally:
        g.update(keep)
    print('selftest ok')


def compare(addrs):
    """Each row as matched, then with an error in it: an open container and a new one must print the same."""
    global ON
    s, ON = config.load(), True
    s['sandbox_warm'] = 1
    rows = {l.split(',')[0]: l.split(',') for l in open(config.WT + '/matches.csv', encoding='utf-8').read().splitlines()[1:]}
    said = lambda r, a: [re.sub(r'\S*[/\\]%s\.cpp' % a, 'F', l) for l in (r.stdout + r.stderr).splitlines() if l.strip()]
    with tempfile.TemporaryDirectory() as d:
        for a in addrs:
            src, (_, sym, flags) = open(config.WT + '/src/%s.cpp' % a, encoding='utf-8').read(), rows[a][:3]
            for what, text in (('as matched', src), ('with an error', src + '\nint x = ;\n')):
                p = '%s/%s.cpp' % (d, a)
                open(p, 'w', encoding='utf-8', newline='\n').write(text)
                t0 = time.time()
                w = warm(s, os.path.abspath(config.WT), p, [sym, *flags.split()])
                t1 = time.time()
                f = match(s, config.WT, [p, sym, *flags.split()], only_fresh=True)
                assert w and w.returncode == f.returncode and said(w, a) == said(f, a), (a, what, w, f)
                print('%s %s %s: same (%s), open %.1f s, new %.1f s' % (
                    a, flags, what, 'EXACT' if '-> EXACT' in f.stdout else 'no match', t1 - t0, time.time() - t1))
    for w in POOL.workers:
        w.close()
    print('compare ok')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--selftest']:
        selftest()
    elif sys.argv[1:2] == ['--compare']:
        compare(sys.argv[2:])
    else:
        sys.exit(__doc__)
