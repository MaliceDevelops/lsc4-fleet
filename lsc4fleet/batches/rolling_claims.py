"""Rolling claims (the agent's "rolling" setting, off by default): a batch's PR opens with the rows done
so far and the rest go on in the next one, so a claim never waits on its slowest rows."""
import os, time
from lsc4fleet.matching import cli_limits, harness
from lsc4fleet.core import common, function_sizes
from lsc4fleet.batches import claiming, pull_requests, releases


PR_ROWS = 20     # one_batch: this many matches in a PR send it for review, unless the agent's `pr_rows` says another number
SWEEP = 10       # finished rows that are pushed or released together, so the hand-out issue doesn't get a comment a row
SWEEP_SECS = 900   # but none waits longer than this


def rolling(ag):
    """The agent's `rolling` setting: one batch that takes new rows as slots free up (advance)."""
    return bool(harness.BACKENDS.get(ag.keys[0], {}).get('rolling'))


def pr_rows(ag):
    return harness.BACKENDS.get(ag.keys[0], {}).get('pr_rows') or PR_ROWS


def one_batch(ag):
    """Whether advance runs the agent's batch: `rolling`, or `pr_rows` alone. That one claims as a plain batch does (`batch`
    rows, with the queue empty and half the slots free), but its matches go for review pr_rows at a time and one draft
    names all its slow rows: a draft per batch held finished matches back and filled the open-PR limit."""
    return rolling(ag) or bool(harness.BACKENDS.get(ag.keys[0], {}).get('pr_rows'))


def free_slots(ag):
    return sum(max(0, common.slots(ag, k) - ag.busy[k]) for k in ag.keys)


