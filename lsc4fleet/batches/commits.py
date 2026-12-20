"""The commits the fleet makes: one per EXACT row, each compiled again from its committed text, main merged
into a PR's branch, and a branch someone else moved taken over."""
import collections, concurrent.futures, os, re, threading
from lsc4fleet.core import config
from lsc4fleet.matching import compile_compare, fix_record, row_commit, seeds
from lsc4fleet.core import common
from lsc4fleet.batches import holds


def fewer_volatile(src, exact):
    """Drop every `volatile` the match doesn't need (HOW-TO-MATCH.md: "Try without any `volatile` first"), one at a time,
    keeping each drop that stays EXACT. exact(src) compiles and says. Comments are left alone."""
    k = 0
    while True:
        hits = [m for m in re.finditer(r'\bvolatile\b\s*', src) if '//' not in src[src.rfind('\n', 0, m.start()) + 1:m.start()]]
        if k >= len(hits):
            return src
        m = hits[k]
        trial = src[:m.start()] + src[m.end():]
        if exact(trial):
            src = trial   # the next one now sits at index k
        else:
            k += 1


def verify_all(rows, exact_for, jobs=8, step=None):
    """Each row's volatile trimming and its last compile, `jobs` rows at a time (a compile is its own process, so the
    batch's PR opens in minutes, not half an hour): [(row, still EXACT)] in the rows' order. exact_for(row) gives that
    row's exact(text); step(n) is called as each row is done."""
    done, lk = [0], threading.Lock()

    def one(r):
        exact = exact_for(r)
        if 'volatile' in r['src']:
            n0, r['src'] = r['src'].count('volatile'), fewer_volatile(r['src'], exact)
            if r['src'].count('volatile') < n0:
                common.log('%s: dropped %d of %d volatile it did not need' % (r['addr'], n0 - r['src'].count('volatile'), n0))
        ok = exact(r['src'])
        with lk:
            done[0] += 1
            n = done[0]
        if step:
            step(n)
        return r, ok
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        return list(ex.map(one, rows))


def index_file(ag):
    """The git index build, share and merge_main write their trees with: in this checkout's state/, so a test run or a
    second checkout never shares it with this fleet (in the system temp folder one did, and its PR commits failed)."""
    return os.path.join(common.STATE_DIR, 'fleet-%s.idx' % ag.name)


