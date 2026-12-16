"""Claiming rows: how many and how big, the picker (the Rust repo's tools/nextbatch.py, run on a copy that
filters for this fleet), and the batch a claim becomes."""
import csv, glob, json, os, re, subprocess, time
from lsc4fleet.core import config
from lsc4fleet.matching import harness
from lsc4fleet.core import runner
from lsc4fleet.batches import tools_hold
from lsc4fleet.fleet import overnight
from lsc4fleet.core import common
from lsc4fleet.batches import holds, rolling_claims
from lsc4fleet.fleet import night_routes


def refill_capacity(ag):
    """Admit one new claim alongside a published batch. nextbatch checks live PR coverage."""
    with common.LOCK:
        pending=[b for b in ag.batches if not b['settled']]
        if not pending:
            return ag.count
        for b in pending:   # each published, its PR naming its last rows, and none running: one batch at a time left 400
                            # slots idle behind 13 rows, and a claim made after settle waits on its near-miss push, up to 10 min
            if not b['final'] or not b.get('pr') or b['queue'] or common.late(b):
                return 0
            if any(not r['exact'] and a not in b['released'] for a,r in b['results'].items()):
                return 0
        capacity=sum(common.slots(ag,k) for k in ag.keys)
        free=sum(max(0,common.slots(ag,k)-ag.busy[k]) for k in ag.keys)
        return min(free,ag.count) if 2*free>=capacity else 0


def claim(ag):
    count = refill_capacity(ag) if common.routed(ag) else claim_size(ag)
    if not count:
        return
    common.doing(ag, 'claiming %d rows: nextbatch reads every open C++ issue (about a minute)' % count)
    try:
        claim_rows(ag)
    finally:
        if common.ACTIVITY.get(ag.name, [''])[0].startswith('claiming'):
            common.doing(ag, None)


CLAIM_SECS = 1200   # nextbatch's longest run
CLAIM_STALE = 2700   # the claim lock counts as left behind by a killed run only after this: above the longest claim (2400 s)


CLAIM_BYTES_PER_ROW = 64   # a claim holds about this many bytes of code per row its count allows: bigger rows, fewer rows,
                           # so the rest stay free for everyone else


def claim_budget(ag):
    """(bytes of code a claim may hold, the fewest rows it takes): one row a slot, so every slot starts with one."""
    if rolling_claims.rolling(ag):   # only the free slots
        return claim_size(ag) * CLAIM_BYTES_PER_ROW, claim_size(ag)
    return ag.count * CLAIM_BYTES_PER_ROW, sum(common.slots(ag, k) for k in ag.keys)


def claim_size(ag):
    return max(1, rolling_claims.free_slots(ag)) if rolling_claims.rolling(ag) else ag.count


SKIP_SYSTEMS = ('network', 'kernel imports')   # never claimed: network by JOIN.md; import thunks are the linker's (0 of 246 matched)
HANDOUT_BYTES = 64   # PVCPC's OK: rows up to 64 B in other managers' hand-outs are ours to take; PVCPC wants them all matched


MAX_BYTES = 256   # Muse matches 2 of 3 rows up to here and far fewer above; hand-out #5180 says the same cut. An agent's `max_bytes` replaces it


def max_bytes(ag):
    """The biggest function the agent claims. Read on each claim, so a change needs no restart."""
    a = next((x for x in config.load().get('agents', []) if x.get('name') == ag.name), {})
    return int(a.get('max_bytes') or MAX_BYTES)


def full_tries(ag):
    """The most compiles the agent gives a row: one that missed with as many already is its last choice."""
    return harness.BACKENDS.get(ag.keys[0], {}).get('runs') or 2 * harness.cap(MAX_BYTES)


