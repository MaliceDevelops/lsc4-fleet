"""Near misses shared in a batch's PR (near-misses/), so the next agent starts from the closest source."""
import os, re
from lsc4fleet.matching import harness, inverse_draft, seeds
from lsc4fleet.core import common
from lsc4fleet.batches import claiming, commits


NEAR, NEAR_FILES = 80, 50   # share(): a miss with at least this % of its instructions equal is kept (the agent's `near_pct` replaces it), this many files a PR


def near_misses(ag, tip):
    """The agent's released misses worth keeping for others, closest first: [(words off, row)]: at least near_pct (else NEAR) % equal, all
    its compiles used. None that is matched, that main already keeps as close, or that was shared before."""
    done = set(re.findall(r'^([0-9A-F]{8}),', common.git('show', 'origin/main:matches.csv') + common.git('show', tip + ':matches.csv'), re.M))
    best, full, pct = {}, claiming.full_tries(ag), harness.BACKENDS.get(ag.keys[0], {}).get('near_pct') or NEAR
    for b in ag.batches:
        for a, r in list(b['results'].items()):
            eq, _, tot = (r.get('score') or '').partition('/')
            off = int(tot) - int(eq) if eq.isdigit() and tot.isdigit() else 0
            if r['exact']:
                done.add(a)
            elif (off > 0 and 100 * int(eq) >= pct * int(tot) and (r.get('early') or (r.get('runs') or 0) >= full) and r.get('src')
                  and not inverse_draft.mechanical(r['src']) and a in b['released']
                  and not r.get('shared') and (a not in best or off < best[a][0])):
                best[a] = off, r
    here = lambda rev: set(re.findall(r'([0-9A-F]{8})\.cpp', common.git('ls-tree', '--name-only', rev, seeds.NEAR_DIR + '/')))
    main, mine, out = here('origin/main'), here(tip), []
    for a, (off, r) in best.items():
        if a in done or a in main and a not in mine:   # (added on main meanwhile: the two would conflict)
            continue
        if a in main:
            m = re.match(r'// near miss: (\d+)/(\d+) ', common.git('show', 'origin/main:%s/%s.cpp' % (seeds.NEAR_DIR, a)))
            if not m or int(m[2]) - int(m[1]) <= off:
                continue
        out.append((off, r))
    return sorted(out, key=lambda x: (x[0], x[1]['addr']))


def share(ag, b):
    """The agent's `share_near`: its closest misses go in the C++ repo's near-misses folder, as one commit on the batch's PR
    right before that goes out for review. Never sooner: nextbatch.py takes a function an open PR names, in a file name
    too, as that PR's, so a draft would keep everyone else off them for hours."""
    if not harness.BACKENDS.get(ag.keys[0], {}).get('share_near') or not b.get('tip') or b.get('near') or common.moved(b):
        return
    env = dict(os.environ, GIT_INDEX_FILE=commits.index_file(ag))
    common.git('read-tree', b['tip'], env=env)
    kept = []
    for _, r in near_misses(ag, b['tip']):
        text = seeds.near_text(r, '%s batch %d, %d compiles' % (ag.model, b['num'], r['runs']))
        if text is None:
            continue
        blob = common.git('hash-object', '-w', '--stdin', inp=text.encode('utf-8')).strip()
        common.git('update-index', '--add', '--cacheinfo', '100644,%s,%s/%s.cpp' % (blob, seeds.NEAR_DIR, r['addr']), env=env)
        kept.append(r)
        if len(kept) == NEAR_FILES:
            break
    if not kept:
        return
    tip = common.git('commit-tree', common.git('write-tree', env=env).strip(), '-p', b['tip'], '-m',
              '%s: keep %d near misses (%s/)\n\nAgent: %s' % (b['issue'], len(kept), seeds.NEAR_DIR, ag.line)).strip()
    common.git(*common.CRED, 'push', '-q', common.remote(), '%s:refs/heads/%s' % (tip, b['branch']))
    with common.LOCK:
        b['tip'], b['near'] = tip, len(kept)
        for r in kept:
            r['shared'] = True
        common.save()
    common.log('%s batch %d: shared %d near misses in #%d' % (ag.name, b['num'], len(kept), b['pr']))
