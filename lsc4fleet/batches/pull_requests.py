"""A batch's PR from opening to merged: opened (or a draft first), finished, late matches pushed,
unblocked when main moved, and settled."""
import json, os, re, time, types
from lsc4fleet.core import config
from lsc4fleet.core import common
from lsc4fleet.batches import checks, commits, holds, near_share, pr_text, releases
from lsc4fleet.matching import harness, row_commit


def open_pr(ag, b, ex, owner=None):
    """Open b's PR with a commit for each of ex: True, False when none verified, 'full' at the PR limit. What goes up is
    recorded in owner['publish_intent'] before the push, so a lost reply or a stopped run carries on with that commit and
    branch (publish_intent) instead of opening a second PR. owner: the batch in ag.batches that keeps the record; b,
    unless b is split's new batch, which isn't there yet."""
    owner = b if owner is None else owner
    if owner.get('publish_intent') and (got := publish_intent(ag, b, owner)) != 'rebuild':
        return got
    again = owner.get('publish_intent')   # it waited at the PR limit with its branch up: that branch takes a new commit
    b['base'] = checks.base()
    b['check'] = common.CHECKED[b['base']]
    tip, kept = commits.build(ag, b['base'], ex)
    if not kept:
        if again:   # nothing left to put on the branch that waited for room: it goes, then its record
            common.git(*common.CRED, 'push', '-q', '--force-with-lease=refs/heads/%s:%s' % (again['branch'], again['was']),
                       common.remote(), ':refs/heads/' + again['branch'])
            with common.LOCK:
                del owner['publish_intent']
                common.save()
        return False
    if again:
        b['num'], b['branch'] = again['num'], again['branch']
    else:
        names = common.git(*common.CRED, 'ls-remote', '--heads', common.remote())
        while True:
            b['branch'] = 'work-%s-rolling-batch-%d-%s-%s' % (b['issue'], b['num'], config.me().lower(), ag.name)
            if '/' + b['branch'] + '\n' not in names + '\n':
                break
            b['num'] += 1
    with common.flock('fleet-pr', 300):   # both fleets: count and open as one step, so two can't make it four
        if open_prs() >= common.MAX_PRS:
            return 'full'
        with common.LOCK:   # rows still running: a draft, which can't merge and leave them held in no open PR (settle marks it ready)
            work = dict(num=b['num'], branch=b['branch'], tip=tip, addresses=[r['addr'] for r in kept], base=b['base'],
                        check=b['check'], fork=common.FORK, split=owner is not b,
                        draft=bool(b['running'] or b['queue'] or again and again['draft']))
            if again:
                work['was'] = again['was']
            owner['publish_intent'] = work
            common.touch(ag)
            common.save()
        push_branch(work, work.get('was'))
        number = create_pr(ag, b, work)
        take_pr(ag, b, owner, work, number)
    common.log('%s batch %d: PR #%d with %d rows' % (ag.name, b['num'], number, len(kept)))
    return True


def publish_intent(ag, b, owner=None):
    """Carry on a publication that didn't finish, even after a restart: take its PR if it was opened, else push the saved
    commit and open one. At the PR limit it isn't published later as it is, being out of date by then: with nothing
    pushed the record goes, and with its branch up, 'rebuild' tells open_pr, once there is room, to build again for it."""
    owner = b if owner is None else owner
    work = owner['publish_intent']
    branch, tip = work.get('branch') or b['branch'], work['tip']
    if not re.fullmatch(r'work-[\w.-]+', branch) or not re.fullmatch('[0-9a-f]{40}', tip):
        raise ValueError('Unexpected publication target')
    with common.LOCK:
        work['branch'] = branch
    ours = (tip, work.get('was'))   # (was: what the branch held before a newer commit was to replace it)
    with common.flock('fleet-pr', 300):
        prs = json.loads(common.sh(['gh', 'pr', 'list', '-R', common.CPP, '--head', branch, '--state', 'all', '--json',
                                    'number,headRefOid,author']))
        mine = [p for p in prs if p['author']['login'].lower() == config.me().lower()]
        seen = next((p for p in mine if p['headRefOid'] == tip), None)
        if seen:
            number = seen['number']
            # its text as of now: rows released since it opened (idle_release, which had no PR to edit) must not stay named
            view = dict(b, **published(b, work))
            common.gh_body(['pr', 'edit', str(number), '-R', common.CPP, '--title', pr_text.pr_title(ag, view)],
                           pr_text.pr_body(ag, view))
        else:
            if any(p not in mine or p['headRefOid'] not in ours for p in prs):
                raise RuntimeError('Publication branch changed. Review ' + branch)
            there = common.git(*common.CRED, 'ls-remote', '--heads', common.remote(), 'refs/heads/' + branch).split()
            there = there[0] if there else None   # (on your fork, when it pushes there)
            if there and there not in ours:
                raise RuntimeError('Unexpected remote tip for ' + branch)
            full = not prs and open_prs() >= common.MAX_PRS
            if full or work.get('rebuild'):
                with common.LOCK:
                    if there:
                        work.update(rebuild=True, was=there)
                    else:
                        del owner['publish_intent']
                    common.save()
                return 'full' if full else 'rebuild'
            with common.LOCK:   # push rights may have changed since it was saved: its branch goes where this run pushes
                work.update(fork=common.FORK, draft=bool(work['draft'] or b['running'] or b['queue']))
                common.save()
            if there != tip:
                push_branch(work, there)
            number = create_pr(ag, b, work)
        take_pr(ag, b, owner, work, number)
    common.log('Recovered PR #%d with %d verified matches' % (number, len(work['addresses'])))
    return True