def retry_rank(paths, full=10 ** 9):
    """Every row a fleet tried and missed: address -> (whether a try already used `full` compiles, tries, minus its best
    score as a fraction), for the picker's retry order (not used up, fewest tries, closest to a match). No score counts as 0."""
    rank = {}
    for f in paths:
        for bs in json.load(open(f, encoding='utf-8')).values():
            for b in bs if isinstance(bs, list) else ():
                for a, r in b['results'].items():
                    if not r.get('exact'):
                        x, _, y = (r.get('score') or '0/0').partition('/')
                        used, tries, best = rank.get(a, (False, 0, 0))
                        rank[a] = (used or bool(r.get('early')) or (r.get('runs') or 0) >= full, tries + 1, min(best, -int(x) / int(y) if y and int(y) else 0))
    return rank


def picker_source(src, rank=None, budget=(10 ** 9, 0), first=(), biggest=MAX_BYTES, strict=False):
    """The fleet's copy of nextbatch.py: (source, whether the small-first patch applied). Its last check reads every
    open issue once instead of once per picked row (7 s each, 23 min for 200 rows). It hands out the smallest rows
    first across your systems and systems no hand-out names (other people's after them), none over `biggest` bytes;
    rows functions.csv doesn't list are kept. Rows you gave up on come back last, after every row never tried (JOIN.md:
    the tool won't hand them back unless you claim them by hand): ones that used up their tries last, else fewest tries,
    then closest (`rank`, retry_rank's), then smallest; ones functions.csv doesn't list after all of those (mostly other
    agents' cause-not-found rows). `first` (rows the user wants done now) go before every row past the table, tried or
    not. `strict` (an overnight agent's
    claim: its router turns the rest away): only rows the index gives a system (not SKIP_SYSTEMS) that are code and a
    multiple of 4 bytes, unlisted ones never; and after `first`, rows up to HANDOUT_BYTES in other managers' hand-outs. A claim stops
    at `budget`'s bytes once it has its fewest rows. Every patch is an exact-text swap, so a changed picker just isn't patched."""
    slow = '    if clash := [x for x in got if x in everyone(listing())]:'
    src = src.replace(slow, '    now_taken = everyone(listing())\n    if clash := [x for x in got if x in now_taken]:')
    more = "rows.append((z, int(f['size'] or 0), a))"
    pick = '    return [a for a in dict.fromkeys(todo) if a not in taken and a not in matched and a not in text][:count]'
    index = re.search(r"^INDEX = .*\n", src, re.M)
    later = '        got = cpp_pick(todo + cpp_more(me, systems, local_csv(INDEX), skip), taken, matched, prs, a.count)'
    back = 'gone - others - nothing'
    # nextbatch since 12-16 (#6059, vexel-ac's #38): the index is read once, and rows it doesn't list as code never go
    # out, so ours given up on don't either
    if later not in src and 'def cpp_code(' in src:
        later = later.replace('local_csv(INDEX)', 'index')
        back = 'cpp_code(index) & (%s)' % back
    if not (index and 'NOT_YET =' in src and more in src and pick in src and later in src):
        return src, False
    size = ('\nMAX_BYTES = %d   # lsc4-fleet: no row over this many bytes\n_SIZES = {}\n_RANK = %r\n_FIRST = %r\nBYTES, LEAST = %r\n\n\ndef size(a):\n'
            '    if not _SIZES:\n' % (biggest, rank or {}, list(first), tuple(budget)) + (
            '        for f in local_csv(INDEX):\n'
            '            system = f.get("system", "").strip().lower()\n'
            '            status = f.get("status", "").strip().lower()\n'
            '            if system and system not in (NOT_YET | %r) and status != "not code" and not status.startswith("part of"):\n'
            '                _SIZES[f["address"].upper()] = int(f["size"] or 0)\n'
            '    return _SIZES.get(a, 0)\n\n\ndef small(a):\n    return 0 < size(a) <= MAX_BYTES and size(a) %% 4 == 0\n\n\n' % (set(SKIP_SYSTEMS),)
            if strict else
            "        _SIZES.update((f['address'].upper(), int(f['size'] or 0)) for f in local_csv(INDEX))\n"
            '    return _SIZES.get(a, 0)\n\n\ndef small(a):\n    return size(a) <= MAX_BYTES\n\n\n') +
            'def again(rows):   # lsc4-fleet: rows you gave up on, last: not used up, fewest tries, closest to a match, smallest; unlisted last\n'
            '    return sorted(rows, key=lambda a: (not size(a), *_RANK.get(a, (False, 1, 0)), size(a), a))\n\n\n'
            'def fit(rows, count):   # lsc4-fleet: stop at BYTES of code once LEAST rows are in\n'
            '    out, total = [], 0\n'
            '    for a in rows[:count]:\n'
            '        if len(out) >= LEAST and total + size(a) > BYTES:\n'
            '            break\n'
            '        out.append(a)\n'
            '        total += size(a)\n'
            '    return out\n\n' + (
            '\nHANDOUT_BYTES = %d   # lsc4-fleet: rows up to this size in other managers\' hand-outs are yours (PVCPC, 12-14)\n\n\n'
            'def small_handouts(rows):   # lsc4-fleet: those rows, smallest first\n'
            '    return sorted((a for a in rows if small(a) and size(a) <= HANDOUT_BYTES), key=lambda a: (size(a), a))\n\n' % HANDOUT_BYTES
            if strict else ''))
    src = src.replace(index.group(0), index.group(0) + size, 1)
    src = src.replace(more, "rows.append((z == 3, int(f['size'] or 0), a)) if int(f['size'] or 0) <= MAX_BYTES else None")
    src = src.replace(later, later.replace('skip)', 'skip) + again(%s)' % back)
                      .replace('todo + ', 'todo + _FIRST + ' + 'small_handouts(others - nothing - gone) + ' * strict))
    return src.replace(pick, '    return fit([a for a in dict.fromkeys(todo) if a not in taken and a not in matched and a not in text '
                                     'and small(a)], count)'), True


