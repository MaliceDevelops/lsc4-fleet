"""Faster GitHub reads for the fleet's copy of nextbatch.py.

`claiming.picker_source` inserts this text into the generated picker before its `main()` runs, so these definitions
shadow nextbatch's own. They return the same results, only with independent GitHub reads run in parallel and the
post-claim checks fetching the live-claim window instead of every comment again. They rely on the picker's globals
(`run`, `gh_json`, `bare`, ...); the fleet never imports this module, and tests exec it into that namespace.
"""
from concurrent.futures import ThreadPoolExecutor


def without_near(rows, near):
    """Rows without a shared near miss, keeping their order."""
    marked = set(near)
    return [a for a in rows if a not in marked]


def by_near(rows, near):
    """Rows without a shared near miss first, then those with one, keeping each group's order."""
    marked = set(near)
    return without_near(rows, near) + [a for a in rows if a in marked]


def _comment_counts(repo, numbers):
    """GitHub's total comment count for each issue, in one GraphQL request."""
    owner, name = repo.split('/', 1)
    fields = ' '.join('i%d:issue(number:%d){comments{totalCount}}' % (n, n) for n in numbers)
    query = 'query($owner:String!,$name:String!){repository(owner:$owner,name:$name){' + fields + '}}'
    data = gh_json('api', 'graphql', '-f', 'query=' + query, '-f', 'owner=' + owner, '-f', 'name=' + name)
    found = data['data']['repository']
    return {n: found['i%d' % n]['comments']['totalCount'] for n in numbers}


def _rest_comment(c):
    return {'body': c.get('body') or '', 'createdAt': c['created_at'],
            'author': {'login': (c.get('user') or {}).get('login') or ''}}


