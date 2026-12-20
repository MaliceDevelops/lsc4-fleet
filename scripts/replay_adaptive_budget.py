"""M12 offline replay: the adaptive within-row budget (lsc4fleet/matching/adaptive_budget.py) against what the rows did.

Run from the fleet root: python -I scripts/replay_adaptive_budget.py --fixture [--json]
                         python -I scripts/replay_adaptive_budget.py --events state/*/harness/events.jsonl [--sizes sizes.json]

Input is events.jsonl in the fleet's own format (state/<worker>/harness/, or the sanitized rows moonshot_export.py writes).
Each recorded visit (a `start` to its `done`) is the baseline: what search.py's stretch did. The replay asks the policy,
reply by reply, whether it would have let the visit go on, using only what the events carry: builds, best rank, fresh
listings, time. Nothing is compiled and no model is called, so only these can be counted:
- displaced wins: a recorded win that comes after the reply where the policy stops the row;
- freed builds: what the baseline spent after that point;
- late wins retained: wins past the base budget the policy still lets happen;
and these cannot, and are reported as unknown rather than guessed: what a row the policy would have extended would have done,
wins in a reply the policy would have cut short, anchor progress (not in the events), the reason a visit ended.
Equal total spend: the policy's extensions are paid from the builds it freed, richest rows first; whatever is left unpaid is
reported, and the policy never spends more than the baseline did.

The built-in --fixture corpus is scripted to exercise every path. Its totals say nothing about yield.
Tests: python -I tests/test_replay_adaptive_budget.py"""
import argparse
import collections
import glob
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lsc4fleet.matching import adaptive_budget as ab

REPLY = ('compile', 'repeat', 'empty', 'format', 'banned')   # events.jsonl: one model reply each
O1_FROM = 0x82A00000   # harness.O1_FROM: from here a reply holds two sources, not four
BASE = 30              # harness.cap(2 KiB+) = 15 compiles in each of 2 passes
LONGEST = 5 * 3600


def number(v):
    return v if type(v) in (int, float) and not isinstance(v, bool) and math.isfinite(v) else None


def read(paths):
    """[event] from files: invalid lines skipped, the worker named by state/<worker>/harness/events.jsonl, time in `t`."""
    out, bad = [], 0
    for path in paths:
        path = Path(path)
        worker = path.parent.parent.name if path.parent.name == 'harness' else path.stem
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    bad += 1
                    continue
                t = number(e.get('t')) if isinstance(e, dict) else None
                t = number(e.get('elapsed')) if t is None and isinstance(e, dict) else t
                if not isinstance(e, dict) or t is None or not isinstance(e.get('addr'), str) or not isinstance(e.get('what'), str):
                    bad += 1
                    continue
                out.append(dict(e, t=t, worker=e.get('worker') or worker, addr=e['addr'].upper()))
    return out, bad


def visits(events, sizes=None):
    """One dict per recorded visit: the row's start to its `done` (open: none yet). A reply's fresh count is the event's `fresh`;
    without it (sanitized exports drop it) a new listing_id counts as one, a lower bound, and the visit says so."""
    sizes = sizes or {}
    seen, out = collections.defaultdict(list), []
    for e in sorted(events, key=lambda e: e['t']):
        seen[e['worker'], e['addr']].append(e)
    for (worker, addr), stream in seen.items():
        cur = None
        for e in stream:
            if e['what'] == 'start' or cur is None:
                carried = e.get('carried') if isinstance(e.get('carried'), list) and len(e['carried']) == 2 else [0, 0]
                best = number(e.get('best'))
                cur = dict(worker=worker, addr=addr, size=e['size'] if isinstance(e.get('size'), int) else sizes.get(addr),
                           start=e['t'], end=e['t'], closed=False, carried=[number(carried[0]) or 0, number(carried[1]) or 0],
                           rank0=best if best is not None and best >= 0 else None, replies=[], derived_fresh=False,
                           had_start=e['what'] == 'start')
                out.append(cur)
                if e['what'] == 'start':
                    continue
            cur['end'] = e['t']
            if e['what'] in REPLY:
                builds = int(number(e.get('builds')) or 0)
                fresh = number(e.get('fresh'))
                if fresh is None:
                    ids = {r.get('listing') for r in cur['replies']}
                    fresh = int(bool(e.get('listing_id')) and e.get('listing_id') not in ids and builds > 0)
                    cur['derived_fresh'] = True
                cur['replies'].append(dict(t=e['t'], builds=builds, best=number(e.get('best')), fresh=min(int(fresh), builds),
                                           exact=e.get('exact') is True, listing=e.get('listing_id')))
            elif e['what'] == 'done':
                cur['closed'] = True
                cur['done_exact'] = e.get('exact') is True
                cur = None
    return out


