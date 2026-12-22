"""Rolling batches for harness.py. Each agent claims a batch with nextbatch.py --cpp, and one queue per batch feeds
every API key it has. When the queue is empty and half of all its slots (keys x jobs) are free, the
batch's matches go up as one PR, its misses are released on the hand-out issue, and the next batch is claimed: one or
two slow rows never hold the rest. Rows still running then are named in the PR; when they finish, matches are pushed to
its branch (or carried into the next batch's PR if it has closed) and misses are released. With the agent's `rolling`
setting one batch goes on instead: free slots get new rows while slow ones run, and every 20 matches or so are a PR
(advance). `pr_rows` gives the same PRs with a whole batch per claim.

  python -I fleet.py --up              start every enabled agent's fleet that is not running (settings.json)
  python -I fleet.py --stop [agent]     stop one fleet, or all of them
  python -I fleet.py --quit             stop the whole fleet program: every fleet, then the portal (stop.bat)
  python -I fleet.py --restart <agent>  stop it and start it again (after changing its settings)
  python -I fleet.py --portal [--open]  start only the portal, http://127.0.0.1:8787 (start.cmd does this, and prints
                                        the links to this PC's pages and the map's Fleet tab: nothing opens a browser;
                                        with --open it then stays, the program's window: a feed of what it does,
                                        and Ctrl+C or closing it stops the whole program)
  python -I fleet.py --status           one look: processes, proxies, batches, what it is doing
  python -I tests/fleet_checks.py      its checks (python -m unittest discover -s tests runs them with the rest)

One process per agent, so a slow or broken agent never holds up another. Everything it starts (each fleet, the LiteLLM
proxies and the portal, which it restarts when one has been down 30 s) runs with no window and outlives the terminal or
Claude Code session that started it.

--fleet <agent>=<harness workers, one per API key>:<rows per claim>:<rows at once per key>; claims go in the order given,
and nextbatch hands out the smallest rows first. The README allows a PR only after `match.py --all` prints EXACT, so each
branch starts from a main commit whose --all run passed in the worktree (checked out detached), and every new row is
compiled again from its committed source. State: state/fleet-state-<agent>.json. Create state/fleet.stop to finish
every batch and claim no more.
"""
import argparse, hashlib, json, os, re, sys, threading, time, types
from lsc4fleet.core import config
from lsc4fleet.matching import cli_limits, harness, helper, provider
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import common, pinning
from lsc4fleet.batches import checks, claiming, holds, idle_release, pull_requests, releases
from lsc4fleet.fleet import lifecycle, routing
from lsc4fleet.batches import rolling_claims

KICKED, KICK_LOCK = [0.0], threading.Lock()   # when compile_held last started a full check of main


def compile_held():
    """Why no compile can run in the C++ clone now ('' when one can). Each would come back "not compiled", so a model
    asked meanwhile spends its tokens for nothing: a clone left at an older main than the matches.csv flags you OK'd
    cost ~370k tokens a row. A full check of main moves the clone to the newest main, often the fix: one starts, at
    most every 10 minutes (it does nothing when main is already checked, or its tools/ wait for your OK)."""
    if not common.CPP_CLONE:   # no C++ clone set up yet (tests, first start): nothing to compile, so nothing held
        return ''
    try:
        why = tools_hold.flags_held(common.CPP_CLONE) or pinning.compiler_changed()
    except (OSError, ValueError):   # matches.csv or settings.json is being replaced: look again, as stopped() does
        return 'a file it reads is being replaced'
    with KICK_LOCK:
        kick = why and not common.CHECK_LOCK.locked() and time.time() - KICKED[0] > 600
        if kick:
            KICKED[0] = time.time()
    if kick:
        def check():
            holds.fetch_main()
            checks.full_check(common.git('rev-parse', 'origin/main').strip())
        threading.Thread(target=check, daemon=True).start()
    return why


UP_AT = [time.time()]   # when this fleet started (main sets it): ramp_slots counts from here