def claim_wait(out):
    """Seconds before claiming again after nextbatch posted no claim. Its pick losing rows to another agent's claim
    while it ran (several fleets share the small-row pool) is a race: the next tick's fresh read
    skips those rows. So are misses of yours not handed back yet: the next tick does. Anything else (the PR limit, say)
    waits 10 minutes."""
    return 60 if 'were claimed while this ran' in out else 120 if 'that are unmatched and in no open pull request' in out else 600


def claim_rows(ag):
    holds.fetch_main()   # the batch's rows read the newest HOW-TO-MATCH.md, also when the last batch opened no PR
    # One claim at a time on this PC, from the fetch until nextbatch has posted its claim: two agents that read the
    # claims together would both take the same rows (nextbatch's own check after posting only frees rows another login
    # took first, never another agent of yours). Both fleet processes share the lock file; a claim takes about a minute.
    with common.RUST_CLONE_LOCK, common.flock('fleet-rn', CLAIM_STALE):
        common.sh(['git', '-C', common.RUST_CLONE, *common.CRED, 'fetch', '-q', 'origin', 'main'])
        if h := holds.on_hold(now=True):   # the team changed tools/ since you OK'd it: nothing of theirs runs until you OK it
            ag.wait_until = time.time() + 60
            return common.doing(ag, "waiting: %s tools/ changed since you OK'd it. OK it on this PC's settings page; until then the fleet "
                             "claims and compiles nothing" % ' and '.join(holds.HOLD[w] for w in h))
        with tools_hold.rust_stage() as (root, env, revs):   # the OK'd commit's tools/, never the clone's checkout
            row_pin = tools_hold.pin_rows(revs)
            wish = common.STATE_DIR + '/%s-first.txt' % ag.name   # rows the user wants in the next claim, first; one claim, then it is removed
            first = open(wish, encoding='utf-8').read().split() if os.path.exists(wish) else []
            src, capped = picker_source(open(root + '/tools/nextbatch.py', encoding='utf-8').read(),
                                        retry_rank(glob.glob(common.STATE_DIR + '/fleet-state-*.json'), full_tries(ag)),
                                        claim_budget(ag), first, max_bytes(ag), strict=common.routed(ag))
            if common.routed(ag) and capped:
                with common.LOCK:   # rows missed under the current guide are retried too (no skip), fewest tries first
                    held_here={r[1] for b in ag.batches if not b['settled'] for r in b['rows']}
                policy=overnight.policy()
                if not policy['tiers'] or policy['mode']!='run' or not policy['muse']:
                    return
                src=guard_picker(src,held_here)
                src=tier_picker(src, policy, runner.compile_env()['GTA4_IMAGE'], overnight.database(), common.STOP)
            tool = 'tools/.nextbatch-fleet.py'
            open(root + '/' + tool, 'x', encoding='utf-8', newline='\n').write(src)
            if not capped:
                if common.routed(ag):   # an overnight claim never runs without its size and system filters
                    ag.wait_until = time.time() + 600
                    return common.doing(ag, "Claim paused: upstream picker changed. Review the size and system filters.")
                common.log('%s claim error: the picker source changed, so this claim uses the repo order with no %d-byte cap' % (ag.name, max_bytes(ag)))
            count = min(refill_capacity(ag), 2*claim_budget(ag)[1]+1) if common.routed(ag) else claim_size(ag)
            if count<=0:
                return
            if common.routed(ag) and (overnight.policy()!=policy or os.path.exists(common.STOP)):
                return
            p = subprocess.run([common.PY, '-I', root + '/' + tool, '--cpp', '--count', str(count), '--agent', ag.name,   # (from this app's folder)
                                '--model=' + ag.model], cwd=config.HERE, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=CLAIM_SECS,
                               env=env)   # (it runs gh and git by name: PATH holds only theirs and Windows' folders)
    out = p.stdout + p.stderr
    m, iss = re.search(r'^claim: \S+ \(\S+\) (.+)$', out, re.M), re.search(r'from #(\d+)', out)
    held = re.search(r'still holds \d+ claimed row\(s\) on C\+\+ #(\d+) .*?\(([0-9A-F]{8})', out)
    stuck = re.search(r'in no open pull request of yours \(([0-9A-F ]+)', out)
    if stuck and not common.routed(ag) and rolling_claims.drop_tail(ag, stuck.group(1).split()):
        return claim_rows(ag)   # handed back: claim again now (drop_tail is False the second time, so this runs once)
    if held and adopt(ag, held.group(1), held.group(2),row_pin):
        return
    # Use only the survivors of nextbatch's post-claim conflict check.
    accepted=re.search(r'^CLAIMED (\d+) rows on C\+\+ #(\d+): ([0-9A-F ]+)$',out,re.M)
    if 'CLAIMED' not in out or not m or (common.routed(ag) and not accepted):
        if common.routed(ag) and (overnight.policy()!=policy or 'Fleet controls changed' in out):
            ag.empty_scans=0
            return
        if common.routed(ag) and 'nothing free for ' in out and 'in C++ right now' in out and all(b['settled'] for b in ag.batches):
            ag.empty_scans=getattr(ag,'empty_scans',0)+1
            if ag.empty_scans>=2:
                with overnight.db(True) as c:
                    if overnight.current_policy(c)!=policy:
                        return
                    overnight.put(c,'policy',dict(policy,mode='complete',revision=policy['revision']+1))
                return common.doing(ag,'Complete · no eligible rows after two scans')
            ag.wait_until=time.time()+60
            return common.doing(ag,'No eligible rows · checking again in one minute')
        ag.empty_scans=0
        ag.wait_until = time.time() + claim_wait(out)
        common.doing(ag, 'no claim; trying again at %s: %s' % (time.strftime('%H:%M', time.localtime(ag.wait_until)),
                                                       out.strip().splitlines()[-1][:200] if out.strip() else 'no output'))
        return
    ag.empty_scans=0
    picked=accepted[3].split() if accepted else m.group(1).split()
    new_batch(ag, accepted[2] if accepted else iss.group(1), picked, None,row_pin)
    if first:
        os.remove(wish)
        common.log('%s: %d of the %d rows in %s went first in this claim (the rest were taken or matched meanwhile); file removed'
            % (ag.name, len(set(first) & set(m.group(1).split())), len(first), os.path.basename(wish)))


