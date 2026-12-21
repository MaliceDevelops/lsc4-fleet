"""What is matched so far: your functions on C++ main (mycpp), and every function by size, matched or held by
whom (sizes, from holders.py)."""
import collections, csv, glob, io, json, os, re, statistics, time
from lsc4fleet.core import config
from lsc4fleet.core.function_sizes import SIZES
from lsc4fleet.batches import tools_hold
from lsc4fleet.portal import page_state


def my_cpp_code():
    """Functions you added to C++ main that its matches.csv still lists, and their code size (sizes from the Rust repo's
    functions.csv). From the fleet's C++ clone as last fetched: git history, since a PR's file list stops at 100 files."""
    sizes, ME = {}, config.me()
    for d, name in ((config.RUST_CLONE, 'Rust'), (config.CPP_CLONE, 'C++')):
        if not os.path.exists(d + '/.git'):
            raise RuntimeError('no %s clone yet: press "Set up repos" on the settings page' % name)
    for l in page_state.run(['git', '-C', config.RUST_CLONE, 'show',
                  'origin/main:rust/docs/function-index/functions.csv']).splitlines()[1:]:
        p = l.split(',', 2)
        if len(p) > 1 and p[1].isdigit():
            sizes[p[0].upper()] = int(p[1])
    added = re.findall(r'^src/([0-9A-Fa-f]{8})\.cpp$', page_state.run(['git', '-C', config.CPP_CLONE, 'log', 'origin/main', '--author=[+<]%s@' % ME,
                                                             '--diff-filter=A', '--name-only', '--format=', '--', 'src/'], timeout=120), re.M)
    matched = {l.split(',')[0].upper() for l in page_state.run(['git', '-C', config.CPP_CLONE, 'show', 'origin/main:matches.csv']).splitlines()[1:]}
    addrs = {a.upper() for a in added} & matched
    return {'fns': len(addrs), 'bytes': sum(sizes.get(a, 0) for a in addrs), 'unsized': sum(a not in sizes for a in addrs)}


def by_size(index, matched, results, spans, held=None, sdk=frozenset()):
    """Every function with code, by size: how many, how many matched on C++ main, how many of the rest the SDK or the
    linker supplies (`sdk`, sdk_supplied.csv: no C++ to write, so held by no one), and Muse's record there (each row's
    latest try: matched or not, compiles, minutes from its first event to its last). `index` is functions.csv's text,
    `results` the batches' results oldest first, `spans` address -> seconds, `held` holders.py's address -> who holds it."""
    rows = [(r['address'].upper(), int(r['size'] or 0)) for r in csv.DictReader(io.StringIO(index))
            if r['status'] != 'not code' and not r['status'].startswith('part of')]
    last = {}
    for res in results:
        last.update(res)
    out = []
    for lo, hi, label in SIZES:
        mine = [(a, n) for a, n in rows if lo <= n and (hi is None or n <= hi)]
        tried = [last[a] for a, _ in mine if a in last]
        mins = [spans[a] / 60 for a, _ in mine if a in last and a in spans]
        supplied = [(a, n) for a, n in mine if a in sdk and a not in matched]
        out.append({'label': label, 'hi': hi, 'total': len(mine), 'bytes': sum(n for _, n in mine),
                    'matched': sum(a in matched for a, _ in mine), 'matched_bytes': sum(n for a, n in mine if a in matched),
                    'sdk': len(supplied), 'sdk_bytes': sum(n for _, n in supplied),
                    'held': dict(collections.Counter(held[a] for a, _ in mine if a not in matched and a not in sdk
                                                     and a in held)) if held else None,
                    'muse': {'tried': len(tried), 'exact': sum(bool(r.get('exact')) for r in tried),
                             'compiles': statistics.median(r.get('runs') or 0 for r in tried),
                             'minutes': round(statistics.median(mins), 1) if mins else None} if tried else None})
    return out


HELD = {'t': 0, 'v': None}   # legacy inline cache, kept for callers that want a synchronous answer with its own 5-min TTL