def push_branch(work, was):
    """Push the recorded commit to its branch; was: what the branch holds now, if it is there."""
    lease = ['--force-with-lease=refs/heads/%s:%s' % (work['branch'], was)] if was else []
    common.git(*common.CRED, 'push', '-q', *lease, common.remote(), '%s:refs/heads/%s' % (work['tip'], work['branch']))


def published(b, work):
    """What b holds once the recorded commit is its PR."""
    return dict({k: work[k] for k in ('num', 'base', 'check') if k in work}, branch=work['branch'], tip=work['tip'],
                pushed=list(work['addresses']), draft=work['draft'], fork=work.get('fork', ''))


def create_pr(ag, b, work):
    """Open the PR for the recorded commit, which is on its branch; its number. b itself is left as it was."""
    view = dict(b, **published(b, work))
    title, body = pr_text.pr_title(ag, view), pr_text.pr_body(ag, view)
    try:
        url = common.gh_body(['pr', 'create', '-R', common.CPP, '--head', common.head(view), '--base', 'main', '--title',
                              title, *(['--draft'] if view['draft'] else [])], body)
    except RuntimeError as e:   # opened already, and `gh pr list` didn't show it yet: gh names it
        if not (had := re.search(r'already exists:\s*\S+/pull/(\d+)', str(e))):
            raise
        common.gh_body(['pr', 'edit', had[1], '-R', common.CPP, '--title', title], body)
        return int(had[1])
    return int(url.rstrip('/').split('/')[-1])


def take_pr(ag, b, owner, work, number):
    """b has its PR. split's new batch isn't saved yet, so there the record stays until split saves both at once."""
    with common.LOCK:
        b.update(published(b, work), pr=number)
        if owner is b:
            del b['publish_intent']
        common.touch(ag)
        if owner is b:
            common.save()


def open_prs():
    """Your open C++ PRs as JOIN.md counts them: one draft is free (ready ones, plus every draft past the first)."""
    d = [p['isDraft'] for p in json.loads(common.sh(['gh', 'pr', 'list', '-R', common.CPP, '--author', '@me', '--state', 'open', '--limit', '200',
                                               '--json', 'isDraft']) or '[]')]
    return d.count(False) + max(0, d.count(True) - 1)


def pr_wait(ag, b, n):
    text = ("batch %d: waiting: %d PRs of yours are open (one draft doesn't count), the most allowed; it opens its PR when one of them merges"
            % (b['num'], n))
    if common.ACTIVITY.get(ag.name, [''])[0] != text:   # checked every minute: log it once
        common.doing(ag, text)


