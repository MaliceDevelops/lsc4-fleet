"""Claims left behind: after 48 hours with no work on them, an agent's unfinished rows go back on the issue the next
time the app is opened, so they don't block everyone else. Its matches and the rows in its PRs stay.

An agent's own fleet does this as it starts, before its workers. The portal does it for every agent with no fleet
running (fleet.py --release-idle), also one since disabled or removed. The agent's lock below keeps the two apart."""
import glob, json, os, re, time, types
from lsc4fleet.core import common, config
from lsc4fleet.fleet import lifecycle, routing
from lsc4fleet.batches import releases

IDLE_SECS = 48 * 3600
CLAIM = re.compile(r'claim:\s*[^\s/]+/([^\s(]+)', re.I)   # claim: <github>/<agent> (<model>) <addresses>
ADDRESS = re.compile(r'\b(?:0x)?(8[0-9A-Fa-f]{7})\b')
CHUNK = 100   # rows a comment: GitHub refuses one over 65,536 characters, and a batch can hold hundreds of misses


def lock(name):
    """Agent name's lock, or None while another process has it. A fleet holds it as long as it runs; close it (or end)
    to let go. An OS lock: a killed process leaves nothing behind."""
    f = open('%s/agent-%s.hold' % (common.STATE_DIR, name), 'a+b')
    if routing._reserve(f, 0):
        return f
    f.close()


def last_active(name):
    """When agent name last worked on a claim, by any state file that has it; None when none does. A state file from
    before the fleet recorded that counts from when it was last written, so read this before anything rewrites it."""
    seen = []
    for f in glob.glob(common.STATE_DIR + '/fleet-state-*.json'):
        with open(f, encoding='utf-8') as h:
            data = json.load(h)
        if name in data:
            seen.append(data.get('_active', {}).get(name) or os.path.getmtime(f))
    return max(seen, default=None)


def held(b):
    """The batch's claimed rows that are not finished: queued, running, waiting for a helper, or missed and not yet
    released. Not a match, nor a row in its PR."""
    if b.get('settled'):
        return []
    done = set(b.get('released', [])) | set(b.get('pushed', [])) | {a for a, r in b['results'].items() if r['exact']}
    rows = b['queue'] + list(b['running']) + list(b.get('line') or {})
    rows += [a for a, r in b['results'].items() if not r['exact']]
    return [a for a in dict.fromkeys(rows) if a not in done]