def holders():
    """holders.py's answer, or None, INLINE: runs the Rust repo's nextbatch.py so as Dry run — never while that repo's
    tools/ waits for your OK, never while a fleet claim checks the clone out, and with git and gh only where you OK'd
    them. The portal's size chart no longer calls this: production goes through the 'holders' collector (which calls
    `_holders_tick` on its own 300 s thread), so sizes() paints in seconds instead of blocking on the walk. This entry
    point stays for anything that still wants to force a synchronous read (and for the test suite)."""
    if time.time() - HELD['t'] >= 300:
        if 'rust' in tools_hold.tools_held():   # no 15-minute wait: the next refresh after your OK runs it
            HELD['v'] = None
            return None
        HELD['t'] = time.time()
        from lsc4fleet.core import common
        from lsc4fleet.batches import claiming
        try:
            with common.RUST_CLONE_LOCK, common.flock('fleet-rn', claiming.CLAIM_STALE), tools_hold.rust_stage() as (root, env, _):
                HELD['v'] = json.loads(page_state.run([config.PY, '-I', config.HERE + '/scripts/holders.py', root],
                                                      timeout=300, env=env))
            with page_state.LOCK:
                page_state.LATEST['err'].pop('holders', None)
        except Exception as e:   # by size goes on without it; the page says why until a read works
            HELD['v'] = None
            with page_state.LOCK:
                page_state.LATEST['err']['holders'] = '%s: %s' % (type(e).__name__, e)
    return HELD['v']


def _holders_tick():
    """The 'holders' collector's tick: walk every open issue through holders.py, store the result under LATEST['holders']
    so sizes() can read it on its own schedule. Raises on failure — page_state.every then puts the reason under
    LATEST['err']['holders'], same as every other collector. Keeps HELD in sync so a `holders()` call afterwards
    returns the fresh read without re-running the walk."""
    if 'rust' in tools_hold.tools_held():   # the Rust repo's tools/ is waiting for your OK: don't run anything
        return None
    from lsc4fleet.core import common
    from lsc4fleet.batches import claiming
    with common.RUST_CLONE_LOCK, common.flock('fleet-rn', claiming.CLAIM_STALE), tools_hold.rust_stage() as (root, env, _):
        v = json.loads(page_state.run([config.PY, '-I', config.HERE + '/scripts/holders.py', root],
                                       timeout=300, env=env))
    HELD['t'], HELD['v'] = time.time(), v
    return v


def sizes():
    index = page_state.run(['git', '-C', config.RUST_CLONE, 'show', 'origin/main:rust/docs/function-index/functions.csv'])
    raw = lambda name: page_state.run(['gh', 'api', 'repos/%s/contents/%s' % (page_state.REPOS['cpp'], name), '-H',
                                       'Accept: application/vnd.github.raw']).splitlines()[1:]   # (past the header)
    matched = {l.split(',')[0].upper() for l in raw('matches.csv')}
    sdk = {l.split(',')[0].upper() for l in raw('sdk_supplied.csv')}   # what the leaderboard calls SDK or linker
    st = '%s/fleet-state-muse.json' % page_state.STATE_DIR
    results = [b['results'] for b in page_state.read_json(st).get('muse', [])] if os.path.exists(st) else []
    span = {}   # address -> (first, last) event time of its latest run on any Muse key
    for f in glob.glob('%s/muse*/harness/events.jsonl' % page_state.STATE_DIR):
        seen = {}
        for l in open(f, encoding='utf-8', errors='replace'):
            try:
                e = json.loads(l)
            except ValueError:
                continue
            a, t = (e.get('addr') or '').upper(), e.get('t') or 0
            if a:
                t0 = seen.get(a, (t, t))[0]
                seen[a] = (min(t0, t), max(seen.get(a, (t, t))[1], t))
        for a, v in seen.items():
            if v[1] > span.get(a, (0, 0))[1]:
                span[a] = v
    # Read the 'holders' collector's latest answer (may be missing on a cold start; by_size handles held=None fine).
    with page_state.LOCK:
        held = page_state.LATEST.get('holders')
    return by_size(index, matched, results, {a: v[1] - v[0] for a, v in span.items()}, held, sdk)