def build(ag, parent, rows):
    """One commit per EXACT row on top of parent, each compiled again from its committed text; returns (tip, rows kept)."""
    env = dict(os.environ, GIT_INDEX_FILE=index_file(ag))
    csvt, readme, tip, kept = common.git('show', parent + ':matches.csv'), common.git('show', parent + ':README.md'), parent, []
    rows, head = sorted(rows, key=lambda r: int(r['addr'], 16)), common.ACTIVITY.get(ag.name)
    line = lambda r: '%s,%s,%s' % (r['addr'], r['sym'], r['flags'])
    ready = []
    for r in rows:   # as row_commit.commit: no notes and no path of this PC's, so the text checked below is the one committed
        if re.search(r'^%s,' % r['addr'], csvt, re.M):
            common.log('%s is already in matches.csv; skipped' % r['addr'])
        elif (src := row_commit.commit_text(r['src'], line(r))) is None:
            common.log('%s: its source names a place on this PC (your home or user name, this app, the XDK or the image); left out' % r['addr'])
        else:
            r['src'] = src
            ready.append(r)

    need = [r for r in ready if 'fix' not in r]   # rows from before records, and helpers' matches: made once, side by side
    if need:                                      # (fix_record.BUSY bounds how many run), and kept with the row for the next push
        with concurrent.futures.ThreadPoolExecutor(min(8, len(need))) as ex:
            for r, fix in zip(need, ex.map(lambda r: fix_record.make(common.CPP_CLONE, r, r.get('helper') or r.get('key') or ag.name), need)):
                r['fix'] = fix

    def show(what):   # live count for the portal; not logged, 600 lines would flood the log
        if head:
            common.ACTIVITY[ag.name] = ['%s: %s' % (head[0], what), head[1]]
            with common.LOCK:
                common.save()

    def exact_for(r):
        def exact(text):   # each compile alone in a fresh folder, not beside the other rows' files
            return compile_compare.score(compile_compare.compile_text(common.CPP_CLONE, text, r['addr'], r['sym'], r['flags']))[2]
        return exact
    for i, (r, ok) in enumerate(verify_all(ready, exact_for, step=lambda n: show('checked %d of %d' % (n, len(ready)))), 1):
        a = r['addr']
        show('commit %d of %d' % (i, len(ready)))
        if config.scrub(r['src']) != r['src']:
            common.log('%s: its source holds something shaped like a key; left out' % a); continue
        if row_commit.commit_text(r['src'], line(r)) != r['src']:   # (a volatile dropped inside a string can make one)
            common.log('%s: without its volatile it names a place on this PC; left out' % a); continue
        if not ok:
            common.log('%s does not verify from its own text; left out' % a); continue
        lines = csvt.splitlines()
        lines.insert(next((j for j in range(1, len(lines)) if int(lines[j][:8], 16) > int(a, 16)), len(lines)), line(r))
        csvt, readme = '\n'.join(lines) + '\n', row_commit.readme_insert(readme, a, r['src'], r['flags'])
        common.git('read-tree', tip, env=env)
        if common.git('ls-tree', '--name-only', tip, '%s/%s.cpp' % (seeds.NEAR_DIR, a)).strip():   # matched: the near miss goes (its README)
            common.git('update-index', '--force-remove', '%s/%s.cpp' % (seeds.NEAR_DIR, a), env=env)
        record = [('fixes/%s.json' % a, fix_record.text(r['fix']))] if r['fix'] else []   # what closed it (the C++ repo's fixes/README.md)
        for p, text in (('matches.csv', csvt), ('README.md', readme), ('src/%s.cpp' % a, r['src']), *record):
            blob = common.git('hash-object', '-w', '--stdin', inp=text.encode('utf-8')).strip()
            common.git('update-index', '--add', '--cacheinfo', '100644,%s,%s' % (blob, p), env=env)
        tree = common.git('write-tree', env=env).strip()
        tip = common.git('commit-tree', tree, '-p', tip, '-m', '%s: match %s (past the table)\n\nAgent: %s' % (r['issue'], a, r.get('line') or ag.line)).strip()
        kept.append(r)
        common.touch(ag)
    return tip, kept


LISTS = {'matches.csv': r'([0-9A-F]{8}),', 'README.md': r'\| ([0-9A-F]{8}) \|'}   # files with a row an address, in address order


def add_rows(old, ours, main, pat):
    """main's text with the rows ours added since old, each at its address; None when ours did more than add rows, or main
    has another row for one of their addresses."""
    key = lambda line: (m := re.match(pat, line)) and m[1]
    was, now, out = (collections.Counter(old.split('\n')), collections.Counter(ours.split('\n')), main.split('\n'))
    new, have = list((now - was).elements()), {key(x): x for x in out if key(x)}
    if was - now or not have or not all(map(key, new)) or len({key(x) for x in new}) < len(new):
        return None
    for x in new:
        if key(x) in have:
            if have[key(x)] != x:
                return None
            continue
        rows = [i for i, y in enumerate(out) if key(y)]
        out.insert(next((i for i in rows if int(key(out[i]), 16) > int(key(x), 16)), rows[-1] + 1), x)
    return '\n'.join(out)