def ramp_slots(ag, key, now=None):
    """slots(), rising evenly from 1 to all of them over the agent's `ramp` minutes after the fleet starts (0: all at once).
    After a restart every row recompiles its best code and then asks the provider within the same minute or two: with
    hundreds of rows that burst alone draws 429s (600 at once drew ~200 in 8 minutes), so they start a few at a time."""
    full, mins = common.slots(ag, key), harness.BACKENDS.get(key, {}).get('ramp', config.RAMP)
    gone = ((time.time() if now is None else now) - UP_AT[0]) / 60
    if not mins or gone >= mins:
        return full
    return max(1, min(full, -(-full * max(gone, 0) // mins)))


HELP_LOCK, HELP_REST = threading.Lock(), {}   # one helper row at a time; helper worker -> when it may try again


def rescue(ag, key, a, guide, matched, row, r):
    """One more conversation on a row ag just missed, by the agent whose settings say `helps: <ag>` (a bigger model with
    a small daily allowance), from the best source so far. While it is busy or resting, misses go out as before."""
    h = next((w for w, i in harness.BACKENDS.items() if i.get('helps') == ag.name and not i.get('close')), None)   # (`close`: helper.py)
    if not h or time.time() < HELP_REST.get(h, 0) or cli_limits.paused(harness.BACKENDS[h]) or not HELP_LOCK.acquire(blocking=False):
        return r
    hb, idle = harness.BACKENDS[h], 'waiting for a row %s misses' % ag.name.capitalize()
    try:
        os.makedirs('%s/%s/harness' % (common.STATE_DIR, h), exist_ok=True)
        common.log('%s %s: %s takes one more try' % (key, row[1], h))
        common.helper_note(h, 'one more try at %s, which %s missed' % (row[1], ag.by(key)))
        r2 = harness.work(types.SimpleNamespace(**dict(vars(a), worker=h, passes=1, used=0, carry={}, prior=r)), guide, matched, row)
        common.helper_note(h, idle)
    except Exception as e:   # most likely its daily allowance ran out: rest until it resets if the error says when
        m = re.search(r'\[reset (\d{10,13})\]', str(e))
        HELP_REST[h] = int(m.group(1)) / (1000 if len(m.group(1)) == 13 else 1) + 60 if m else time.time() + 3600
        common.log('%s %s error: %s; it rests until %s' % (h, row[1], e, time.strftime('%m-%d %H:%M', time.localtime(HELP_REST[h]))))
        common.helper_note(h, 'its calls failed (%s); resting until %s' % (str(e)[:90], time.strftime('%H:%M', time.localtime(HELP_REST[h]))))
        return r
    finally:
        HELP_LOCK.release()
    common.log('%s %s %s %s in %s compiles' % (h, row[1], 'EXACT' if r2['exact'] else 'miss', r2['score'], r2['runs']))
    ratio = lambda x: int(x['score'].split('/')[0]) / max(1, int(x['score'].split('/')[1]))
    out = dict(r2 if r2['exact'] or ratio(r2) > ratio(r) else r, key=key, size=row[2], helped=hb['model'],
               runs=r['runs'] + r2['runs'], tokens=r['tokens'], helper_tokens=r2['tokens'])
    if r2['exact']:
        out.update(helper=h, line=config.line(h, hb))   # its commit carries the helper's own Agent line
    return out


def load():
    old = json.load(open(common.STATE_FILE, encoding='utf-8')) if os.path.exists(common.STATE_FILE) else {}
    checks.shared_checks()
    common.ACTIVE.update(old.get('_active', {}))
    common.IDLE.update(old.get('_idle', {}))
    for a in common.AGENTS:
        a.batches = old.get(a.name, [])
        for b in a.batches:   # rows that were running when the fleet stopped go back in the queue
            line = helper.restore(a, b)   # (misses that wait for a helper are no work for the agent's own keys)
            b['running'] = {x: k for x, k in b['running'].items() if x not in line}
            b['queue'] = [x for x in b['queue'] + list(b['running']) if x not in b['results'] and x not in b.get('released', [])]
            if b['running']:
                got = history(a, b)
                b['used'] = dict(b.get('used', {}), **{x: v['used'] for x, v in got.items()})
                b['carry'] = dict(b.get('carry', {}),
                                  **{x: {k: value for k, value in v.items() if k != 'used'} for x, v in got.items()})
            b['running'] = line


REPLY = ('compile', 'repeat', 'empty', 'format', 'banned')   # events.jsonl: one model reply each


def history(ag, b):
    """What the rows running when the fleet stopped have had in this batch, since their last end: address -> {used:
    compiles, flat: compiles since their best last rose, replies, secs: time spent on them, gaps between runs left out}.
    A restart starts none of it over (search.work_row); their best source is read back as any earlier one is. Before
    12-15 only the compiles carried, so every restart gave each row a fresh `early_stop` streak and a fresh 5 hours."""
    seen = {}
    for k in set(ag.keys) | set(b['running'].values()):   # (a row may have run on another key before the restart)
        f = '%s/%s/harness/events.jsonl' % (common.STATE_DIR, k)
        for l in open(f, encoding='utf-8', errors='replace') if os.path.exists(f) else ():
            try:
                e = json.loads(l)
            except ValueError:   # a line cut off by the stop
                continue
            if e.get('addr') in b['running']:
                seen.setdefault(e['addr'], []).append(e)
    out = {}
    for a, v in seen.items():
        v.sort(key=lambda e: e['t'])
        last = max((k for k, e in enumerate(v) if e['what'] == 'done'), default=-1)
        r, top, began, at = dict(used=0, flat=0, replies=0, secs=0), None, None, None
        for e in v[last + 1:]:
            if e['what'] == 'start':   # a run begins: the one before it counts, the stop between them doesn't
                r['secs'] += at - began if began is not None else 0
                began = at = e['t']
                continue
            at = e['t']
            if e['what'] == 'sibling_probe':   # (search.work_row: a row's one probe, charged once across restarts)
                r['used'] += e.get('builds') or 0
                r['sibling_probes'] = 1
            if e['what'] == 'cpu_preflight_start':
                r['cpu_preflight_started'] = True
            elif e['what'] == 'cpu_preflight_attempt':
                r['cpu_preflight_attempts'] = r.get('cpu_preflight_attempts', 0) + 1
            elif e['what'] == 'cpu_preflight_result':
                r['cpu_preflight_builds'] = r.get('cpu_preflight_builds', 0) + (e.get('builds') == 1)
            if e['what'] not in REPLY:
                continue
            n = e.get('builds') or 0
            r['used'] += n
            r['replies'] += 1
            if top is None or e.get('best', -1) > top:
                top, r['flat'] = e.get('best', -1), 0
            else:
                r['flat'] += n
        r['secs'] = int(r['secs'] + (at - began if began is not None else 0))
        out[a] = r
    return out


def compiled(ag, b):
    """The compiles that the rows running when the fleet stopped have had in this batch: address -> how many
    (history)."""
    return {a: v['used'] for a, v in history(ag, b).items()}


def stopped(ag):
    """claiming.past_stop for a worker, whose thread an error would end for good: while settings.json can't be read (being
    replaced, or a typo in a hand edit) no row starts, and the worker looks again in a few seconds."""
    try:
        return claiming.past_stop(ag)
    except (OSError, ValueError):
        return True


def paused_while_stopping(ag, b):
    """Draining while every key of this agent is paused by cli_limits: no queued row can start, so hand it back to
    settle."""
    return (os.path.exists(common.STOP) and bool(b['queue']) and not b['running']
            and all(cli_limits.paused(harness.BACKENDS[k]) for k in ag.keys))


def worker(ag, key):
    a = types.SimpleNamespace(worker=key, wt=common.CPP_CLONE, issue='105', rounds=8, seed=True, passes=2)
    last_pause = ''
    while True:
        while 'cpp' in holds.on_hold():   # no compiles while the C++ team's changed tools/ waits for your OK (a Rust one: no claims)
            time.sleep(30)
        if why := compile_held():   # no model calls while no compile can run: the row waits in its queue
            last_pause = why
            if common.ACTIVITY.get(ag.name, [''])[0] != why:
                common.doing(ag, why)
            time.sleep(30)
            continue
        if pause := cli_limits.recheck(harness.BACKENDS[key]):
            last_pause = pause
            if common.ACTIVITY.get(ag.name, [''])[0] != pause:
                common.doing(ag, pause)
            time.sleep(15)
            continue
        if last_pause and common.ACTIVITY.get(ag.name, [''])[0] == last_pause:
            common.doing(ag, None)
        last_pause = ''
        if not lifecycle.proxy_up(key):   # a dead proxy pauses this key; its rows wait instead of failing
            common.log('%s: proxy down, waiting for it' % key)
            while not lifecycle.proxy_up(key):
                time.sleep(15)
            common.log('%s: proxy back' % key)
        with common.LOCK:
            while (common.regular_paused() or ag.name in common.IDLE
                   or not (b := next((b for b in ag.batches if b['queue']), None))
                   or ag.busy[key] >= ramp_slots(ag, key) or stopped(ag)):
                common.LOCK.wait(5 if ramp_slots(ag, key) < common.slots(ag, key) else 15)   # (an adaptive key's rows, and a ramp's, change without a word)
            addr = b['queue'].pop(0)
            b['running'][addr] = key
            ag.busy[key] += 1
            common.touch(ag)
            a.used, a.carry = b.get('used', {}).get(addr, 0), b.get('carry', {}).get(addr) or {}
            row, a.issue, matched = next(tuple(r) for r in b['rows'] if r[1] == addr), b['issue'], ag.matched
            a.row_pin=b.get('row_pin')
        try:
            guide = holds.current_guide()
            r = routing.visit(ag, key, b, a, guide, matched, row)
            r.setdefault('key', key)
            r['size'] = row[2]
            common.log('%s %s %s %s in %s compiles' % (key, addr, 'EXACT' if r['exact'] else 'miss', r['score'], r['runs']))
            if not r['exact'] and not r.get('path'):
                r = rescue(ag, key, a, guide, matched, row, r)
            r.update(harness=common.HARNESS, guide=hashlib.sha1(guide.encode()).hexdigest()[:8])
        except cli_limits.Paused as e:
            last_pause = str(e)
            common.doing(ag, last_pause)
            with common.LOCK:
                ag.busy[key] -= 1
                del b['running'][addr]
                b['queue'].append(addr)
                common.save()
                common.LOCK.notify_all()
            continue
        except Exception as e:   # the model call failed four times: try the row again, up to three times
            common.log('%s %s error: %s' % (key, addr, e))
            r = None
        with common.LOCK:
            common.STREAK[key] = 0 if r else common.STREAK[key] + 1
            ag.busy[key] -= 1
            del b['running'][addr]
            fails = b.setdefault('fails', {})
            # a down proxy is not the row's fault, nor is a key whose calls keep failing (an expired aws login, a dead key)
            fails[addr] = fails.get(addr, 0) + (r is None and lifecycle.proxy_up(key) and common.STREAK[key] <= 1)
            if r:
                b.get('route_results', {}).pop(addr, None)
            if r and not r.get('path') and helper.wait_for(ag, b, r):
                pass
            elif r:
                b['results'][addr] = r
            elif fails[addr] < 3:
                b['queue'].append(addr)
            else:
                b['results'][addr] = dict(n='-', addr=addr, exact=False, score='0/0', runs=0, key=key, size=row[2],
                                          diff=[], tokens=[0, 0], error=True)
            if r:
                common.touch(ag)
            common.save()
            common.LOCK.notify_all()
        note = '%s: its model calls keep failing; paused, trying again every 5 minutes%s' % (
            key, ' (check `aws login`)' if 'bedrock/' in json.dumps(harness.BACKENDS[key]['litellm']) else
            ' (check its key and model on the settings page)')
        if r is None:
            if common.STREAK[key] >= 2 and common.ACTIVITY.get(ag.name, [''])[0] != note:
                common.doing(ag, note)
            time.sleep(300 if common.STREAK[key] >= 2 else 60)
        elif common.ACTIVITY.get(ag.name, [''])[0] == note:
            common.doing(ag, None)


def tick(ag):
    if ag.name in common.IDLE and not idle_release.attempt(ag):
        return   # nothing of it goes on while its release is undecided
    for batch in ag.batches:
        if batch.get('pending_notes'):
            releases.release_notes(ag, batch)
    if 'cpp' in holds.on_hold():
        return
    b = ag.cur()
    stop_time = bool(b and b['queue'] and claiming.past_stop(ag))
    if b and b['queue'] and (stop_time or paused_while_stopping(ag, b)):
        # its rows already running finish; the rest go back on the issue now
        with common.LOCK:
            left, b['queue'] = b['queue'], []
            common.save()
        if stop_time:
            opening = ('%s batch %d hands these %d rows back untouched: %s has reached its stop time and starts '
                       'nothing more. Its matches from this batch, if any, go in its PR.'
                       % (ag.name.capitalize(), b['num'], len(left), ag.name.capitalize()))
            why = (opening, 'other: not started')
        else:
            opening = ('%s batch %d hands these %d rows back untouched: every model CLI for %s is paused, and the '
                       'fleet is stopping. Its matches from this batch, if any, go in its PR.'
                       % (ag.name.capitalize(), b['num'], len(left), ag.name))
            why = (opening, 'other: not started: model CLI paused while stopping')
        releases.release(ag, b, [dict(addr=a, untried=True) for a in left], why)
    with common.LOCK:
        # half the slots free: waiting for whole keys to go idle left most slots empty behind a few slow rows
        # (a batch with none of its own rows running has nothing to wait for, whoever's rows fill the slots)
        ready = b and not b['queue'] and (not b['running'] or 2 * sum(max(0, common.slots(ag, k) - ag.busy[k]) for k in ag.keys)
                                           >= sum(common.slots(ag, k) for k in ag.keys))
    helper.sweep(ag)
    if b and (rolling_claims.one_batch(ag) or b.get('publish_intent', {}).get('split')):   # (split: the setting changed)
        rolling_claims.advance(ag, b)
    elif ready:
        pull_requests.finalize(ag, b)
    for x in ag.batches:   # a tail row that missed is released now: an unreleased miss makes nextbatch refuse the next claim
        if x['final'] and not x['settled']:
            releases.release(ag, x, [r for r in list(x['results'].values()) if not r['exact'] and r['addr'] not in x['released']])
    for x in ag.batches:   # a row that matches after its batch's PR opened goes in that PR now: held, it blocks the next claim
        if x['final'] and not x['settled'] and x['pr'] and common.late(x):
            pull_requests.push_late(ag, x)
    claiming.claim_next(ag)   # before settle: its near-miss push waits up to 10 min on the full check of main, every slot idle
    for x in ag.batches:
        if x['final'] and not x['settled'] and set(x['running']) <= set(x['released']) and not x['queue']:
            pull_requests.settle(ag, x)   # a row still running that was already handed back is not ours: its batch need not wait for it
    pull_requests.unblock(ag)


def supervise(ag):
    while True:
        try:
            tick(ag)
        except Exception as e:   # GitHub or git hiccup: log it, try again next minute
            common.log('%s: %s' % (ag.name, e))
        time.sleep(60)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--wt', default=config.CPP_CLONE); ap.add_argument('--fleet', action='append', default=[])
    ap.add_argument('--up', action='store_true')
    ap.add_argument('--status', action='store_true'); ap.add_argument('--portal', action='store_true'); ap.add_argument('--open', action='store_true')
    ap.add_argument('--keep-portal', action='store_true'); ap.add_argument('--restart')
    ap.add_argument('--stop', nargs='?', const='', default=None); ap.add_argument('--quit', action='store_true')
    ap.add_argument('--release-idle', nargs='?', const='', default=None)   # the portal's (idle_release.sweep)
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    os.makedirs(common.STATE_DIR, exist_ok=True)
    if a.up:
        return lifecycle.up()
    if a.portal:
        links = lifecycle.portal(a.open)
        return a.open and lifecycle.watch(links)
    if a.quit:
        return lifecycle.quit_app()
    if a.status:
        return lifecycle.status()
    if a.restart:
        return lifecycle.restart(a.restart)
    if a.stop is not None:
        return lifecycle.stop(a.stop or None)
    if a.release_idle is not None:
        return idle_release.sweep(a.release_idle == 'retry')
    common.CPP_CLONE, lifecycle.KEEP_PORTAL = a.wt.replace('\\', '/'), a.keep_portal
    assert 'noreply.github.com' in common.git('config', 'user.email'), 'commits need your GitHub noreply address: press "Set up repos"'
    common.FORK = common.fork()
    if common.FORK:
        common.log("you can't push to %s: batch branches go to your fork %s" % (common.CPP, common.FORK))
    UP_AT[0] = time.time()
    common.AGENTS.extend(common.Agent(s) for s in a.fleet)
    common.STATE_FILE ='%s/fleet-state-%s.json' % (common.STATE_DIR, '-'.join(g.name for g in common.AGENTS))
    locks = []   # held as long as this fleet runs, so nothing else releases its rows (idle_release)
    for ag in common.AGENTS:
        while not (held := idle_release.lock(ag.name)):
            common.log('%s: waiting for the process that has its claims' % ag.name)
            time.sleep(5)
        locks.append(held)
    # read before anything rewrites the state file
    last = {g.name: idle_release.last_active(g.name) for g in common.AGENTS}
    load()
    for ag in common.AGENTS:
        idle_release.decide(ag, last[ag.name])
        if ag.name not in common.IDLE:
            releases.hand_back(ag)
    for i in harness.BACKENDS.values():   # a helper of one of these agents waits for its first miss
        if any(i.get('helps') == g.name for g in common.AGENTS):
            common.ACTIVITY[i['agent']] = [('waiting for a close miss of %s' if i.get('close') else 'waiting for a row %s misses')
                                           % i['helps'].capitalize(), time.time()]
    holds.current_guide()   # a worktree with no guide fails here, at start, not on every row
    common.HARNESS = holds.fleet_version()
    for ag in common.AGENTS:
        for batch in ag.batches:
            if not batch['settled'] and batch['queue']:
                if not batch.get('row_pin'):
                    batch['row_pin']=tools_hold.pin_rows()
                for oid in batch['row_pin']:
                    tools_hold.pinned_bytes(oid)
        ag.matched = {l.split(',')[0]: l.split(',')[2] for l in open(common.CPP_CLONE + '/matches.csv').read().splitlines()[1:]}
        if ag.name in common.IDLE:
            idle_release.attempt(ag)   # before its workers start; tick tries again while it can't
        # Older routed batches may still have queued claims. Verify ownership before resuming on the owner.
        if ag.name not in common.IDLE and any(b.get('tiers') and b['queue'] for b in ag.batches):
            routing.recover_claims(ag)
        for k in ag.keys:
            os.makedirs('%s/%s/harness' % (common.STATE_DIR, k), exist_ok=True)
            p = provider.pace(harness.BACKENDS[k])
            for _ in range(type(p).MOST + type(p).MOST // 4 if p else ag.jobs):   # (an adaptive key's threads mostly wait for their turn)
                threading.Thread(target=worker, args=(ag, k), daemon=True).start()
        for w in helper.helpers(ag.name):
            os.makedirs('%s/%s/harness' % (common.STATE_DIR, w), exist_ok=True)
            threading.Thread(target=helper.run, args=(ag, w), daemon=True).start()
    threading.Thread(target=checks.base, daemon=True).start()   # the first full check runs while the first batch does
    threading.Thread(target=lifecycle.keepup, daemon=True).start()
    if common.SETTINGS['sandbox']:
        from lsc4fleet.matching import sandbox
        sandbox.ON = True   # only this process keeps containers open (settings: sandbox_warm)
    common.log('fleet up: ' + ', '.join('%s on %d keys x %s, %d rows a claim' % (
        g.name, len(g.keys), '%d (adaptive)' % common.slots(g, g.keys[0]) if provider.pace(harness.BACKENDS[g.keys[0]]) else g.jobs,
        g.count) for g in common.AGENTS))
    for ag in common.AGENTS:   # one supervisor per agent: a 10-minute nextbatch claim for one never holds up another
        threading.Thread(target=supervise, args=(ag,), daemon=True).start()
    while True:
        if os.path.exists(common.STOP) and all(not g.cur() and all(x['settled'] for x in g.batches) for g in common.AGENTS):
            common.log('fleet.stop: every batch is finished; stopping'); return
        time.sleep(60)


def cli():
    """The command line: fleet.py in the app's folder runs this."""
    main()