def simulate(v, base=BASE, replies_cap=None):
    """What the policy does with one recorded visit (see the module docstring for what that can and cannot say)."""
    recorded = sum(r['builds'] for r in v['replies'])
    win_at = next((i for i, r in enumerate(v['replies']) if r['exact']), None)
    won = win_at is not None
    res = dict(worker=v['worker'], addr=v['addr'], size=v['size'], base=base, recorded_builds=recorded, closed=v['closed'], won=won,
               win_run=None, eligible=False, why_not='', cutoff=None, policy_builds=recorded, freed=0, wanted=0, displaced=False,
               at_risk=False, late=False, late_retained=False, secs_base=round(v['end'] - v['start'], 1),
               secs_policy=round(v['end'] - v['start'], 1), gains=0, grants=[], derived_fresh=v['derived_fresh'])
    per = 2 if int(v['addr'], 16) >= O1_FROM else 4
    used = int(min(v['carried'][0], base))
    limit = min(base, max(base - used, per))
    if won:
        res['win_run'] = int(v['carried'][0]) + sum(r['builds'] for r in v['replies'][:win_at + 1])
        res['late'] = res['win_run'] > base
    if v['size'] is None:
        res['why_not'] = 'size_unknown'
        return res
    plan = ab.plan_for({'adaptive_budget': True}, None, v['size'], base, per, v['rank0'], LONGEST)
    if plan is None:
        res['why_not'] = 'below_2kib'
        return res
    res['eligible'] = True
    most = replies_cap or 10 ** 9   # the row's reply ceiling is not in the events: unbounded unless it is given
    runs, best, k0 = 0, v['rank0'], v['carried'][1]
    for i, r in enumerate(v['replies']):
        left = plan.left(runs, limit, carried=v['carried'][0], replies=k0 + i, most=most,
                         secs=(v['replies'][i - 1]['t'] if i else v['start']) - v['start'])
        if left <= 0:
            res.update(cutoff=i, policy_builds=runs, freed=recorded - runs, displaced=won, secs_policy=round(
                (v['replies'][i - 1]['t'] if i else v['start']) - v['start'], 1), gains=len(plan.gains), grants=list(plan.grants))
            res['late_retained'] = False
            return res
        n = min(r['builds'], left)
        if n < r['builds'] and r['exact']:
            res['at_risk'] = True   # the reply that won is shortened: whether its winning source survives is unknown
        top = max(x for x in (best, r['best'], 0.0) if x is not None)
        for j in range(n):
            plan.note(runs + j + 1, top if j == n - 1 else (best if best is not None else top), j < min(r['fresh'], n))
        best, runs = top, runs + n
        if r['exact'] and not res['at_risk']:
            break
    res.update(policy_builds=runs, freed=recorded - runs, gains=len(plan.gains), grants=list(plan.grants))
    res['late_retained'] = res['late'] and won and not res['at_risk']
    if not won and v['closed'] and runs >= limit:   # the baseline ran its budget out: would the policy have gone on?
        res['wanted'] = max(0, plan.left(runs, limit, carried=v['carried'][0], replies=k0 + len(v['replies']),
                                         most=most, secs=v['end'] - v['start']))
    return res