def refill(ag):
    """How many slots are free before a batch that goes on claims more rows: rolling, 20, a sixth of a big fleet, half of a
    small one; with `pr_rows` alone, half."""
    n = sum(common.slots(ag, k) for k in ag.keys)
    if not rolling(ag):
        return max(1, (n + 1) // 2)
    return max(1, min(n // 2, max(20, n // 6)))


def may_claim(ag):
    agent = function_sizes.for_agent(ag.name)
    sizes = function_sizes.ranges(agent) if agent.get('enabled', True) and not agent.get('helps') else ()
    if getattr(ag, 'last_sizes', sizes) != sizes:
        ag.wait_until = 0
    ag.last_sizes = sizes
    return (bool(sizes) and not os.path.exists(common.STOP) and time.time() >= ag.wait_until and not claiming.past_stop(ag)
            and not common.regular_paused() and not cli_limits.paused(agent))


def split(ag, b, new=()):
    """What a rolling batch finished leaves it as a batch of its own, whose PR tick then settles and marks ready. The rows
    still running go on under a new number: with new, matches not in the old PR yet, in a draft PR that is opened first,
    so each running row is named in an open PR throughout. b stays the same dict: its workers hold it. A new PR that
    didn't finish opening is recorded on b (open_pr), and this is called again until it has."""
    work = b.get('publish_intent')
    for r in new:
        r['issue'] = b['issue']
    with common.LOCK:
        mine = {r['addr'] for r in new} | set(b['running']) | set(b['queue'])
        nxt = dict(b, num=work['num'] if work else max(x['num'] for x in ag.batches) + 1, rows=[r for r in b['rows'] if r[1] in mine],
                   results={r['addr']: r for r in new}, pushed=[], released=[], release_urls=[], pr=None, branch=None,
                   tip=None, base=None, carried=[], told=None, draft=False)   # (running and queue are b's own: they go on meanwhile)
        nxt.pop('publish_intent', None)
    if new and (got := pull_requests.open_pr(ag, nxt, new, b)) is not True:
        return got
    with common.LOCK:
        b.pop('publish_intent', None)   # saved below with the new PR, never one without the other
        gone = set(b['pushed']) | set(b['released'])
        done = dict(b, rows=[r for r in b['rows'] if r[1] in gone], results={a: r for a, r in b['results'].items() if a in gone},
                    running={}, queue=[], line={}, final=True, settled=not new)   # (without new its PR was closed or merged by hand)
        b.update({k: nxt[k] for k in ('num', 'pushed', 'released', 'release_urls', 'pr', 'branch', 'tip', 'base', 'carried', 'told',
                                      'draft', 'fork') if k in nxt},
                 check=nxt.get('check'), rows=[r for r in b['rows'] if r[1] not in gone],
                 results={a: r for a, r in b['results'].items() if a not in gone})
        for field in ('routes', 'visits', 'route_results'):
            if field in b:
                done[field] = {k: v for k, v in b[field].items() if k in gone}
                b[field] = {k: v for k, v in b[field].items() if k not in gone}
        ag.batches.insert(next(i for i, x in enumerate(ag.batches) if x is b), done)
        common.save()
    common.log('%s batch %d: %d rows still running go on as batch %d%s' % (
        ag.name, done['num'], len(mine) - len(new), b['num'], '' if new else ': #%s is no longer open' % done['pr']))
    return True


def advance(ag, b):
    """A batch that goes on (one_batch), once a minute. Finished rows leave it a few at a time: matches go in its draft PR, misses back on
    the issue. Free slots then get a new claim while slow rows go on, named in the draft (nextbatch refuses a claim over
    rows held in no open PR). At pr_rows matches the PR is sent for review and the rows still running move to a new one,
    unless that would use the last PR you may have open: then it just grows, since no more could be claimed."""
    b['rolling'] = True
    with common.LOCK:
        idle, missed = not (b['running'] or b['queue']), [r for r in b['results'].values() if not r['exact'] and r['addr'] not in b['released']]
        new, room = common.late(b), not b['queue'] and free_slots(ag) >= refill(ag)
    pending = b.get('publish_intent')
    if pending and pending.get('split'):   # finish that PR first: its matches must not be pushed to the old one
        releases.release(ag, b, missed)
        if split(ag, b, new) == 'full':
            return pull_requests.pr_wait(ag, b, common.MAX_PRS)
        return common.doing(ag, None)
    if idle:   # nothing more came in: its PR closes it
        return pull_requests.finalize(ag, b)
    room = room and bool(b['pr'] or new) and may_claim(ag)
    if not (pending or room or len(missed) + len(new) >= SWEEP or (missed or new) and time.time() - b.setdefault('swept', time.time()) >= SWEEP_SECS):
        return
    b['swept'] = time.time()
    releases.release(ag, b, missed)
    if b['pr'] and pull_requests.pr_state(b) != 'OPEN':
        split(ag, b)
    for r in new:
        r['issue'] = b['issue']
    if new:
        full = False
        if not b['pr']:
            if not pending and (n := pull_requests.open_prs()) >= common.MAX_PRS:
                return pull_requests.pr_wait(ag, b, n)
            common.doing(ag, 'batch %d: opening its draft PR (%d matches, the other rows go on)' % (b['num'], len(new)))
            full = pull_requests.open_pr(ag, b, new) == 'full'
        elif common.moved(b) or len(b['pushed']) >= pr_rows(ag) and pull_requests.open_prs() < max(1, common.MAX_PRS - 1):
            common.doing(ag, 'batch %d: #%d %s; opening the next draft PR'
                         % (b['num'], b['pr'], "is on a branch this run can't push to" if common.moved(b) else 'is full'))
            full = split(ag, b, new) == 'full'
        elif pull_requests.push_late(ag, b) != 'OPEN':
            return   # closed this minute: the next look moves its rows on
        if full:   # the other fleet opened one meanwhile
            return pull_requests.pr_wait(ag, b, common.MAX_PRS)
        common.doing(ag, None)
        if not pending:   # (carrying on an earlier commit, a match not in it may be newer: it goes up with the next push)
            releases.release(ag, b, [r for r in new if r['addr'] not in b['pushed'] and r['addr'] in b['results']])   # left out of the PR (build says why)
    if b['pr']:
        pull_requests.tell(ag, b)
        if room and may_claim(ag):
            with common.LOCK:   # misses that ended while this ran (a push takes a minute or two): nextbatch refuses a claim over one
                since = [r for r in b['results'].values() if not r['exact'] and r['addr'] not in b['released']]
            releases.release(ag, b, since)
            claiming.claim(ag)
    with common.LOCK:
        common.save()


def drop_tail(ag, addrs):
    """nextbatch refuses the next claim over tail rows held in no open PR: ones still running in a batch whose PR has
    already merged, and ones that finished between the tick's releases and the claim's read, in any batch (a rolling one
    too: a row that matches while its matches are pushed). Hand them back (a match goes in its open PR), so one slow row
    never holds the fleet up. A row handed back that matches later is not used."""
    hit = False
    for b in ag.batches:
        # a tail row that finished after this tick's releases and before nextbatch read the claims: settle it now
        missed = [b['results'][a] for a in addrs if a in b['results'] and not b['results'][a]['exact']
                  and a not in b['released'] and a not in b.get('line', {})]   # (one a helper still works on stays held)
        if missed:
            releases.release(ag, b, missed)
            hit = True
        if b.get('pr') and {r['addr'] for r in common.late(b)} & set(addrs):
            n = len(b['pushed'])
            pull_requests.push_late(ag, b)
            hit |= len(b['pushed']) > n   # a PR no longer open pushes nothing: no claim again over it
        rows = [a for a in addrs if b['final'] and (a in b['running'] or a in b['queue']) and a not in b['released']]
        if rows:
            with common.LOCK:   # one still queued (a restart puts running rows back) is never started
                b['queue'] = [x for x in b['queue'] if x not in rows]
            releases.release(ag, b, [dict(addr=a, stopped=b['running'].get(a, 'no key yet')) for a in rows],
                    ('%s batch %d\'s PR merged while these %d rows were still running; they are handed back so the next batch '
                     'can start.' % (ag.name.capitalize(), b['num'], len(rows)),
                     'out-of-budget: still running when its batch\'s PR merged; handed back so the next batch could start'))
            hit = True
    if hit:
        with common.LOCK:
            common.save()
    return hit