def adopt(ag, issue, first, row_pin=None):
    """nextbatch posted a claim the fleet never recorded (it was stopped mid-claim): take that claim's rows as a batch."""
    me = common.sh(['gh', 'api', 'user', '-q', '.login']).strip()
    found = common.sh(['gh', 'api', '--paginate', 'repos/%s/issues/%s/comments?per_page=100' % (common.CPP, issue), '-q',
                '.[] | select(.user.login=="%s" and (.body|startswith("claim: %s/%s "))) | "\\(.html_url) \\(.body|gsub("\\n";" "))"'
                % (me, me, ag.name)]).strip().splitlines()
    url, _, body = found[-1].partition(' ') if found else ('', '', '')
    known = {r[1] for b in ag.batches for r in b['rows']}
    addrs = [a for a in re.findall(r'\b[0-9A-F]{8}\b', body) if a not in known]
    if first not in addrs:   # the refusal is about some other claim: leave it to the human
        return False
    common.log('%s: adopting its own claim that was posted but never recorded (%s)' % (ag.name, url))
    new_batch(ag, issue, addrs, url,row_pin)
    return True


def new_batch(ag, issue, addrs, url, row_pin=None):
    # the batch's pinned function index (the claim's), else the Rust clone's
    with (tools_hold.batch_index(row_pin) if row_pin
          else open(common.RUST_CLONE + '/rust/docs/function-index/functions.csv', encoding='utf-8', newline='')) as index:
        fn = {r['address'].upper(): int(r['size'] or 0) for r in csv.DictReader(index)}
    for a in addrs:
        if not fn.get(a):
            if common.routed(ag):
                fn[a] = 0   # prepare_routes turns it away
            else:   # shortcut: a row missing from functions.csv gets 64 bytes of words, enough for most; read it if one shows up
                common.log('%s has no size in functions.csv; using 64' % a); fn[a] = 64
    if not url:
        me = common.sh(['gh', 'api', 'user', '-q', '.login']).strip()
        urls = common.sh(['gh', 'api', '--paginate', 'repos/%s/issues/%s/comments?per_page=100' % (common.CPP, issue), '-q',
                   '.[] | select(.user.login=="%s" and (.body|startswith("claim: %s/%s "))) | .html_url' % (me, me, ag.name)]).split()
        url = urls[-1] if urls else 'https://github.com/%s/issues/%s' % (common.CPP, issue)
    ag.matched = {l.split(',')[0]: l.split(',')[2] for l in open(common.CPP_CLONE + '/matches.csv').read().splitlines()[1:]}
    cur = ag.cur()   # only a batch that goes on (one_batch) claims while it runs
    if cur and cur['issue'] == issue:
        with common.LOCK:   # (a row it gave up on and got again starts afresh)
            cur['rows'] = [r for r in cur['rows'] if r[1] not in addrs] + [['-', a, fn[a], ''] for a in addrs]
            cur['results'] = {a: r for a, r in cur['results'].items() if a not in addrs}
            cur['released'] = [a for a in cur['released'] if a not in addrs]
            cur['claims'] = (cur.get('claims') or [cur['claim']]) + [url]
            cur['queue'] += addrs
            common.save()
            common.LOCK.notify_all()
        return common.log('%s batch %d: claimed %d more rows of %d-%d bytes on #%s' % (ag.name, cur['num'], len(addrs), min(fn[a] for a in addrs),
                                                                                max(fn[a] for a in addrs), issue))
    num = max([b['num'] for b in ag.batches] + [0]) + 1
    with common.LOCK:
        if cur:   # its rows are on another hand-out issue: they end there, named in its PR
            cur['final'] = True
        ag.batches.append(dict(num=num, issue=issue, claim=url, started=time.time(), row_pin=row_pin, rows=[['-', a, fn[a], ''] for a in addrs],
                               queue=list(addrs), running={}, results={}, final=False, settled=False, pr=None,
                               branch=None, tip=None, base=None, pushed=[], released=[]))
        if common.routed(ag):
            night_routes.prepare_routes(ag,ag.batches[-1])
        common.save()
        common.LOCK.notify_all()
    common.log('%s batch %d: claimed %d rows of %d-%d bytes on #%s' % (ag.name, num, len(addrs), min(fn[a] for a in addrs),
                                                                 max(fn[a] for a in addrs), issue))