def finalize(ag, b):
    with common.LOCK:
        res = list(b['results'].values())
        tail = len(b['running']) + len(b['queue'])
    ex = [r for r in res if r['exact']]
    if b['pr'] and b.get('rolling'):   # its PR is open already: tick pushes what's left, hands the misses back and settles it
        with common.LOCK:
            b['final'] = True
            common.save()
        return
    if not ex and tail:
        return   # nothing to open a PR with yet, so the running rows can't be named in one: wait for them
    fresh = not b.get('publish_intent')   # (a started publication goes on: its PR may be open, and be what fills the limit)
    if ex and not b['pr'] and fresh and (n := open_prs()) >= common.MAX_PRS:   # nextbatch won't hand out more until these rows are in a PR
        return pr_wait(ag, b, n)
    for r in ex:
        r['issue'] = b['issue']
    common.doing(ag, 'batch %d: releasing misses and opening the PR (%d matches, %d rows still running)' % (b['num'], len(ex), tail))
    releases.release(ag, b, [r for r in res if not r['exact'] and r['addr'] not in b['released']])
    got = ex and not b['pr'] and open_pr(ag, b, ex)
    if got == 'full':   # the other fleet opened one while this one was building
        return pr_wait(ag, b, common.MAX_PRS)
    if ex and not b['pr'] and not got and tail:
        return
    # Release what the commit left out. Not after carrying on an earlier one, or with a PR from before this call: a match
    # not in it may have come in since, and goes up as a late one (settle).
    if got and fresh or not b['pr']:
        releases.release(ag, b, [r for r in ex if r['addr'] not in b['pushed'] and r['addr'] not in b['released']])
    if b['pr'] and not b.get('noted'):
        common.gh_body(['issue', 'comment', b['issue'], '-R', common.CPP],
                'Note: #%d opens %s batch %d: %d of %d rows match, %d released%s.\n\nAgent: %s'
                % (b['pr'], ag.name.capitalize(), b['num'], len(b['pushed']), len(b['rows']), len(b['released']),
                   ', %d still running' % tail if tail else '', ag.line))
        b['noted'] = True
    with common.LOCK:
        b['final'] = True
        common.save()
    common.doing(ag, None)


def push_late(ag, b):
    """Push a batch's late matches to its PR while that PR is open; returns the PR's state ('' with no PR, 'MOVED': moved).
    It returns only once every match build kept is on the branch and recorded in b['pushed'] (or raises, recording
    nothing): its callers release a late match that isn't in b['pushed'] by then as left out. Before the push,
    b['pushing'] records what goes up, so a run stopped mid-push (a Restart) leaves a record the next run settles first
    (adopt_remote)."""
    if common.moved(b):
        return 'MOVED'
    new = common.late(b)
    state = common.sh(['gh', 'pr', 'view', str(b['pr']), '-R', common.CPP, '--json', 'state', '-q', '.state']).strip() if b['pr'] else ''
    if b.get('pushing') and state == 'OPEN':   # a run stopped mid-push: did that push land?
        commits.adopt_remote(ag, b)
        new = common.late(b)
    elif b.get('pushing') and state:   # merged or closed since: it takes no more, but what landed is in it
        head = common.sh(['gh', 'pr', 'view', str(b['pr']), '-R', common.CPP, '--json', 'headRefOid', '-q', '.headRefOid']).strip()
        with common.LOCK:
            was = b.pop('pushing')
            if head == was['tip']:   # (else the rows stay late: settle carries them on, as with no record)
                b['tip'] = head
                b['pushed'] += [a for a in was['rows'] if a not in b['pushed']]
            common.save()
        new = common.late(b)
    if new and state == 'OPEN':
        common.doing(ag, 'batch %d: pushing %d late matches to #%d' % (b['num'], len(new), b['pr']))
        for attempt in range(3):
            for r in new:   # (each try: a row that matched since the last one has none yet)
                r['issue'] = b['issue']
            tip, kept = commits.build(ag, b['tip'], new)
            with common.LOCK:   # what goes up, before it does: a stop between the push and the save below can't lose track of it
                b['pushing'] = {'tip': tip, 'rows': [r['addr'] for r in kept]}
                common.save()
            try:
                common.git(*common.CRED, 'push', '-q', common.remote(), '%s:refs/heads/%s' % (tip, b['branch']))
                break
            except RuntimeError as e:
                if not any(x in str(e) for x in REJECTED) or attempt == 2 or not commits.adopt_remote(ag, b):
                    with common.LOCK:
                        b.pop('pushing', None)
                        common.save()
                    raise
                new = common.late(b)   # the branch as it is: the rest go up on it now (the loop builds again)
                if not new:
                    break
        else:
            raise RuntimeError('batch %d: #%d kept moving while it pushed' % (b['num'], b['pr']))
        with common.LOCK:
            if b.pop('pushing', None) is not None:   # (adopt_remote took it already when the branch was this tip)
                b['tip'] = tip
                b['pushed'] += [r['addr'] for r in kept if r['addr'] not in b['pushed']]
            common.touch(ag)
            common.save()
        common.gh_body(['pr', 'edit', str(b['pr']), '-R', common.CPP], pr_text.pr_body(ag, b))
        common.log('%s batch %d: pushed %d late rows to #%d' % (ag.name, b['num'], len(kept), b['pr']))
        common.doing(ag, None)
    return state


