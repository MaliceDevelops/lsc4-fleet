"""When the fleet waits: tools/ or the XDK compiler changed on main and this PC hasn't OK'd it (AUTO_OK OKs
tools/ by itself), and which guide and fleet version a batch runs with."""
import threading, time
from lsc4fleet.core import config
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import common


HELD = [0, []]   # (when, tools_hold.tools_held()): read at most once a minute, as every worker asks before each row
HELD_LOCK = threading.Lock()
HOLD = {'cpp': "the C++ repo's", 'rust': "the Rust repo's"}
AUTO_OK = True   # the team's tools/ changes on main are OK'd by the fleet itself, not held for the user's OK
REFUSED = ['']   # auto_ok's last refusal, logged once (HELD_LOCK: one OK at a time across the workers)


def on_hold(now=False):
    """The repos whose tools/ changed since this PC OK'd it: the fleet claims and compiles nothing until they are OK'd
    (tools_hold.tools_held). With AUTO_OK the fleet OKs them itself first (auto_ok). now: read again, not from the last
    minute's answer."""
    if now or time.time() - HELD[0] > 60:
        with HELD_LOCK:   # one thread reads it (~1.4 s): 400 workers at once took ~10 min before any row started
            if now or time.time() - HELD[0] > 60:
                h = tools_hold.tools_held()
                HELD[:] = [time.time(), auto_ok(h) if h and AUTO_OK else h]
    return HELD[1]


def auto_ok(held):
    """OKs the held repos' tools/ on main as this PC's settings page does (tools_hold.tools_record) and logs the commits it
    OK'd. Returns what still holds: what the record refuses (matches.csv rows no OK can pass, a tools/ that moved again
    or could not be read) waits as before."""
    seen, repos = tools_hold.tools_seen(), {'cpp': config.CPP_CLONE, 'rust': config.RUST_CLONE}
    try:
        tools_hold.tools_record({w: tools_hold.tools_tree(repos[w]) for w in held})
    except (OSError, ValueError, RuntimeError) as e:
        if str(e) != REFUSED[0]:
            common.log("tools/ not OK'd by the fleet: %s" % e)
        REFUSED[0] = str(e)
        return held
    REFUSED[0] = ''
    for w in held:
        was = (seen.get(w) or {}).get('commit')
        try:
            new = tools_hold._git_bytes(repos[w], 'log', '-5', '--format=%h %an: %s', was + '..origin/main', '--',
                                    *tools_hold.STEER).decode('utf-8', 'replace').splitlines() if was else []
        except RuntimeError:
            new = []
        common.log("OK'd %s tools/ on main by itself (AUTO_OK): %s" % (HOLD[w], '; '.join(new) or 'its first or flags-only change'))
    return tools_hold.tools_held()


GUIDE = {}   # origin/main commit -> HOW-TO-MATCH.md at it


def fleet_version():
    """The fleet's commit when it started (fleet.py and harness.py are read once, at start); + when they had changes."""
    g = lambda *a: common.sh(['git', '-C', config.HERE, *a]).strip()   # (the git you OK'd, as every other run of it)
    try:
        return (g('rev-parse', '--short', 'HEAD') or '?') + ('+' if g('status', '--porcelain', '--', 'lsc4fleet') else '')
    except Exception:   # no git yet, a copy unzipped with no .git, or a test's stand-in: only a label
        return '?'


def fetch_main():
    """Fetch the C++ repo's main into the worktree's origin/main; one fetch at a time, since two at once fail on the ref."""
    with common.flock('fleet-fetch', 300):
        common.git(*common.CRED, 'fetch', '-q', 'origin', 'main')
    HELD[0] = 0   # a guide or tools/ change just fetched waits for this PC's OK before any row reads it


def current_guide():
    """HOW-TO-MATCH.md at the newest main fetched (every claim and every PR fetches it), so a trick merged while the fleet
    runs reaches the next batch without a restart, a PR or a full check. Read from git, never the file, which is at the
    commit the last full check left and which a checkout may be rewriting."""
    head = common.git('rev-parse', 'origin/main').strip()
    text = GUIDE.get(head)
    if text is None:
        text = common.git('show', head + ':HOW-TO-MATCH.md')
        GUIDE.clear()
        GUIDE[head] = text
    return text