def full_comments(repo, issues):
    """Re-read the comments past `gh issue list`'s oldest 100 per issue, fetching pages in parallel."""
    heavy = [i for i in issues if len(i.get('comments') or []) >= 100]
    if not heavy:
        return issues
    totals = _comment_counts(repo, [i['number'] for i in heavy])
    jobs = [(i, page) for i in heavy
            for page in range(2, (int(totals.get(i['number'], 100)) + 99) // 100 + 1)]

    def read(job):
        issue, page = job
        out = run('gh', 'api', 'repos/%s/issues/%s/comments?per_page=100&page=%d' % (repo, issue['number'], page))
        return issue, page, [_rest_comment(c) for c in json.loads(out)]

    if jobs:
        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
            for issue, _, rows in pool.map(read, jobs):
                issue['comments'].extend(rows)
    return issues


def recent_cpp_issues(now):
    """Open C++ issues with only the comments a live claim can come from (the CPP_STALE_HOURS window).

    cpp_claims drops claims older than that window, so now_taken and cpp_beaten get the same answer without
    re-reading thousands of older comments and progress notes.
    """
    since = (now - datetime.timedelta(hours=CPP_STALE_HOURS)).strftime('%Y-%m-%dT%H:%M:%SZ')
    jq = '.[] | [.issue_url, .created_at, .user.login, .body]'

    def open_numbers():
        rows = gh_json('issue', 'list', '-R', CPP, '--state', 'open', '--limit', '200', '--json', 'number')
        return {i['number'] for i in rows}

    def recent_comments():
        out = run('gh', 'api', '--paginate', 'repos/%s/issues/comments?since=%s&per_page=100' % (CPP, since),
                  '--jq', jq)
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    with ThreadPoolExecutor(max_workers=2) as pool:
        numbers, rows = pool.submit(open_numbers), pool.submit(recent_comments)
        numbers, rows = numbers.result(), rows.result()
    found = {}
    for url, when, who, body in rows:
        m = re.search(r'/issues/(\d+)$', url or '')
        if m and int(m.group(1)) in numbers:
            found.setdefault(int(m.group(1)), []).append(
                {'createdAt': when, 'author': {'login': who or ''}, 'body': body or ''})
    for comments in found.values():
        comments.sort(key=lambda c: c['createdAt'])
    return [{'number': n, 'comments': found.get(n, [])} for n in sorted(numbers)]


def _bare_head(repo, me, since):
    """(last page, this user's rows on page 1) from one include-headers request."""
    out = run('gh', 'api', '-i', 'repos/%s/issues/comments?since=%s&per_page=100' % (repo, since))
    head, sep, body = out.partition('\r\n\r\n')
    if not sep:
        head, _, body = out.partition('\n\n')
    m = re.search(r'[?&]page=(\d+)>; rel="last"', head)
    pages = int(m.group(1)) if m else 1
    rows = json.loads(body) if body.strip() else []
    return pages, [tuple(c) for c in (
        [c.get('created_at'), c.get('issue_url'), c.get('body'), c.get('html_url')]
        for c in rows if ((c.get('user') or {}).get('login') or '') == me)]


def refuse_bare_releases(me):
    """Refuse bare releases, reading the comment pages in parallel (page 1's headers give the last page)."""
    since = max(BARE_SINCE, (datetime.datetime.now(datetime.timezone.utc)
                             - datetime.timedelta(days=14)).strftime('%Y-%m-%dT%H:%M:%SZ'))
    repos = (REPO, CPP)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = list(pool.map(lambda repo: _bare_head(repo, me, since), repos))
    jobs = [(repo, page) for repo, (pages, _) in zip(repos, first) for page in range(2, pages + 1)]
    mine = [row for _, (_, rows) in zip(repos, first) for row in rows]
    if jobs:
        jq = '.[] | select(.user.login == "%s") | [.created_at, .issue_url, .body, .html_url]' % me

        def page(job):
            repo, n = job
            out = run('gh', 'api', 'repos/%s/issues/comments?since=%s&per_page=100&page=%d' % (repo, since, n),
                      '--jq', jq)
            return [tuple(json.loads(line)) for line in out.splitlines() if line.strip()]

        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
            for chunk in pool.map(page, jobs):
                mine.extend(chunk)
    gone = bare(mine)
    if gone:
        sys.exit(
            f'REFUSED: {me} released rows with no word of what was tried: {" ".join(gone)}. '
            'Giving up leaves a line (JOIN.md section 12): add a comment on that issue (or edit the release) with '
            '`gave up: <reason>: <one line of what you tried>`, reason one of cause-not-found, '
            'needs-unwritten-function, harness-wrong, out-of-budget, below-bar, other '
            '(`gave up: other: not started` if you did nothing on them), then run this again.')


def sent_back(me):
    """`me`'s open PRs waiting on a fix: both repos' lists and each PR's comments read in parallel."""
    repos = ((REPO, ''), (CPP, 'C++ '))

    def listed(item):
        repo, tag = item
        rows = gh_json('pr', 'list', '-R', repo, '--state', 'open', '--limit', '500',
                       '--json', 'number,author,isDraft')
        return tag, repo, [p['number'] for p in rows
                           if ((p.get('author') or {}).get('login') or '') == me and not p.get('isDraft')]

    with ThreadPoolExecutor(max_workers=2) as pool:
        lists = list(pool.map(listed, repos))
    jobs = [(tag, repo, n) for tag, repo, nums in lists for n in nums]

    def detail(job):
        tag, repo, n = job
        v = gh_json('pr', 'view', str(n), '-R', repo, '--json', 'commits,comments,reviews')
        who = lambda x: (x.get('author') or {}).get('login') or ''
        words = [(c.get('createdAt'), who(c), c.get('body') or '') for c in v['comments']]
        words += [(r.get('submittedAt'), who(r), r.get('body') or '') for r in v['reviews']]
        return tag, n, waiting_on_you(v['commits'], words)

    out = []
    if jobs:
        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
            for tag, n, waiting in pool.map(detail, jobs):
                if waiting:
                    out.append(f'{tag}#{n}')
    return out, sum(len(nums) for _, _, nums in lists)


def cpp_systems():
    """The Rust map-batch issues and hand-outs read together, only the fields systems_map needs."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = pool.submit(gh_json, 'issue', 'list', '-R', REPO, '--state', 'open', '--label', 'map-batch',
                              '--limit', '3000', '--json', 'number,body')
        hands = pool.submit(handouts, REPO)
        _, systems = owners(reserving(hands.result()), systems_map(batches.result()))
    return systems


def cpp_inputs():
    """matches.csv, sdk_supplied.csv and README.md fetched together."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        files = [pool.submit(raw, path) for path in ('matches.csv', 'sdk_supplied.csv', 'README.md')]
        matched, supplied, readme = (f.result() for f in files)
    return ({x.upper() for x in HEX.findall(matched)},
            {x.upper() for x in HEX.findall(supplied)} | {x.upper() for x in not_here_yet(readme)})
