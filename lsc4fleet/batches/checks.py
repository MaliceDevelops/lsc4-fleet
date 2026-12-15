"""The full check of main: `match.py --all` in a fresh checkout, which a branch's base must have passed
before the fleet builds a PR on it."""
import glob, json, os, re, threading, time
from lsc4fleet.core import source_rules
from lsc4fleet.core import pinning, runner
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import common
from lsc4fleet.batches import holds


def shared_checks():
    """Full checks either fleet process has passed (each saves its own in its state file)."""
    for f in glob.glob(common.STATE_DIR + '/fleet-state-*.json'):
        try:
            common.CHECKED.update((k, tuple(v)) for k, v in json.load(open(f, encoding='utf-8')).get('_checked', {}).items() if v[1])
        except (OSError, ValueError):   # the other process is writing it: next time
            pass


def check_counts(out):
    """(EXACT, rows) from match.py --all's summary line "N of M EXACT"; (0, 0) when it has none (12-11, cpp#427: --all
    prints only the rows that aren't EXACT, so counting row lines saw 0 of 0)."""
    m = re.search(r'^(\d+) of (\d+) EXACT', out, re.M)
    return (int(m[1]), int(m[2])) if m else (0, 0)


HELD_SHAS = set()   # mains whose full check waits for an OK of their tools/ (logged once each)


def full_secs(csv_path):
    """match.py --all's time limit: as if every row took a compile's whole limit, one per CPU as --all runs them (it times
    no row itself), and an hour at least: so it stops only a run that never ends, never a slow PC's real one."""
    try:
        rows = sum(1 for _ in open(csv_path)) - 1
    except OSError:
        rows = 0
    return max(3600, runner.COMPILE_SECS * (-(-rows // (os.cpu_count() or 4)) + 1))


CHECK_EVERY = 3600   # a full check keeps every core (and Defender) busy ~10 min: at most one an hour


def check_due():
    """Whether an hour has passed since a full check last started (either fleet's; the file's time says when)."""
    f = common.STATE_DIR + '/fleet-check.last'
    return not os.path.exists(f) or time.time() - os.path.getmtime(f) >= CHECK_EVERY


def fresh_checkout(sha):
    """The worktree at sha with every tracked file matching it. On Windows git leaves a file another process holds open
    (each compile's match.py reads matches.csv) at its old text, with only a warning: force it again until it matches."""
    for _ in range(20):
        common.git('checkout', '-q', '-f', '--detach', sha)
        if not common.git('status', '--porcelain', '--untracked-files=no').strip():
            return True
        time.sleep(3)
    return False


def full_check(sha):
    """match.py --all in the worktree at sha; remembered only when every row is EXACT."""
    with common.CHECK_LOCK, common.flock('fleet-check', 2400):   # both fleets check out in the one worktree: never at once
        shared_checks()
        if sha in common.CHECKED:
            return
        if tools_hold.tools_tree(common.CPP_CLONE, sha) != (tools_hold.tools_seen().get('cpp') or {}).get('tree'):   # its tools/ isn't OK'd here
            if sha not in HELD_SHAS:
                HELD_SHAS.add(sha)
                common.log("full check of main %s not run: the C++ repo's tools/, guide or matches.csv flags changed since you OK'd them; "
                           "OK them on the settings page" % sha[:8])
            return
        # shortcut: the harness compiles in this worktree too; a compile during the checkout may fail once and cost one run
        if not fresh_checkout(sha):
            common.log('full check of main %s: the worktree would not match it (a file stayed open); trying at the next PR' % sha[:8])
            return
        if why := tools_hold.flags_held(common.CPP_CLONE):   # what --all reads: each row's flags go on cl's command line
            HELD_SHAS.add(sha); common.log('full check of main %s not run: %s' % (sha[:8], why)); return
        if why := pinning.compiler_changed():
            HELD_SHAS.add(sha); common.log('full check of main %s not run: %s' % (sha[:8], why)); return
        try:   # each row's file is compiled in place, beside every file in src/ (an XDK header may include one): all checked
            bad = source_rules.src_ok(common.CPP_CLONE, [r['address'].upper() + '.cpp'
                                                         for r in tools_hold.csv_rows(open(common.CPP_CLONE + '/matches.csv', 'rb').read())])
        except (OSError, ValueError) as e:
            bad = 'matches.csv (%s)' % e
        if bad:
            HELD_SHAS.add(sha); common.log('full check of main %s not run: %s %s' % (sha[:8], bad, source_rules.REPO_BAD)); return
        open(common.STATE_DIR + '/fleet-check.last', 'w').close()   # (a check held above isn't one: the next PR tries again)
        common.log('full check of main %s started' % sha[:8])
        for ag in common.AGENTS:
            if common.ACTIVITY.get(ag.name, [''])[0].startswith('batch'):
                common.ACTIVITY[ag.name][0] += '; waiting for the full check of main %s (about 10 min)' % sha[:8]
        # (run from this app's folder, not the clone: see config's top; a row that never ends stops the whole check)
        r = runner.match(common.CPP_CLONE, ['--all'], full_secs(common.CPP_CLONE + '/matches.csv'))
        n, tot = check_counts(r.stdout)
        common.log('full check of main %s: %d of %d EXACT, exit %d' % (sha[:8], n, tot, r.returncode))
        if r.returncode == 0 and tot and n == tot:
            common.CHECKED[sha] = (n, tot)
            with common.LOCK:
                common.save()


def base():
    """The newest main commit whose full check passed; starts a check of origin/main in the background when it is newer."""
    holds.fetch_main()
    sha = common.git('rev-parse', 'origin/main').strip()
    shared_checks()
    if sha not in common.CHECKED and not common.CHECK_LOCK.locked() and (not common.CHECKED or check_due()):   # between checks: the newest that passed
        threading.Thread(target=full_check, args=(sha,), daemon=True).start()
    while not common.CHECKED:   # the first PR waits for the first passing check (the caller's activity line says so)
        time.sleep(30)
        shared_checks()
    return list(common.CHECKED)[-1]