LOOK_SECS, LOOKED = 600, {}   # agent -> when unblock last asked GitHub
TEAM = ('OWNER', 'MEMBER', 'COLLABORATOR')   # whose comment can hold a PR here: anyone on GitHub may comment on one


def unblock(ag):
    """Every 10 minutes: merge main into the agent's PRs that are out for review and conflict with it, and act on a
    review comment that holds one (fix_hold). Drafts wait: settle does it right before one goes out, so main moving on
    doesn't fill them with merges."""
    from lsc4fleet.batches import claiming   # (claiming reaches this module through rolling_claims)
    mine = {b['pr']: b for b in ag.batches if b.get('pr') and b.get('tip') and not b.get('draft')}
    if not mine or time.time() - LOOKED.get(ag.name, 0) < LOOK_SECS:
        return
    LOOKED[ag.name] = time.time()
    # 40, not 200: `commits` asks for every commit's authors, and 200 PRs came to 1,000,000 nodes, past GitHub's
    # 500,000, so the whole call failed (12-16: "requesting up to 1,000,000 possible nodes")
    for p in json.loads(common.sh(['gh', 'pr', 'list', '-R', common.CPP, '--author', '@me', '--state', 'open', '--limit', '40',
                            '--json', 'number,isDraft,mergeable,headRefOid,author,comments,commits']) or '[]'):
        b = mine.get(p['number'])
        if b and not p['isDraft'] and p['mergeable'] == 'CONFLICTING' and p['headRefOid'] == b['tip']:   # (else someone works on it)
            unblock_one(ag, b)
        team = dict(p, comments=[c for c in p.get('comments') or [] if c.get('authorAssociation') in TEAM])
        h = b and not p['isDraft'] and config.held(team, (p.get('author') or {}).get('login'))
        if h and h['url'] not in b.get('holds', ()) and 'cpp' not in holds.on_hold() and not claiming.past_stop(ag):
            fix_hold(ag, b, h, p['headRefOid'])   # (no compile while tools/ waits for an OK, none past stop_at)