def decide(ag, last):
    """Marks ag's claims for release when it has been idle long enough. The mark is saved before anything is posted:
    until the release is through, no worker starts on those rows, however many restarts that takes."""
    if last is None:
        return
    now = time.time()
    with common.LOCK:
        if last > now:   # the clock went back: how long it has been is unknown, so it counts from now
            common.ACTIVE[ag.name] = now
            common.save()
            return common.log('%s: its last activity is in the future (was the clock changed?); nothing released'
                              % ag.name)
        common.ACTIVE.setdefault(ag.name, last)
        if ag.name not in common.IDLE and now - last >= IDLE_SECS and any(held(b) for b in ag.batches):
            common.IDLE[ag.name] = now
            common.save()
            common.log('%s: no activity for %d hours: releasing its unfinished claims'
                       % (ag.name, (now - last) // 3600))


def attempt(ag):
    """Releases a marked agent's claims; False when it could not: they stay recorded and marked for the next try."""
    try:
        give_back(ag)
    except Exception as e:
        common.doing(ag, "holding its rows: idle for 48 hours, and they couldn't be released yet; trying again (%s)"
                     % config.paths(str(e))[:200])
        return False
    with common.LOCK:
        common.IDLE.pop(ag.name, None)
        common.LOCK.notify_all()
    wish = '%s/%s-hand-back' % (common.STATE_DIR, ag.name)   # it asked for the rows that have just gone back
    if os.path.exists(wish):
        os.remove(wish)
    common.doing(ag, None)
    return True


def comments(path):
    """The claim and release comments at this API path, as (when, id, issue's URL, login, text), read as nextbatch.py
    reads them: space before `claim:` or `release` doesn't count."""
    data = common.sh(['gh', 'api', '--paginate', 'repos/%s/%s' % (common.CPP, path),
                      '--jq', '.[]|[.created_at,.id,.issue_url,.user.login,.body]|@json'])
    out = []
    for line in data.splitlines():
        when, ident, issue, who, body = json.loads(line)
        body = (body or '').strip()
        if re.match(r'claim:|release', body, re.I):
            out.append((when, ident, issue, (who or '').lower(), body))
    return out


def owners(issues, claimer, rows):
    """row -> (login, agent, issue number) of its newest claim that its claimer hasn't released since. claimer: (login,
    agent) whose rows these are. A claim is live for only 12 hours, so by now someone else may have claimed one from an
    issue of their own: every issue's comments since ours are read, however long ago that was."""
    seen, ours = [], {}
    for issue in issues:
        got = comments('issues/%s/comments?per_page=100' % issue)
        if not got:
            raise RuntimeError('Cannot confirm the claims on #%s' % issue)
        seen += got
    for when, _, _, who, body in sorted(seen):
        if (m := CLAIM.match(body)) and (who, m[1].lower()) == claimer:
            ours.update((a.upper(), when) for a in ADDRESS.findall(body))
    if since := min((ours[a] for a in rows if a in ours), default=None):
        seen += comments('issues/comments?since=%s&sort=created&direction=asc&per_page=100' % since)
    claims = {}
    for _, _, issue, who, body in sorted(set(seen)):
        named = {a.upper() for a in ADDRESS.findall(body)}
        if body.lower().startswith('claim:'):
            m = CLAIM.match(body)
            for a in named:
                claims.setdefault(a, []).append((who, m[1].lower() if m else '', issue.rsplit('/', 1)[-1]))
        else:   # as nextbatch.py: a release frees its writer's claims on that issue, all of them when it names none
            for a in named or list(claims):
                claims[a] = [c for c in claims.get(a, []) if (c[0], c[2]) != (who, issue.rsplit('/', 1)[-1])]
    return {a: v[-1] for a, v in claims.items() if v}


def give_back(ag):
    me = config.me().lower()
    todo = [(b, held(b)) for b in ag.batches]
    newest = owners(sorted({str(b['issue']) for b, rows in todo if rows}), (me, ag.name.lower()),
                    [a for _, rows in todo for a in rows]) if any(rows for _, rows in todo) else {}
    for b, rows in todo:
        if rows:
            # not ours any more (released, or claimed again) or matched by someone meanwhile: nothing to post about
            mine = (me, ag.name.lower(), str(b['issue']))
            gone = [a for a in rows if newest.get(a) != mine or a in ag.matched]
            with common.LOCK:
                # for the PR's text, below
                b['idle_released'] = list(dict.fromkeys(b.get('idle_released', []) + rows))
                drop(b, gone)
                b['released'] += gone
                common.save()
            if gone:
                common.log('%s batch %d: not released, no longer its claim or already matched: %s'
                           % (ag.name, b['num'], ' '.join(gone)))
            ours = [a for a in rows if a not in gone]
            if ours and not ag.line:
                ag.line = agent_line(ag.name)
            for i in range(0, len(ours), CHUNK):
                part = ours[i:i + CHUNK]
                releases.release(ag, b, [entry(b, a) for a in part], (
                    '%s batch %d releases these %d rows: 48 hours without activity on the PC that claimed them.'
                    % (ag.name.capitalize(), b['num'], len(part)), 'other: released after 48 hours without activity'))
                with common.LOCK:
                    drop(b, part)
                    common.save()
                common.log('%s batch %d: released after 48 hours without activity: %s'
                           % (ag.name, b['num'], ' '.join(part)))
        if b.get('idle_released'):
            if b.get('pr'):
                unname(b)
            with common.LOCK:
                del b['idle_released']
                b['told'] = None
                common.save()


def entry(b, a):
    """Row a as releases.release lists it."""
    r = b['results'].get(a) or (b.get('line') or {}).get(a, {}).get('r')
    # a skipped row's reason can name other addresses, which would be released with it
    if r and not r.get('skipped'):
        return dict(r, addr=a)
    started = r or a in b['running'] or b.get('used', {}).get(a)
    return dict(addr=a, unfinished=True) if started else dict(addr=a, untried=True)


def drop(b, rows):
    """Takes rows out of the batch's work (under common.LOCK). Their best sources stay on disk."""
    b['queue'] = [a for a in b['queue'] if a not in rows]
    for a in rows:
        b['running'].pop(a, None)
        if x := (b.get('line') or {}).pop(a, None):
            b['results'][a] = x['r']


def unname(b):
    """nextbatch takes a row named in an open PR's text as that PR's: the released ones are written there as
    8200_0010."""
    body = common.sh(['gh', 'pr', 'view', str(b['pr']), '-R', common.CPP, '--json', 'body', '-q', '.body']).strip()
    new = body
    for a in b['idle_released']:
        new = re.sub(r'(?i)\b(?:0x)?%s\b' % a, '%s_%s' % (a[:4], a[4:]), new)
    if new != body:
        common.gh_body(['pr', 'edit', str(b['pr']), '-R', common.CPP], new)


def agent_line(name):
    """The Agent line for an agent with no fleet of its own, also one that settings no longer has."""
    a = next((a for a in config.load().get('agents', []) if a.get('name') == name), {})
    model = a.get('model') or a.get('api_model') or a.get('connect')
    return config.line(name, dict(agent=name, model=model)) if model else '%s/%s' % (config.me(), name)


def matched():
    try:
        with open(config.CPP_CLONE + '/matches.csv', encoding='utf-8') as f:
            return {l.split(',')[0] for l in f.read().splitlines()[1:]}
    except OSError:
        return set()


def sweep(retry=False):
    """Every state file whose agents have no fleet running. retry: only releases already marked, none newly found."""
    for f in glob.glob(common.STATE_DIR + '/fleet-state-*.json'):
        try:
            one(f, retry)
        except Exception as e:
            common.log('%s: idle claims not looked at: %s' % (os.path.basename(f), config.paths(str(e))))


def one(f, retry):
    with open(f, encoding='utf-8') as h:
        data = json.load(h)
    names = [k for k in data if not k.startswith('_')]
    if not (data.get('_idle') or not retry and any(held(b) for n in names for b in data[n])):
        return
    locks = [lock(n) for n in names]
    try:
        if not all(locks) or any(lifecycle.running(n, strict=True) for n in names):
            return   # its fleet does this itself
        written = os.path.getmtime(f)
        last = {n: last_active(n) for n in names}
        with open(f, encoding='utf-8') as h:   # as it is now that it's ours
            data = json.load(h)
        common.STATE_FILE = f
        for target, key in ((common.CHECKED, '_checked'), (common.ACTIVITY, '_activity'), (common.ACTIVE, '_active'),
                            (common.IDLE, '_idle')):
            target.clear()
            target.update(data.get(key, {}))
        for n in names:   # a save must not make an old state file's other agents look newly active
            common.ACTIVE.setdefault(n, written)
        common.AGENTS[:] = [types.SimpleNamespace(name=n, keys=[n], batches=data[n], line=None, matched=matched())
                            for n in names]
        for ag in common.AGENTS:
            if not retry:
                decide(ag, last[ag.name])
            if ag.name in common.IDLE:
                attempt(ag)
    finally:
        for held_lock in locks:
            if held_lock:
                held_lock.close()
