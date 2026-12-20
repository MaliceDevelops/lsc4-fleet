"""M06, shadow mode only: what would rotating stalled rows have cost, and which late wins would it have delayed?

Nothing here is called by the fleet. worker() and routing.visit() decide as before; this module reads what they
recorded (state/<worker>/harness/events.jsonl, and optionally the fleet-state file's routes) and replays it in
chronological order through the policy below. It opens no network, model, git, claim or settings file, writes
nothing but what a caller asks for, and imports no live module, so it cannot change a claim, a worker or a verdict.

Policy (a proposal to measure, not a rule that runs):
- A visit is a start event closed by a done or error event. Each repeat is first traced to its cause: first,
  restart (the visit before it was cut off), retry (it ended in error), helper, route, claim (a new claim, or the
  row was released and got again), or revisit (nothing above explains it). Only a revisit is ever deferred; every
  other cause runs, and a new claim starts the row afresh (as claiming.py does).
- A row is stalled after DEFER_AFTER finished visits in a row that brought no new best score and no structural
  signature it had not shown before. A stalled row's next revisit is deferred, except:
    * reopen: a changed seed (a start source other than the one the last visit left), guide, tools or strategy
      (agent, loop, harness profile) runs it and starts the count again, that visit the first of the two;
    * explore: every EXPLORE_EVERY-th revisit of a stalled row runs anyway, so at most a tenth of all visits are
      reserved for exploration and no row starves. The count is the row's own, so a restart changes nothing.
- A row whose claim is not confirmed (pending) is never deferred. A row that is released is left out until it is
  claimed again. Nothing starts after stop; the rows deferred then are listed as handed back.
- The scheduler only learns from visits it would have run. A win that arrived on a visit it would have deferred is
  a delayed win, and is reported with how many visits and how many seconds it would have waited, at least.

What a replay cannot say is whether the freed time would have produced more matches. Net unique EXACT per fleet
hour is reported as unmeasured: it takes a prospective trial. Run it by hand from the fleet's folder:

    python -m lsc4fleet.fleet.shadow_schedule [--state state] [--stop EPOCH] [--evidence FILE] [--json]
"""
import argparse
import bisect
import glob
import json
import os
from dataclasses import dataclass, field
from typing import Optional

DEFER_AFTER = 2       # finished visits without a new best or signature before a row is stalled
EXPLORE_EVERY = 10    # one stalled revisit in this many runs anyway: 10% of such visits
EPS = 1e-6            # scores are rounded to four places in events.jsonl
CAUSES = ('first', 'restart', 'retry', 'helper', 'route', 'claim', 'revisit')
DEFERRABLE = frozenset(('revisit',))
UNMEASURED = ('net unique EXACT per fleet hour: a replay cannot say whether the time a deferral frees would be '
              'spent on matches; confirm it in a prospective trial before any rollout',)


@dataclass
class Visit:
    """One start..done (or error) of a row on one worker, as the events recorded it."""
    addr: str
    worker: str
    t0: float
    t1: float = 0.0
    end: str = 'done'        # done, error, interrupted (a later start came first) or open (still going, or cut off last)
    agent: str = ''
    issue: str = ''
    seed: float = -1.0       # best score when it started
    best: float = -1.0       # best score when it ended
    exact: bool = False
    runs: int = 0
    replies: int = 0
    strategy: tuple = ()     # (agent, loop, harness profile); '' where an event did not say
    signature: str = ''      # structural signature of what it ended with, when the event carries one
    seq: int = 0
    cause: str = ''
    seed_shift: bool = False  # it started from other source than the one the visit before it left
    ordinal: int = 0         # which of the row's recorded visits this is, from 1

    @property
    def secs(self):
        return max(0.0, self.t1 - self.t0) if self.end == 'done' else 0.0