def past_stop(ag):
    """settings.json can give an agent `stop_at` (epoch seconds; Muse's is an hour before its free period ends): from then
    on it claims nothing and starts no row. Read on each tick, so a change needs no restart."""
    a = next((x for x in config.load().get('agents', []) if x.get('name') == ag.name), {})
    return bool(a.get('stop_at')) and time.time() >= a['stop_at']


def claim_next(ag):
    if common.routed(ag):
        p=overnight.policy()
        if getattr(ag,'last_tiers',None)!=p['tiers']:
            ag.empty_scans=0
            ag.last_tiers=p['tiers']
            ag.wait_until=0
        if p['mode']!='run' or not p['muse'] or not p['tiers'] or (any(not x['settled'] for x in ag.batches) and not refill_capacity(ag)):
            return
    if not ag.cur() and rolling_claims.may_claim(ag) and (not rolling_claims.rolling(ag) or rolling_claims.free_slots(ag) >= rolling_claims.refill(ag)):
        claim(ag)


def tier_picker(src, policy, image, db, stop):
    """Filter before posting a claim. Reuse the dispatch classifier in the isolated picker."""
    import inspect
    fit='    for a in rows[:count]:\n        if len(out) >= LEAST'
    post="    run('gh', 'issue', 'comment', n, '-R', CPP, '--body', comment)"
    if src.count(fit)!=1 or src.count(post)!=1:
        raise ValueError('Upstream picker changed. Check the tier and pre-claim gates.')
    code = inspect.getsource(overnight.classify)+'\n'+inspect.getsource(overnight.classify_words)
    code += '''
import functools as _cache
_enabled = %r
_image = %r
_reader = None

@_cache.lru_cache(maxsize=None)
def _allowed(addr):
    global _reader
    if not _enabled:
        return False
    n=size(addr)
    floor=1+(n>64)+(n>100)+(n>200)
    if floor>max(_enabled):
        return False
    if all(k in _enabled for k in range(floor,5)):
        return True
    if _reader is None:
        import capstone
        _reader=(capstone.Cs(capstone.CS_ARCH_PPC,capstone.CS_MODE_32|capstone.CS_MODE_BIG_ENDIAN),open(_image,'rb'))
    return classify_words(*_reader,addr,n)[0] in _enabled

def _check_control():
    import sqlite3, os, json
    db = sqlite3.connect(%r,uri=True,timeout=8)
    try:
        row=db.execute("SELECT body FROM kv WHERE name='policy'").fetchone()
    finally:
        db.close()
    p=json.loads(row[0]) if row else {}
    if (p.get('revision',0)!=%d or p.get('mode','run')!='run' or not p.get('muse',True)
        or p.get('tiers',[1,2,3,4])!=_enabled or os.path.exists(%r)):
        raise SystemExit('Fleet controls changed before claim')

''' % (policy['tiers'],str(image),db.resolve().as_uri()+'?mode=ro',policy['revision'],str(stop))
    src=src.replace('def fit(rows, count):',code+'\ndef fit(rows, count):',1)
    src=src.replace(fit,'    for a in rows:\n        if len(out)>=count: break\n'
                    '        if not _allowed(a): continue\n        if len(out) >= LEAST')
    return src.replace(post,"    _check_control()\n"+post)


def guard_picker(src, skip):
    old='def small(a):\n    return 0 < size(a) <= MAX_BYTES and size(a) % 4 == 0'
    if src.count(old)!=1:
        raise ValueError('Picker filter changed. Claims stopped.')
    return src.replace(old, '_TRIED = set(%r)\n' % sorted(skip)+
        'def small(a):\n    return (a not in _TRIED and len(a)==8 and a.startswith("8") and '
        'all(c in "0123456789ABCDEF" for c in a) and int(a,16)%4==0 and '
        '0 < size(a) <= MAX_BYTES and size(a) % 4 == 0)')
