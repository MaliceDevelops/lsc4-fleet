"""What every part of the fleet shares: its settings and folders, the agents and their batches, the lock that
guards them, the log, the state file, and running git and gh. It imports no other part of the fleet, so any part may
import it."""
import collections, contextlib, json, os, subprocess, tempfile, threading, time
from lsc4fleet.core import config
from lsc4fleet.matching import harness, provider
from lsc4fleet.core import pinning


STATE_DIR, PY = harness.STATE_DIR, harness.PY

SETTINGS = config.load()
CPP = SETTINGS['cpp_repo']
RUST_CLONE = config.RUST_CLONE   # a sparse clone of the Rust repo, for tools/nextbatch.py
CRED = config.CRED   # git through gh's sign-in
STATE_FILE, STOP = None, STATE_DIR + '/fleet.stop'   # STATE_FILE: fleet-state-<agent>.json, one per fleet process (main sets it)
LOCK = threading.Condition()   # guards every batch dict and Agent.busy
CHECKED, CHECK_LOCK, RUST_CLONE_LOCK = {}, threading.Lock(), threading.Lock()   # main sha -> (EXACT, total) from a passing --all
CPP_CLONE = None   # the C++ clone this fleet works in: --wt, else config.CPP_CLONE (main sets it)
ACTIVITY = {}   # agent -> [what the fleet is doing for it, since]; the portal shows it on the agent's cards
STREAK = collections.Counter()   # key -> model calls that failed in a row
ACTIVE = {}   # agent -> when it last worked on a claim (touch); idle_release gives back claims left too long
IDLE = {}   # agent -> when its claims were found left too long; while here, no worker starts on them
MAX_PRS = int(SETTINGS['max_prs'])   # open C++ PRs one person may have (JOIN.md), counting every fleet's and your own; one draft doesn't count


def log(*a):
    print(time.strftime('%H:%M:%S'), config.scrub(' '.join(map(str, a))), flush=True)


def sh(cmd, cwd=None, inp=None, env=None, ok=(0,)):
    r = subprocess.run(pinning.argv(cmd), cwd=cwd, input=inp, capture_output=True, env=env, timeout=600)   # a stalled git or gh raises
    out = r.stdout.decode('utf-8', 'replace')
    if r.returncode not in ok:
        raise RuntimeError('%s failed: %s' % (' '.join(cmd[:5]), (r.stderr.decode('utf-8', 'replace') or out)[-500:]))
    return out


def doing(ag, text):
    if text:
        ACTIVITY[ag.name] = [text, time.time()]
        log('%s: %s' % (ag.name, text))
    else:
        ACTIVITY.pop(ag.name, None)
    with LOCK:
        save()


def touch(ag):
    """Agent ag just did work on its claims. Saved at most once a minute from here: rows end by the hundred."""
    with LOCK:
        last, ACTIVE[ag.name] = ACTIVE.get(ag.name, 0), time.time()
        if STATE_FILE and not 0 <= ACTIVE[ag.name] - last < 60:
            save()


def git(*a, **k):
    return sh(['git', '-C', CPP_CLONE, *a], **k)


FORK = ''   # login/repo: your own fork of the C++ repo when you can't push there (Triage); main sets it. '' pushes to origin


def fork():
    """At start: '' when your gh account can push to the C++ repo, else your fork of it (made once). Main and claims still
    come from the C++ repo itself: a claim is an issue comment, which Triage may post."""
    if config.can_push(CPP):
        return ''
    mine = '%s/%s' % (config.me(), CPP.split('/')[1])
    if sh(['gh', 'api', 'repos/' + mine, '--jq', '.parent.full_name'], ok=(0, 1)).strip().lower() != CPP.lower():   # (404: none yet)
        sh(['gh', 'repo', 'fork', CPP, '--clone=false', '--default-branch-only'])
    return mine


def remote():
    """Where batch branches are pushed: origin, or your fork."""
    return 'https://github.com/%s' % FORK if FORK else 'origin'


def head(b):
    """The batch's branch as `gh pr create --head` names it: owner:branch when it is on your fork."""
    return '%s:%s' % (FORK.split('/')[0], b['branch']) if FORK else b['branch']


def moved(b):
    """A batch whose PR branch is where this run no longer pushes: opened on the C++ repo before you lost push rights there
    (or on your fork before you got them). It takes no more pushes: its new matches and running rows go on in a new PR
    (advance splits it, settle carries them on), and the PR itself goes out for review as it is."""
    return bool(b.get('pr')) and b.get('fork', '') != FORK


def slots(ag, key):
    """How many rows this key works on at once: the agent's `jobs`, or what its provider keeps up with (`adaptive`)."""
    p = provider.pace(harness.BACKENDS.get(key))
    return p.rows() if p else ag.jobs