@dataclass
class Evidence:
    """What the events alone cannot tell, from the fleet's state or the person running the replay."""
    agent_of: dict = field(default_factory=dict)   # worker -> agent (a key of an agent has its own worker name)
    helpers: frozenset = frozenset()               # workers or agents that only help (settings: helps)
    routes: dict = field(default_factory=dict)     # addr -> agents in its route plan (first, owner, miss)
    releases: dict = field(default_factory=dict)   # addr -> [(released at, claimed again at or None)]
    pending: dict = field(default_factory=dict)    # addr -> [(from, to or None)]: claim not confirmed
    guides: list = field(default_factory=list)     # [(from, digest)], by time: holds.current_guide() changes
    tools: list = field(default_factory=list)      # [(from, digest)], by time: the pinned tools
    stop: Optional[float] = None                   # fleet.stop or stop_at: no visit starts from then on

    def agent(self, worker):
        return self.agent_of.get(worker, worker)

    def released(self, addr, t):
        return any(a <= t and (b is None or t < b) for a, b in self.releases.get(addr, ()))

    def reclaimed(self, addr, lo, hi):
        return any(b is not None and lo <= b <= hi for _, b in self.releases.get(addr, ()))

    def unconfirmed(self, addr, t):
        return any(a <= t and (b is None or t < b) for a, b in self.pending.get(addr, ()))

    @staticmethod
    def at(timeline, t):
        stamps = [x[0] for x in timeline]
        i = bisect.bisect_right(stamps, t)
        return timeline[i - 1][1] if i else None


def _num(value, default=-1.0):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else default