def merge_main(ag, b):
    """Merge main into the batch's branch when the two conflict; returns whether it did. Every match adds a row to the same
    two lists, so a PR merged from anyone else can put each open one in conflict. Only what has one right answer is
    resolved: the lists keep both sides' rows; a near miss that either side deleted (it matched) goes, and one that both
    changed stays as main has it. Any other conflict raises: a person decides. Nothing is checked out, no source changes."""
    holds.fetch_main()
    main, tip, near = common.git('rev-parse', 'origin/main').strip(), b['tip'], seeds.NEAR_DIR + '/'
    tree, *clash = common.git('-c', 'merge.renames=false', 'merge-tree', '--write-tree', '-z', '--name-only', '--no-messages', main, tip,
                              ok=(0, 1)).rstrip('\0').split('\0')
    if not clash:
        return False
    if odd := [f for f in clash if f not in LISTS and not f.startswith(near)]:
        raise RuntimeError('both sides changed %s' % ', '.join(odd[:3]))
    old, env = common.git('merge-base', main, tip).strip(), dict(os.environ, GIT_INDEX_FILE=index_file(ag))
    common.git('read-tree', tree, env=env)
    for f in clash:
        if f in LISTS:
            text = add_rows(*(common.git('show', '%s:%s' % (x, f)) for x in (old, tip, main)), LISTS[f])
            if text is None:
                raise RuntimeError('both sides changed the same rows of %s' % f)
            blob = common.git('hash-object', '-w', '--stdin', inp=text.encode('utf-8')).strip()
        else:
            here = [common.git('ls-tree', '--format=%(objectname)', x, f).strip() for x in (main, tip)]
            blob = here[0] if all(here) else ''
        common.git('update-index', *(['--add', '--cacheinfo', '100644,%s,%s' % (blob, f)] if blob else ['--force-remove', f]), env=env)
    tree = common.git('write-tree', '--missing-ok', env=env).strip()   # (the clone fetches contents when they're read: main's own needn't be here)
    files = lambda x, y: set(common.git('diff', '--no-renames', '--name-only', x, y).splitlines())
    mine = files(old, tip)   # the PR must still change only what it changed, and its sources must be as they were checked
    if more := files(main, tree) - mine | {f for f in files(tip, tree) & mine if f not in LISTS and not f.startswith(near)}:
        raise RuntimeError('the merge would also change %s' % ', '.join(sorted(more)[:3]))
    new = common.git('commit-tree', tree, '-p', tip, '-p', main, '-m', "%s: merge main, keeping both sides' rows\n\nAgent: %s" % (b['issue'], ag.line)).strip()
    common.git(*common.CRED, 'push', '-q', common.remote(), '%s:refs/heads/%s' % (new, b['branch']))   # (refused if anyone else pushed there)
    with common.LOCK:
        b['tip'] = new
        common.save()
    common.log('%s batch %d: #%d conflicted with main; merged main into it (%s)' % (ag.name, b['num'], b['pr'], ', '.join(sorted(clash)[:3])))
    return True


def ours(tip, there):
    """Whether every commit after tip up to there is this fleet's: committed here (this clone's git identity) with an Agent
    line, as build() and merge_main() make them. Not a maintainer's fixup, nor GitHub's "Update branch" (GitHub commits it)."""
    try:
        common.git('merge-base', '--is-ancestor', tip, there)
    except RuntimeError:
        return False
    me = re.search(r'<([^>]*)>', common.git('var', 'GIT_COMMITTER_IDENT'))
    # (first parent: a merge of main, merge_main's, brings main's own commits, which aren't the branch's)
    msgs = [c.strip() for c in common.git('log', '--first-parent', '--format=%ce%n%B%x00', '%s..%s' % (tip, there)).split('\0') if c.strip()]
    return bool(me) and all(c.split('\n', 1)[0] == me[1] and '\nAgent: ' in c for c in msgs)


def adopt_remote(ag, b):
    """The branch on GitHub as this batch's own, when it is b['tip'] or comes after it with only this fleet's commits (ours):
    a run stopped between its push and its save (a Restart mid-push) left it ahead. Its matches.csv rows past b['tip'] count
    as pushed. True when it took it; False for anything else (someone else's commits): the push's refusal then stands, and
    unblock's "someone works on it" leaves the PR alone. Clears b['pushing'] either way."""
    ref = 'refs/fleet/%s-%d' % (ag.name, b['num'])   # its own ref: FETCH_HEAD is every fetch's in this clone (fetch_main, the other fleet)
    try:
        common.git(*common.CRED, 'fetch', '-q', common.remote(), '+refs/heads/%s:%s' % (b['branch'], ref))   # (your fork, when it pushes there)
        there = common.git('rev-parse', ref).strip()
    finally:
        common.git('update-ref', '-d', ref, ok=(0, 1))
    if there != b['tip'] and not ours(b['tip'], there):
        with common.LOCK:
            b.pop('pushing', None)
            common.save()
        return False
    added = [a for a in re.findall(r'^\+([0-9A-F]{8}),', common.git('diff', b['tip'], there, '--', 'matches.csv'), re.M)
             if a in b['results']]   # (only this batch's: a merge of main, merge_main, brings main's rows too)
    with common.LOCK:
        b['tip'] = there
        b['pushed'] += [a for a in added if a not in b['pushed']]
        b.pop('pushing', None)
        common.save()
    if added:
        common.log('%s batch %d: #%d already had %d rows a stopped run pushed; took its branch as it is' % (ag.name, b['num'], b['pr'], len(added)))
    return True