class Agent:
    def __init__(s, spec):
        s.name, rest = spec.split('=')
        keys, count, jobs = rest.split(':')
        s.keys, s.count, s.jobs = keys.split(','), int(count), int(jobs)
        s.line = config.line(s.keys[0], harness.BACKENDS[s.keys[0]])   # <github>/<agent> (<model>)
        s.model = harness.BACKENDS[s.keys[0]]['model']
        s.batches, s.busy, s.wait_until, s.matched = [], {k: 0 for k in s.keys}, 0, {}

    def cur(s):
        return next((b for b in s.batches if not b['final']), None)

    def by(s, key):
        return '%s (key %d)' % (s.name.capitalize(), s.keys.index(key) + 1) if len(s.keys) > 1 else s.name.capitalize()


AGENTS = []


def helper_note(h, text):
    """The helper's line on the portal: it has no fleet of its own to show one."""
    ACTIVITY[harness.BACKENDS[h]['agent']] = [text, time.time()]
    with LOCK:
        save()


def _lock_owner_gone(path):
    with open(path, encoding='ascii', errors='replace') as f:
        owner = f.read().split()
    if len(owner) != 2 or len(owner[0]) > 10 or not owner[0].isdecimal():
        return False
    pid = int(owner[0])
    if not 0 < pid < 2**31:
        return False
    if os.name == 'nt':
        import _winapi
        try:
            process = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
        except OSError as e:
            return e.winerror == 87  # No such PID. Access denied leaves the lock alone.
        try:
            return _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False


@contextlib.contextmanager
def flock(name, stale, *, orphan_after=None):
    """A lock shared with the other fleet process (Muse and Ergo run as two): a file made with O_EXCL, holding this
    process's PID and a value of this hold's own. Its time is renewed while it's held, so only a run killed while
    holding it leaves one that goes stale. Callers can reclaim a dead owner's lock earlier after allowing its children
    time to finish. A release removes only its own file."""
    p, mine = '%s/%s.lock' % (STATE_DIR, name), '%d %s' % (os.getpid(), os.urandom(8).hex())
    first_check = stale if orphan_after is None else min(stale, orphan_after)
    while True:
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, mine.encode())   # --restart frees the locks of the run it kills, by the PID
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(p) >= first_check:
                    # Serialize reclamation so two waiters cannot remove each other's replacement lock.
                    with pinning.locked(p + '.reclaim', secs=0):
                        heartbeat = os.path.getmtime(p)
                        age = time.time() - heartbeat
                        orphaned = orphan_after is not None and age >= orphan_after and _lock_owner_gone(p)
                        if (orphaned or age >= stale) and os.path.getmtime(p) == heartbeat:
                            os.remove(p)
                            log('recovered %s lock (%s)' % (name, 'owner exited' if orphaned else 'heartbeat expired'))
                            continue
            except (OSError, pinning.LockBusy):
                pass
            time.sleep(2)
    done = threading.Event()
    def renew():
        while not done.wait(min(60, stale / 4)):
            try:
                if open(p).read() == mine:
                    os.utime(p)
            except OSError:
                pass
    threading.Thread(target=renew, daemon=True).start()
    try:
        yield
    finally:
        done.set()
        try:
            if open(p).read() == mine:
                os.remove(p)
        except OSError:
            pass


def save():
    # one string, then one write: json.dump to a file encodes in Python, 1 s a save on a 55 MB state (0.33 s this way),
    # all under LOCK, so a batch's last 180 rows took 8 min to finish and the Agents page's heartbeat stalled
    text = json.dumps(dict({a.name: a.batches for a in AGENTS},
                           _checked=CHECKED, _activity=ACTIVITY, _active=ACTIVE, _idle=IDLE), indent=1)
    with open(STATE_FILE + '.tmp', 'w', encoding='utf-8') as f:
        f.write(text)
    for _ in range(50):
        try:
            return os.replace(STATE_FILE + '.tmp', STATE_FILE)
        except PermissionError:   # Windows refuses while the portal has the file open for a read
            time.sleep(0.1)
    log('%s was busy for 5 s; the next save writes it' % os.path.basename(STATE_FILE))


HARNESS = '?'   # fleet_version() once the fleet starts (main); each row's result names it, and the guide it read, for state/muse-stats.py


def regular_paused():
    # Finishing takes priority so a paused queue can drain.
    return os.path.exists(STATE_DIR + '/regular.pause') and not os.path.exists(STOP)


def gh_body(args, text):
    f = tempfile.NamedTemporaryFile('w', suffix='.md', delete=False, encoding='utf-8')
    f.write(config.scrub(config.paths(text))); f.close()   # nothing that looks like a key, nor a path on this PC, reaches GitHub
    try:
        url=sh(['gh', *map(config.scrub, args), '--body-file', f.name]).strip()
        return url
    finally:
        os.remove(f.name)


def late(b):
    """A batch's matches that are in neither its PR nor handed back. Under LOCK: workers add to b['results'] meanwhile."""
    with LOCK:   # (a Condition on an RLock: callers that hold it already may call this)
        return [r for r in b['results'].values() if r['exact'] and r['addr'] not in b['pushed'] and r['addr'] not in b['released']]