def summarize(results, bad=0):
    """The comparison at equal total spend, with every unknown named."""
    base_builds = sum(r['recorded_builds'] for r in results)
    wins = [r for r in results if r['won']]
    freed = sum(r['freed'] for r in results)
    pool, funded, funded_rows = freed, 0, []
    for r in sorted((r for r in results if r['wanted']), key=lambda r: (-r['gains'], -r['wanted'], r['worker'], r['addr'])):
        pay = min(r['wanted'], pool)
        if pay:
            pool -= pay
            funded += pay
            funded_rows.append((r['worker'], r['addr'], pay))
    wanted = sum(r['wanted'] for r in results)
    displaced = [r for r in results if r['displaced']]
    known_wins = sum(not r['displaced'] and not r['at_risk'] for r in wins)
    policy_builds = base_builds - freed + funded
    secs_base = sum(r['secs_base'] for r in results)
    secs_policy = sum(r['secs_policy'] for r in results)
    per = lambda a, b: round(a / b, 2) if b else None
    return dict(
        visits=len(results), eligible=sum(r['eligible'] for r in results), unreadable_lines=bad,
        baseline=dict(builds=base_builds, wins=len(wins), late_wins=sum(r['late'] for r in wins), builds_per_win=per(base_builds, len(wins)),
                      secs=round(secs_base, 1), secs_per_win=per(secs_base, len(wins))),
        policy=dict(
            stopped_earlier=sum(r['cutoff'] is not None for r in results), displaced_wins=len(displaced),
            displaced=[(r['worker'], r['addr'], r['win_run']) for r in displaced],
            late_wins_retained=sum(r['late_retained'] for r in results), known_wins=known_wins,
            freed_builds=freed, wanted_extension_builds=wanted, funded_extension_builds=funded, unfunded_extension_builds=wanted - funded,
            builds=policy_builds, spend_vs_baseline=policy_builds - base_builds,
            builds_per_known_win=per(policy_builds, known_wins), secs_without_extensions=round(secs_policy, 1),
            secs_per_known_win=per(secs_policy, known_wins),
            break_even_builds_per_extension_win=per(funded, len(displaced))),
        unknown=dict(
            extension_outcomes='%d funded builds on %d rows: no source for them was ever compiled' % (funded, len(funded_rows)),
            funded_rows=funded_rows, wins_in_shortened_replies=sum(r['at_risk'] for r in results),
            anchor_progress='not in events: the replay runs without that signal, so it can only grant less than live',
            rows_without_size=sum(r['why_not'] == 'size_unknown' for r in results),
            rows_with_derived_fresh=sum(r['derived_fresh'] for r in results),
            open_visits=sum(not r['closed'] for r in results),
            end_reasons='a visit that ran its budget out is assumed to have been stopped by it (early_stop, replies and fleet stops look alike)',
            budget='base %s compiles assumed for every row and no reply ceiling; the recorded settings are not in the events' % BASE,
            time_of_extensions='unknown', side_builds='seed and CPU probe builds are not in the events: counted as 0',
        ))


def report(s):
    b, p, u = s['baseline'], s['policy'], s['unknown']
    lines = ['M12 replay: %d recorded visits, %d of them 2 KiB+ with a known size (%d unreadable lines)' % (s['visits'], s['eligible'], s['unreadable_lines']),
             '', '| | baseline (recorded) | policy, equal spend |', '|---|---:|---:|',
             '| builds | %d | %d (%+d) |' % (b['builds'], p['builds'], p['spend_vs_baseline']),
             '| verified wins | %d | %d known + extension wins unknown |' % (b['wins'], p['known_wins']),
             '| late wins (past the base budget) | %d | %d retained |' % (b['late_wins'], p['late_wins_retained']),
             '| displaced wins | | %d |' % p['displaced_wins'],
             '| builds per win | %s | %s, if extensions win nothing |' % (b['builds_per_win'], p['builds_per_known_win']),
             '| seconds per win | %s | %s, extensions excluded |' % (b['secs_per_win'], p['secs_per_known_win']),
             '', 'Freed %d builds by stopping %d rows earlier; the policy wanted %d more on others and %d were funded (%d unfunded).' % (
                 p['freed_builds'], p['stopped_earlier'], p['wanted_extension_builds'], p['funded_extension_builds'], p['unfunded_extension_builds']),
             ('Break-even: one win per %s funded builds.' % p['break_even_builds_per_extension_win']
              if p['break_even_builds_per_extension_win'] else 'No funded break-even rate available.'),
             '', 'Unknown, not estimated:']
    lines += ['- %s: %s' % (k.replace('_', ' '), v) for k, v in u.items() if k != 'funded_rows']
    return '\n'.join(lines)


# --- the scripted corpus -----------------------------------------------------------------------------------------------