def fix_hold(ag, b, hold, head):
    """A team member's comment holds b's PR (config.held: newer than its last commit; the team's checker posts one for
    a refused row). Once per comment: each row of the PR it names (an address, or src/<ADDRESS>.cpp) is tried again
    with it as a note. One that comes back EXACT (so passing the team's source rules: compile_compare.compile_bytes)
    and changed goes on the PR's branch in place of the old; any other is taken out of the PR (its file, matches.csv
    and README.md lines) and handed back on the issue. head: the branch's tip as GitHub has it."""
    with common.LOCK:   # recorded first: whatever happens below, one comment is acted on once, never in a loop
        b.setdefault('holds', []).append(hold['url'])
        common.save()
    if common.moved(b):
        return common.log("%s batch %d: #%d is held by a review comment, on a branch this run can't push to; "
                          "left for you" % (ag.name, b['num'], b['pr']))
    if not commits.adopt_remote(ag, b):   # (it fetched the branch: others' commits stay; the fix goes on top)
        common.log('%s batch %d: #%d has commits someone else pushed; the fix goes on top of them'
                   % (ag.name, b['num'], b['pr']))
        b['tip'] = head
    said = {a.upper() for a in re.findall(r'\b([0-9A-Fa-f]{8})\b', hold['text'])}
    rows = sorted((a for a in said & set(b['pushed'])
                   if common.git('ls-tree', '--name-only', b['tip'], 'src/%s.cpp' % a).strip()),
                  key=lambda a: int(a, 16))
    if not rows:
        return common.log('%s batch %d: #%d is held by a review comment that names none of its rows; left for you'
                          % (ag.name, b['num'], b['pr']))
    common.doing(ag, 'batch %d: a review comment holds #%d over %s; trying %s again with it' % (
        b['num'], b['pr'], ' '.join(rows), 'it' if len(rows) == 1 else 'them'))
    fixed, back = [], []
    for a in rows:
        old = common.git('show', '%s:src/%s.cpp' % (b['tip'], a))
        r = rerun(ag, b, a, hold['text'], old)
        if r and r['exact'] and row_commit.commit_text(r['src']) != old:
            fixed.append(dict(r, issue=b['issue']))
        else:   # (the same file again fixes nothing: the comment would still hold it)
            back.append(r or dict(addr=a, error=True))
    tip = drop_rows(ag, b, b['tip'], rows)
    tip, kept = commits.build(ag, tip, fixed) if fixed else (tip, [])
    back += [r for r in fixed if r not in kept]   # (build logs why it left one out)
    common.git(*common.CRED, 'push', '-q', common.remote(),   # (refused if anyone pushed meanwhile)
               '%s:refs/heads/%s' % (tip, b['branch']))
    with common.LOCK:
        b['tip'] = tip
        b['pushed'] = [a for a in b['pushed'] if a not in {r['addr'] for r in back}]
        for r in kept:
            b['results'][r['addr']].update(src=r['src'], sym=r['sym'], flags=r['flags'])
        common.touch(ag)
        common.save()
    common.gh_body(['pr', 'edit', str(b['pr']), '-R', common.CPP, '--title', pr_text.pr_title(ag, b)],
                   pr_text.pr_body(ag, b))
    common.log('%s batch %d: #%d was held by a review comment on %s: %d fixed and pushed%s' % (
        ag.name, b['num'], b['pr'], ' '.join(rows), len(kept),
        ', %d taken out of it (%s)' % (len(back), ' '.join(r['addr'] for r in back)) if back else ''))
    releases.release(ag, b, back, (
        '%s batch %d takes these %d rows out of #%d: a review comment held them there, and one more try with it '
        'gave no changed source that matches EXACT and passes the checker.'
        % (ag.name.capitalize(), b['num'], len(back), b['pr']),
        'other: held in its PR by a review comment, and one more try with it did not fix that'))
    common.doing(ag, None)


def rerun(ag, b, addr, text, old):
    """addr once more, on the agent's least busy key, from scratch with the comment that holds it and its source in the
    PR as a note (harness.work_row); its result, or None when the model calls failed."""
    key = min(ag.keys, key=lambda k: ag.busy[k])
    row = next((tuple(r) for r in b['rows'] if r[1] == addr), None) or ('-', addr, b['results'][addr]['size'], '')
    note = ('\n\nThis function is matched already, in your open PR, but a review comment holds it there. Write it '
            'again so it does what the comment asks and still matches EXACT; the same file again does not fix it. '
            'The comment:'
            '\n"""\n%s\n"""\nIts source in the PR:\n```cpp\n%s\n```' % (text, old.strip()))
    a = types.SimpleNamespace(worker=key, wt=common.CPP_CLONE, issue=b['issue'], rounds=8, seed=False, passes=2,
                              note=note, row_pin=b.get('row_pin'))
    with common.LOCK:
        ag.busy[key] += 1
    try:
        return harness.work(a, holds.current_guide(), ag.matched, row)
    except Exception as e:
        common.log('%s %s error: %s' % (key, addr, e))
        return None
    finally:
        with common.LOCK:
            ag.busy[key] -= 1
            common.LOCK.notify_all()


def drop_rows(ag, b, parent, addrs):
    """A commit on parent that takes addrs out of the PR: each one's src/ file, matches.csv and README.md lines."""
    env = dict(os.environ, GIT_INDEX_FILE=commits.index_file(ag))
    common.git('read-tree', parent, env=env)
    for f, pat in commits.LISTS.items():
        text = '\n'.join(x for x in common.git('show', '%s:%s' % (parent, f)).split('\n')
                         if not ((m := re.match(pat, x)) and m[1] in addrs))
        blob = common.git('hash-object', '-w', '--stdin', inp=text.encode('utf-8')).strip()
        common.git('update-index', '--add', '--cacheinfo', '100644,%s,%s' % (blob, f), env=env)
    for a in addrs:
        common.git('update-index', '--force-remove', 'src/%s.cpp' % a, 'fixes/%s.json' % a, env=env)
    return common.git('commit-tree', common.git('write-tree', env=env).strip(), '-p', parent, '-m',
                      '%s: take %s out for one more try (a review comment held them)\n\nAgent: %s'
                      % (b['issue'], ' '.join(addrs), ag.line)).strip()