def _int(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else 0


def parse(lines, evidence=None):
    """Visits from events.jsonl lines, in the order they began. A line that is cut off or not an event is skipped."""
    evidence = evidence or Evidence()
    events = []
    for n, line in enumerate(lines):
        try:
            e = json.loads(line)
        except (ValueError, TypeError, RecursionError):
            continue
        if isinstance(e, dict) and isinstance(e.get('addr'), str) and isinstance(e.get('what'), str) \
                and isinstance(e.get('t'), (int, float)) and not isinstance(e.get('t'), bool):
            events.append((float(e['t']), n, e))
    events.sort(key=lambda x: (x[0], x[1]))
    out, opened = [], {}

    def begin(e, t):
        w = str(e.get('worker') or '')
        v = Visit(e['addr'], w, t, t, 'open', evidence.agent(w), str(e.get('issue') or ''), _num(e.get('best')), seq=len(out))
        out.append(v)
        return v

    for t, _, e in events:
        what, addr = e['what'], e['addr']
        if what == 'start':
            if addr in opened:
                old = opened.pop(addr)
                old.end, old.t1 = 'interrupted', t
            opened[addr] = begin(e, t)
        elif what in ('done', 'error'):
            v = opened.pop(addr, None) or begin(e, t)
            v.t1, v.end = t, what
            if what == 'done':
                v.best, v.exact = _num(e.get('best')), e.get('exact') is True
                v.runs, v.replies = _int(e.get('runs')), _int(e.get('replies'))
                v.signature = e['signature'] if isinstance(e.get('signature'), str) else ''
                v.strategy = (v.agent, str(e.get('loop') or ''), str(e.get('harness_profile') or ''))
            if not v.strategy:
                v.strategy = (v.agent, '', '')
    for v in out:
        if v.end == 'open':
            v.t1 = v.t0
        v.strategy = v.strategy or (v.agent, '', '')
    return out


def read(paths, evidence=None):
    lines = []
    for path in paths:
        with open(path, encoding='utf-8', errors='replace') as f:
            lines.extend(f.read().splitlines())
    return parse(lines, evidence)


def trace(visits, evidence=None):
    """Give each visit its cause, and mark a start source that is not where the last visit left off. Returns visits."""
    evidence = evidence or Evidence()
    last = {}
    for v in sorted(visits, key=lambda v: (v.t0, v.seq)):
        prev = last.get(v.addr)
        v.ordinal = prev.ordinal + 1 if prev else 1
        helper = v.worker in evidence.helpers or v.agent in evidence.helpers
        plan = evidence.routes.get(v.addr, ())
        if prev is None:
            v.cause = 'first'
        elif helper:
            v.cause = 'helper'
        elif prev.end == 'interrupted':
            v.cause = 'restart'
        elif prev.end == 'error':
            v.cause = 'retry'
        elif v.agent != prev.agent and v.agent in plan and prev.agent in plan:
            v.cause = 'route'
        elif evidence.reclaimed(v.addr, prev.t1, v.t0) or (v.issue and prev.issue and v.issue != prev.issue):
            v.cause = 'claim'
        else:
            v.cause = 'revisit'
        v.seed_shift = bool(prev and prev.end == 'done' and prev.best >= 0 and v.seed >= 0 and abs(v.seed - prev.best) > EPS)
        if v.cause == 'helper' and prev:
            v.seed_shift = False   # a helper starts from the best source on purpose
        last[v.addr] = v
    return visits


def _unknown(x):
    return x in (None, '', -1)


def _differs(a, b):
    a, b = (tuple(x) if isinstance(x, list) else x for x in (a, b))   # (a tuple read back from JSON is a list)
    if isinstance(a, tuple) and isinstance(b, tuple):
        return any(_differs(x, y) for x, y in zip(a, b))
    return not (_unknown(a) or _unknown(b)) and a != b


@dataclass
class Decision:
    action: str     # run or defer
    reason: str     # first, restart, ..., active, reopen, explore, claim_pending, exact, stalled
    changed: tuple = ()


class Row:
    """What the scheduler knows of one row: only what happened on visits it ran."""
    def __init__(self):
        self.best, self.sigs, self.stalled, self.skipped = None, set(), 0, 0
        self.context, self.exact, self.deferred_from = {}, False, None

    def dump(self):
        return dict(best=self.best, sigs=sorted(self.sigs), stalled=self.stalled, skipped=self.skipped,
                    context=self.context, exact=self.exact, deferred_from=self.deferred_from)

    @classmethod
    def load(cls, data):
        row = cls()
        row.best, row.sigs, row.stalled, row.skipped = data['best'], set(data['sigs']), data['stalled'], data['skipped']
        row.context, row.exact, row.deferred_from = data['context'], data['exact'], data['deferred_from']
        if isinstance(row.context.get('strategy'), list):
            row.context['strategy'] = tuple(row.context['strategy'])
        return row


class Scheduler:
    """Decides, one visit at a time in chronological order. It holds no clock, no random source and no connection."""
    def __init__(self, evidence=None, defer_after=DEFER_AFTER, explore_every=EXPLORE_EVERY):
        self.evidence = evidence or Evidence()
        self.defer_after, self.explore_every = defer_after, explore_every
        self.rows, self.log = {}, []

    def context(self, v):
        ev = self.evidence
        return dict(guide=ev.at(ev.guides, v.t0), tools=ev.at(ev.tools, v.t0), strategy=v.strategy,
                    seed=True if v.seed_shift else None)

    def decide(self, v):
        """The decision for v, from the row's state. Changes nothing."""
        row = self.rows.get(v.addr) or Row()
        if row.exact:
            return Decision('run', 'exact')   # the harness hands back the saved match at once
        if v.cause not in DEFERRABLE:
            return Decision('run', v.cause)
        if self.evidence.unconfirmed(v.addr, v.t0):
            return Decision('run', 'claim_pending')   # a claim not confirmed is never moved
        now = self.context(v)
        changed = tuple(k for k in ('seed', 'guide', 'tools', 'strategy')
                        if (now[k] is True if k == 'seed' else _differs(row.context.get(k), now[k])))
        if changed:
            return Decision('run', 'reopen', changed)
        if row.stalled < self.defer_after:
            return Decision('run', 'active')
        if row.skipped + 1 >= self.explore_every:
            return Decision('run', 'explore')
        return Decision('defer', 'stalled')

    def step(self, v):
        """Decide v, then learn from it if it would have run. Returns (decision, deferred so far, since when)."""
        d = self.decide(v)
        if d.reason == 'exact':
            return d, 0, None
        row = self.rows.setdefault(v.addr, Row())
        done = v.end == 'done'
        rose = done and v.best >= 0 and (row.best is None or v.best > row.best + EPS)
        progress = rose or (done and bool(v.signature) and v.signature not in row.sigs)
        if d.action == 'defer':
            row.skipped += 1
            row.deferred_from = v.t0 if row.deferred_from is None else row.deferred_from
            return d, row.skipped, row.deferred_from
        row.skipped, row.deferred_from = 0, None
        if v.cause != 'helper':   # a helper's strategy is not the row's: its owner's next visit is not a changed one
            row.context = self.context(v)
        if v.cause == 'claim' or d.reason == 'reopen':
            row.stalled = 0   # a new claim starts afresh; a changed input is a new question
        if done:
            if progress:
                row.stalled = 0
            elif v.cause != 'helper':   # a helper's miss is the owner's visit again, not a second one
                row.stalled += 1
            if v.best >= 0 and (row.best is None or v.best > row.best):
                row.best = v.best
            if v.signature:
                row.sigs.add(v.signature)
            row.exact = row.exact or v.exact
        return d, 0, None

    def snapshot(self):
        return {a: r.dump() for a, r in sorted(self.rows.items())}

    def restore(self, data):
        self.rows = {a: Row.load(r) for a, r in data.items()}
        return self


def replay(visits, evidence=None, defer_after=DEFER_AFTER, explore_every=EXPLORE_EVERY):
    """Run recorded visits through the policy in chronological order and report. Same visits in, same report out."""
    evidence = evidence or Evidence()
    trace(visits, evidence)
    sched = Scheduler(evidence, defer_after, explore_every)
    causes = dict.fromkeys(CAUSES, 0)
    count = dict(visits=0, run=0, defer=0, explore=0, reopen=0, claim_pending=0, post_exact=0, open=0, after_stop=0,
                 released=0)
    displaced = dict(attempts=0, unfinished=0, runs=0, secs=0.0, would_improve=0)
    wins, rows = [], {}
    seen_done = {}
    for v in sorted(visits, key=lambda v: (v.t0, v.seq)):
        causes[v.cause] += 1
        info = rows.setdefault(v.addr, dict(visits=0, run=0, deferred=0, best=None, exact=False))
        if evidence.stop is not None and v.t0 >= evidence.stop:
            count['after_stop'] += 1   # fleet.stop or stop_at: none of these would have started, whatever the policy says
            continue
        if evidence.released(v.addr, v.t0):
            count['released'] += 1   # not ours between its release and the claim that gets it again
            continue
        if v.end == 'open':
            count['open'] += 1   # no outcome to judge yet
            continue
        if info['exact']:
            count['post_exact'] += 1   # a row already won: the harness returns the saved match, nothing to rotate
            continue
        recorded = info['best']   # what really happened so far, deferred visits included
        d, streak, first = sched.step(v)
        count['visits'] += 1
        info['visits'] += 1
        if v.end == 'done':
            seen_done[v.addr] = seen_done.get(v.addr, 0) + 1
        if d.reason == 'claim_pending':
            count['claim_pending'] += 1
        if d.action == 'defer':
            count['defer'] += 1
            info['deferred'] += 1
            displaced['attempts'] += 1
            displaced['unfinished'] += v.end != 'done'
            displaced['runs'] += v.runs
            displaced['secs'] += v.secs
            displaced['would_improve'] += bool(v.end == 'done' and v.best >= 0
                                               and (recorded is None or v.best > recorded + EPS))
        else:
            count['run'] += 1
            info['run'] += 1
            count['explore'] += d.reason == 'explore'
            count['reopen'] += d.reason == 'reopen'
        if v.end == 'done' and v.best >= 0:
            info['best'] = max(info['best'] if info['best'] is not None else -1.0, v.best)
        if v.exact and v.end == 'done':
            info['exact'] = True
            late = seen_done[v.addr] > 1
            kind = ('displaced' if d.action == 'defer' else 'rescued_explore' if d.reason == 'explore'
                    else 'rescued_reopen' if d.reason == 'reopen' else 'kept_late' if late else 'first_visit')
            wins.append(dict(addr=v.addr, visit=seen_done[v.addr], late=late, kind=kind, cause=v.cause,
                             delay_visits=streak if d.action == 'defer' else 0,
                             delay_secs=round(v.t1 - first, 1) if d.action == 'defer' else 0.0,
                             until_explore=max(0, explore_every - streak) if d.action == 'defer' else 0))
    stalled = count['defer'] + count['explore']
    exact = {a for a, r in rows.items() if r['exact']}
    late = [w for w in wins if w['late']]
    at_risk = [w for w in late if w['kind'] == 'displaced']
    handed_back = sorted(a for a, r in sched.rows.items() if r.skipped and not r.exact) if evidence.stop is not None else []
    return dict(
        mode='shadow',
        policy=dict(defer_after=defer_after, explore_every=explore_every, deferrable=sorted(DEFERRABLE)),
        counts=count, causes=causes,
        unexplained_revisits=causes['revisit'],
        displaced=dict(displaced, secs=round(displaced['secs'], 1)),
        exploration=dict(visits=count['explore'], share_of_visits=round(count['explore'] / max(1, count['visits']), 4),
                         share_of_stalled=round(count['explore'] / max(1, stalled), 4)),
        wins=wins,
        delayed_wins=dict(late=len(late), late_share=round(len(late) / max(1, len(wins)), 4),
                          displaced=len(at_risk), rescued=sum(w['kind'].startswith('rescued') for w in late),
                          rows=sorted((w['addr'], w['visit'], w['kind']) for w in late)),
        exact=dict(unique=len(exact)),
        handed_back_at_stop=handed_back,
        rows=rows,
        unmeasured=list(UNMEASURED))


def evidence_from_state(path, workers=()):
    """Routes and agent names from a fleet-state file (state/fleet-state-<agents>.json). Reads only."""
    with open(path, encoding='utf-8') as f:
        old = json.load(f)
    agents = {a for a, v in old.items() if isinstance(v, list)}
    routes = {}
    for owner, batches in old.items():
        for b in batches if isinstance(batches, list) else ():
            for addr, rule in (b.get('routes') or {}).items():
                names = [x for x in (rule.get('first'), owner, rule.get('miss')) if x]
                routes[addr] = frozenset(routes.get(addr, ())) | frozenset(names)
    agent_of = {}
    for w in workers:
        base = w.rstrip('0123456789')
        agent_of[w] = w if w in agents else base if base in agents else w
    return Evidence(agent_of=agent_of, routes=routes)


def load_evidence(path):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    pairs = lambda m: {k: [tuple(x) for x in v] for k, v in (data.get(m) or {}).items()}
    return Evidence(agent_of=dict(data.get('agent_of') or {}), helpers=frozenset(data.get('helpers') or ()),
                    routes={k: frozenset(v) for k, v in (data.get('routes') or {}).items()},
                    releases=pairs('releases'), pending=pairs('pending'),
                    guides=[tuple(x) for x in data.get('guides') or ()], tools=[tuple(x) for x in data.get('tools') or ()],
                    stop=data.get('stop'))


def render(report):
    c, d, e, w = report['counts'], report['displaced'], report['exploration'], report['delayed_wins']
    lines = ['M06 shadow scheduling (replay only; nothing ran differently)',
             'policy: defer a revisit after %(defer_after)d visits with no new best or signature; every '
             '%(explore_every)d-th stalled revisit runs' % report['policy'],
             'visits %d: ran %d (explore %d, reopen %d), would defer %d; after stop %d, released %d, open %d, '
             'already exact %d' % (c['visits'], c['run'], c['explore'], c['reopen'], c['defer'], c['after_stop'],
                                   c['released'], c['open'], c['post_exact']),
             'causes: ' + ', '.join('%s %d' % kv for kv in report['causes'].items()),
             'displaced attempts %d (%d unfinished): %d runs, %.0f s; %d of them would have improved the best'
             % (d['attempts'], d['unfinished'], d['runs'], d['secs'], d['would_improve']),
             'exploration: %d visits, %.1f%% of all visits, %.1f%% of stalled revisits'
             % (e['visits'], 100 * e['share_of_visits'], 100 * e['share_of_stalled']),
             'EXACT rows %d; late wins %d (%.0f%%): %d on a visit it would have deferred, %d rescued by exploring or '
             'reopening' % (report['exact']['unique'], w['late'], 100 * w['late_share'], w['displaced'], w['rescued'])]
    lines += ['  delayed %s visit %d: waits >= %d visits and %.0f s, up to %d more until it is explored'
              % (x['addr'], x['visit'], x['delay_visits'], x['delay_secs'], x['until_explore'])
              for x in report['wins'] if x['kind'] == 'displaced']
    if report['handed_back_at_stop']:
        lines.append('handed back at stop: ' + ' '.join(report['handed_back_at_stop']))
    return '\n'.join(lines + ['unmeasured: ' + x for x in report['unmeasured']])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--state', default='state')
    ap.add_argument('--evidence', help='JSON: agent_of, helpers, routes, releases, pending, guides, tools, stop')
    ap.add_argument('--stop', type=float)
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    paths = sorted(glob.glob(os.path.join(a.state, '*', 'harness', 'events.jsonl')))
    workers = [os.path.basename(os.path.dirname(os.path.dirname(p))) for p in paths]
    if a.evidence:
        evidence = load_evidence(a.evidence)
    else:
        states = sorted(glob.glob(os.path.join(a.state, 'fleet-state-*.json')))
        evidence = evidence_from_state(states[0], workers) if states else Evidence()
    if a.stop is not None:
        evidence.stop = a.stop
    report = replay(read(paths, evidence), evidence)
    print(json.dumps(report, indent=1, sort_keys=True) if a.json else render(report))


if __name__ == '__main__':
    main()