def scripted_events():
    """Events of 28 visits, one archetype each group, 90 s a reply. Scripted to hit every path; not a sample of anything."""
    out, clock = [], [1_000.0]

    def visit(addr, size, replies, carried=None, closed=True, worker='fx'):
        start = clock[0]
        out.append(dict(t=start, worker=worker, addr=addr, what='start', best=-1.0, **({'carried': carried} if carried else {})))
        if size:
            out[-1]['size'] = size
        for i, (builds, best, fresh, exact) in enumerate(replies, 1):
            clock[0] += 90
            out.append(dict(t=clock[0], worker=worker, addr=addr, what='compile', builds=builds, best=round(best, 4), fresh=fresh,
                            exact=exact, listing_id='%012x' % (int(addr, 16) * 64 + i)))
        if closed:
            clock[0] += 1
            out.append(dict(t=clock[0], worker=worker, addr=addr, what='done', exact=bool(replies and replies[-1][3])))
        clock[0] += 3600

    def rise(n, start=0.30, step=0.01, exact_at=None, fresh=1):
        return [(1, min(0.99, start + step * i), fresh, exact_at == i + 1) for i in range(n if exact_at is None else exact_at)]

    def creep(n, exact_at=None):   # one word in 500 a compile after run 28
        return [(1, 0.40 + (0.002 if i >= 28 else 0), 1, exact_at == i + 1) for i in range(n if exact_at is None else exact_at)]

    def repeats(n, exact_at=None):   # a gain every fourth reply, three known listings between
        return [(1, 0.30 + 0.02 * (i // 4), int(i % 4 == 0), exact_at == i + 1) for i in range(n if exact_at is None else exact_at)]

    a = 0x82100000
    for k, win in enumerate((33, 38, 40, None)):      # rising, 3 late wins inside the baseline's own stretch, 1 not won
        visit('%08X' % (a + 4 * k), 2400 + 64 * k, rise(40, exact_at=win))
    for k, win in enumerate((None, None, None, 33)):  # creeping: the stretch's 5 extra builds, one of which wins
        visit('%08X' % (a + 0x100 + 4 * k), 3000, creep(35, exact_at=win))
    for k, win in enumerate((None, None, 36, None)):  # periodic gains, mostly known listings
        visit('%08X' % (a + 0x200 + 4 * k), 4096, repeats(40, exact_at=win))
    for k in range(3):                                # early wins
        visit('%08X' % (a + 0x300 + 4 * k), 2600, rise(9 + 3 * k, exact_at=9 + 3 * k))
    for k in range(3):                                # flat: nothing ever moves
        visit('%08X' % (a + 0x400 + 4 * k), 2800, [(1, 0.35, 1, False)] * 30)
    for k, used in enumerate((35, 41)):               # restarted: builds carried from before
        visit('%08X' % (a + 0x500 + 4 * k), 3300, rise(8, start=0.5), carried=[used, 9])
    for k in range(2):                                # under 2 KiB: no policy
        visit('%08X' % (a + 0x600 + 4 * k), 1024 + 512 * k, rise(40))
    visit('%08X' % (a + 0x700), None, rise(40))      # no size known
    visit('%08X' % (a + 0x704), 2500, rise(20), closed=False)   # still open: no end
    for k in range(4):                                # rising to the very end of the stretch and not won: the policy would go on
        visit('%08X' % (a + 0x800 + 4 * k), 2500 + 100 * k, rise(40, start=0.2, step=0.012))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--events', nargs='*', default=[], help='events.jsonl files or globs')
    ap.add_argument('--sizes', help='JSON {address: bytes} for events without a size')
    ap.add_argument('--fixture', action='store_true', help='the scripted corpus (nothing is read)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    if args.fixture == bool(args.events):
        ap.error('give --fixture or --events')
    sizes = {k.upper(): v for k, v in json.load(open(args.sizes, encoding='utf-8')).items()} if args.sizes else {}
    if args.fixture:
        events, bad = scripted_events(), 0
    else:
        events, bad = read([p for g in args.events for p in sorted(glob.glob(g)) or [g]])
    summary = summarize([simulate(v) for v in visits(events, sizes)], bad)
    print(json.dumps(summary, indent=2) if args.json else report(summary))


if __name__ == '__main__':
    main()
