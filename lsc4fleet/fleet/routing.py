"""Run an owner's size-specific plan in its own process. A destination never claims the row or expands its own routes."""
import contextlib, itertools, json, os, re, time, types
from lsc4fleet.core import common, config, function_sizes
from lsc4fleet.fleet import lifecycle
from lsc4fleet.matching import cli_limits, harness, provider


def plan(owner, rule):
    return [name for name in (rule.get('first'), owner, rule.get('miss')) if name]


def _reserve(file, slot):
    """An OS lock per slot, shared by all owner processes and automatically released on exit."""
    try:
        if os.name == 'nt':
            import msvcrt
            file.seek(slot)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


_offsets = itertools.count()


def available(a):
    return a and a.get('enabled', True) and not a.get('helps') and not 0 < (a.get('stop_at') or 0) <= time.time()


@contextlib.contextmanager
def slot(keys, jobs, destination=None):
    """A routed visit and the agent's own visits count towards the same per-key limit."""
    while True:
        for w in keys:
            pace = provider.pace(harness.BACKENDS[w])
            limit = max(1, pace.rows() if pace else jobs)
            path = os.path.join(common.STATE_DIR, w, 'harness')
            os.makedirs(path, exist_ok=True)
            # Hundreds of simultaneous visits shouldn't all scan from the first slot.
            start = next(_offsets)
            for index in range(limit):
                i = (start + index) % limit
                with open(os.path.join(path, 'slot-%d.lock' % i), 'a+b') as f:
                    if _reserve(f, i):
                        yield w
                        return
        time.sleep(1)
        if destination and not available(function_sizes.for_agent(destination)):
            raise RuntimeError('Destination stopped while waiting for a worker')


def _score(r):
    eq, _, total = (r.get('score') or '0/0').partition('/')
    return int(eq) / max(1, int(total))


def combine(previous, current):
    """Keep the best source and its attribution, but charge every visit."""
    if not previous:
        return current
    best = current if current['exact'] or _score(current) > _score(previous) else previous
    result = dict(best)
    if not result['exact']:
        notes = (previous.get('tried') or []) + (current.get('tried') or [])
        result['tried'] = list(dict.fromkeys(notes))[-20:]
    for field in ('runs', 'secs', 'replies'):
        result[field] = sum(r.get(field) or 0 for r in (previous, current))
    if any('cpu_preflight_started' in r for r in (previous, current)):
        result['cpu_preflight_started'] = any(r.get('cpu_preflight_started') for r in (previous, current))
        for field in ('cpu_preflight_attempts', 'cpu_preflight_builds'):
            result[field] = sum(r.get(field) or 0 for r in (previous, current))
    result['tokens'] = [a + b for a, b in zip(previous['tokens'], current['tokens'])]
    return result


def visit(ag, key, b, args, guide, matched, row):
    """Persist each completed miss before the next call so a restart resumes at the right agent."""
    addr = row[1]
    rule = b.get('routes', {}).get(addr, {})
    if not rule:
        with slot([key], ag.jobs):
            return harness.work(args, guide, matched, row)
    steps = plan(ag.name, rule)
    progress = b.get('route_results', {}).get(addr, {})
    best, tried = progress.get('best'), progress.get('tried', [])
    resume = len(tried)
    for index, name in enumerate(steps[resume:], resume):
        own = name == ag.name
        choice = None if own else function_sizes.for_agent(name)
        keys = [key] if own else [w for w, info in harness.BACKENDS.items()
                                   if info.get('agent') == name and not info.get('helps') and lifecycle.proxy_up(w)]
        if not own and (not keys or not available(choice) or cli_limits.paused(harness.BACKENDS[keys[0]])):
            common.log('%s: %s unavailable for %s, skipping this visit' % (ag.name, name, addr))
            tried = tried + [name]
            continue
        try:
            with slot(keys, ag.jobs if own else int(choice.get('jobs') or 2), None if own else name) as worker:
                with common.LOCK:
                    b['running'][addr] = worker
                    path = b.setdefault('visits', {}).setdefault(addr, [])
                    if not path or path[-1] != name:
                        path.append(name)
                    common.save()
                call = types.SimpleNamespace(**dict(vars(args), worker=worker, prior=best))
                if index != resume:
                    call.used, call.carry = 0, {}
                result = harness.work(call, guide, matched, row)
                result.update(key=worker, size=row[2], line=config.line(worker, harness.BACKENDS[worker]))
                best = combine(best, result)
        except Exception as exc:
            if own:
                raise
            common.log('%s: %s failed for %s: %s' % (ag.name, name, addr, exc))
        tried = tried + [name]
        if best and (best['exact'] or best.get('skipped')):
            break
        if len(tried) == len(steps):
            break
        with common.LOCK:
            b.setdefault('route_results', {})[addr] = dict(best=best, tried=tried)
            b.get('used', {}).pop(addr, None)
            b.get('carry', {}).pop(addr, None)
            common.save()
    if not best:
        raise RuntimeError('No result for the routed function')
    return dict(best, path=list(b['visits'][addr]))


def recover_claims(ag):
    """Recheck the original issue before resuming a claim after restart."""
    me=config.me().lower()
    for issue in {str(b['issue']) for b in ag.batches if b['queue']}:
        since=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime(time.time()-7*86400))
        data=common.sh(['gh','api','--paginate',f'repos/{common.CPP}/issues/{issue}/comments?since={since}&per_page=100',
                 '--jq','.[]|[.user.login,.body]|@json'])
        owners={}
        for line in data.splitlines():
            user,body=json.loads(line)
            # Match nextbatch's parser, including leading whitespace in issue comments.
            body = body.strip()
            if not re.match(r'^(claim:|release)', body, re.I):
                continue
            who=user.lower()
            names={a.upper() for a in re.findall(r'\b(?:0x)?(8[0-9a-fA-F]{7})\b',body)}
            if body.lower().startswith('claim:'):
                m=re.match(r'claim:\s*[^\s/]+/([^\s(]+)',body,re.I)
                owners.update({x:(who,m[1].lower() if m else '') for x in names})
            else:
                for x in names or list(owners):
                    if owners.get(x,('',))[0]==who:
                        owners.pop(x,None)
        if not owners:
            raise RuntimeError('Cannot confirm active claims on #'+issue)
        for b in ag.batches:
            if str(b['issue'])!=issue:
                continue
            for addr in b['queue'][:]:
                if owners.get(addr)!=(me,ag.name.lower()) or addr in ag.matched:
                    b['queue'].remove(addr)
                    b['released'].append(addr)
                    common.log('Skipping %s, already matched or no longer claimed' % addr)