def unblock_one(ag, b):
    if common.moved(b):   # (its branch can't be pushed to from here: GitHub shows the conflict, a person merges)
        return
    try:
        commits.merge_main(ag, b)
    except Exception as e:   # the PR stays as it is: GitHub shows the conflict, and the next look tries again
        why = re.sub(r'\b[0-9a-f]{40}\b', '(commit)', str(e))[:200]
        if b.get('stuck') != why:
            b['stuck'] = why
            common.log("%s batch %d: #%d: main is not merged in: %s" % (ag.name, b['num'], b['pr'], why))


REJECTED = ('non-fast-forward', 'fetch first')   # git push's words for a branch that moved on (the second: to commits this clone lacks)


def settle(ag, b):
    """A finalized batch whose last rows are done: push their matches to its PR (or carry them on) and release the rest."""
    new = common.late(b)
    for r in new:
        r['issue'] = b['issue']
    if new and push_late(ag, b) != 'OPEN':
        if not ag.cur():   # no batch to carry them into, and these held rows make nextbatch refuse to claim one:
            with common.LOCK:     # they start a batch of their own, which opens its own PR on the next tick
                ag.batches.append(dict(num=max(x['num'] for x in ag.batches) + 1, issue=b['issue'], claim=b['claim'], rows=[],
                                       queue=[], running={}, results={}, final=False, settled=False, pr=None, branch=None,
                                       tip=None, base=None, pushed=[], released=[]))
        cur = ag.cur()
        with common.LOCK:   # handed over: the next batch's PR has them, and this one no longer does (not counted as in two PRs)
            for r in new:
                cur['results'][r['addr']] = r
                cur['rows'].append(['-', r['addr'], r['size'], ''])
                cur.setdefault('carried', []).append(r['addr'])
                b['results'].pop(r['addr'], None)
                b.setdefault('handed', []).append(r['addr'])
            b['rows'] = [x for x in b['rows'] if x[1] not in b['handed']]
    releases.release(ag, b, [r for r in b['results'].values() if not r['exact'] and r['addr'] not in b['released']] +
            [r for r in new if r['addr'] not in b['pushed'] and r['addr'] not in b.get('handed', ())])
    if b.get('draft') and b['pr']:   # its last rows are done: the draft may merge now
        try:
            unblock_one(ag, b)
            try:
                near_share.share(ag, b)
            except Exception as e:   # never worth holding the matches back
                common.log('%s batch %d: near misses not shared: %s' % (ag.name, b['num'], str(e)[:150]))
            if b.get('rolling') or b.get('near'):   # its text still names rows that went on in the next PR
                b['told'] = None
                tell(ag, b)
            common.sh(['gh', 'pr', 'ready', str(b['pr']), '-R', common.CPP])
            b['draft'] = False
        except RuntimeError as e:   # closed or merged by hand meanwhile
            if pr_state(b) == 'OPEN':   # no: GitHub didn't answer. Again in a minute, or it stays a draft for good
                raise
            common.log('%s batch %d: #%d not marked ready: %s' % (ag.name, b['num'], b['pr'], str(e)[:150]))
    with common.LOCK:
        b['settled'] = True
        common.save()
    common.doing(ag, None)


def pr_state(b):
    return common.sh(['gh', 'pr', 'view', str(b['pr']), '-R', common.CPP, '--json', 'state', '-q', '.state']).strip()


def tell(ag, b):
    """The PR's text names the rows that run now and the matches not pushed yet, and no row that was handed back: nextbatch
    takes a row named in an open PR as held by it. Only when that changed."""
    with common.LOCK:
        now = [sorted(list(b['running']) + b['queue'] + [r['addr'] for r in common.late(b)]), len(b['pushed'])]
    if b.get('told') != now:
        common.gh_body(['pr', 'edit', str(b['pr']), '-R', common.CPP, '--title', pr_text.pr_title(ag, b)], pr_text.pr_body(ag, b))
        b['told'] = now
